"""Plan Gate enforcement, post-execution credential tracking, and MCP plan tools."""
from __future__ import annotations

from pathlib import Path
import threading
import time
from typing import Any

from mcp.types import ToolAnnotations

from ..permission_scope import Scope
from . import plan_policy, plan_store
from .multi_engine.config import get_multi_engine_config

PLAN_ACTIONS = frozenset({"plan_upsert", "plan_step", "plan_complete"})
EXEMPT_TOOLS = frozenset({
    "plan_upsert",
    "plan_step",
    "plan_complete",
    "ctl_todo",
    "ctl_report",
    "workspace_memory_update",
    "checkpoints_restore",
    "git_ship",
    "run_checks",
})
MAJOR_GATED_TOOLS = frozenset({
    "agent_delegate",
    "patch_project_files",
    "write_project_files",
    "delete_file",
})
WRITE_PERMISSIONS = frozenset({"write", "delete", "push", "command"})
CHANGE_VERSION_PERMISSIONS = frozenset({"write", "delete"})


def get_plan_mode(state_dir: Path | str | None) -> str:
    if state_dir is None:
        return "off"
    try:
        cfg = get_multi_engine_config(Path(state_dir), include_env=False)
        mode = str(cfg.get("planMode") or "off").strip().lower()
        return mode if mode in ("off", "major", "strict") else "off"
    except Exception:
        return "off"


def check_plan_gate(
    state_dir: Path | str | None,
    *,
    action: str,
    args: dict[str, Any],
    scope: Any,
    project_root: Path | None = None,
) -> dict[str, Any]:
    """Evaluate active plan requirement and target_files scope for a tool call."""
    allow = {"decision": "allow", "reason": "", "plan_id": "", "approved_revision": 0, "out_of_scope": []}
    if state_dir is None or action in EXEMPT_TOOLS:
        return allow
    mode = get_plan_mode(state_dir)
    if mode == "off":
        return allow
    perms = set(getattr(scope, "permissions", ()) or ())
    if action != "agent_delegate" and not (perms & WRITE_PERMISSIONS):
        return allow
    if mode == "major" and action not in MAJOR_GATED_TOOLS:
        return allow

    project_id = str(getattr(scope, "project", "") or "").strip()
    active = plan_store.get_active_plan(state_dir, project_id)
    if active is None:
        return {
            "decision": "deny",
            "reason": (
                f"当前项目「{project_id}」无已激活的规划（planMode={mode}），本次写入已拦截。"
                "请先调用 plan_upsert(..., submit=True) 提交规划并等待用户在侧栏「规划」页审批激活。\n"
                f"{plan_policy.format_gate_guidance('no_active_plan', mode=mode)}"
            ),
            "plan_id": "",
            "approved_revision": 0,
            "out_of_scope": [],
        }

    rev = int(active.get("revision") or 1)
    arev = int(active.get("approved_revision") or 0)
    if rev != arev:
        return {
            "decision": "deny",
            "reason": (
                f"当前激活计划 #{active['id']} 已被修改（revision={rev} != approved_revision={arev}），"
                "请等待用户在侧栏「规划」页重新审批后再继续执行。\n"
                f"{plan_policy.format_gate_guidance('revision_mismatch', mode=mode, plan=active)}"
            ),
            "plan_id": active["id"],
            "approved_revision": arev,
            "out_of_scope": [],
        }

    if action == "agent_delegate":
        locked_author, lock_src = plan_policy.resolve_locked_author_engine(active)
        if locked_author:
            req_engine = str(args.get("engine") or "").strip().lower()
            is_host_lock_violation = locked_author == "host" and not bool(args.get("explicit_override"))
            is_ext_mismatch = (
                bool(req_engine)
                and req_engine != "auto"
                and req_engine != locked_author
                and not bool(args.get("explicit_override"))
            )
            if is_host_lock_violation or is_ext_mismatch:
                detail = (
                    "锁定由宿主直接执行，禁止委派给外部引擎"
                    if is_host_lock_violation
                    else f"本次 agent_delegate 显式指定了 {req_engine}"
                )
                return {
                    "decision": "deny",
                    "reason": (
                        f"执行方门禁拦截：{lock_src}已锁定执行方为 {locked_author}，"
                        f"{detail}（当前计划 #{active['id']}）。\n"
                        f"{plan_policy.format_gate_guidance('author_mismatch', mode=mode, plan=active)}"
                    ),
                    "plan_id": active["id"],
                    "approved_revision": active["approved_revision"],
                    "out_of_scope": [],
                }

    if mode == "strict" and action == "agent_delegate":
        raw_tf = [str(x or "").strip() for x in (args.get("target_files") or []) if str(x or "").strip()]
        if not raw_tf:
            return {
                "decision": "deny",
                "reason": (
                    f"strict 模式下 agent_delegate 必须显式指定 target_files（当前计划 #{active['id']}）。\n"
                    f"{plan_policy.format_gate_guidance('missing_target_files', mode=mode, plan=active)}"
                ),
                "plan_id": active["id"],
                "approved_revision": active["approved_revision"],
                "out_of_scope": [],
            }

    return {
        "decision": "allow",
        "reason": "",
        "plan_id": active["id"],
        "approved_revision": active["approved_revision"],
        "out_of_scope": [],
    }


