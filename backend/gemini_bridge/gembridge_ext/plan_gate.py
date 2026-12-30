"""Plan Gate enforcement, post-execution credential tracking, and MCP plan tools."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from mcp.types import ToolAnnotations

from ..permission_scope import Scope
from . import plan_store
from .multi_engine.config import get_multi_engine_config
from .multi_engine.delegate_guard import _normalize_repo_rel_path

PLAN_ACTIONS = frozenset({"plan_upsert", "plan_step", "plan_complete"})
EXEMPT_TOOLS = frozenset({
    "plan_upsert",
    "plan_step",
    "plan_complete",
    "ctl_todo",
    "ctl_report",
    "workspace_memory_update",
    "checkpoints_restore",
})
MAJOR_GATED_TOOLS = frozenset({
    "agent_delegate",
    "patch_project_files",
    "write_project_files",
    "delete_file",
    "git_ship",
})
WRITE_PERMISSIONS = frozenset({"write", "delete", "push", "command"})


def get_plan_mode(state_dir: Path | str | None) -> str:
    if state_dir is None:
        return "off"
    try:
        cfg = get_multi_engine_config(Path(state_dir), include_env=False)
        mode = str(cfg.get("planMode") or "off").strip().lower()
        return mode if mode in ("off", "major", "strict") else "off"
    except Exception:
        return "off"


def _matches_scope(rel_path: str, allowed_patterns: list[str]) -> bool:
    norm = rel_path.replace("\\", "/").strip("/")
    if not norm or norm == ".":
        return True
    fold = os.name == "nt"
    cand = norm.lower() if fold else norm
    for raw_pat in allowed_patterns:
        pat = str(raw_pat or "").replace("\\", "/").strip("/")
        if not pat:
            continue
        if pat == ".":
            return True
        target = pat.lower() if fold else pat
        if cand == target or cand.startswith(target + "/"):
            return True
    return False


def _collect_candidate_paths(action: str, args: dict[str, Any], scope: Any, project_root: Path | None) -> list[str]:
    raw_items: list[str] = []
    if action == "agent_delegate":
        for x in (args.get("target_files") or []):
            if isinstance(x, str) and x.strip():
                raw_items.append(x.strip())
    for t in (getattr(scope, "targets", None) or ()):
        if isinstance(t, str) and t.strip():
            raw_items.append(t.strip())
    out: list[str] = []
    seen: set[str] = set()
    for raw in raw_items:
        rel = _normalize_repo_rel_path(raw, project_root)
        if not rel or rel == ".":
            continue
        key = rel.lower() if os.name == "nt" else rel
        if key not in seen:
            seen.add(key)
            out.append(rel)
    return out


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
                "请先调用 plan_upsert(..., submit=True) 提交规划并等待用户在侧栏「规划」页审批激活。"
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
                "请等待用户在侧栏「规划」页重新审批后再继续执行。"
            ),
            "plan_id": active["id"],
            "approved_revision": arev,
            "out_of_scope": [],
        }

    if mode == "strict" and action == "agent_delegate":
        raw_tf = [str(x or "").strip() for x in (args.get("target_files") or []) if str(x or "").strip()]
        if not raw_tf:
            return {
                "decision": "deny",
                "reason": f"strict 模式下 agent_delegate 必须显式指定 target_files（当前计划 #{active['id']}）。",
                "plan_id": active["id"],
                "approved_revision": active["approved_revision"],
                "out_of_scope": [],
            }

    allowed_targets = active.get("target_files") or []
    if allowed_targets:
        candidates = _collect_candidate_paths(action, args, scope, project_root)
        out_of_scope = [c for c in candidates if not _matches_scope(c, allowed_targets)]
        if out_of_scope:
            preview_list = ", ".join(out_of_scope[:4])
            extra = f" 等 {len(out_of_scope)} 项" if len(out_of_scope) > 4 else ""
            return {
                "decision": "ask",
                "reason": f"[超出计划 #{active['id']} 范围] {preview_list}{extra}",
                "plan_id": active["id"],
                "approved_revision": active["approved_revision"],
                "out_of_scope": out_of_scope,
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


_EXT_ENGINE_MAP = {
    "gemini_web": "gemini",
    "gemini": "gemini",
    "copilot_web": "copilot",
    "copilot": "copilot",
}


_PENDING_REVIEW_JOBS: dict[str, tuple[str, str, int, str]] = {}


def _remember_review_job(job_id: str, project_id: str, plan_id: str, change_version: int, engine: str) -> None:
    jid = str(job_id or "").strip()
    if not jid or not plan_id:
        return
    if len(_PENDING_REVIEW_JOBS) >= 128:
        _PENDING_REVIEW_JOBS.pop(next(iter(_PENDING_REVIEW_JOBS)), None)
    _PENDING_REVIEW_JOBS[jid] = (project_id, plan_id, int(change_version), engine)


def on_tool_succeeded(
    state_dir: Path | str | None,
    *,
    action: str,
    args: dict[str, Any] | None,
    scope: Any,
    result: Any,
) -> None:
    """Track write change_version and verification credentials on successful tool execution."""
    if state_dir is None:
        return
    project_id = str(getattr(scope, "project", "") or "").strip()
    if not project_id:
        return
    req_args = args if isinstance(args, dict) else {}
    data = getattr(result, "structuredContent", None)
    if not isinstance(data, dict) and isinstance(result, dict):
        data = result

    if action == "project_scout":
        if isinstance(data, dict):
            mode_val = str(data.get("mode") or req_args.get("mode") or "").strip().lower()
            if mode_val == "verify" and data.get("ok") is True and str(data.get("status") or "").strip().lower() == "completed":
                plan_store.record_verification(state_dir, project_id, "scout_verify")
        return

    if action == "agent_consult":
        if bool(req_args.get("review")) and isinstance(data, dict) and data.get("ok") is not False:
            is_batch = isinstance(data.get("jobs"), list)
            raw_jobs = [j for j in data["jobs"] if isinstance(j, dict)] if is_batch else [data]
            completed_engines: list[str] = []
            ok_count = 0
            for j in raw_jobs:
                st = str(j.get("status") or "").strip().lower()
                raw_eng = str(j.get("engine") or ("" if is_batch else req_args.get("engine") or "")).strip().lower()
                mapped = _EXT_ENGINE_MAP.get(raw_eng)
                jid = str(j.get("jobId") or "").strip()
                if st == "completed" and not j.get("error") and j.get("ok") is not False:
                    ok_count += 1
                    if mapped and mapped not in completed_engines:
                        completed_engines.append(mapped)
                    if jid:
                        _PENDING_REVIEW_JOBS.pop(jid, None)
                elif st == "running" and jid and mapped:
                    act = plan_store.get_active_plan(state_dir, project_id)
                    if act is not None:
                        _remember_review_job(jid, project_id, str(act["id"]), int(act["change_version"]), mapped)
            if completed_engines or (not is_batch and ok_count == 1):
                plan_store.record_verification(state_dir, project_id, "ext_review", engines=completed_engines or None)
        return

    if action == "agent_job_status":
        has_explicit_ids = bool(str(req_args.get("job_id") or "").strip() or req_args.get("job_ids"))
        if has_explicit_ids and isinstance(data, dict) and data.get("ok") is not False:
            if isinstance(data.get("jobs"), list):
                raw_jobs = [j for j in data["jobs"] if isinstance(j, dict)]
            elif isinstance(data.get("job"), dict):
                raw_jobs = [data["job"]]
            else:
                raw_jobs = []
            for j in raw_jobs:
                jid = str(j.get("jobId") or "").strip()
                rec = _PENDING_REVIEW_JOBS.get(jid) if jid else None
                if not rec:
                    continue
                rec_proj, rec_plan_id, rec_cv, rec_eng = rec
                j_proj = str(j.get("projectId") or "").strip()
                if rec_proj != project_id or (j_proj and j_proj != project_id):
                    continue
                st = str(j.get("status") or "").strip().lower()
                if st == "completed" and not j.get("error"):
                    _PENDING_REVIEW_JOBS.pop(jid, None)
                    plan_store.record_verification(
                        state_dir, project_id, "ext_review",
                        engines=[rec_eng], expected_plan_id=rec_plan_id, expected_change_version=rec_cv,
                    )
                elif st in ("failed", "cancelled", "timeout"):
                    _PENDING_REVIEW_JOBS.pop(jid, None)
        return

    if action in EXEMPT_TOOLS:
        return
    perms = set(getattr(scope, "permissions", ()) or ())
    if action == "agent_delegate" or (perms & WRITE_PERMISSIONS):
        if action in ("apply_patch", "patch_project_files"):
            if req_args.get("dry_run") or (isinstance(data, dict) and data.get("written") is False):
                return
        if action == "delete_file" and str(req_args.get("mode") or "").strip().lower() == "preview":
            return
        plan_store.bump_change_version(state_dir, project_id)


def register_plan_tools(ctx: Any, state_dir: Path) -> None:
    """Register zero-approval MCP planning tools on PluginContext."""
    mcp = ctx.mcp

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
    def plan_upsert(
        title: str = "",
        goal: str = "",
        plan_id: str = "",
        difficulty: str = "medium",
        reuse_checked: bool | None = None,
        reuse_note: str = "",
        author_engine: str = "",
        reviewer_engine: str | None = None,
        reviewer_engines: list[str] | None = None,
        commit_mode: str = "manual",
        review_timing: str | None = None,
        target_files: list[str] | None = None,
        steps: list[dict[str, Any]] | None = None,
        submit: bool = False,
        worktree: str = "",
        project: str | None = None,
    ) -> dict[str, Any]:
        """创建或更新项目规划草稿；传 submit=true 提交用户审批（需填 title 且确认 reuse_checked=true 或填 reuse_note）。steps 支持 id, title, what, why, check, difficulty, author_engine, reviewer_engines。"""
        project_id, _, _ = ctx.projects.select(project, None)
        plan = plan_store.upsert_plan(
            state_dir,
            project_id=project_id,
            plan_id=plan_id,
            worktree=worktree or None,
            title=title or None,
            goal=goal or None,
            difficulty=difficulty or None,
            reuse_checked=reuse_checked,
            reuse_note=reuse_note or None,
            author_engine=author_engine or None,
            reviewer_engine=reviewer_engine,
            reviewer_engines=reviewer_engines,
            commit_mode=commit_mode or None,
            review_timing=review_timing,
            target_files=target_files,
            steps=steps,
            submit=submit,
            from_user=False,
        )
        return {"ok": True, "plan": plan}

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
    def plan_step(
        plan_id: str,
        step_id: str,
        status: str,
        note: str = "",
        job_id: str = "",
        project: str | None = None,
    ) -> dict[str, Any]:
        """更新规划中某一步骤的状态（pending/in_progress/done/skipped）与检查点备注。"""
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
        """将规划标记为完成（done）。若期间有代码改动且计划要求核验，将校验对应复核/外审凭据。"""
        project_id, _, _ = ctx.projects.select(project, None)
        existing = plan_store.get_plan(state_dir, plan_id)
        if existing is None:
            raise ValueError(f"Plan not found: {plan_id}")
        if existing["project_id"] != project_id:
            raise ValueError(f"Plan {plan_id} belongs to project {existing['project_id']}, not {project_id}")
        if existing["status"] in ("draft", "pending_approval"):
            raise PermissionError(f"计划 #{plan_id} 尚未激活（当前状态：{existing['status']}），不能结单。")
        plan = plan_store.complete_plan(state_dir, plan_id, summary=summary, force=False)
        return {"ok": True, "plan": plan}

    def resolve_plans(resolver, cid, action, arguments):
        project_id, _, _ = resolver.projects.select(arguments.get("project"), None)
        return Scope(project_id, (), [], action)

    ctx.register_tools(PLAN_ACTIONS, resolve_plans)
