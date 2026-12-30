"""SQLite-backed Plan Store and Native Control-Plane Ops (MIT, clean-room).

Provides per-project single-active plan lifecycle management, revisioned scope
authorization, step checkpoints, verification credentials, and lightweight HUD
summaries backed by ``control.sqlite3``.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import time
from typing import Any
import uuid

from ..settings import read_json

VALID_STATUSES = frozenset({"draft", "pending_approval", "active", "paused", "done"})
VALID_DIFFICULTIES = frozenset({"low", "medium", "high"})
VALID_COMMIT_MODES = frozenset({"manual", "auto_end", "auto_step"})
VALID_REVIEW_TIMINGS = frozenset({"end", "per_step"})
VALID_STEP_STATUSES = frozenset({"pending", "in_progress", "done", "skipped"})
_SELF_REVIEW_TOKENS = ("self", "自审", "自检", "自审自检")
_SCOUT_REVIEW_TOKENS = ("scout", "小模型", "flash", "verify")
_EXT_REVIEW_TOKENS = ("gemini", "copilot", "外审", "external", "codex", "agy")
_EXT_ENGINES = ("gemini", "copilot")
_REVIEWER_ORDER = ("self", "scout", "gemini", "copilot")
_REVIEWER_NONE = frozenset({"", "none", "off", "无", "无审核", "自核"})
_REVIEWER_SPLIT_RE = re.compile(r"[+,，、;/|]+")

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


def _get_store(state_dir: Path | str):
    from ..control_store import get_store

    return get_store(Path(state_dir) / "control.sqlite3")


def _norm_path(raw: str) -> str:
    s = str(raw or "").strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s.rstrip("/")


def _norm_target_files(raw: Any) -> list[str]:
    if not isinstance(raw, (list, tuple)):
        return []
    out, seen = [], set()
    for item in raw:
        p = _norm_path(str(item or ""))
        if p and p.lower() not in seen:
            seen.add(p.lower())
            out.append(p)
    return out


def _norm_commit_mode(raw: Any, default: str = "manual") -> str:
    s = str(raw or "").strip().lower()
    if s == "auto":
        return "auto_end"
    return s if s in VALID_COMMIT_MODES else default


def _norm_reviewer_engines(raw: Any) -> list[str]:
    if raw is None:
        return []
    parts = [str(x or "") for x in raw] if isinstance(raw, (list, tuple, set)) else _REVIEWER_SPLIT_RE.split(str(raw))
    found: set[str] = set()
    for part in parts:
        tok = part.strip().lower()
        if tok in _REVIEWER_NONE:
            continue
        if any(k in tok for k in _SELF_REVIEW_TOKENS):
            found.add("self")
        if any(k in tok for k in _SCOUT_REVIEW_TOKENS):
            found.add("scout")
        if "gemini" in tok:
            found.add("gemini")
        if "copilot" in tok:
            found.add("copilot")
    return [k for k in _REVIEWER_ORDER if k in found]


def _format_reviewer_engines(items: list[str]) -> str:
    return "+".join(_norm_reviewer_engines(items))


def _resolve_reviewer(cur: str, reviewer_engine: Any, reviewer_engines: Any) -> str:
    if reviewer_engines is not None:
        return _format_reviewer_engines(_norm_reviewer_engines(reviewer_engines))
    if reviewer_engine is not None:
        return _format_reviewer_engines(_norm_reviewer_engines(reviewer_engine))
    return cur


def _norm_steps(raw: Any, *, existing_steps: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    if not isinstance(raw, (list, tuple)):
        return []
    prev_by_id = {str(s["id"]): s for s in (existing_steps or []) if isinstance(s, dict) and s.get("id")}
    out, seen = [], set()
    for idx, item in enumerate(raw[:80]):
        if isinstance(item, str):
            item = {"title": item}
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or item.get("content") or "").strip()[:240]
        if not title:
            continue
        sid = str(item.get("id") or f"s{idx + 1}").strip()[:48] or f"s{idx + 1}"
        sid = f"{sid}_{idx + 1}" if sid in seen else sid
        seen.add(sid)
        prev = prev_by_id.get(sid) or {}
        raw_st = item.get("status") if item.get("status") is not None else prev.get("status", "pending")
        st = str(raw_st or "pending").strip().lower()
        st = st if st in VALID_STEP_STATUSES else "pending"
        raw_note = item.get("note") if item.get("note") is not None else prev.get("note", "")
        raw_job = item.get("job_id") if item.get("job_id") is not None else prev.get("job_id", "")
        raw_diff = str(item.get("difficulty") or "").strip().lower()
        if "reviewer_engines" in item and item["reviewer_engines"] is not None:
            step_revs = _norm_reviewer_engines(item["reviewer_engines"])
        elif "reviewer_engine" in item and item["reviewer_engine"] is not None:
            step_revs = _norm_reviewer_engines(item["reviewer_engine"])
        elif "reviewer_engines" in prev:
            step_revs = _norm_reviewer_engines(prev["reviewer_engines"])
        else:
            step_revs = ["self"]
        out.append({
            "id": sid, "title": title, "status": st,
            "note": str(raw_note or "").strip()[:400], "job_id": str(raw_job or "").strip()[:64],
            "what": str(item.get("what") or "").strip()[:1200], "why": str(item.get("why") or "").strip()[:1200],
            "check": str(item.get("check") or "").strip()[:400],
            "difficulty": raw_diff if raw_diff in VALID_DIFFICULTIES else "",
            "author_engine": str(item.get("author_engine") or "").strip()[:32],
            "reviewer_engines": step_revs,
        })
    return out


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
    return {str(k): int(v) for k, v in parsed.items() if str(k) in _EXT_ENGINES and isinstance(v, (int, float))}


def _row_to_dict(row: Any) -> dict[str, Any]:
    rev_list = _norm_reviewer_engines(row["reviewer_engine"])
    keys = row.keys() if hasattr(row, "keys") else ()
    rt_raw = row["review_timing"] if "review_timing" in keys else "end"
    stamps_raw = row["ext_review_stamps_json"] if "ext_review_stamps_json" in keys else "{}"
    return {
        "id": str(row["id"]), "project_id": str(row["project_id"]), "worktree": str(row["worktree"] or ""),
        "title": str(row["title"] or ""), "goal": str(row["goal"] or ""), "status": str(row["status"] or "draft"),
        "difficulty": str(row["difficulty"] or "medium"), "reuse_checked": bool(row["reuse_checked"]),
        "reuse_note": str(row["reuse_note"] or ""), "author_engine": str(row["author_engine"] or ""),
        "reviewer_engine": _format_reviewer_engines(rev_list), "reviewer_engines": rev_list,
        "commit_mode": _norm_commit_mode(row["commit_mode"]),
        "review_timing": _clean_choice(rt_raw, VALID_REVIEW_TIMINGS, "end"),
        "target_files": _parse_json_list(row["target_files_json"]), "steps": _parse_json_list(row["steps_json"]),
        "summary": str(row["summary"] or ""), "revision": int(row["revision"] or 1),
        "approved_revision": int(row["approved_revision"] or 0), "change_version": int(row["change_version"] or 0),
        "scout_verified_version": int(row["scout_verified_version"] or 0),
        "ext_reviewed_version": int(row["ext_reviewed_version"] or 0),
        "ext_review_stamps": _parse_stamps(stamps_raw),
        "created_at": float(row["created_at"] or 0.0), "updated_at": float(row["updated_at"] or 0.0),
        "activated_at": float(row["activated_at"]) if row["activated_at"] is not None else None,
        "completed_at": float(row["completed_at"]) if row["completed_at"] is not None else None,
        "archived_at": float(row["archived_at"]) if row["archived_at"] is not None else None,
    }


def aggregate_external_reviews(plan: dict[str, Any]) -> dict[str, list[dict[str, str]]]:
    """Group non-skipped steps by external review engine, falling back to plan-level reviewers."""
    steps = [s for s in (plan.get("steps") or []) if isinstance(s, dict) and str(s.get("status") or "").strip().lower() != "skipped"]
    if not steps:
        return {}
    grouped: dict[str, list[dict[str, str]]] = {eng: [] for eng in _EXT_ENGINES}
    for s in steps:
        revs = _norm_reviewer_engines(s["reviewer_engines"] if "reviewer_engines" in s else s.get("reviewer_engine"))
        entry = {"id": str(s.get("id") or ""), "title": str(s.get("title") or "")}
        for eng in _EXT_ENGINES:
            if eng in revs:
                grouped[eng].append(entry)
    if not any(grouped.values()):
        plan_revs = _norm_reviewer_engines(plan["reviewer_engines"] if "reviewer_engines" in plan else plan.get("reviewer_engine"))
        all_entries = [{"id": str(s.get("id") or ""), "title": str(s.get("title") or "")} for s in steps]
        for eng in _EXT_ENGINES:
            if eng in plan_revs:
                grouped[eng] = list(all_entries)
    return {eng: items for eng, items in grouped.items() if items}


def _clean_choice(val: Any, valid: frozenset[str], default: str) -> str:
    s = str(val or "").strip().lower()
    return s if s in valid else default


def _enabled_ext_engines(state_dir: Path | str) -> set[str] | None:
    try:
        from .effective_policy import resolve_effective_policy
        pol = resolve_effective_policy(Path(state_dir))
        out = {e for e, ok in (("gemini", pol.gemini_web_enabled and pol.review_mode != "off"), ("copilot", pol.copilot_web_enabled and pol.cw_review_mode != "off")) if ok}
        return out
    except Exception:
        return None


def _required_verifications(state_dir: Path | str, plan_or_reviewer: dict[str, Any] | str) -> tuple[bool, bool]:
    tokens: set[str] = set()
    if isinstance(plan_or_reviewer, dict):
        tokens.update(_norm_reviewer_engines(plan_or_reviewer.get("reviewer_engines") or plan_or_reviewer.get("reviewer_engine")))
        for step in plan_or_reviewer.get("steps") or []:
            if isinstance(step, dict):
                tokens.update(_norm_reviewer_engines(step.get("reviewer_engines") if "reviewer_engines" in step else step.get("reviewer_engine")))
    else:
        tokens.update(_norm_reviewer_engines(plan_or_reviewer))
    need_scout, need_ext = "scout" in tokens, ("gemini" in tokens) or ("copilot" in tokens)
    if not (need_scout or need_ext):
        return False, False
    try:
        from .effective_policy import resolve_effective_policy
        pol = resolve_effective_policy(Path(state_dir))
        if need_scout and not pol.scout_available: need_scout = False
        if need_ext and not _enabled_ext_engines(state_dir): need_ext = False
    except Exception:
        pass
    return need_scout, need_ext


def upsert_plan(
    state_dir: Path | str, *, project_id: str, plan_id: str = "", worktree: str | None = None,
    title: str | None = None, goal: str | None = None, difficulty: str | None = None,
    reuse_checked: bool | None = None, reuse_note: str | None = None, author_engine: str | None = None,
    reviewer_engine: str | None = None, reviewer_engines: list[str] | None = None,
    commit_mode: str | None = None, review_timing: str | None = None, target_files: list[str] | None = None,
    steps: list[Any] | None = None, summary: str | None = None, submit: bool = False, from_user: bool = False,
) -> dict[str, Any]:
    pid, clean_id, now = str(project_id or "").strip(), str(plan_id or "").strip(), time.time()
    store = _get_store(state_dir)
    with store.tx() as db:
        existing = db.execute("SELECT * FROM plans WHERE id=?", (clean_id,)).fetchone() if clean_id else None
        if clean_id and existing is None:
            raise ValueError(f"Plan not found: {clean_id}")
        if existing is not None:
            pid = pid or str(existing["project_id"])
            if pid != str(existing["project_id"]):
                raise ValueError(f"Plan {clean_id} belongs to project {existing['project_id']}, not {pid}")
            if not from_user and existing["status"] == "active":
                raise PermissionError("MCP 不能直接篡改已激活计划的授权范围；请新建草稿提审或由用户在侧栏修改。")
            if not from_user and existing["status"] == "done":
                raise PermissionError("已完成计划不可通过 MCP 修改，请新建规划草稿。")
        elif not pid:
            raise ValueError("project_id is required")

        cur = _row_to_dict(existing) if existing is not None else {
            "id": f"plan_{uuid.uuid4().hex[:8]}", "project_id": pid, "worktree": "",
            "title": "", "goal": "", "status": "draft", "difficulty": "medium",
            "reuse_checked": False, "reuse_note": "", "author_engine": "", "reviewer_engine": "",
            "commit_mode": "manual", "review_timing": "end", "target_files": [], "steps": [], "summary": "", "revision": 0,
        }
        next_title = cur["title"] if title is None else str(title).strip()[:160]
        next_goal = cur["goal"] if goal is None else str(goal).strip()[:2000]
        next_worktree = cur["worktree"] if worktree is None else str(worktree).strip()[:300]
        next_diff = cur["difficulty"] if difficulty is None else _clean_choice(difficulty, VALID_DIFFICULTIES, "medium")
        next_reuse_chk = cur["reuse_checked"] if reuse_checked is None else bool(reuse_checked)
        next_reuse_note = cur["reuse_note"] if reuse_note is None else str(reuse_note).strip()[:600]
        next_author = cur["author_engine"] if author_engine is None else str(author_engine).strip()[:64]
        next_reviewer = _resolve_reviewer(cur["reviewer_engine"], reviewer_engine, reviewer_engines)
        next_commit = cur["commit_mode"] if commit_mode is None else _norm_commit_mode(commit_mode)
        next_timing = cur["review_timing"] if review_timing is None else _clean_choice(review_timing, VALID_REVIEW_TIMINGS, "end")
        next_targets = cur["target_files"] if target_files is None else _norm_target_files(target_files)
        next_steps = cur["steps"] if steps is None else _norm_steps(steps, existing_steps=cur["steps"])
        next_summary = cur["summary"] if summary is None else str(summary).strip()[:2000]

        next_status = cur["status"]
        core_changed = existing is not None and (
            next_title != cur["title"] or next_goal != cur["goal"]
            or next_steps != cur["steps"] or next_targets != cur["target_files"]
        )
        if existing is not None and cur["status"] == "active" and core_changed:
            next_status = "pending_approval" if submit else "draft"
        if submit:
            if not next_title:
                raise ValueError("提审前必须填写计划标题 title。")
            if not next_reuse_chk and not next_reuse_note:
                raise ValueError("提审前必须确认已查证记忆/现有框架（reuse_checked=true）或在 reuse_note 中填写说明。")
            next_status = "pending_approval"

        next_rev = int(cur["revision"]) + 1
        next_app_rev = (
            next_rev
            if (existing is not None and cur["status"] == "active" and not core_changed and next_status == "active")
            else int(cur.get("approved_revision") or 0)
        )
        targets_json, steps_json = json.dumps(next_targets, ensure_ascii=False), json.dumps(next_steps, ensure_ascii=False)
        if existing is None:
            db.execute(
                """INSERT INTO plans(
                    id, project_id, worktree, title, goal, status, difficulty,
                    reuse_checked, reuse_note, author_engine, reviewer_engine, commit_mode, review_timing,
                    target_files_json, steps_json, summary, revision, approved_revision,
                    change_version, scout_verified_version, ext_reviewed_version, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,0,0,0,?,?)""",
                (
                    cur["id"], pid, next_worktree, next_title, next_goal, next_status, next_diff,
                    int(next_reuse_chk), next_reuse_note, next_author, next_reviewer, next_commit, next_timing,
                    targets_json, steps_json, next_summary, next_rev, now, now,
                ),
            )
        else:
            db.execute(
                """UPDATE plans SET worktree=?, title=?, goal=?, status=?, difficulty=?,
                   reuse_checked=?, reuse_note=?, author_engine=?, reviewer_engine=?, commit_mode=?,
                   review_timing=?, target_files_json=?, steps_json=?, summary=?, revision=?, approved_revision=?, updated_at=?
                   WHERE id=?""",
                (
                    next_worktree, next_title, next_goal, next_status, next_diff,
                    int(next_reuse_chk), next_reuse_note, next_author, next_reviewer, next_commit,
                    next_timing, targets_json, steps_json, next_summary, next_rev, next_app_rev, now, cur["id"],
                ),
            )
        return _row_to_dict(db.execute("SELECT * FROM plans WHERE id=?", (cur["id"],)).fetchone())


def _upsert_from_dict(state_dir: Path | str, data: dict[str, Any], *, project_id: str = "", plan_id: str = "") -> dict[str, Any]:
    u = data if isinstance(data, dict) else {}
    def _g(c: str, s: str) -> Any:
        return u[c] if c in u else u.get(s)
    return upsert_plan(
        state_dir, project_id=project_id, plan_id=plan_id, worktree=u.get("worktree"), title=u.get("title"),
        goal=u.get("goal"), difficulty=u.get("difficulty"), reuse_checked=_g("reuseChecked", "reuse_checked"),
        reuse_note=_g("reuseNote", "reuse_note"), author_engine=_g("authorEngine", "author_engine"),
        reviewer_engine=_g("reviewerEngine", "reviewer_engine"), reviewer_engines=_g("reviewerEngines", "reviewer_engines"),
        commit_mode=_g("commitMode", "commit_mode"), review_timing=_g("reviewTiming", "review_timing"),
        target_files=_g("targetFiles", "target_files"), steps=u.get("steps"), summary=u.get("summary"),
        submit=bool(u.get("submit", False)), from_user=True,
    )


def update_plan_fields(state_dir: Path | str, plan_id: str, updates: dict[str, Any]) -> dict[str, Any]:
    cid = str(plan_id or "").strip()
    if not cid:
        raise ValueError("plan_id is required")
    return _upsert_from_dict(state_dir, updates, plan_id=cid)


def activate_plan(state_dir: Path | str, plan_id: str, *, updates: dict[str, Any] | None = None) -> dict[str, Any]:
    cid = str(plan_id or "").strip()
    if not cid:
        raise ValueError("plan_id is required")
    now = time.time()
    store = _get_store(state_dir)
    with store.tx() as db:
        row = db.execute("SELECT * FROM plans WHERE id=?", (cid,)).fetchone()
        if row is None:
            raise ValueError(f"Plan not found: {cid}")
        cur = _row_to_dict(row)
        upd = updates if isinstance(updates, dict) else {}
        def _g(c: str, s: str) -> Any:
            return upd[c] if c in upd else upd.get(s)
        rev = cur["revision"] + (1 if upd else 0)
        title = str(upd["title"]).strip()[:160] if upd.get("title") is not None else cur["title"]
        goal = str(upd["goal"]).strip()[:2000] if upd.get("goal") is not None else cur["goal"]
        diff = _clean_choice(upd["difficulty"], VALID_DIFFICULTIES, cur["difficulty"]) if "difficulty" in upd else cur["difficulty"]
        ae_raw = _g("authorEngine", "author_engine")
        author = str(ae_raw).strip()[:64] if ae_raw is not None else cur["author_engine"]
        reviewer = _resolve_reviewer(cur["reviewer_engine"], _g("reviewerEngine", "reviewer_engine"), _g("reviewerEngines", "reviewer_engines"))
        cm_raw = _g("commitMode", "commit_mode")
        commit = _norm_commit_mode(cm_raw, cur["commit_mode"]) if cm_raw is not None else cur["commit_mode"]
        rt_raw = _g("reviewTiming", "review_timing")
        timing = _clean_choice(rt_raw, VALID_REVIEW_TIMINGS, cur["review_timing"]) if rt_raw is not None else cur["review_timing"]
        tf_raw = _g("targetFiles", "target_files")
        targets = _norm_target_files(tf_raw) if tf_raw is not None else cur["target_files"]
        steps = _norm_steps(upd["steps"], existing_steps=cur["steps"]) if upd.get("steps") is not None else cur["steps"]
        db.execute("UPDATE plans SET status='paused', updated_at=? WHERE project_id=? AND status='active' AND id<>?", (now, cur["project_id"], cid))
        db.execute(
            """UPDATE plans SET title=?, goal=?, difficulty=?, author_engine=?, reviewer_engine=?,
               commit_mode=?, review_timing=?, target_files_json=?, steps_json=?, status='active',
               revision=?, approved_revision=?, activated_at=?, archived_at=NULL, updated_at=?
               WHERE id=?""",
            (
                title, goal, diff, author, reviewer, commit, timing,
                json.dumps(targets, ensure_ascii=False), json.dumps(steps, ensure_ascii=False),
                rev, rev, now, now, cid,
            ),
        )
        return _row_to_dict(db.execute("SELECT * FROM plans WHERE id=?", (cid,)).fetchone())


def pause_plan(state_dir: Path | str, plan_id: str) -> dict[str, Any]:
    cid = str(plan_id or "").strip()
    now = time.time()
    store = _get_store(state_dir)
    with store.tx() as db:
        row = db.execute("SELECT * FROM plans WHERE id=?", (cid,)).fetchone()
        if row is None:
            raise ValueError(f"Plan not found: {cid}")
        db.execute("UPDATE plans SET status='paused', updated_at=? WHERE id=?", (now, cid))
        return _row_to_dict(db.execute("SELECT * FROM plans WHERE id=?", (cid,)).fetchone())


def archive_plan(state_dir: Path | str, plan_id: str, *, archived: bool = True) -> dict[str, Any]:
    cid = str(plan_id or "").strip()
    now = time.time()
    store = _get_store(state_dir)
    with store.tx() as db:
        row = db.execute("SELECT * FROM plans WHERE id=?", (cid,)).fetchone()
        if row is None:
            raise ValueError(f"Plan not found: {cid}")
        next_status = "paused" if (archived and row["status"] == "active") else row["status"]
        db.execute(
            "UPDATE plans SET status=?, archived_at=?, updated_at=? WHERE id=?",
            (next_status, now if archived else None, now, cid),
        )
        return _row_to_dict(db.execute("SELECT * FROM plans WHERE id=?", (cid,)).fetchone())


def delete_plan(state_dir: Path | str, plan_id: str) -> dict[str, Any]:
    cid = str(plan_id or "").strip()
    store = _get_store(state_dir)
    with store.tx() as db:
        cur = db.execute("DELETE FROM plans WHERE id=?", (cid,))
        if cur.rowcount == 0:
            raise ValueError(f"Plan not found: {cid}")
    return {"ok": True, "id": cid}


def expand_plan_scope(state_dir: Path | str, plan_id: str, paths: list[str]) -> dict[str, Any]:
    cid = str(plan_id or "").strip()
    added = _norm_target_files(paths)
    now = time.time()
    store = _get_store(state_dir)
    with store.tx() as db:
        row = db.execute("SELECT * FROM plans WHERE id=?", (cid,)).fetchone()
        if row is None:
            raise ValueError(f"Plan not found: {cid}")
        cur = _row_to_dict(row)
        merged = _norm_target_files([*cur["target_files"], *added])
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
        steps = _parse_json_list(row["steps_json"])
        matched = False
        for item in steps:
            if isinstance(item, dict) and str(item.get("id") or "") == sid:
                item["status"] = st
                if note:
                    item["note"] = str(note).strip()[:400]
                if job_id:
                    item["job_id"] = str(job_id).strip()[:64]
                matched = True
                break
        if not matched:
            raise ValueError(f"Step not found: {sid}")
        db.execute("UPDATE plans SET steps_json=?, updated_at=? WHERE id=?", (json.dumps(steps, ensure_ascii=False), now, cid))
        return _row_to_dict(db.execute("SELECT * FROM plans WHERE id=?", (cid,)).fetchone())


def complete_plan(
    state_dir: Path | str,
    plan_id: str,
    *,
    summary: str = "",
    force: bool = False,
    waive_reason: str = "",
) -> dict[str, Any]:
    cid = str(plan_id or "").strip()
    now = time.time()
    store = _get_store(state_dir)
    with store.tx() as db:
        row = db.execute("SELECT * FROM plans WHERE id=?", (cid,)).fetchone()
        if row is None:
            raise ValueError(f"Plan not found: {cid}")
        plan = _row_to_dict(row)
        if not force and plan["status"] in ("draft", "pending_approval"):
            raise PermissionError(f"计划 #{plan['id']} 尚未激活（当前状态：{plan['status']}），不能结单。")
        if plan["change_version"] > 0 and not force:
            need_scout, need_ext = _required_verifications(state_dir, plan)
            missing: list[str] = []
            cv = plan["change_version"]
            if need_scout and plan["scout_verified_version"] != cv:
                missing.append(f"小模型复核（当前变更版本 v{cv}，已核验 v{plan['scout_verified_version']}）")
            if need_ext:
                agg = aggregate_external_reviews(plan)
                stamps = plan.get("ext_review_stamps") or {}
                if agg:
                    en = _enabled_ext_engines(state_dir)
                    req_engs = [eng for eng in agg if en is None or eng in en]
                    missing_engs = [eng for eng in req_engs if int(stamps.get(eng) or 0) != cv]
                    if missing_engs:
                        scope_hint = "、".join(f"{eng}:[{','.join(s['id'] for s in agg[eng])}]" for eng in missing_engs)
                        missing.append(f"外部审查（当前变更版本 v{cv}，缺少引擎：{scope_hint}）")
                elif plan["ext_reviewed_version"] != cv:
                    missing.append(f"外部审查（当前变更版本 v{cv}，已审查 v{plan['ext_reviewed_version']}）")
            if missing:
                raise PermissionError(f"结单门禁拦截：尚未完成计划要求的核验：{'；'.join(missing)}。")
        next_summary = str(summary or "").strip()[:2000] or plan["summary"]
        if force and waive_reason:
            tag = f"[强制结单豁免] {str(waive_reason).strip()[:300]}"
            next_summary = f"{next_summary}\n{tag}".strip()[:2000]
        db.execute(
            "UPDATE plans SET status='done', summary=?, completed_at=?, updated_at=? WHERE id=?",
            (next_summary, now, now, cid),
        )
        return _row_to_dict(db.execute("SELECT * FROM plans WHERE id=?", (cid,)).fetchone())


def bump_change_version(state_dir: Path | str, project_id: str) -> int:
    pid = str(project_id or "").strip()
    if not pid:
        return 0
    now = time.time()
    store = _get_store(state_dir)
    with store.tx() as db:
        row = db.execute(
            "UPDATE plans SET change_version = change_version + 1, updated_at=? "
            "WHERE project_id=? AND status='active' RETURNING change_version",
            (now, pid),
        ).fetchone()
        return int(row[0]) if row is not None else 0


def record_verification(
    state_dir: Path | str, project_id: str, kind: str, *, engines: list[str] | None = None,
    expected_plan_id: str = "", expected_change_version: int | None = None,
) -> int:
    pid = str(project_id or "").strip()
    if not pid: return 0
    if kind not in ("scout_verify", "ext_review"): raise ValueError(f"Unknown verification kind: {kind!r}")
    now, store = time.time(), _get_store(state_dir)
    with store.tx() as db:
        if kind == "scout_verify":
            row = db.execute(
                "UPDATE plans SET scout_verified_version = change_version, updated_at=? "
                "WHERE project_id=? AND status='active' RETURNING change_version",
                (now, pid),
            ).fetchone()
            return int(row[0]) if row is not None else 0
        row = db.execute(
            "SELECT id, change_version, ext_review_stamps_json FROM plans WHERE project_id=? AND status='active'",
            (pid,),
        ).fetchone()
        if row is None: return 0
        cv = int(row["change_version"] or 0)
        if expected_plan_id and str(row["id"]) != expected_plan_id: return 0
        if expected_change_version is not None and cv != int(expected_change_version): return 0
        stamps = _parse_stamps(row["ext_review_stamps_json"])
        for eng in (engines or []):
            e = str(eng or "").strip().lower()
            if e in _EXT_ENGINES: stamps[e] = cv
        db.execute(
            "UPDATE plans SET ext_reviewed_version=?, ext_review_stamps_json=?, updated_at=? WHERE id=?",
            (cv, json.dumps(stamps, ensure_ascii=False), now, row["id"]),
        )
        return cv


def _mutate_active_step(state_dir: Path | str, project_id: str, step_id: str, *, job_id: str = "", error_note: str | None = None) -> bool:
    pid, sid = str(project_id or "").strip(), str(step_id or "").strip()
    if not (pid and sid):
        return False
    now = time.time()
    with _get_store(state_dir).tx() as db:
        row = db.execute("SELECT id, steps_json FROM plans WHERE project_id=? AND status='active'", (pid,)).fetchone()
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
    store = _get_store(state_dir)
    with store.read_snapshot() as db:
        row = db.execute("SELECT * FROM plans WHERE id=?", (cid,)).fetchone()
        return _row_to_dict(row) if row is not None else None


def get_active_plan(state_dir: Path | str, project_id: str = "") -> dict[str, Any] | None:
    pid = str(project_id or "").strip()
    store = _get_store(state_dir)
    with store.read_snapshot() as db:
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
    with _get_store(state_dir).read_snapshot() as db:
        return [_row_to_dict(r) for r in db.execute(sql, params).fetchall()]


def get_plan_summary(state_dir: Path | str, project_id: str = "") -> dict[str, Any]:
    """Return a compact (<300B typical) summary for hud.batch badges and pending projections."""
    plans = list_plans(state_dir, project_id=project_id, include_archived=False)
    counts = {"active": 0, "pending": 0, "draft": 0, "paused": 0, "done": 0}
    pending_plans: list[dict[str, Any]] = []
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
            pending_plans.append({"id": p["id"], "projectId": p["project_id"], "title": p["title"][:60], "difficulty": p["difficulty"]})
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
    from .plan_gate import get_plan_mode

    c_sig = f"{counts['active']},{counts['pending']},{counts['draft']},{counts['paused']},{counts['done']}"
    return {
        "activePlan": active_brief, "pendingPlans": pending_plans[:8], "counts": counts,
        "hasInterrupted": has_interrupted, "planMode": get_plan_mode(state_dir),
        "rev": f"{len(plans)}:{rev_acc}:{c_sig}:{step_sig}:{updated_acc}",
    }


def check_workspace_dirty(state_dir: Path | str, project_id: str) -> dict[str, Any]:
    """Check git dirty state (1.5s timeout) and running delegate jobs before switching active plans."""
    pid = str(project_id or "").strip()
    dirty = False
    dirty_files: list[str] = []
    git_error = ""
    cfg = read_json(Path(state_dir) / "projects.json", {})
    raw_projs = cfg.get("projects") if isinstance(cfg, dict) else {}
    spec = raw_projs.get(pid) if isinstance(raw_projs, dict) else None
    root_str = str((spec or {}).get("root") or (spec or {}).get("path") or "").strip() if isinstance(spec, dict) else ""
    if root_str and Path(root_str).is_dir():
        try:
            proc = subprocess.run(  # noqa: S603,S607
                ["git", "-C", root_str, "status", "--porcelain"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1.5, check=False,
            )
            if proc.returncode == 0:
                lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
                dirty = bool(lines)
                dirty_files = lines[:20]
        except Exception as exc:
            git_error = str(exc)[:160]
    running_jobs: list[str] = []
    try:
        from .multi_engine import get_multi_engine_manager

        mgr = get_multi_engine_manager(Path(state_dir))
        for job in mgr.list_jobs(limit=20, include_running=True, project_id=pid or None):
            if isinstance(job, dict) and str(job.get("status") or "").lower() == "running":
                jid = str(job.get("jobId") or "").strip()
                if jid:
                    running_jobs.append(jid)
    except Exception:
        pass
    return {"ok": True, "projectId": pid, "dirty": dirty, "dirtyFiles": dirty_files, "runningJobs": running_jobs, "gitError": git_error}


# ---------------------------------------------------------------------------
# Native control-plane handlers (merged into hub_native_ops.NATIVE_OP_HANDLERS)
# ---------------------------------------------------------------------------


def _native_plans_upsert(req: dict[str, Any], directory: Path) -> dict[str, Any]:
    plan = _upsert_from_dict(
        directory,
        req,
        project_id=str(req.get("projectId") or req.get("project_id") or ""),
        plan_id=str(req.get("id") or req.get("planId") or ""),
    )
    return {"ok": True, "plan": plan}


PLAN_OP_HANDLERS: dict[str, Any] = {
    "plans.list": lambda req, d: {"ok": True, "items": list_plans(d, str(req.get("projectId") or ""), include_archived=bool(req.get("includeArchived")))},
    "plans.get": lambda req, d: {"ok": True, "plan": get_plan(d, str(req.get("id") or req.get("planId") or ""))},
    "plans.upsert": _native_plans_upsert,
    "plans.update": lambda req, d: {"ok": True, "plan": update_plan_fields(d, str(req.get("id") or req.get("planId") or ""), req.get("updates") if isinstance(req.get("updates"), dict) else req)},
    "plans.activate": lambda req, d: {"ok": True, "plan": activate_plan(d, str(req.get("id") or req.get("planId") or ""), updates=req.get("updates"))},
    "plans.pause": lambda req, d: {"ok": True, "plan": pause_plan(d, str(req.get("id") or req.get("planId") or ""))},
    "plans.archive": lambda req, d: {"ok": True, "plan": archive_plan(d, str(req.get("id") or req.get("planId") or ""), archived=bool(req.get("archived", True)))},
    "plans.delete": lambda req, d: delete_plan(d, str(req.get("id") or req.get("planId") or "")),
    "plans.complete": lambda req, d: {"ok": True, "plan": complete_plan(d, str(req.get("id") or req.get("planId") or ""), summary=str(req.get("summary") or ""), force=bool(req.get("force", False)), waive_reason=str(req.get("waiveReason") or req.get("waive_reason") or ""))},
    "plans.step": lambda req, d: {"ok": True, "plan": update_step(d, str(req.get("id") or req.get("planId") or ""), str(req.get("stepId") or req.get("step_id") or ""), str(req.get("status") or ""), note=str(req.get("note") or ""), job_id=str(req.get("jobId") or req.get("job_id") or ""))},
    "plans.expand_scope": lambda req, d: {"ok": True, "plan": expand_plan_scope(d, str(req.get("id") or req.get("planId") or ""), list(req.get("paths") or []))},
    "plans.check_dirty": lambda req, d: check_workspace_dirty(d, str(req.get("projectId") or req.get("project_id") or "")),
}
