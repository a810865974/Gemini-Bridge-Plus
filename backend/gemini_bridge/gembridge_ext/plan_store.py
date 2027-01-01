"""SQLite-backed Plan Store and Native Control-Plane Ops (MIT, clean-room)."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import time
from typing import Any
import uuid

from ..settings import read_json
from .plan_policy import (
    EXT_ENGINES, VALID_AUTHOR_ENGINES, VALID_COMMIT_MODES, VALID_DIFFICULTIES,
    VALID_REVIEW_TIMINGS, VALID_STATUSES, VALID_STEP_STATUSES,
    approval_spec, clean_choice, evaluate_completion, format_gate_guidance,
    format_reviewer_engines, norm_commit_mode, norm_reviewer_engines,
    norm_target_files, normalize_plan_patch, resolve_effective_reviews,
)

__all__ = [
    "PLAN_OP_HANDLERS", "VALID_AUTHOR_ENGINES", "VALID_COMMIT_MODES", "VALID_DIFFICULTIES",
    "VALID_REVIEW_TIMINGS", "VALID_STATUSES", "VALID_STEP_STATUSES",
]

_PLANS_DDL = """
CREATE TABLE IF NOT EXISTS plans(
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, worktree TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '', goal TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'draft',
    difficulty TEXT NOT NULL DEFAULT 'medium', reuse_checked INTEGER NOT NULL DEFAULT 0,
    reuse_note TEXT NOT NULL DEFAULT '', author_engine TEXT NOT NULL DEFAULT '',
    reviewer_engine TEXT NOT NULL DEFAULT '', commit_mode TEXT NOT NULL DEFAULT 'manual',
    review_timing TEXT NOT NULL DEFAULT 'end', target_files_json TEXT NOT NULL DEFAULT '[]',
    steps_json TEXT NOT NULL DEFAULT '[]', summary TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL DEFAULT 1, approved_revision INTEGER NOT NULL DEFAULT 0,
    change_version INTEGER NOT NULL DEFAULT 0, scout_verified_version INTEGER NOT NULL DEFAULT 0,
    ext_reviewed_version INTEGER NOT NULL DEFAULT 0, ext_review_stamps_json TEXT NOT NULL DEFAULT '{}',
    defaults_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL, updated_at REAL NOT NULL,
    activated_at REAL, completed_at REAL, archived_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_plans_active_project ON plans(project_id) WHERE status='active';
CREATE INDEX IF NOT EXISTS idx_plans_project_status ON plans(project_id, status, updated_at DESC);
"""


def ensure_tables(db: Any) -> None:
    """Idempotently create the plans table, indexes, and missing columns."""
    db.executescript(_PLANS_DDL)
    cols = {row[1] for row in db.execute("PRAGMA table_info(plans)").fetchall()}
    if "review_timing" not in cols:
        db.execute("ALTER TABLE plans ADD COLUMN review_timing TEXT NOT NULL DEFAULT 'end'")
    if "ext_review_stamps_json" not in cols:
        db.execute("ALTER TABLE plans ADD COLUMN ext_review_stamps_json TEXT NOT NULL DEFAULT '{}'")
    if "defaults_json" not in cols:
        db.execute("ALTER TABLE plans ADD COLUMN defaults_json TEXT NOT NULL DEFAULT '{}'")


def _get_store(state_dir: Path | str):
    from ..control_store import get_store

    return get_store(Path(state_dir) / "control.sqlite3")


def _parse_json_list(raw: Any) -> list[Any]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except (TypeError, ValueError):
        return []


def _parse_stamps(raw: Any) -> dict[str, int]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {str(k): int(v) for k, v in parsed.items() if str(k) in EXT_ENGINES and isinstance(v, (int, float))}


def _parse_defaults(raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def _build_defaults_snapshot(plan: dict[str, Any]) -> dict[str, Any]:
    steps_map = {
        str(s["id"]): {
            "author_engine": str(s.get("author_engine") or ""),
            "reviewer_engines": None if s.get("reviewer_engines") is None else list(s.get("reviewer_engines")),
        }
        for s in (plan.get("steps") or []) if isinstance(s, dict) and s.get("id")
    }
    return {
        "author_engine": str(plan.get("author_engine") or ""),
        "reviewer_engines": list(plan.get("reviewer_engines") or []),
        "commit_mode": str(plan.get("commit_mode") or "manual"),
        "review_timing": str(plan.get("review_timing") or "end"),
        "steps": steps_map,
    }


def _load_project_roots(state_dir: Path | str) -> dict[str, str]:
    cfg = read_json(Path(state_dir) / "projects.json", {})
    raw = cfg.get("projects") if isinstance(cfg, dict) else None
    if not isinstance(raw, dict):
        return {}
    return {
        str(k): str(v.get("root") or v.get("path") or "").strip()
        for k, v in raw.items() if isinstance(v, dict)
    }


def _row_to_dict(row: Any) -> dict[str, Any]:
    rev_list = norm_reviewer_engines(row["reviewer_engine"])
    keys = row.keys() if hasattr(row, "keys") else ()
    rt_raw = row["review_timing"] if "review_timing" in keys else "end"
    stamps_raw = row["ext_review_stamps_json"] if "ext_review_stamps_json" in keys else "{}"
    defaults_raw = row["defaults_json"] if "defaults_json" in keys else "{}"
    return {
        "id": str(row["id"]), "project_id": str(row["project_id"]), "worktree": str(row["worktree"] or ""),
        "title": str(row["title"] or ""), "goal": str(row["goal"] or ""), "status": str(row["status"] or "draft"),
        "difficulty": str(row["difficulty"] or "medium"), "reuse_checked": bool(row["reuse_checked"]),
        "reuse_note": str(row["reuse_note"] or ""), "author_engine": str(row["author_engine"] or ""),
        "reviewer_engine": format_reviewer_engines(rev_list), "reviewer_engines": rev_list,
        "commit_mode": norm_commit_mode(row["commit_mode"]),
        "review_timing": clean_choice(rt_raw, VALID_REVIEW_TIMINGS, "end"),
        "target_files": _parse_json_list(row["target_files_json"]), "steps": _parse_json_list(row["steps_json"]),
        "summary": str(row["summary"] or ""), "revision": int(row["revision"] or 1),
        "approved_revision": int(row["approved_revision"] or 0), "change_version": int(row["change_version"] or 0),
        "scout_verified_version": int(row["scout_verified_version"] or 0),
        "ext_reviewed_version": int(row["ext_reviewed_version"] or 0),
        "ext_review_stamps": _parse_stamps(stamps_raw),
        "defaults": _parse_defaults(defaults_raw),
        "created_at": float(row["created_at"] or 0.0), "updated_at": float(row["updated_at"] or 0.0),
        "activated_at": float(row["activated_at"]) if row["activated_at"] is not None else None,
        "completed_at": float(row["completed_at"]) if row["completed_at"] is not None else None,
        "archived_at": float(row["archived_at"]) if row["archived_at"] is not None else None,
    }


def _parse_expected_revision(raw: Any) -> int | None:
    if raw is None or raw == "":
        return None
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"无效的 expectedRevision: {raw!r}") from exc


def _check_expected_revision(cur: dict[str, Any], expected_revision: int | None) -> None:
    if expected_revision is not None and int(cur["revision"]) != int(expected_revision):
        raise ValueError(f"规划版本冲突：期望 v{expected_revision}，当前为 v{cur['revision']}，请刷新后重试。")


def aggregate_external_reviews(plan: dict[str, Any]) -> dict[str, list[dict[str, str]]]:
    """Group non-skipped steps by external review engine using unified tri-state inheritance."""
    return resolve_effective_reviews(plan)["external_by_engine"]


def _verification_availability(state_dir: Path | str) -> tuple[bool, set[str] | None]:
    try:
        from .effective_policy import resolve_effective_policy

        pol = resolve_effective_policy(Path(state_dir))
        enabled_ext = {
            e for e, ok in (
                ("gemini", pol.gemini_web_enabled),
                ("copilot", pol.copilot_web_enabled),
            ) if ok
        }
        return bool(pol.scout_available), enabled_ext
    except Exception:
        return True, None


def _insert_new_plan(db: Any, pid: str, patch: dict[str, Any], *, submit: bool, now: float) -> dict[str, Any]:
    base = {
        "id": f"plan_{uuid.uuid4().hex[:8]}", "project_id": pid, "worktree": "", "title": "", "goal": "",
        "status": "draft", "difficulty": "medium", "reuse_checked": False, "reuse_note": "",
        "author_engine": "", "reviewer_engine": "", "reviewer_engines": [], "commit_mode": "manual",
        "review_timing": "end", "target_files": [], "steps": [], "summary": "", "revision": 0, "approved_revision": 0,
    }
    merged = normalize_plan_patch(base, patch, is_new=True)
    next_status = "draft"
    if submit:
        if not merged["title"]:
            raise ValueError("提审前必须填写计划标题 title。")
        if not merged["reuse_checked"] and not merged["reuse_note"]:
            raise ValueError("提审前必须确认已查证记忆/现有框架（reuse_checked=true）或在 reuse_note 中填写说明。")
        next_status = "pending_approval"
    defaults_json = json.dumps(_build_defaults_snapshot(merged), ensure_ascii=False)
    db.execute(
        """INSERT INTO plans(
            id, project_id, worktree, title, goal, status, difficulty,
            reuse_checked, reuse_note, author_engine, reviewer_engine, commit_mode, review_timing,
            target_files_json, steps_json, summary, revision, approved_revision,
            change_version, scout_verified_version, ext_reviewed_version, ext_review_stamps_json,
            defaults_json, created_at, updated_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,0,0,0,0,'{}',?,?,?)""",
        (
            merged["id"], pid, merged["worktree"], merged["title"], merged["goal"], next_status,
            merged["difficulty"], int(merged["reuse_checked"]), merged["reuse_note"],
            merged["author_engine"], merged["reviewer_engine"], merged["commit_mode"],
            merged["review_timing"], json.dumps(merged["target_files"], ensure_ascii=False),
            json.dumps(merged["steps"], ensure_ascii=False), merged["summary"], defaults_json, now, now,
        ),
    )
    return _row_to_dict(db.execute("SELECT * FROM plans WHERE id=?", (merged["id"],)).fetchone())


def upsert_plan(
    state_dir: Path | str, *, project_id: str, plan_id: str = "", worktree: str | None = None,
    title: str | None = None, goal: str | None = None, difficulty: str | None = None,
    reuse_checked: bool | None = None, reuse_note: str | None = None, author_engine: str | None = None,
    reviewer_engine: str | None = None, reviewer_engines: list[str] | None = None,
    commit_mode: str | None = None, review_timing: str | None = None, target_files: list[str] | None = None,
    steps: list[Any] | None = None, step_overrides: dict[str, Any] | None = None,
    summary: str | None = None, submit: bool = False, from_user: bool = False,
    expected_revision: int | None = None,
) -> dict[str, Any]:
    pid, clean_id, now = str(project_id or "").strip(), str(plan_id or "").strip(), time.time()
    exp_rev = _parse_expected_revision(expected_revision)
    patch = {
        "worktree": worktree, "title": title, "goal": goal, "difficulty": difficulty,
        "reuse_checked": reuse_checked, "reuse_note": reuse_note, "author_engine": author_engine,
        "reviewer_engine": reviewer_engine, "reviewer_engines": reviewer_engines,
        "commit_mode": commit_mode, "review_timing": review_timing, "target_files": target_files,
        "steps": steps, "step_overrides": step_overrides, "summary": summary,
    }
    with _get_store(state_dir).tx() as db:
        existing = db.execute("SELECT * FROM plans WHERE id=?", (clean_id,)).fetchone() if clean_id else None
        if clean_id and existing is None:
            raise ValueError(f"Plan not found: {clean_id}")
        if existing is None:
            if not pid:
                raise ValueError("project_id is required")
            return _insert_new_plan(db, pid, patch, submit=submit, now=now)

        pid = pid or str(existing["project_id"])
        if pid != str(existing["project_id"]):
            raise ValueError(f"Plan {clean_id} belongs to project {existing['project_id']}, not {pid}")
        cur = _row_to_dict(existing)
        _check_expected_revision(cur, exp_rev)
        merged = normalize_plan_patch(cur, patch, is_new=False)
        spec_changed = approval_spec(merged) != approval_spec(cur)
        summary_changed = merged["summary"] != cur["summary"]

        # True zero-write idempotency evaluated BEFORE running-jobs guard.
        if not spec_changed and not summary_changed:
            if cur["status"] in ("active", "pending_approval"):
                return cur
            if cur["status"] in ("draft", "paused", "done") and not submit:
                return cur

        if not from_user and cur["status"] == "active" and _list_running_jobs(state_dir, pid):
            raise PermissionError("当前有运行中的委派任务，禁止修改已激活规划。")
        if cur["status"] == "done":
            raise PermissionError("已完成计划为终态，不可修改或重新提审，请新建规划草稿。")

        next_status = cur["status"]
        if cur["status"] == "active" and spec_changed:
            next_status = "pending_approval" if submit else "draft"
        if submit and not (cur["status"] == "active" and not spec_changed):
            if not merged["title"]:
                raise ValueError("提审前必须填写计划标题 title。")
            if not merged["reuse_checked"] and not merged["reuse_note"]:
                raise ValueError("提审前必须确认已查证记忆/现有框架（reuse_checked=true）或在 reuse_note 中填写说明。")
            next_status = "pending_approval"

        next_rev = int(cur["revision"]) + (1 if spec_changed else 0)
        defaults_json = (
            json.dumps(_build_defaults_snapshot(merged), ensure_ascii=False)
            if not from_user
            else json.dumps(cur.get("defaults") or {}, ensure_ascii=False)
        )
        db.execute(
            """UPDATE plans SET worktree=?, title=?, goal=?, status=?, difficulty=?,
               reuse_checked=?, reuse_note=?, author_engine=?, reviewer_engine=?, commit_mode=?,
               review_timing=?, target_files_json=?, steps_json=?, summary=?, defaults_json=?, revision=?, updated_at=?
               WHERE id=?""",
            (
                merged["worktree"], merged["title"], merged["goal"], next_status, merged["difficulty"],
                int(merged["reuse_checked"]), merged["reuse_note"], merged["author_engine"],
                merged["reviewer_engine"], merged["commit_mode"], merged["review_timing"],
                json.dumps(merged["target_files"], ensure_ascii=False),
                json.dumps(merged["steps"], ensure_ascii=False), merged["summary"], defaults_json, next_rev, now, cur["id"],
            ),
        )
        return _row_to_dict(db.execute("SELECT * FROM plans WHERE id=?", (cur["id"],)).fetchone())


def _upsert_from_dict(
    state_dir: Path | str, data: dict[str, Any], *, project_id: str = "", plan_id: str = "", expected_revision: int | None = None,
) -> dict[str, Any]:
    u = data if isinstance(data, dict) else {}
    def _g(c: str, s: str) -> Any:
        return u[c] if c in u else u.get(s)
    exp_rev = expected_revision if expected_revision is not None else _g("expectedRevision", "expected_revision")
    return upsert_plan(
        state_dir, project_id=project_id, plan_id=plan_id, worktree=u.get("worktree"), title=u.get("title"),
        goal=u.get("goal"), difficulty=u.get("difficulty"), reuse_checked=_g("reuseChecked", "reuse_checked"),
        reuse_note=_g("reuseNote", "reuse_note"), author_engine=_g("authorEngine", "author_engine"),
        reviewer_engine=_g("reviewerEngine", "reviewer_engine"), reviewer_engines=_g("reviewerEngines", "reviewer_engines"),
        commit_mode=_g("commitMode", "commit_mode"), review_timing=_g("reviewTiming", "review_timing"),
        target_files=_g("targetFiles", "target_files"), steps=u.get("steps"),
        step_overrides=_g("stepOverrides", "step_overrides"), summary=u.get("summary"),
        submit=bool(u.get("submit", False)), from_user=True, expected_revision=exp_rev,
    )


def update_plan_fields(
    state_dir: Path | str, plan_id: str, updates: dict[str, Any], *, expected_revision: int | None = None,
) -> dict[str, Any]:
    cid = str(plan_id or "").strip()
    if not cid:
        raise ValueError("plan_id is required")
    return _upsert_from_dict(state_dir, updates, plan_id=cid, expected_revision=expected_revision)


def activate_plan(
    state_dir: Path | str, plan_id: str, *, updates: dict[str, Any] | None = None, expected_revision: int | None = None,
) -> dict[str, Any]:
    cid = str(plan_id or "").strip()
    if not cid:
        raise ValueError("plan_id is required")
    exp_rev, now = _parse_expected_revision(expected_revision), time.time()
    with _get_store(state_dir).tx() as db:
        row = db.execute("SELECT * FROM plans WHERE id=?", (cid,)).fetchone()
        if row is None:
            raise ValueError(f"Plan not found: {cid}")
        cur = _row_to_dict(row)
        _check_expected_revision(cur, exp_rev)
        if cur["status"] == "done":
            raise PermissionError("已完成计划不可重新激活，请新建规划。")
        running = _list_running_jobs(state_dir, cur["project_id"])
        if running:
            raise PermissionError(f"当前有运行中的委派任务（{', '.join(running[:6])}），禁止激活或切换活跃计划。")

        merged = normalize_plan_patch(cur, updates if isinstance(updates, dict) else {}, is_new=False)
        if not merged["title"]:
            raise ValueError("激活前必须填写计划标题 title。")

        spec_changed = approval_spec(merged) != approval_spec(cur)
        next_rev = int(cur["revision"]) + (1 if spec_changed else 0)
        reapproved_new_def = spec_changed or int(cur["approved_revision"]) != next_rev
        scout_v = 0 if reapproved_new_def else int(cur["scout_verified_version"])
        ext_v = 0 if reapproved_new_def else int(cur["ext_reviewed_version"])
        stamps_json = "{}" if reapproved_new_def else json.dumps(cur["ext_review_stamps"], ensure_ascii=False)

        db.execute("UPDATE plans SET status='paused', updated_at=? WHERE project_id=? AND status='active' AND id<>?", (now, cur["project_id"], cid))
        db.execute(
            """UPDATE plans SET worktree=?, title=?, goal=?, difficulty=?, reuse_checked=?, reuse_note=?,
               author_engine=?, reviewer_engine=?, commit_mode=?, review_timing=?, target_files_json=?,
               steps_json=?, summary=?, status='active', revision=?, approved_revision=?,
               scout_verified_version=?, ext_reviewed_version=?, ext_review_stamps_json=?,
               activated_at=?, archived_at=NULL, updated_at=? WHERE id=?""",
            (
                merged["worktree"], merged["title"], merged["goal"], merged["difficulty"],
                int(merged["reuse_checked"]), merged["reuse_note"], merged["author_engine"],
                merged["reviewer_engine"], merged["commit_mode"], merged["review_timing"],
                json.dumps(merged["target_files"], ensure_ascii=False),
                json.dumps(merged["steps"], ensure_ascii=False), merged["summary"],
                next_rev, next_rev, scout_v, ext_v, stamps_json, now, now, cid,
            ),
        )
        return _row_to_dict(db.execute("SELECT * FROM plans WHERE id=?", (cid,)).fetchone())


def pause_plan(state_dir: Path | str, plan_id: str) -> dict[str, Any]:
    cid, now = str(plan_id or "").strip(), time.time()
    with _get_store(state_dir).tx() as db:
        if db.execute("SELECT id FROM plans WHERE id=?", (cid,)).fetchone() is None:
            raise ValueError(f"Plan not found: {cid}")
        db.execute("UPDATE plans SET status='paused', updated_at=? WHERE id=?", (now, cid))
        return _row_to_dict(db.execute("SELECT * FROM plans WHERE id=?", (cid,)).fetchone())


def archive_plan(state_dir: Path | str, plan_id: str, *, archived: bool = True) -> dict[str, Any]:
    cid, now = str(plan_id or "").strip(), time.time()
    with _get_store(state_dir).tx() as db:
        row = db.execute("SELECT * FROM plans WHERE id=?", (cid,)).fetchone()
        if row is None:
            raise ValueError(f"Plan not found: {cid}")
        next_status = "paused" if (archived and row["status"] == "active") else row["status"]
        db.execute("UPDATE plans SET status=?, archived_at=?, updated_at=? WHERE id=?", (next_status, now if archived else None, now, cid))
        return _row_to_dict(db.execute("SELECT * FROM plans WHERE id=?", (cid,)).fetchone())


def delete_plan(state_dir: Path | str, plan_id: str) -> dict[str, Any]:
    cid = str(plan_id or "").strip()
    with _get_store(state_dir).tx() as db:
        if db.execute("DELETE FROM plans WHERE id=?", (cid,)).rowcount == 0:
            raise ValueError(f"Plan not found: {cid}")
    return {"ok": True, "id": cid}


def expand_plan_scope(state_dir: Path | str, plan_id: str, paths: list[str]) -> dict[str, Any]:
    cid, added, now = str(plan_id or "").strip(), norm_target_files(paths), time.time()
    with _get_store(state_dir).tx() as db:
        row = db.execute("SELECT * FROM plans WHERE id=?", (cid,)).fetchone()
        if row is None:
            raise ValueError(f"Plan not found: {cid}")
        cur = _row_to_dict(row)
        merged = norm_target_files([*cur["target_files"], *added])
        next_rev = cur["revision"] + 1
        next_app_rev = next_rev if cur["status"] == "active" else cur["approved_revision"]
        db.execute(
            "UPDATE plans SET target_files_json=?, revision=?, approved_revision=?, updated_at=? WHERE id=?",
            (json.dumps(merged, ensure_ascii=False), next_rev, next_app_rev, now, cid),
        )
        return _row_to_dict(db.execute("SELECT * FROM plans WHERE id=?", (cid,)).fetchone())


def update_step(
    state_dir: Path | str, plan_id: str, step_id: str, status: str, *, note: str = "", job_id: str = "",
) -> dict[str, Any]:
    cid, sid, st = str(plan_id or "").strip(), str(step_id or "").strip(), str(status or "").strip().lower()
    if st not in VALID_STEP_STATUSES:
        raise ValueError(f"Invalid step status: {status!r}")
    now = time.time()
    with _get_store(state_dir).tx() as db:
        row = db.execute("SELECT * FROM plans WHERE id=?", (cid,)).fetchone()
        if row is None:
            raise ValueError(f"Plan not found: {cid}")
        plan = _row_to_dict(row)
        if plan["status"] != "active":
            raise PermissionError(f"仅 active 状态规划允许更新阶段进度（当前状态：{plan['status']}）。")
        if plan["archived_at"] is not None:
            raise PermissionError("已归档规划不可更新阶段进度。")

        steps = plan["steps"]
        target_item = next((item for item in steps if isinstance(item, dict) and str(item.get("id") or "") == sid), None)
        if target_item is None:
            raise ValueError(f"Step not found: {sid}")

        cv = int(plan["change_version"] or 0)
        if st == "done" and plan["review_timing"] == "per_step" and cv > 0:
            eff = resolve_effective_reviews(plan)
            eff_step = next((s for s in eff["steps"] if s["id"] == sid), None)
            req_ext = [e for e in EXT_ENGINES if eff_step and e in eff_step["reviewer_engines"]]
            stamps = plan.get("ext_review_stamps") or {}
            missing_engs = [e for e in req_ext if int(stamps.get(e) or 0) != cv]
            if missing_engs:
                _, enabled_ext = _verification_availability(state_dir)
                hints = [f"{e}(未启用)" if (enabled_ext is not None and e not in enabled_ext) else e for e in missing_engs]
                raise PermissionError(f"逐段审核（per_step）门禁拦截：阶段 {sid} 标记 done 前须完成外部审查（当前变更版本 v{cv}，缺少：{', '.join(hints)}）。")

        target_item["status"] = st
        if note:
            target_item["note"] = str(note).strip()[:400]
        if job_id:
            target_item["job_id"] = str(job_id).strip()[:64]
        db.execute("UPDATE plans SET steps_json=?, updated_at=? WHERE id=?", (json.dumps(steps, ensure_ascii=False), now, cid))
        return _row_to_dict(db.execute("SELECT * FROM plans WHERE id=?", (cid,)).fetchone())


def complete_plan(
    state_dir: Path | str, plan_id: str, *, summary: str = "", force: bool = False,
    waive_reason: str = "", expected_revision: int | None = None,
) -> dict[str, Any]:
    cid, exp_rev, now = str(plan_id or "").strip(), _parse_expected_revision(expected_revision), time.time()
    with _get_store(state_dir).tx() as db:
        row = db.execute("SELECT * FROM plans WHERE id=?", (cid,)).fetchone()
        if row is None:
            raise ValueError(f"Plan not found: {cid}")
        plan = _row_to_dict(row)
        _check_expected_revision(plan, exp_rev)

        scout_ok, enabled_ext = _verification_availability(state_dir)
        eval_res = evaluate_completion(plan, {
            "running_jobs": _list_running_jobs(state_dir, plan["project_id"]),
            "scout_available": scout_ok, "enabled_ext_engines": enabled_ext,
        })
        blockers = eval_res["blockers"]
        non_waivable = [b for b in blockers if not b["waivable"]]
        waivable = [b for b in blockers if b["waivable"]]
        if non_waivable:
            guidance = format_gate_guidance("verification_missing", plan=plan)
            raise PermissionError(f"结单门禁拦截：{'；'.join(b['message'] for b in non_waivable)}\n{guidance}")

        clean_waive = str(waive_reason or "").strip()[:300]
        if force:
            if not clean_waive:
                raise ValueError("强制豁免结单必须填写非空的豁免原因 waive_reason。")
        elif waivable:
            guidance = format_gate_guidance("verification_missing", plan=plan)
            raise PermissionError(f"结单门禁拦截：尚未完成计划要求的核验：{'；'.join(b['message'] for b in waivable)}。\n{guidance}")

        base_summary = str(summary or "").strip() or plan["summary"]
        if force:
            tag = f"[强制结单豁免] {clean_waive}"
            max_base = max(0, 2000 - len(tag) - (1 if base_summary else 0))
            trimmed_base = base_summary[:max_base].rstrip()
            next_summary = f"{trimmed_base}\n{tag}" if trimmed_base else tag
        else:
            next_summary = base_summary[:2000]

        db.execute("UPDATE plans SET status='done', summary=?, completed_at=?, updated_at=? WHERE id=?", (next_summary, now, now, cid))
        return _row_to_dict(db.execute("SELECT * FROM plans WHERE id=?", (cid,)).fetchone())


def bump_change_version(state_dir: Path | str, project_id: str) -> int:
    pid = str(project_id or "").strip()
    if not pid:
        return 0
    with _get_store(state_dir).tx() as db:
        row = db.execute(
            "UPDATE plans SET change_version = change_version + 1, updated_at=? "
            "WHERE project_id=? AND status='active' AND archived_at IS NULL RETURNING change_version",
            (time.time(), pid),
        ).fetchone()
        return int(row[0]) if row is not None else 0


def record_verification(
    state_dir: Path | str, project_id: str, kind: str, *, engines: list[str] | None = None,
    expected_plan_id: str = "", expected_approved_revision: int | None = None,
    expected_change_version: int | None = None,
) -> int:
    """Stamp verification credential only when active plan matches the pre-invocation snapshot."""
    pid = str(project_id or "").strip()
    if not pid:
        return 0
    if kind not in ("scout_verify", "ext_review"):
        raise ValueError(f"Unknown verification kind: {kind!r}")
    exp_pid = str(expected_plan_id or "").strip()
    if not exp_pid or expected_approved_revision is None or expected_change_version is None:
        return 0

    now = time.time()
    with _get_store(state_dir).tx() as db:
        row = db.execute(
            "SELECT id, approved_revision, change_version, ext_review_stamps_json "
            "FROM plans WHERE project_id=? AND status='active' AND archived_at IS NULL",
            (pid,),
        ).fetchone()
        if row is None:
            return 0
        cv, arev = int(row["change_version"] or 0), int(row["approved_revision"] or 0)
        if str(row["id"]) != exp_pid or arev != int(expected_approved_revision) or cv != int(expected_change_version):
            return 0
        if kind == "scout_verify":
            db.execute("UPDATE plans SET scout_verified_version=?, updated_at=? WHERE id=?", (cv, now, row["id"]))
            return cv
        valid_engs = [str(e or "").strip().lower() for e in (engines or []) if str(e or "").strip().lower() in EXT_ENGINES]
        if not valid_engs:
            return 0
        stamps = _parse_stamps(row["ext_review_stamps_json"])
        for e in valid_engs:
            stamps[e] = cv
        db.execute("UPDATE plans SET ext_review_stamps_json=?, updated_at=? WHERE id=?", (json.dumps(stamps, ensure_ascii=False), now, row["id"]))
        return cv


def _mutate_active_step(
    state_dir: Path | str, project_id: str, step_id: str, *, job_id: str = "", error_note: str | None = None,
) -> bool:
    pid, sid = str(project_id or "").strip(), str(step_id or "").strip()
    if not (pid and sid):
        return False
    now = time.time()
    with _get_store(state_dir).tx() as db:
        row = db.execute("SELECT id, steps_json FROM plans WHERE project_id=? AND status='active' AND archived_at IS NULL", (pid,)).fetchone()
        if row is None:
            return False
        steps = _parse_json_list(row["steps_json"])
        for item in steps:
            if isinstance(item, dict) and str(item.get("id") or "") == sid:
                item["status"] = "in_progress"
                if job_id:
                    item["job_id"] = job_id[:64]
                if error_note is not None:
                    item["note"] = f"[中断/异常] {str(error_note or '').strip()}"[:400]
                db.execute("UPDATE plans SET steps_json=?, updated_at=? WHERE id=?", (json.dumps(steps, ensure_ascii=False), now, row["id"]))
                return True
        return False


def bind_delegate_step(state_dir: Path | str, project_id: str, step_id: str, job_id: str) -> bool:
    return _mutate_active_step(state_dir, project_id, step_id, job_id=str(job_id or "").strip())


def mark_delegate_step_failed(state_dir: Path | str, project_id: str, step_id: str, error_note: str) -> bool:
    return _mutate_active_step(state_dir, project_id, step_id, error_note=error_note)


def get_plan(state_dir: Path | str, plan_id: str) -> dict[str, Any] | None:
    cid = str(plan_id or "").strip()
    if not cid:
        return None
    with _get_store(state_dir).read_snapshot() as db:
        row = db.execute("SELECT * FROM plans WHERE id=?", (cid,)).fetchone()
        return _row_to_dict(row) if row is not None else None


def get_active_plan(state_dir: Path | str, project_id: str = "") -> dict[str, Any] | None:
    pid = str(project_id or "").strip()
    with _get_store(state_dir).read_snapshot() as db:
        if pid:
            row = db.execute("SELECT * FROM plans WHERE project_id=? AND status='active' LIMIT 1", (pid,)).fetchone()
        else:
            row = db.execute("SELECT * FROM plans WHERE status='active' ORDER BY activated_at DESC, updated_at DESC LIMIT 1").fetchone()
        return _row_to_dict(row) if row is not None else None


def list_plans(state_dir: Path | str, project_id: str = "", *, include_archived: bool = False) -> list[dict[str, Any]]:
    pid, clauses, params = str(project_id or "").strip(), [], []
    if pid:
        clauses.append("project_id=?")
        params.append(pid)
    if not include_archived:
        clauses.append("archived_at IS NULL")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = (
        f"SELECT * FROM plans {where} "
        "ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'pending_approval' THEN 1 "
        "WHEN 'draft' THEN 2 WHEN 'paused' THEN 3 ELSE 4 END, updated_at DESC"
    )
    roots = _load_project_roots(state_dir)
    with _get_store(state_dir).read_snapshot() as db:
        items = [_row_to_dict(r) for r in db.execute(sql, params).fetchall()]
    for item in items:
        item["projectRoot"] = roots.get(item["project_id"], "")
    return items


def get_plan_summary(state_dir: Path | str, project_id: str = "") -> dict[str, Any]:
    """Return a compact summary for hud.batch badges and cross-project pending projections."""
    pid = str(project_id or "").strip()
    all_plans = list_plans(state_dir, project_id="", include_archived=False)
    plans = [p for p in all_plans if p["project_id"] == pid] if pid else all_plans
    all_pending = [p for p in all_plans if p["status"] == "pending_approval"]
    counts = {"active": 0, "pending": 0, "draft": 0, "paused": 0, "done": 0}
    active_brief: dict[str, Any] | None = None
    has_interrupted = False
    rev_acc = updated_acc = step_sig = 0
    for p in plans:
        st = p["status"]
        rev_acc += int(p["revision"] or 0) + int(p["change_version"] or 0)
        updated_acc += int(float(p["updated_at"] or 0.0) * 1000)
        steps = p["steps"] or []
        for s in steps:
            if isinstance(s, dict):
                sst = s.get("status")
                step_sig += (1 if sst == "done" else 2 if sst == "in_progress" else 3 if sst == "skipped" else 0)
                step_sig += (10 if s.get("job_id") else 0) + (100 if s.get("note") else 0)
        if st == "pending_approval":
            counts["pending"] += 1
        elif st in counts:
            counts[st] += 1
        if st == "active" and active_brief is None:
            in_prog = next((s for s in steps if isinstance(s, dict) and s.get("status") == "in_progress"), None)
            has_interrupted = bool(in_prog and (in_prog.get("note") or "").startswith("[中断"))
            active_brief = {
                "id": p["id"], "projectId": p["project_id"], "title": p["title"][:60],
                "approvedRevision": p["approved_revision"],
                "stepDone": sum(1 for s in steps if isinstance(s, dict) and s.get("status") == "done"),
                "stepTotal": len(steps), "inProgressStepId": str(in_prog.get("id") or "") if in_prog else "",
                "hasInterrupted": has_interrupted,
            }
    pending_plans = [
        {
            "id": p["id"], "projectId": p["project_id"], "projectRoot": p.get("projectRoot", ""),
            "title": p["title"][:60], "difficulty": p["difficulty"],
            "revision": p["revision"], "updatedAt": p["updated_at"],
        }
        for p in all_pending
    ]
    from .plan_gate import get_plan_mode, get_waiting_plan_id

    waiting_id = get_waiting_plan_id()
    c_sig = f"{counts['active']},{counts['pending']},{counts['draft']},{counts['paused']},{counts['done']}"
    p_sig = (
        f"{len(all_pending)}:{sum(int(p['revision'] or 0) for p in all_pending)}:"
        f"{sum(int(float(p['updated_at'] or 0.0) * 1000) for p in all_pending)}:"
        f"{','.join(p['id'] for p in all_pending[:8])}"
    )
    return {
        "activePlan": active_brief, "pendingPlans": pending_plans[:8], "pendingCount": len(all_pending),
        "waitingPlanId": waiting_id, "counts": counts,
        "hasInterrupted": has_interrupted, "planMode": get_plan_mode(state_dir),
        "rev": f"{len(plans)}:{rev_acc}:{c_sig}:{step_sig}:{updated_acc}:{p_sig}:{waiting_id}",
    }


def _list_running_jobs(state_dir: Path | str, pid: str) -> list[str]:
    out: list[str] = []
    try:
        from .multi_engine import get_multi_engine_manager

        mgr = get_multi_engine_manager(Path(state_dir))
        for job in mgr.list_jobs(limit=20, include_running=True, project_id=pid or None):
            if isinstance(job, dict) and str(job.get("status") or "").lower() == "running":
                jid = str(job.get("jobId") or "").strip()
                if jid:
                    out.append(jid)
    except Exception:
        return out
    return out


def check_workspace_dirty(state_dir: Path | str, project_id: str) -> dict[str, Any]:
    """Check git dirty state (1.5s timeout) and running delegate jobs before switching active plans."""
    pid, dirty, dirty_files, git_error = str(project_id or "").strip(), False, [], ""
    root_str = _load_project_roots(state_dir).get(pid, "")
    if root_str and Path(root_str).is_dir():
        try:
            proc = subprocess.run(  # noqa: S603,S607
                ["git", "-C", root_str, "status", "--porcelain"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1.5, check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode == 0:
                lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
                dirty, dirty_files = bool(lines), lines[:20]
        except Exception as exc:
            git_error = str(exc)[:160]
    return {"ok": True, "projectId": pid, "dirty": dirty, "dirtyFiles": dirty_files, "runningJobs": _list_running_jobs(state_dir, pid), "gitError": git_error}


def _req_expected_revision(req: dict[str, Any]) -> Any:
    return req["expectedRevision"] if "expectedRevision" in req else req.get("expected_revision")


def _native_plans_upsert(req: dict[str, Any], directory: Path) -> dict[str, Any]:
    plan = _upsert_from_dict(
        directory, req, project_id=str(req.get("projectId") or req.get("project_id") or ""),
        plan_id=str(req.get("id") or req.get("planId") or ""), expected_revision=_req_expected_revision(req),
    )
    return {"ok": True, "plan": plan}


def _native_plans_cancel_wait(req: dict[str, Any], _directory: Path) -> dict[str, Any]:
    from .plan_gate import cancel_plan_wait

    return cancel_plan_wait(str(req.get("id") or req.get("planId") or ""))


PLAN_OP_HANDLERS: dict[str, Any] = {
    "plans.list": lambda req, d: {"ok": True, "items": list_plans(d, "" if req.get("allProjects") else str(req.get("projectId") or ""), include_archived=bool(req.get("includeArchived")))},
    "plans.get": lambda req, d: {"ok": True, "plan": get_plan(d, str(req.get("id") or req.get("planId") or ""))},
    "plans.upsert": _native_plans_upsert,
    "plans.update": lambda req, d: {"ok": True, "plan": update_plan_fields(d, str(req.get("id") or req.get("planId") or ""), req.get("updates") if isinstance(req.get("updates"), dict) else req, expected_revision=_req_expected_revision(req))},
    "plans.activate": lambda req, d: {"ok": True, "plan": activate_plan(d, str(req.get("id") or req.get("planId") or ""), updates=req.get("updates"), expected_revision=_req_expected_revision(req))},
    "plans.pause": lambda req, d: {"ok": True, "plan": pause_plan(d, str(req.get("id") or req.get("planId") or ""))},
    "plans.archive": lambda req, d: {"ok": True, "plan": archive_plan(d, str(req.get("id") or req.get("planId") or ""), archived=bool(req.get("archived", True)))},
    "plans.delete": lambda req, d: delete_plan(d, str(req.get("id") or req.get("planId") or "")),
    "plans.complete": lambda req, d: {"ok": True, "plan": complete_plan(d, str(req.get("id") or req.get("planId") or ""), summary=str(req.get("summary") or ""), force=bool(req.get("force", False)), waive_reason=str(req.get("waiveReason") or req.get("waive_reason") or ""), expected_revision=_req_expected_revision(req))},
    "plans.step": lambda req, d: {"ok": True, "plan": update_step(d, str(req.get("id") or req.get("planId") or ""), str(req.get("stepId") or req.get("step_id") or ""), str(req.get("status") or ""), note=str(req.get("note") or ""), job_id=str(req.get("jobId") or req.get("job_id") or ""))},
    "plans.expand_scope": lambda req, d: {"ok": True, "plan": expand_plan_scope(d, str(req.get("id") or req.get("planId") or ""), list(req.get("paths") or []))},
    "plans.check_dirty": lambda req, d: check_workspace_dirty(d, str(req.get("projectId") or req.get("project_id") or "")),
    "plans.cancel_wait": _native_plans_cancel_wait,
}
