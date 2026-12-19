#!/usr/bin/env python3
"""One-time, idempotent migration of legacy ArcPilot local state to canonical v1 formats.

Converts:
1. SQLite `control.sqlite3`:
   - `gwb_*` job IDs -> collision-free canonical `me_<ms>_<hex6>` across
     `engine_usage_records`, `activity` (`job_id`, `aid`, `summary`, `log`),
     `engine_live_prompts` (`job_id`), `active_tool_calls` (`id`, `job_id`),
     `last_tool_calls` (`id`), and `local_job_controls` (`id`).
   - Route A `activity` rows (`action='mcp_hub_call'` for `gemini_web` submit/ask/poll)
     -> canonical `agent_consult` / `agent_job_status`.
   - Sets `PRAGMA user_version = 1` inside an explicit `BEGIN IMMEDIATE` transaction.
2. JSON state files in `state_dir`:
   - `multi_engine_config.json`: removes legacy keys (`allowAgyInAuto`, `agyDailyModel`,
     `agyOrchestratorModel`, `agyHeavyModel`, `codexDefaultModel`), maps
     `geminiWebEffortPolicy="follow_web"` -> `"auto"`, maps boolean
     `geminiWebClosedLoopReview` -> `"smart"` / `"off"`.
   - `multi_engine_quota_cache.json`: removes legacy `allowAgyInAuto`.
   - `hud_org.json`: converts legacy `deletedChats` list -> dict `{chat_key: ts}`.
   - `task_progress.json`: converts legacy flat `{todos, reports}` or `{title, items}`
     -> canonical multi-task `{activeTaskId, tasks: list[dict], updatedAt}`.

Always creates a timestamped backup under `<state_dir>/backups/legacy_migration_<ts>_<ms>/`
before mutating anything (skipped on `--dry-run` or when 0 changes are needed).
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

TARGET_SCHEMA_VERSION = 1

_GWB_RE = re.compile(r"\bgwb_[a-z0-9_]+\b", re.IGNORECASE)
_SUBMIT_MARKERS = (
    "分身派发",
    "gemini_web:submit_gemini_web_task",
    "gemini_web:ask_gemini_web",
)
_POLL_MARKERS = (
    "分身轮询进度",
    "gemini_web:poll_gemini_web_task",
)
_LEGACY_MULTI_ENGINE_KEYS = (
    "allowAgyInAuto",
    "agyDailyModel",
    "agyOrchestratorModel",
    "agyHeavyModel",
    "codexDefaultModel",
)
_EXTRA_ID_COLUMNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("engine_live_prompts", ("job_id",)),
    ("active_tool_calls", ("id", "job_id")),
    ("last_tool_calls", ("id",)),
    ("local_job_controls", ("id",)),
)


def default_state_dir() -> Path:
    env = os.environ.get("GEMINI_BRIDGE_STATE_DIR", "").strip()
    if env:
        return Path(env).expanduser()
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        return Path(local_app_data) / "GeminiBridgePlusState"
    return Path.home() / ".local" / "share" / "GeminiBridgePlusState"


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _allocate_gwb_id(
    old_id: str,
    started_ts: float | None,
    reserved_ids: set[str],
    id_map: dict[str, str],
) -> str:
    key = old_id.lower()
    if key in id_map:
        return id_map[key]
    ms = int(float(started_ts) * 1000) if started_ts and float(started_ts) > 0 else 1700000000000
    salt = 0
    while True:
        seed = key if salt == 0 else f"{key}#{salt}"
        digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:6]
        candidate = f"me_{ms}_{digest}"
        if candidate.lower() not in reserved_ids:
            reserved_ids.add(candidate.lower())
            id_map[key] = candidate
            return candidate
        salt += 1


def _classify_route_a_action(summary: str) -> str | None:
    low = summary.lower()
    if any(m in low for m in _POLL_MARKERS):
        return "agent_job_status"
    if any(m in low for m in _SUBMIT_MARKERS):
        return "agent_consult"
    return None


def _replace_gwb_ids(text: str | None, id_map: dict[str, str]) -> tuple[str | None, bool]:
    if not text or not id_map:
        return text, False

    changed = False

    def _sub(match: re.Match[str]) -> str:
        nonlocal changed
        key = match.group(0).lower()
        mapped = id_map.get(key)
        if mapped:
            changed = True
            return mapped
        return match.group(0)

    out = _GWB_RE.sub(_sub, text)
    return out, changed


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {str(r[1]) for r in rows}


def _existing_tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {str(r[0]) for r in rows}


def _collect_reserved_ids(conn: sqlite3.Connection, tables: set[str]) -> set[str]:
    reserved: set[str] = set()
    targets: list[tuple[str, str]] = [("engine_usage_records", "job_id")]
    for tbl, cols in _EXTRA_ID_COLUMNS:
        for col in cols:
            targets.append((tbl, col))
    for tbl, col in targets:
        if tbl not in tables:
            continue
        if col not in _table_columns(conn, tbl):
            continue
        for (val,) in conn.execute(
            f"SELECT DISTINCT {col} FROM {tbl} "
            f"WHERE {col} IS NOT NULL AND {col} != '' AND lower({col}) NOT LIKE 'gwb_%'"
        ).fetchall():
            reserved.add(str(val).lower())
    return reserved


def _plan_sqlite_migration(conn: sqlite3.Connection) -> dict[str, Any]:
    tables = _existing_tables(conn)
    user_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    reserved_ids = _collect_reserved_ids(conn, tables)
    id_map: dict[str, str] = {}

    usage_updates: list[tuple[str, str]] = []
    usage_dedup_deletes: list[str] = []
    if "engine_usage_records" in tables:
        eu_cols = _table_columns(conn, "engine_usage_records")
        ts_expr = "started_ts" if "started_ts" in eu_cols else "0"
        seen_lower: set[str] = set()
        for row in conn.execute(
            f"SELECT job_id, {ts_expr} FROM engine_usage_records "
            f"WHERE lower(job_id) LIKE 'gwb_%' ORDER BY {ts_expr} DESC, job_id ASC"
        ).fetchall():
            old_id = str(row[0])
            low = old_id.lower()
            new_id = _allocate_gwb_id(old_id, row[1], reserved_ids, id_map)
            if low in seen_lower:
                usage_dedup_deletes.append(old_id)
            else:
                seen_lower.add(low)
                usage_updates.append((new_id, old_id))

    activity_action_updates: list[tuple[str, int]] = []
    activity_text_updates: list[tuple[str | None, str | None, str | None, str | None, int]] = []

    if "activity" in tables:
        acols = _table_columns(conn, "activity")
        has_job_id = "job_id" in acols
        has_aid = "aid" in acols
        has_log = "log" in acols
        has_created = "created" in acols
        sel_cols = [
            "seq",
            "action",
            "summary",
            "job_id" if has_job_id else "NULL AS job_id",
            "aid" if has_aid else "NULL AS aid",
            "log" if has_log else "NULL AS log",
            "created" if has_created else "0 AS created",
        ]
        where_parts = [
            "action = 'mcp_hub_call'",
            "lower(coalesce(summary, '')) LIKE '%gwb_%'",
        ]
        if has_job_id:
            where_parts.append("lower(coalesce(job_id, '')) LIKE 'gwb_%'")
        if has_aid:
            where_parts.append("lower(coalesce(aid, '')) LIKE 'gwb_%'")
        if has_log:
            where_parts.append("lower(coalesce(log, '')) LIKE '%gwb_%'")
        rows = conn.execute(
            f"SELECT {', '.join(sel_cols)} FROM activity WHERE {' OR '.join(where_parts)}"
        ).fetchall()

        # First pass: collect any orphan gwb_* IDs present only in activity.
        for _seq, _action, summary, job_id, aid, log_txt, created in rows:
            for blob in (job_id, aid, summary, log_txt):
                if not blob:
                    continue
                for m in _GWB_RE.findall(str(blob)):
                    _allocate_gwb_id(
                        m,
                        created if isinstance(created, (int, float)) else None,
                        reserved_ids,
                        id_map,
                    )

        # Second pass: compute exact updates.
        for seq, action, summary, job_id, aid, log_txt, _created in rows:
            if action == "mcp_hub_call":
                new_action = _classify_route_a_action(str(summary or ""))
                if new_action:
                    activity_action_updates.append((new_action, int(seq)))
            new_jid = job_id
            jid_changed = False
            if has_job_id and job_id:
                mapped = id_map.get(str(job_id).lower())
                if mapped and mapped != job_id:
                    new_jid = mapped
                    jid_changed = True
            new_aid = aid
            aid_changed = False
            if has_aid and aid:
                mapped_aid = id_map.get(str(aid).lower())
                if mapped_aid and mapped_aid != aid:
                    new_aid = mapped_aid
                    aid_changed = True
            new_sum, sum_changed = _replace_gwb_ids(summary, id_map)
            new_log, log_changed = _replace_gwb_ids(log_txt, id_map) if has_log else (log_txt, False)
            if jid_changed or aid_changed or sum_changed or log_changed:
                activity_text_updates.append((new_jid, new_aid, new_sum, new_log, int(seq)))

    extra_table_gwb: dict[str, list[tuple[str, str, str]]] = {}
    for tbl, cols in _EXTRA_ID_COLUMNS:
        if tbl not in tables:
            continue
        tcols = _table_columns(conn, tbl)
        table_ops: list[tuple[str, str, str]] = []
        for col in cols:
            if col not in tcols:
                continue
            for (old_val,) in conn.execute(
                f"SELECT DISTINCT {col} FROM {tbl} WHERE lower(coalesce({col}, '')) LIKE 'gwb_%'"
            ).fetchall():
                mapped = _allocate_gwb_id(str(old_val), None, reserved_ids, id_map)
                table_ops.append((col, mapped, str(old_val)))
        if table_ops:
            extra_table_gwb[tbl] = table_ops

    needs_version_bump = user_version < TARGET_SCHEMA_VERSION
    return {
        "user_version": user_version,
        "needs_version_bump": needs_version_bump,
        "id_map": id_map,
        "usage_updates": usage_updates,
        "usage_dedup_deletes": usage_dedup_deletes,
        "activity_action_updates": activity_action_updates,
        "activity_text_updates": activity_text_updates,
        "extra_table_gwb": extra_table_gwb,
        "has_changes": bool(
            usage_updates
            or usage_dedup_deletes
            or activity_action_updates
            or activity_text_updates
            or extra_table_gwb
            or needs_version_bump
        ),
    }


def _apply_sqlite_migration(conn: sqlite3.Connection, plan: dict[str, Any]) -> None:
    tables = _existing_tables(conn)
    conn.execute("BEGIN IMMEDIATE")
    try:
        if "engine_usage_records" in tables:
            for dup_id in plan["usage_dedup_deletes"]:
                conn.execute("DELETE FROM engine_usage_records WHERE job_id = ?", (dup_id,))
            if plan["usage_updates"]:
                conn.executemany(
                    "UPDATE engine_usage_records SET job_id = ? WHERE job_id = ?",
                    plan["usage_updates"],
                )
        if "activity" in tables:
            acols = _table_columns(conn, "activity")
            if plan["activity_action_updates"]:
                conn.executemany(
                    "UPDATE activity SET action = ? WHERE seq = ?",
                    plan["activity_action_updates"],
                )
            if plan["activity_text_updates"]:
                has_job_id = "job_id" in acols
                has_aid = "aid" in acols
                has_log = "log" in acols
                for new_jid, new_aid, new_sum, new_log, seq in plan["activity_text_updates"]:
                    set_clauses = ["summary = ?"]
                    params: list[Any] = [new_sum]
                    if has_job_id:
                        set_clauses.append("job_id = ?")
                        params.append(new_jid)
                    if has_aid:
                        set_clauses.append("aid = ?")
                        params.append(new_aid)
                    if has_log:
                        set_clauses.append("log = ?")
                        params.append(new_log)
                    params.append(seq)
                    conn.execute(
                        f"UPDATE activity SET {', '.join(set_clauses)} WHERE seq = ?",
                        params,
                    )
        for tbl, ops in plan["extra_table_gwb"].items():
            for col, mapped, old_val in ops:
                conn.execute(
                    f"UPDATE OR REPLACE {tbl} SET {col} = ? WHERE {col} = ?",
                    (mapped, old_val),
                )
        if plan["needs_version_bump"]:
            conn.execute(f"PRAGMA user_version = {TARGET_SCHEMA_VERSION}")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def _migrate_multi_engine_config(raw: Any) -> tuple[Any, list[str]]:
    if not isinstance(raw, dict):
        return raw, []
    out = dict(raw)
    notes: list[str] = []
    if "allowAgyInAuto" in out and "agyEnabled" not in out:
        out["agyEnabled"] = bool(out["allowAgyInAuto"])
        notes.append("allowAgyInAuto->agyEnabled")
    for k in _LEGACY_MULTI_ENGINE_KEYS:
        if k in out:
            out.pop(k, None)
            notes.append(f"drop:{k}")
    if str(out.get("geminiWebEffortPolicy") or "").strip().lower() == "follow_web":
        out["geminiWebEffortPolicy"] = "auto"
        notes.append("geminiWebEffortPolicy:follow_web->auto")
    review_val = out.get("geminiWebClosedLoopReview")
    if isinstance(review_val, bool):
        out["geminiWebClosedLoopReview"] = "smart" if review_val else "off"
        notes.append(f"geminiWebClosedLoopReview:{review_val}->{out['geminiWebClosedLoopReview']}")
    return out, notes


def _migrate_quota_cache(raw: Any) -> tuple[Any, list[str]]:
    if not isinstance(raw, dict):
        return raw, []
    if "allowAgyInAuto" not in raw:
        return raw, []
    out = dict(raw)
    out.pop("allowAgyInAuto", None)
    return out, ["drop:allowAgyInAuto"]


def _migrate_hud_org(raw: Any) -> tuple[Any, list[str]]:
    if not isinstance(raw, dict):
        return raw, []
    dc = raw.get("deletedChats")
    if not isinstance(dc, list):
        return raw, []
    out = dict(raw)
    now = time.time()
    out["deletedChats"] = {str(k): now for k in dc if str(k).strip()}
    return out, [f"deletedChats:list({len(dc)})->dict"]


def _normalize_legacy_todos(raw_items: Any) -> list[dict[str, Any]]:
    todos: list[dict[str, Any]] = []
    if not isinstance(raw_items, list):
        return todos
    for idx, item in enumerate(raw_items, start=1):
        if not isinstance(item, dict):
            continue
        content = str(item.get("content") or item.get("text") or "").strip()
        if not content:
            continue
        status = str(item.get("status") or "").strip().lower()
        if status not in ("pending", "in_progress", "completed"):
            status = "completed" if item.get("done") else "pending"
        priority = str(item.get("priority") or "medium").strip().lower()
        if priority not in ("low", "medium", "high"):
            priority = "medium"
        todos.append({
            "id": str(item.get("id") or f"todo_{idx}"),
            "content": content,
            "status": status,
            "priority": priority,
        })
    return todos


def _migrate_task_progress(raw: Any) -> tuple[Any, list[str]]:
    if not isinstance(raw, dict):
        return raw, []
    if isinstance(raw.get("tasks"), list):
        return raw, []
    raw_todos = raw.get("todos") if isinstance(raw.get("todos"), list) else raw.get("items")
    raw_reports = raw.get("reports") if isinstance(raw.get("reports"), list) else []
    title = str(raw.get("title") or "").strip()
    if not isinstance(raw_todos, list) and not raw_reports and not title:
        return raw, []
    now_iso = _iso_now()
    todos = _normalize_legacy_todos(raw_todos)
    all_done = bool(todos) and all(t["status"] == "completed" for t in todos)
    updated_at = raw.get("updatedAt")
    if not isinstance(updated_at, str) or not updated_at.strip():
        updated_at = now_iso
    tid = "legacy_task_1"
    task_obj = {
        "id": tid,
        "title": title or "Migrated Task",
        "project": str(raw.get("project") or ""),
        "status": "completed" if all_done else "in_progress",
        "todos": todos,
        "reports": raw_reports,
        "createdAt": str(raw.get("createdAt") or updated_at),
        "updatedAt": updated_at,
        "completedAt": updated_at if all_done else None,
    }
    out = {
        "activeTaskId": tid,
        "tasks": [task_obj],
        "updatedAt": updated_at,
    }
    return out, ["flat->multi_task_list"]


_JSON_MIGRATORS = (
    ("multi_engine_config.json", _migrate_multi_engine_config),
    ("multi_engine_quota_cache.json", _migrate_quota_cache),
    ("hud_org.json", _migrate_hud_org),
    ("task_progress.json", _migrate_task_progress),
)


def _atomic_write_json(path: Path, data: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _backup_sqlite(src_conn: sqlite3.Connection, dst_path: Path) -> None:
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    dst_conn = sqlite3.connect(str(dst_path))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()


def run_migration(state_dir: Path, *, dry_run: bool = False) -> dict[str, Any]:
    state_dir = Path(state_dir).expanduser().resolve()
    db_path = state_dir / "control.sqlite3"
    report: dict[str, Any] = {
        "stateDir": str(state_dir),
        "dryRun": dry_run,
        "backupDir": "",
        "sqlite": {
            "exists": db_path.exists(),
            "userVersionBefore": None,
            "userVersionAfter": None,
            "gwbIdsMapped": 0,
            "routeAActionsConverted": 0,
            "activityRowsRewritten": 0,
            "extraTableUpdates": {},
        },
        "jsonFiles": {},
        "totalChanges": 0,
    }

    json_plans: list[tuple[Path, Any, list[str]]] = []
    for filename, fn in _JSON_MIGRATORS:
        p = state_dir / filename
        if not p.exists():
            continue
        raw = json.loads(p.read_text(encoding="utf-8"))
        new_data, notes = fn(raw)
        if notes:
            json_plans.append((p, new_data, notes))
            report["jsonFiles"][filename] = notes

    sql_plan: dict[str, Any] | None = None
    conn: sqlite3.Connection | None = None
    try:
        if db_path.exists():
            conn = sqlite3.connect(str(db_path), timeout=30.0, isolation_level=None)
            sql_plan = _plan_sqlite_migration(conn)
            report["sqlite"]["userVersionBefore"] = sql_plan["user_version"]
            report["sqlite"]["userVersionAfter"] = (
                TARGET_SCHEMA_VERSION if sql_plan["needs_version_bump"] else sql_plan["user_version"]
            )
            report["sqlite"]["gwbIdsMapped"] = len(sql_plan["id_map"])
            report["sqlite"]["routeAActionsConverted"] = len(sql_plan["activity_action_updates"])
            report["sqlite"]["activityRowsRewritten"] = len(sql_plan["activity_text_updates"])
            report["sqlite"]["extraTableUpdates"] = {
                tbl: len(ops) for tbl, ops in sql_plan["extra_table_gwb"].items()
            }

        extra_total = (
            sum(len(ops) for ops in sql_plan["extra_table_gwb"].values()) if sql_plan else 0
        )
        has_sql_changes = bool(sql_plan and sql_plan["has_changes"])
        report["totalChanges"] = (
            (len(sql_plan["id_map"]) if sql_plan else 0)
            + (len(sql_plan["activity_action_updates"]) if sql_plan else 0)
            + (len(sql_plan["activity_text_updates"]) if sql_plan else 0)
            + extra_total
            + (1 if (sql_plan and sql_plan["needs_version_bump"]) else 0)
            + sum(len(notes) for _, _, notes in json_plans)
        )

        if dry_run or (not has_sql_changes and not json_plans):
            return report

        ts = time.strftime("%Y%m%d_%H%M%S")
        ms = int(time.time() * 1000) % 1000
        backup_dir = state_dir / "backups" / f"legacy_migration_{ts}_{ms:03d}"
        backup_dir.mkdir(parents=True, exist_ok=True)
        report["backupDir"] = str(backup_dir)

        if has_sql_changes and conn is not None and sql_plan is not None:
            _backup_sqlite(conn, backup_dir / "control.sqlite3")
            _apply_sqlite_migration(conn, sql_plan)

        for p, new_data, _notes in json_plans:
            shutil.copy2(p, backup_dir / p.name)
            _atomic_write_json(p, new_data)

        return report
    finally:
        if conn is not None:
            conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Migrate legacy ArcPilot state to canonical v1 formats.")
    parser.add_argument("--state-dir", type=Path, default=default_state_dir(), help="Path to GeminiBridgePlusState directory")
    parser.add_argument("--dry-run", action="store_true", help="Preview changes without modifying any files")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print machine-readable JSON report")
    args = parser.parse_args(argv)

    report = run_migration(args.state_dir, dry_run=args.dry_run)
    if args.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        mode = "DRY-RUN" if report["dryRun"] else "APPLIED"
        print(f"[{mode}] state_dir={report['stateDir']}")
        if report["backupDir"]:
            print(f"  backup: {report['backupDir']}")
        sq = report["sqlite"]
        print(
            f"  sqlite: user_version {sq['userVersionBefore']} -> {sq['userVersionAfter']}, "
            f"gwb_mapped={sq['gwbIdsMapped']}, routeA_actions={sq['routeAActionsConverted']}, "
            f"activity_rewritten={sq['activityRowsRewritten']}, extra={sq['extraTableUpdates']}"
        )
        if report["jsonFiles"]:
            for fn, notes in report["jsonFiles"].items():
                print(f"  json {fn}: {', '.join(notes)}")
        else:
            print("  json: no legacy changes needed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
