"""Host (gemini_web_2) 5h quota attribution history in control.sqlite3."""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any

from ..effective_policy import effective_scout_modes

_PENDING_CTX_LOCK = threading.Lock()
_PENDING_CTX: dict[str, tuple[float, dict[str, str]]] = {}
_PENDING_CTX_TTL_SEC = 120.0
_ROLL_GAP_SEC = 1800.0

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS host_quota_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    chat_id TEXT NOT NULL DEFAULT '',
    turn_id TEXT NOT NULL DEFAULT '',
    trigger TEXT NOT NULL DEFAULT '',
    web2_5h_rem INTEGER NOT NULL,
    web2_7d_rem INTEGER,
    resets_at TEXT NOT NULL DEFAULT '',
    delta_5h INTEGER,
    window_rolled INTEGER NOT NULL DEFAULT 0,
    scout_policy TEXT NOT NULL DEFAULT '',
    inspect_calls INTEGER NOT NULL DEFAULT 0,
    scout_calls INTEGER NOT NULL DEFAULT 0,
    other_tool_calls INTEGER NOT NULL DEFAULT 0,
    read_bucket TEXT NOT NULL DEFAULT 'pure_chat'
);
CREATE INDEX IF NOT EXISTS idx_hqh_ts ON host_quota_history(ts DESC);
CREATE INDEX IF NOT EXISTS idx_hqh_chat_turn ON host_quota_history(chat_id, turn_id);
"""


def set_pending_quota_context(
    state_dir: Path | None, *, trigger: str = "", chat_id: str = "", turn_id: str = "",
) -> None:
    if state_dir is None or not (trigger or chat_id or turn_id):
        return
    ctx = {
        "trigger": str(trigger or "").strip(),
        "chat_id": str(chat_id or "").strip(),
        "turn_id": str(turn_id or "").strip(),
    }
    with _PENDING_CTX_LOCK:
        _PENDING_CTX[str(Path(state_dir).resolve())] = (time.monotonic(), ctx)


def pop_pending_quota_context(state_dir: Path | None) -> dict[str, str]:
    if state_dir is None:
        return {}
    with _PENDING_CTX_LOCK:
        entry = _PENDING_CTX.pop(str(Path(state_dir).resolve()), None)
    if entry is None or (time.monotonic() - entry[0]) > _PENDING_CTX_TTL_SEC:
        return {}
    return dict(entry[1])


def _open_control_db(state_dir: Path) -> sqlite3.Connection:
    base = Path(state_dir).resolve()
    base.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(base / "control.sqlite3"), timeout=2.0)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA_SQL)
    return conn


def _parse_int(val: Any) -> int | None:
    return val if isinstance(val, int) and not isinstance(val, bool) else None


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _resolve_chat_turn(conn: sqlite3.Connection, chat_id: str, turn_id: str) -> tuple[str, str]:
    cid, tid = str(chat_id or "").strip(), str(turn_id or "").strip()
    if not cid or not tid:
        try:
            from ..gemini_chat_probe import peek_cached_gemini_chat

            cached = peek_cached_gemini_chat(max_age=60.0)
            if isinstance(cached, dict):
                c_cid = str(cached.get("chatId") or "").strip()
                cid = cid or c_cid
                if not tid and (not cid or c_cid == cid):
                    tid = str(cached.get("turnId") or "").strip()
        except Exception:
            pass
    if (not cid or not tid) and _has_table(conn, "activity"):
        row = (
            conn.execute(
                "SELECT chat_id, turn_id FROM activity WHERE chat_id=? AND turn_id!='' ORDER BY seq DESC LIMIT 1",
                (cid,),
            ).fetchone()
            if cid
            else conn.execute("SELECT chat_id, turn_id FROM activity WHERE chat_id!='' ORDER BY seq DESC LIMIT 1").fetchone()
        )
        if row is not None:
            cid = cid or str(row["chat_id"] or "").strip()
            tid = tid or str(row["turn_id"] or "").strip()
    return cid, tid


def _count_turn_tools(conn: sqlite3.Connection, chat_id: str, turn_id: str) -> tuple[int, int, int, str]:
    inspect_c = scout_c = other_c = 0
    if _has_table(conn, "activity") and turn_id:
        rows = (
            conn.execute("SELECT action FROM activity WHERE chat_id=? AND turn_id=?", (chat_id, turn_id)).fetchall()
            if chat_id
            else conn.execute("SELECT action FROM activity WHERE turn_id=?", (turn_id,)).fetchall()
        )
        for r in rows:
            act = str(r["action"] or "").strip()
            if act == "project_inspect":
                inspect_c += 1
            elif act == "project_scout":
                scout_c += 1
            elif act:
                other_c += 1
    if scout_c > 0 and inspect_c > 0:
        bucket = "mixed"
    elif scout_c > 0:
        bucket = "scout_only"
    elif inspect_c > 0:
        bucket = "inspect_only"
    elif other_c > 0:
        bucket = "other_tools"
    else:
        bucket = "pure_chat"
    return inspect_c, scout_c, other_c, bucket


def _resolve_scout_policy(state_dir: Path) -> str:
    try:
        _, read_mode, audit_mode = effective_scout_modes(state_dir)
        return f"{read_mode}/{audit_mode}"
    except Exception:
        return "off/off"


def record_host_quota_sample(
    state_dir: Path | None,
    web2_res: dict[str, Any] | None,
    *,
    trigger: str = "",
    chat_id: str = "",
    turn_id: str = "",
    now_ts: float | None = None,
) -> dict[str, Any] | None:
    """Persist a gemini_web_2 5h quota sample with tool-bucket attribution and rolling-window filtering."""
    if state_dir is None or not isinstance(web2_res, dict) or not web2_res.get("ok"):
        return None
    slot_5h = web2_res.get("web5h") or web2_res.get("web2_5h")
    rem_5h = _parse_int(slot_5h.get("remaining")) if isinstance(slot_5h, dict) else None
    if rem_5h is None:
        return None
    slot_7d = web2_res.get("web7d") or web2_res.get("web2_7d")
    rem_7d = _parse_int(slot_7d.get("remaining")) if isinstance(slot_7d, dict) else None
    resets_at = str(slot_5h.get("resetsAt") or "").strip() if isinstance(slot_5h, dict) else ""

    pending = pop_pending_quota_context(state_dir) if not (trigger or chat_id or turn_id) else {}
    eff_trigger = str(trigger or pending.get("trigger") or "").strip()
    eff_chat_id = str(chat_id or pending.get("chat_id") or "").strip()
    eff_turn_id = str(turn_id or pending.get("turn_id") or "").strip()
    ts = float(time.time() if now_ts is None else now_ts)
    base = Path(state_dir).resolve()

    try:
        with closing(_open_control_db(base)) as conn:
            eff_chat_id, eff_turn_id = _resolve_chat_turn(conn, eff_chat_id, eff_turn_id)
            prev = conn.execute(
                "SELECT ts, chat_id, turn_id, trigger, web2_5h_rem, resets_at "
                "FROM host_quota_history ORDER BY id DESC LIMIT 1",
            ).fetchone()
            if prev is not None and (
                str(prev["chat_id"]) == eff_chat_id
                and str(prev["turn_id"]) == eff_turn_id
                and str(prev["trigger"]) == eff_trigger
                and int(prev["web2_5h_rem"]) == rem_5h
            ):
                return None

            if prev is None:
                window_rolled, delta_5h = 1, None
            else:
                prev_rem = int(prev["web2_5h_rem"])
                prev_rst = str(prev["resets_at"] or "").strip()
                rolled = (
                    (ts - float(prev["ts"])) > _ROLL_GAP_SEC
                    or rem_5h > prev_rem
                    or (bool(resets_at) and bool(prev_rst) and resets_at != prev_rst)
                )
                window_rolled, delta_5h = (1, None) if rolled else (0, prev_rem - rem_5h)

            inspect_c, scout_c, other_c, bucket = _count_turn_tools(conn, eff_chat_id, eff_turn_id)
            policy = _resolve_scout_policy(base)
            cur = conn.execute(
                "INSERT INTO host_quota_history("
                "ts, chat_id, turn_id, trigger, web2_5h_rem, web2_7d_rem, resets_at, "
                "delta_5h, window_rolled, scout_policy, inspect_calls, scout_calls, "
                "other_tool_calls, read_bucket) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    ts, eff_chat_id, eff_turn_id, eff_trigger, rem_5h, rem_7d, resets_at,
                    delta_5h, window_rolled, policy, inspect_c, scout_c, other_c, bucket,
                ),
            )
            conn.commit()
            return {
                "id": cur.lastrowid, "ts": ts, "chat_id": eff_chat_id, "turn_id": eff_turn_id,
                "trigger": eff_trigger, "web2_5h_rem": rem_5h, "web2_7d_rem": rem_7d,
                "resets_at": resets_at, "delta_5h": delta_5h, "window_rolled": window_rolled,
                "scout_policy": policy, "inspect_calls": inspect_c, "scout_calls": scout_c,
                "other_tool_calls": other_c, "read_bucket": bucket,
            }
    except Exception:
        return None


def summarize_host_quota_history(
    state_dir: Path | None, *, days: int = 7, limit: int = 20, now_ts: float | None = None,
) -> dict[str, Any]:
    """Aggregate host 5h quota consumption by read_bucket and return recent samples."""
    span_days = max(1, min(365, int(days)))
    row_limit = max(1, min(200, int(limit)))
    empty = {"ok": True, "days": span_days, "rolled_excluded": 0, "buckets": {}, "recent": []}
    if state_dir is None:
        return empty
    db_path = Path(state_dir).resolve() / "control.sqlite3"
    if not db_path.is_file():
        return empty

    cutoff = float(time.time() if now_ts is None else now_ts) - span_days * 86400.0
    try:
        with closing(sqlite3.connect(str(db_path), timeout=2.0)) as conn:
            conn.row_factory = sqlite3.Row
            if not _has_table(conn, "host_quota_history"):
                return empty
            rows = conn.execute("SELECT * FROM host_quota_history WHERE ts >= ? ORDER BY id DESC", (cutoff,)).fetchall()
    except Exception as exc:
        return {"ok": False, "error": str(exc), "days": span_days, "rolled_excluded": 0, "buckets": {}, "recent": []}

    buckets: dict[str, dict[str, Any]] = {}
    rolled_total = 0
    for r in rows:
        entry = buckets.setdefault(
            str(r["read_bucket"] or "pure_chat"),
            {"turns": 0, "total_delta_5h": 0, "avg_delta_5h": 0.0, "rolled_excluded": 0},
        )
        if int(r["window_rolled"] or 0) or r["delta_5h"] is None:
            entry["rolled_excluded"] += 1
            rolled_total += 1
        else:
            entry["turns"] += 1
            entry["total_delta_5h"] += int(r["delta_5h"])
    for entry in buckets.values():
        if entry["turns"] > 0:
            entry["avg_delta_5h"] = round(entry["total_delta_5h"] / entry["turns"], 2)
    return {"ok": True, "days": span_days, "rolled_excluded": rolled_total, "buckets": buckets, "recent": [dict(r) for r in rows[:row_limit]]}