def revalidate_approved_plan(state_dir: Path | str | None, project_id: str, snapshot: dict[str, Any]) -> bool:
    """Ensure an approved write still matches the active plan and approved_revision."""
    pg = snapshot.get("planGate") if isinstance(snapshot, dict) else None
    if not isinstance(pg, dict) or not pg.get("planId"):
        return True
    if state_dir is None:
        return True
    active = plan_store.get_active_plan(state_dir, project_id)
    if active is None:
        return False
    return (
        active["id"] == pg.get("planId")
        and int(active["approved_revision"]) == int(pg.get("approvedRevision") or 0)
        and int(active["revision"]) == int(active["approved_revision"])
    )


def on_tool_succeeded(
    state_dir: Path | str | None,
    *,
    action: str,
    args: dict[str, Any] | None,
    scope: Any,
    result: Any,
) -> None:
    """Track write change_version on successful file-mutating tool execution."""
    if state_dir is None or action in EXEMPT_TOOLS:
        return
    project_id = str(getattr(scope, "project", "") or "").strip()
    if not project_id:
        return
    req_args = args if isinstance(args, dict) else {}
    data = getattr(result, "structuredContent", None)
    if not isinstance(data, dict) and isinstance(result, dict):
        data = result

    if action == "agent_delegate":
        if isinstance(data, dict):
            if data.get("readonly") is True or data.get("ok") is False:
                return
            changed = data.get("changedFiles")
            if isinstance(changed, list) and len(changed) == 0:
                return
        plan_store.bump_change_version(state_dir, project_id)
        return

    perms = set(getattr(scope, "permissions", ()) or ())
    if not (perms & CHANGE_VERSION_PERMISSIONS):
        return
    if action in ("apply_patch", "patch_project_files"):
        if req_args.get("dry_run") or (isinstance(data, dict) and data.get("written") is False):
            return
    if action == "delete_file" and str(req_args.get("mode") or "").strip().lower() == "preview":
        return
    plan_store.bump_change_version(state_dir, project_id)


_WAIT_LOCK = threading.Lock()
_ACTIVE_WAITS: dict[str, tuple[threading.Event, list[str]]] = {}


def get_waiting_plan_id() -> str:
    """Return the first plan_id currently blocked in _wait_for_plan_approval, or ''."""
    with _WAIT_LOCK:
        return next(iter(_ACTIVE_WAITS), "")


def cancel_plan_wait(plan_id: str = "") -> dict[str, Any]:
    """Immediately wake up _wait_for_plan_approval without aborting any running task."""
    cid = str(plan_id or "").strip()
    cancelled: list[str] = []
    with _WAIT_LOCK:
        if cid:
            slot = _ACTIVE_WAITS.get(cid)
            if slot is not None:
                slot[1][0] = "user_cancelled"
                slot[0].set()
                cancelled.append(cid)
        else:
            for pid, slot in _ACTIVE_WAITS.items():
                slot[1][0] = "user_cancelled"
                slot[0].set()
                cancelled.append(pid)
    return {"ok": True, "cancelled": bool(cancelled), "planIds": cancelled}


DEFAULT_SUBMIT_WAIT_SEC = 45
MAX_WAIT_SEC = 60


def _wait_for_plan_approval(state_dir: Path, plan: dict[str, Any], wait_sec: int, warn: str) -> dict[str, Any]:
    clamped_wait = max(0, min(MAX_WAIT_SEC, int(wait_sec or 0)))
    if clamped_wait > 0 and plan.get("status") == "pending_approval" and plan.get("archived_at") is None:
        pid = str(plan["id"])
        slot: tuple[threading.Event, list[str]] = (threading.Event(), [""])
        ev, reason_box = slot
        with _WAIT_LOCK:
            prev = _ACTIVE_WAITS.get(pid)
            if prev is not None:
                if not prev[1][0]:
                    prev[1][0] = "superseded"
                prev[0].set()
            _ACTIVE_WAITS[pid] = slot
        deadline = time.monotonic() + clamped_wait
        latest: dict[str, Any] | None = plan
        woken = False
        try:
            while time.monotonic() < deadline:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                if ev.wait(timeout=min(0.5, remaining)):
                    woken = True
                    latest = plan_store.get_plan(state_dir, pid)
                    break
                latest = plan_store.get_plan(state_dir, pid)
                if latest is None:
                    return {"ok": True, "plan": None, "deleted": True}
                if latest.get("status") != "pending_approval" or latest.get("archived_at") is not None:
                    break
        finally:
            with _WAIT_LOCK:
                if _ACTIVE_WAITS.get(pid) is slot:
                    _ACTIVE_WAITS.pop(pid, None)
                wake_reason = reason_box[0]
        if woken:
            if wake_reason == "superseded":
                res: dict[str, Any] = {
                    "ok": True,
                    "plan": latest,
                    "waiting": False,
                    "waitingCancelled": False,
                    "waitingSuperseded": True,
                }
            else:
                res = {
                    "ok": True,
                    "plan": latest,
                    "waiting": False,
                    "waitingCancelled": True,
                    "hint": "用户已主动点击停止等待审批，请立即停止轮询并回复用户。",
                }
            if warn:
                res["warning"] = warn
            return res
        still_waiting = bool(latest and latest.get("status") == "pending_approval" and latest.get("archived_at") is None)
        res = {
            "ok": True,
            "plan": latest,
            "waiting": still_waiting,
        }
        if still_waiting:
            res["hint"] = (
                f'用户仍在审阅规划，请调用 plan_upsert(plan_id="{pid}", wait_sec={DEFAULT_SUBMIT_WAIT_SEC}) '
                "继续零写库轮询等待审批，直到状态变更为 active/deleted 或收到 waitingCancelled=true。"
            )
        if warn:
            res["warning"] = warn
        return res
    res = {"ok": True, "plan": plan}
    if warn:
        res["warning"] = warn
    return res


def register_plan_tools(ctx: Any, state_dir: Path) -> None:
    """Register zero-approval MCP planning tools on PluginContext."""
    mcp = ctx.mcp

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
    def plan_upsert(
        title: str | None = None,
        goal: str | None = None,
        plan_id: str = "",
        difficulty: str | None = None,
        reuse_checked: bool | None = None,
        reuse_note: str | None = None,
        author_engine: str | None = None,
        reviewer_engine: str | None = None,
        reviewer_engines: list[str] | None = None,
        commit_mode: str | None = None,
        review_timing: str | None = None,
        target_files: list[str] | None = None,
        steps: list[dict[str, Any]] | None = None,
        step_overrides: dict[str, Any] | None = None,
        expected_revision: int | None = None,
        submit: bool = False,
        wait_sec: int | None = None,
        worktree: str | None = None,
        project: str | None = None,
    ) -> dict[str, Any]:
        """创建或更新项目规划草稿；传 submit=true 提交用户审批（需填 title 且确认 reuse_checked=true 或填 reuse_note），submit=true 默认零写库等待审批（可由用户随时停止），超时返回 waiting=true 时按 hint 传 plan_id 续等。"""
        project_id, _, _ = ctx.projects.select(project, None)
        plan = plan_store.upsert_plan(
            state_dir, project_id=project_id, plan_id=plan_id, worktree=worktree, title=title, goal=goal,
            difficulty=difficulty, reuse_checked=reuse_checked, reuse_note=reuse_note, author_engine=author_engine,
            reviewer_engine=reviewer_engine, reviewer_engines=reviewer_engines, commit_mode=commit_mode,
            review_timing=review_timing, target_files=target_files, steps=steps, step_overrides=step_overrides,
            expected_revision=expected_revision, submit=submit, from_user=False,
        )
        effective_wait = (DEFAULT_SUBMIT_WAIT_SEC if submit else 0) if wait_sec is None else int(wait_sec)
        return _wait_for_plan_approval(state_dir, plan, effective_wait, plan_policy.routing_drift_warning(plan))

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
    def plan_step(
        plan_id: str,
        step_id: str,
        status: str,
        note: str = "",
        job_id: str = "",
        project: str | None = None,
    ) -> dict[str, Any]:
        """更新规划中某一步骤的状态（pending/in_progress/done/skipped）与检查点备注（仅 active 规划允许）。"""
        project_id, _, _ = ctx.projects.select(project, None)
        existing = plan_store.get_plan(state_dir, plan_id)
        if existing is None:
            raise ValueError(f"Plan not found: {plan_id}")
        if existing["project_id"] != project_id:
            raise ValueError(f"Plan {plan_id} belongs to project {existing['project_id']}, not {project_id}")
        plan = plan_store.update_step(state_dir, plan_id, step_id, status, note=note, job_id=job_id)
        return {"ok": True, "plan": plan}

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
    def plan_complete(
        plan_id: str,
        summary: str = "",
        project: str | None = None,
    ) -> dict[str, Any]:
        """将规划标记为完成（done）。仅在全部步骤 done 且所有必需复核/外审明确返回 completed 后调用，严禁与未完成的 project_scout 续等打包同轮调用。"""
        project_id, _, _ = ctx.projects.select(project, None)
        existing = plan_store.get_plan(state_dir, plan_id)
        if existing is None:
            raise ValueError(f"Plan not found: {plan_id}")
        if existing["project_id"] != project_id:
            raise ValueError(f"Plan {plan_id} belongs to project {existing['project_id']}, not {project_id}")
        try:
            plan = plan_store.complete_plan(state_dir, plan_id, summary=summary, force=False)
        except PermissionError as exc:
            return {
                "ok": False,
                "blocked": True,
                "status": "blocked",
                "reason": str(exc),
                "reminder": "前面有步骤或核验尚未完成，禁止结单；请等待全部步骤与复核/外审明确返回 completed 后，再单独调用 plan_complete。",
                "plan": existing,
            }
        return {"ok": True, "plan": plan}

    def resolve_plans(resolver, cid, action, arguments):
        project_id, _, _ = resolver.projects.select(arguments.get("project"), None)
        return Scope(project_id, (), [], action)

    ctx.register_tools(PLAN_ACTIONS, resolve_plans)
