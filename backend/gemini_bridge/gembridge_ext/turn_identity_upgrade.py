"""One-time idempotent history upgrade for native (chat_id, rid) turn identity."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import time
from typing import Any

from . import hud_card_marks, hud_org, turn_binding
from .chat_dom_identity import normalize_rid

MARKER_FILENAME = "turn_identity_upgrade_v1.json"
_OPS_CARD_RE = re.compile(r"^ops_(\d+)$")
_STALE_TURN_CARD_RE = re.compile(r"^turn:([0-9a-f]{12})@.+$", re.IGNORECASE)
_MENTION_PREFIX_RE = re.compile(
    r"^(?:\s*@?(?:ArcPilot|LocalPilot|Gemini\s+Bridge(?:\s+Plus)?)(?=$|[\s,，:：、\u4e00-\u9fff])[\s,，:：、]*)+",
    re.IGNORECASE,
)
_LIST_NUMBERING_RE = re.compile(r"(?:^|(?<=\s))\d+\.\s+")
_WHITESPACE_RE = re.compile(r"\s+")
_MIN_PROMPT_MATCH_LEN = 20
_MIN_PREFIX_MATCH_LEN = 40
_TIGHT_TS_WINDOW_SEC = 3600.0
_MISBOUND_TIER = {"rid": 1, "allowlisted": 2, "exact": 3, "prefix": 3}
_KNOWN_HISTORICAL_REPAIRS: tuple[dict[str, Any], ...] = (
    {"chat_id": "68a18f6e4c329829", "card_id": "ops_16056", "row_id": 210, "turn_id": "fa53723aed12", "old_owner": "ops_16075"},
)


def _open_db(db_path: Path, *, readonly: bool) -> sqlite3.Connection:
    if readonly:
        conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=5.0)
    else:
        conn = sqlite3.connect(db_path, timeout=5.0)
        conn.execute("PRAGMA busy_timeout=5000")
    conn.row_factory = sqlite3.Row
    return conn


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1", (name,)
    ).fetchone() is not None


def _table_columns(conn: sqlite3.Connection, name: str) -> set[str]:
    if not _table_exists(conn, name):
        return set()
    return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({name})").fetchall()}


def _normalize_prompt(text: Any) -> str:
    cleaned = _WHITESPACE_RE.sub(" ", _MENTION_PREFIX_RE.sub("", str(text or "").strip())).strip()
    return cleaned.removesuffix("...").removesuffix("…").rstrip().casefold()


def _normalize_prompt_verify(text: Any) -> str:
    stripped = _MENTION_PREFIX_RE.sub("", str(text or "").strip()).strip()
    stripped = _LIST_NUMBERING_RE.sub("", stripped)
    cleaned = _WHITESPACE_RE.sub(" ", stripped).strip()
    return cleaned.removesuffix("...").removesuffix("…").rstrip().casefold()


def _has_trailing_ellipsis(text: Any) -> bool:
    raw = str(text or "").rstrip()
    return raw.endswith("...") or raw.endswith("…")


def _prompts_match(prompt_text: Any, user_text: Any) -> bool:
    a, b = _normalize_prompt_verify(prompt_text), _normalize_prompt_verify(user_text)
    if len(a) < _MIN_PROMPT_MATCH_LEN or len(b) < _MIN_PROMPT_MATCH_LEN:
        return False
    if a == b and not _has_trailing_ellipsis(prompt_text):
        return True
    return len(a) >= _MIN_PREFIX_MATCH_LEN and len(b) >= _MIN_PREFIX_MATCH_LEN and (
        b.startswith(a) or a.startswith(b)
    )


def _is_known_historical_repair(
    cid: str, card_id: str, row_id: int, trow_tid: str, owner: str,
) -> bool:
    tid_low = str(trow_tid or "").strip().lower()
    for rec in _KNOWN_HISTORICAL_REPAIRS:
        if (
            cid == rec["chat_id"]
            and card_id == rec["card_id"]
            and owner == rec["old_owner"]
            and row_id == rec["row_id"]
            and tid_low
            and tid_low == rec["turn_id"]
        ):
            return True
    return False


def _backup_state_files(state_dir: Path) -> tuple[Path, list[str]]:
    base_name = f"turn_identity_v1_{int(time.time())}"
    backups_root = state_dir / "backups"
    backup_dir, suffix = backups_root / base_name, 1
    while backup_dir.exists():
        backup_dir, suffix = backups_root / f"{base_name}_{suffix}", suffix + 1
    backup_dir.mkdir(parents=True, exist_ok=True)
    backed_up: list[str] = []
    for filename in ("control.sqlite3", "chat_transcripts.sqlite3", hud_card_marks.DB_FILENAME):
        src = state_dir / filename
        if src.is_file():
            with closing(sqlite3.connect(src, timeout=5.0)) as s_conn, closing(
                sqlite3.connect(backup_dir / filename, timeout=5.0)
            ) as d_conn:
                s_conn.backup(d_conn)
            backed_up.append(filename)
    if (org_src := state_dir / "hud_org.json").is_file():
        shutil.copy2(org_src, backup_dir / "hud_org.json")
        backed_up.append("hud_org.json")
    return backup_dir, backed_up


def _backfill_chat_turns_rid(transcripts_db: Path, *, dry_run: bool) -> tuple[int, dict[int, str]]:
    if not transcripts_db.is_file():
        return 0, {}
    with closing(_open_db(transcripts_db, readonly=dry_run)) as conn:
        cols = _table_columns(conn, "chat_turns")
        if not {"id", "chat_id", "turn_id"}.issubset(cols):
            return 0, {}
        has_rid = "rid" in cols
        if not dry_run and not has_rid:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("ALTER TABLE chat_turns ADD COLUMN rid TEXT NOT NULL DEFAULT ''")
            conn.commit()
            has_rid = True
        occupied: set[tuple[str, str]] = set()
        if has_rid:
            for r in conn.execute("SELECT chat_id, rid FROM chat_turns WHERE COALESCE(rid, '') != ''"):
                cid = str(r["chat_id"] or "")
                if ex := normalize_rid(r["rid"], chat_id=cid) or str(r["rid"] or "").strip():
                    occupied.add((cid, ex))
        where = "COALESCE(rid, '') = '' AND COALESCE(turn_id, '') != ''" if has_rid else "COALESCE(turn_id, '') != ''"
        updates: list[tuple[str, int]] = []
        planned: dict[int, str] = {}
        for r in conn.execute(f"SELECT id, chat_id, turn_id FROM chat_turns WHERE {where} ORDER BY id ASC"):  # noqa: S608
            cid = str(r["chat_id"] or "")
            norm = normalize_rid(r["turn_id"], chat_id=cid)
            if not norm or (cid, norm) in occupied:
                continue
            occupied.add((cid, norm))
            row_id = int(r["id"])
            updates.append((norm, row_id))
            planned[row_id] = norm
        if not dry_run and updates:
            conn.execute("BEGIN IMMEDIATE")
            conn.executemany("UPDATE chat_turns SET rid = ? WHERE id = ?", updates)
            conn.commit()
        return len(updates), planned


def _backfill_control_turn_cards(control_db: Path, *, dry_run: bool) -> int:
    if not control_db.is_file():
        return 0
    with closing(_open_db(control_db, readonly=dry_run)) as conn:
        if not dry_run:
            conn.execute("BEGIN IMMEDIATE")
            turn_binding.ensure_tables(conn)
            conn.commit()
        act_cols = _table_columns(conn, "activity")
        if not {"seq", "chat_id", "turn_id"}.issubset(act_cols):
            return 0
        has_action = "action" in act_cols
        existing = (
            {(str(r["chat_id"] or ""), str(r["rid"] or "")) for r in conn.execute("SELECT chat_id, rid FROM turn_cards")}
            if _table_exists(conn, "turn_cards")
            else set()
        )
        act_col = "action" if has_action else "'' AS action"
        rows = conn.execute(
            f"SELECT seq, chat_id, turn_id, {act_col} FROM activity "  # noqa: S608
            "WHERE COALESCE(chat_id, '') != '' AND COALESCE(turn_id, '') != '' ORDER BY seq ASC"
        ).fetchall()
        min_seq: dict[tuple[str, str], int] = {}
        for r in rows:
            if has_action and not turn_binding.is_visible_ops_action(r["action"]):
                continue
            cid = str(r["chat_id"] or "").strip()
            norm = normalize_rid(r["turn_id"], chat_id=cid)
            seq_val = int(r["seq"] or 0)
            if not cid or not norm or seq_val <= 0 or (cid, norm) in existing:
                continue
            if (cid, norm) not in min_seq or seq_val < min_seq[(cid, norm)]:
                min_seq[(cid, norm)] = seq_val
        if not min_seq or dry_run:
            return len(min_seq)
        now = time.time()
        conn.execute("BEGIN IMMEDIATE")
        for (cid, norm), first_seq in sorted(min_seq.items(), key=lambda kv: kv[1]):
            conn.execute(
                "INSERT OR IGNORE INTO turn_cards(chat_id, rid, first_visible_seq, card_id, org_key, created_ts) "
                "VALUES (?, ?, ?, ?, '', ?)",
                (cid, norm, first_seq, f"ops_{first_seq}", now),
            )
        conn.commit()
        return len(min_seq)


def _load_activity_card_index(control_db: Path) -> tuple[dict[int, dict[str, str]], dict[str, dict[str, str]]]:
    if not control_db.is_file():
        return {}, {}
    with closing(_open_db(control_db, readonly=True)) as conn:
        cols = _table_columns(conn, "activity")
        if "seq" not in cols:
            return {}, {}
        def expr(col: str) -> str:
            return f"COALESCE({col}, '')" if col in cols else "''"

        def num_expr(col: str) -> str:
            return f"COALESCE({col}, 0.0)" if col in cols else "0.0"

        rows = conn.execute(
            f"SELECT seq, {expr('chat_id')} AS chat_id, {expr('turn_id')} AS turn_id, "  # noqa: S608
            f"{expr('turn_prompt')} AS turn_prompt, {expr('action')} AS action, "
            f"{num_expr('started')} AS started, {num_expr('created')} AS created "
            "FROM activity ORDER BY seq ASC"
        ).fetchall()
    by_seq: dict[int, dict[str, Any]] = {}
    prompt_by_turn: dict[tuple[str, str], str] = {}
    first_seq_by_turn: dict[tuple[str, str], int] = {}
    for r in rows:
        seq = int(r["seq"] or 0)
        if seq <= 0:
            continue
        cid, tid = str(r["chat_id"] or "").strip(), str(r["turn_id"] or "").strip()
        prompt, action = str(r["turn_prompt"] or "").strip(), str(r["action"] or "").strip()
        ts_val = float(r["started"] or 0.0) or float(r["created"] or 0.0)
        by_seq[seq] = {"chat_id": cid, "turn_id": tid, "turn_prompt": prompt, "action": action, "ts": ts_val}
        if cid and tid:
            if prompt and (cid, tid) not in prompt_by_turn:
                prompt_by_turn[(cid, tid)] = prompt
            if turn_binding.is_visible_ops_action(action) and (cid, tid) not in first_seq_by_turn:
                first_seq_by_turn[(cid, tid)] = seq
    for info in by_seq.values():
        if not info["turn_prompt"] and info["chat_id"] and info["turn_id"]:
            info["turn_prompt"] = prompt_by_turn.get((info["chat_id"], info["turn_id"]), "")
    by_card = {
        f"ops_{first_seq}": {"chat_id": cid, "turn_id": tid, "turn_prompt": prompt_by_turn.get((cid, tid), "")}
        for (cid, tid), first_seq in first_seq_by_turn.items()
    }
    return by_seq, by_card


def _ops_card_info(card_id: str, chat_id: str, by_seq: dict[int, dict[str, Any]]) -> tuple[str, str, float]:
    match = _OPS_CARD_RE.match(card_id)
    if not match:
        return "", "", 0.0
    info = by_seq.get(int(match.group(1)))
    if not info or (chat_id and info["chat_id"] and info["chat_id"] != chat_id):
        return "", "", 0.0
    return str(info["turn_prompt"] or ""), str(info["turn_id"] or ""), float(info.get("ts") or 0.0)


def _ops_card_prompt(card_id: str, chat_id: str, by_seq: dict[int, dict[str, Any]]) -> tuple[str, str]:
    prompt, tid, _ = _ops_card_info(card_id, chat_id, by_seq)
    return prompt, tid


def _bump_chat_revision(conn: sqlite3.Connection) -> int | None:
    if not _table_exists(conn, "chat_meta"):
        return None
    conn.execute("INSERT OR IGNORE INTO chat_meta(key, value) VALUES ('chat_revision', '0')")
    conn.execute("UPDATE chat_meta SET value = CAST(value AS INTEGER) + 1 WHERE key = 'chat_revision'")
    row = conn.execute("SELECT value FROM chat_meta WHERE key = 'chat_revision'").fetchone()
    return int(row[0]) if row else 0


def _owner_matches_turn(
    owner: str, cid: str, user_text: str, row_rid: str, trow_tid: str, by_seq: dict[int, dict[str, Any]],
) -> bool:
    owner_prompt, owner_tid, _ = _ops_card_info(owner, cid, by_seq)
    owner_rid = normalize_rid(owner_tid, chat_id=cid)
    owner_tid_low = owner_tid.strip().lower()
    trow_tid_low = str(trow_tid or "").strip().lower()
    if owner_rid and row_rid and owner_rid == row_rid:
        return True
    if owner_tid_low and trow_tid_low and owner_tid_low == trow_tid_low:
        return True
    if not owner_prompt and not owner_rid and not owner_tid_low:
        return True
    a, b = _normalize_prompt_verify(owner_prompt), _normalize_prompt_verify(user_text)
    if len(a) >= _MIN_PROMPT_MATCH_LEN and len(b) >= _MIN_PROMPT_MATCH_LEN and (
        a == b or b.startswith(a) or a.startswith(b)
    ):
        return True
    rid_contradicts = bool(owner_rid and row_rid and owner_rid != row_rid)
    tid_contradicts = bool(
        owner_tid_low and trow_tid_low and owner_tid_low != trow_tid_low
        and not (owner_rid and row_rid and owner_rid == row_rid)
    )
    prompt_contradicts = bool(len(a) >= 12 and len(b) >= 12)
    return not (rid_contradicts or tid_contradicts or prompt_contradicts)


def _match_misbound_candidate(
    *, cid: str, card_id: str, prompt: str, card_rid: str, card_ts: float,
    trow: sqlite3.Row, row_rid: str, by_seq: dict[int, dict[str, Any]],
) -> str:
    """Return 'rid'|'allowlisted'|'exact'|'prefix' if high-confidence, 'rid_conflict' or '' otherwise."""
    if card_rid and row_rid and card_rid != row_rid:
        return "rid_conflict"
    owner = str(trow["task_group_id"] or "").strip()
    if owner == card_id or (owner and not _OPS_CARD_RE.match(owner)):
        return ""
    trow_tid, user_text = str(trow["turn_id"] or ""), str(trow["user_text"] or "")
    if owner and _owner_matches_turn(owner, cid, user_text, row_rid, trow_tid, by_seq):
        return ""
    if card_rid and row_rid and card_rid == row_rid:
        return "rid"
    a, b = _normalize_prompt_verify(prompt), _normalize_prompt_verify(user_text)
    exact = len(a) >= _MIN_PROMPT_MATCH_LEN and a == b and not _has_trailing_ellipsis(prompt)
    prefix = (
        len(a) >= _MIN_PREFIX_MATCH_LEN and len(b) >= _MIN_PREFIX_MATCH_LEN
        and (b.startswith(a) or a.startswith(b))
    )
    if _is_known_historical_repair(cid, card_id, int(trow["id"]), trow_tid, owner):
        return "allowlisted" if (len(a) >= 12 and len(b) >= 12 and (a == b or b.startswith(a) or a.startswith(b))) else ""
    turn_ts = float(trow["created_ts"] or 0.0)
    if not (owner and card_ts > 0.0 and turn_ts > 0.0 and abs(turn_ts - card_ts) <= _TIGHT_TS_WINDOW_SEC):
        return ""
    return "exact" if exact else ("prefix" if prefix else "")


def _allocate_misbound_tiers(
    candidates: list[dict[str, Any]],
) -> tuple[dict[int, tuple[int, str]], set[int]]:
    assigned: dict[int, tuple[int, str]] = {}
    ambiguous: set[int] = set()
    claimed: set[int] = set()
    for tier in (1, 2, 3):
        tier_cands: dict[int, list[tuple[int, str]]] = {}
        contenders: dict[int, list[int]] = {}
        for idx, item in enumerate(candidates):
            if idx in assigned or idx in ambiguous:
                continue
            cands = [(row_id, row_rid) for t, row_id, row_rid in item["matches"] if t == tier and row_id not in claimed]
            if cands:
                tier_cands[idx] = cands
                for row_id, _ in cands:
                    contenders.setdefault(row_id, []).append(idx)
        newly_claimed: set[int] = set()
        for idx, cands in tier_cands.items():
            if len(cands) == 1 and len(contenders[cands[0][0]]) == 1:
                assigned[idx] = cands[0]
                newly_claimed.add(cands[0][0])
            else:
                ambiguous.add(idx)
                newly_claimed.update(row_id for row_id, _ in cands)
        claimed.update(newly_claimed)
    return assigned, ambiguous


def _plan_misbound_repairs(
    conn: sqlite3.Connection,
    by_seq: dict[int, dict[str, Any]],
    planned_rids: dict[int, str],
) -> tuple[list[tuple[str, str, int, str, str, str]], list[tuple[str, str, str, str]], list[dict[str, Any]]]:
    turn_cols = _table_columns(conn, "chat_turns")
    if not {"id", "chat_id", "task_group_id", "user_text"}.issubset(turn_cols):
        return [], [], []
    rid_expr = "COALESCE(rid, '')" if "rid" in turn_cols else "''"
    tid_expr = "COALESCE(turn_id, '')" if "turn_id" in turn_cols else "''"
    ts_expr = "COALESCE(created_ts, 0.0)" if "created_ts" in turn_cols else "0.0"
    sync_cols = _table_columns(conn, "card_sync")
    sync_ts_expr = "COALESCE(updated_ts, 0.0)" if "updated_ts" in sync_cols else "0.0"
    err_rows = conn.execute(
        f"SELECT chat_id, card_id, target_turn_id, {sync_ts_expr} AS updated_ts FROM card_sync "  # noqa: S608
        "WHERE status = 'error' AND reason = 'retry_exhausted:target_turn_missing' "
        "AND card_id LIKE 'ops_%' ORDER BY chat_id ASC, card_id ASC"
    ).fetchall()
    repairs: list[tuple[str, str, int, str, str, str]] = []
    links: list[tuple[str, str, str, str]] = []
    unproven: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    turns_by_cid: dict[str, list[sqlite3.Row]] = {}
    for err in err_rows:
        cid, card_id = str(err["chat_id"] or ""), str(err["card_id"] or "")
        err_target = str(err["target_turn_id"] or "").strip()
        prompt, act_tid, act_ts = _ops_card_info(card_id, cid, by_seq)
        err_rid, act_rid = normalize_rid(err_target, chat_id=cid), normalize_rid(act_tid, chat_id=cid)
        if err_rid and act_rid and err_rid != act_rid:
            unproven.append({"chat_id": cid, "card_id": card_id, "target_turn_id": err_target, "reason": "conflicting_native_rid"})
            continue
        card_rid, card_ts = err_rid or act_rid, act_ts or float(err["updated_ts"] or 0.0)
        if not card_rid and len(_normalize_prompt_verify(prompt)) < 12:
            unproven.append({"chat_id": cid, "card_id": card_id, "target_turn_id": err_target, "reason": "prompt_too_short"})
            continue
        turns = turns_by_cid.get(cid)
        if turns is None:
            turns = conn.execute(
                f"SELECT id, task_group_id, user_text, {rid_expr} AS rid, {tid_expr} AS turn_id, {ts_expr} AS created_ts "  # noqa: S608
                "FROM chat_turns WHERE chat_id = ? ORDER BY id ASC",
                (cid,),
            ).fetchall()
            turns_by_cid[cid] = turns
        matches: list[tuple[int, int, str]] = []
        saw_rid_conflict = False
        for trow in turns:
            row_id = int(trow["id"])
            row_rid = (
                planned_rids.get(row_id)
                or normalize_rid(trow["rid"], chat_id=cid)
                or normalize_rid(trow["turn_id"], chat_id=cid)
            )
            verdict = _match_misbound_candidate(
                cid=cid, card_id=card_id, prompt=prompt, card_rid=card_rid,
                card_ts=card_ts, trow=trow, row_rid=row_rid, by_seq=by_seq,
            )
            if verdict == "rid_conflict":
                saw_rid_conflict = True
            elif tier := _MISBOUND_TIER.get(verdict):
                matches.append((tier, row_id, row_rid))
        candidates.append({
            "cid": cid, "card_id": card_id, "err_target": err_target,
            "act_tid": act_tid, "matches": matches, "saw_rid_conflict": saw_rid_conflict,
        })
    assigned, ambiguous = _allocate_misbound_tiers(candidates)
    for idx, item in enumerate(candidates):
        if idx in assigned:
            row_id, rid = assigned[idx]
            repairs.append((item["cid"], item["card_id"], row_id, rid, item["err_target"], item["act_tid"]))
            links.append((item["card_id"], item["act_tid"], item["err_target"], rid))
        else:
            why = "ambiguous_candidates" if idx in ambiguous else (
                "conflicting_native_rid" if item["saw_rid_conflict"] else "no_high_confidence_match"
            )
            unproven.append({
                "chat_id": item["cid"], "card_id": item["card_id"],
                "target_turn_id": item["err_target"], "reason": why,
            })
    return repairs, links, unproven


def _plan_stale_turn_deletes(
    conn: sqlite3.Connection,
    repaired_records: list[tuple[str, str, int, str, str, str]] | None = None,
    planned_rids: dict[int, str] | None = None,
) -> tuple[list[tuple[str, str]], list[dict[str, str]]]:
    turn_cols = _table_columns(conn, "chat_turns")
    turn_id_rids: dict[tuple[str, str], set[str]] = {}
    if {"id", "chat_id", "turn_id"}.issubset(turn_cols):
        rid_e = "COALESCE(rid, '')" if "rid" in turn_cols else "''"
        for row in conn.execute(
            f"SELECT id, chat_id, {rid_e} AS rid, COALESCE(turn_id, '') AS turn_id FROM chat_turns"  # noqa: S608
        ):
            cid = str(row["chat_id"] or "")
            raw_tid = str(row["turn_id"] or "").strip().lower()
            rid = (
                (planned_rids or {}).get(int(row["id"]))
                or normalize_rid(row["rid"], chat_id=cid)
                or normalize_rid(raw_tid, chat_id=cid)
            )
            if cid and rid and raw_tid:
                turn_id_rids.setdefault((cid, raw_tid), set()).add(rid)

    done_exact: dict[str, set[str]] = {}
    done_rids: dict[str, set[str]] = {}
    done_prefixes: dict[str, set[str]] = {}

    def _is_ambiguous_legacy(cid: str, tid_low: str) -> bool:
        return bool(
            cid and tid_low
            and not normalize_rid(tid_low, chat_id=cid)
            and len(turn_id_rids.get((cid, tid_low), ())) > 1
        )

    def _record_done(cid: str, target_val: str, rid_val: str = "") -> None:
        if not cid:
            return
        t_low = str(target_val or "").strip().lower()
        if t_low and not _is_ambiguous_legacy(cid, t_low):
            done_exact.setdefault(cid, set()).add(t_low)
            if len(t_low) >= 12:
                done_prefixes.setdefault(cid, set()).add(t_low[:12])
            if nr := normalize_rid(t_low, chat_id=cid):
                done_rids.setdefault(cid, set()).add(nr)
                done_prefixes.setdefault(cid, set()).add(nr[:12])
        if nr2 := normalize_rid(rid_val, chat_id=cid):
            done_rids.setdefault(cid, set()).add(nr2)
            done_prefixes.setdefault(cid, set()).add(nr2[:12])

    for row in conn.execute(
        "SELECT chat_id, target_turn_id FROM card_sync "
        "WHERE status = 'done' AND card_id LIKE 'ops_%'"
    ):
        cid = str(row["chat_id"] or "")
        target = str(row["target_turn_id"] or "").strip()
        t_low = target.lower()
        if _is_ambiguous_legacy(cid, t_low):
            continue
        _record_done(cid, target)
        if t_low:
            mapped = turn_id_rids.get((cid, t_low), set())
            if len(mapped) == 1:
                _record_done(cid, "", next(iter(mapped)))
    if _table_exists(conn, "turn_sync_jobs"):
        for row in conn.execute("SELECT chat_id, rid FROM turn_sync_jobs WHERE status = 'done'"):
            _record_done(str(row["chat_id"] or ""), "", str(row["rid"] or ""))
    for cid, _card_id, _row_id, rid, err_target, act_tid in (repaired_records or ()):
        _record_done(cid, err_target, rid)
        if act_tid:
            _record_done(cid, act_tid, rid)

    deletes: list[tuple[str, str]] = []
    preserved_same_prefix: list[dict[str, str]] = []
    for row in conn.execute(
        "SELECT chat_id, card_id, target_turn_id FROM card_sync WHERE card_id LIKE 'turn:%' AND status = 'error'"
    ):
        cid, card_id = str(row["chat_id"] or ""), str(row["card_id"] or "")
        row_target = str(row["target_turn_id"] or "").strip().lower() or card_id[5:].strip().lower()
        if _is_ambiguous_legacy(cid, row_target):
            preserved_same_prefix.append({
                "chat_id": cid, "card_id": card_id, "target_turn_id": row_target,
                "reason": "ambiguous_legacy_turn_id",
            })
            continue
        mapped = turn_id_rids.get((cid, row_target), set())
        row_rids: set[str] = set()
        if len(mapped) == 1:
            row_rids.update(mapped)
        if nr := normalize_rid(row_target, chat_id=cid):
            row_rids.add(nr)
        exact_hit = bool(row_target and row_target in done_exact.get(cid, set()))
        rid_hit = bool(row_rids and (row_rids & done_rids.get(cid, set())))
        if exact_hit or rid_hit:
            deletes.append((cid, card_id))
            continue
        match = _STALE_TURN_CARD_RE.match(card_id)
        if match and match.group(1).lower() in done_prefixes.get(cid, set()):
            preserved_same_prefix.append({"chat_id": cid, "card_id": card_id, "target_turn_id": row_target})
    return deletes, preserved_same_prefix


def _repair_sync_tables(
    transcripts_db: Path,
    by_seq: dict[int, dict[str, Any]],
    planned_rids: dict[int, str],
    *,
    dry_run: bool,
) -> tuple[int, int, list[tuple[str, str, str, str]], list[dict[str, Any]], list[dict[str, str]]]:
    if not transcripts_db.is_file():
        return 0, 0, [], [], []
    with closing(_open_db(transcripts_db, readonly=dry_run)) as conn:
        if not _table_exists(conn, "card_sync"):
            return 0, 0, [], [], []
        repairs, links, unproven = _plan_misbound_repairs(conn, by_seq, planned_rids)
        deletes, preserved_same_prefix = _plan_stale_turn_deletes(conn, repairs, planned_rids)
        if dry_run or not (repairs or deletes):
            return len(repairs), len(deletes), links, unproven, preserved_same_prefix
        has_members = _table_exists(conn, "card_turn_members")
        now = time.time()
        conn.execute("BEGIN IMMEDIATE")
        for cid, card_id, row_id, rid, _err_target, _act_tid in repairs:
            conn.execute("UPDATE chat_turns SET task_group_id = ? WHERE id = ?", (card_id, row_id))
            if has_members:
                conn.execute(
                    "DELETE FROM card_turn_members WHERE chat_id = ? AND turn_row_id = ?",
                    (cid, row_id),
                )
                max_seq = conn.execute(
                    "SELECT COALESCE(MAX(seq_order), -1) FROM card_turn_members WHERE chat_id = ? AND card_id = ?",
                    (cid, card_id),
                ).fetchone()
                next_seq = int(max_seq[0]) + 1 if max_seq is not None else 0
                conn.execute(
                    "INSERT OR REPLACE INTO card_turn_members(chat_id, card_id, turn_row_id, rid, seq_order) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (cid, card_id, row_id, rid or "", next_seq),
                )
            rev = _bump_chat_revision(conn)
            sql_rev = ", revision=?" if rev is not None else ""
            params = (rev, now, cid, card_id) if rev is not None else (now, cid, card_id)
            conn.execute(
                f"UPDATE card_sync SET status='done', reason='repaired_misbound_turn'{sql_rev}, "  # noqa: S608
                "updated_ts=? WHERE chat_id=? AND card_id=?",
                params,
            )
        for cid, card_id in deletes:
            conn.execute("DELETE FROM card_sync WHERE chat_id = ? AND card_id = ?", (cid, card_id))
            _bump_chat_revision(conn)
        conn.commit()
        return len(repairs), len(deletes), links, unproven, preserved_same_prefix


def _collect_referenced_org_keys(state_dir: Path) -> set[str]:
    org = hud_org.load_hud_org(state_dir)
    keys = {str(x).strip() for f in ("archivedCards", "deletedCards") for x in (org.get(f) or []) if str(x).strip()}
    keys.update(str(k).strip() for k in (org.get("cardAliases") or {}) if str(k).strip())
    marks_db = state_dir / hud_card_marks.DB_FILENAME
    if marks_db.is_file():
        with closing(_open_db(marks_db, readonly=True)) as conn:
            if _table_exists(conn, "card_marks"):
                keys.update(
                    str(r["card_key"]).strip()
                    for r in conn.execute("SELECT card_key FROM card_marks WHERE COALESCE(card_key, '') != ''")
                    if str(r["card_key"] or "").strip()
                )
    return keys


def _collect_card_links(
    state_dir: Path, by_card: dict[str, dict[str, str]],
    repaired_links: list[tuple[str, str, str, str]], planned_rids: dict[int, str],
) -> tuple[dict[str, dict[str, set[str]]], dict[str, set[str]], dict[str, set[str]]]:
    tiers: dict[str, dict[str, set[str]]] = {}
    card_rids: dict[str, set[str]] = {}
    rid_legacies: dict[str, set[str]] = {}

    def add_tier(card_id: str, tier: str, key: str, rid: str = "") -> None:
        cid, kval, nr = str(card_id or "").strip(), str(key or "").strip(), str(rid or "").strip()
        if cid and kval:
            tiers.setdefault(cid, {}).setdefault(tier, set()).add(kval)
        if cid and nr:
            card_rids.setdefault(cid, set()).add(nr)
        if kval and nr and kval != nr and not cid:
            rid_legacies.setdefault(nr, set()).add(kval)

    for card_id, info in by_card.items():
        tid = info.get("turn_id", "")
        add_tier(card_id, "activity", tid, normalize_rid(tid, chat_id=info.get("chat_id", "")))
    for card_id, act_tid, err_target, rid in repaired_links:
        add_tier(card_id, "activity", act_tid, rid)
        add_tier(card_id, "card_sync", err_target, rid)
    if (control_db := state_dir / "control.sqlite3").is_file():
        with closing(_open_db(control_db, readonly=True)) as conn:
            if _table_exists(conn, "turn_cards"):
                for r in conn.execute("SELECT card_id, rid, org_key FROM turn_cards"):
                    add_tier(str(r["card_id"] or ""), "frozen", str(r["org_key"] or ""), str(r["rid"] or ""))
    if (transcripts_db := state_dir / "chat_transcripts.sqlite3").is_file():
        with closing(_open_db(transcripts_db, readonly=True)) as conn:
            if _table_exists(conn, "card_sync"):
                for r in conn.execute("SELECT chat_id, card_id, target_turn_id FROM card_sync"):
                    target = str(r["target_turn_id"] or "").strip()
                    add_tier(
                        str(r["card_id"] or ""), "card_sync", target,
                        normalize_rid(target, chat_id=str(r["chat_id"] or "")),
                    )
            tcols = _table_columns(conn, "chat_turns")
            if {"id", "chat_id", "task_group_id"}.issubset(tcols):
                rid_e = "COALESCE(rid, '')" if "rid" in tcols else "''"
                tid_e = "COALESCE(turn_id, '')" if "turn_id" in tcols else "''"
                for r in conn.execute(
                    f"SELECT id, chat_id, task_group_id, {rid_e} AS rid, {tid_e} AS turn_id FROM chat_turns"  # noqa: S608
                ):
                    cid, tid = str(r["chat_id"] or ""), str(r["turn_id"] or "").strip()
                    rid = (
                        planned_rids.get(int(r["id"]))
                        or normalize_rid(r["rid"], chat_id=cid)
                        or normalize_rid(tid, chat_id=cid)
                    )
                    add_tier(str(r["task_group_id"] or ""), "chat_turns", tid, rid)
    return tiers, card_rids, rid_legacies


def _resolve_card_org_key(
    card_id: str, card_tiers: dict[str, set[str]], rids: list[str],
    existing_map: dict[str, str], referenced: set[str],
) -> tuple[str, dict[str, Any] | None]:
    frozen_cands = {existing_map[k] for k in (card_id, *rids) if k in existing_map}
    frozen_cands.update(k for k in card_tiers.get("frozen", set()) if k)
    provenance = (
        ("cardOrgKeyMap", frozen_cands),
        ("activity", {k for k in card_tiers.get("activity", set()) if k in referenced}),
        ("card_id", {card_id} if card_id in referenced else set()),
        ("card_sync", {k for k in card_tiers.get("card_sync", set()) if k in referenced}),
        ("chat_turns", {k for k in card_tiers.get("chat_turns", set()) if k in referenced}),
    )
    for tier_name, cands in provenance:
        if len(cands) == 1:
            return next(iter(cands)), None
        if len(cands) > 1:
            return "", {"card_id": card_id, "tier": tier_name, "candidates": sorted(cands)}
    return "", None


def _compute_legacy_org_key_freeze_map(
    state_dir: Path, by_card: dict[str, dict[str, str]],
    repaired_links: list[tuple[str, str, str, str]], planned_rids: dict[int, str],
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    org = hud_org.load_hud_org(state_dir)
    existing_map = {
        str(k).strip(): str(v).strip()
        for k, v in (org.get("cardOrgKeyMap") or {}).items()
        if str(k).strip() and str(v).strip()
    }
    referenced = _collect_referenced_org_keys(state_dir)
    if not referenced and not existing_map:
        return {}, []
    tiers, card_rids, rid_legacies = _collect_card_links(state_dir, by_card, repaired_links, planned_rids)
    freeze_map: dict[str, str] = {}
    conflicts: list[dict[str, Any]] = []
    conflicted_rids: set[str] = set()
    for card_id in sorted(set(tiers) | set(card_rids)):
        rids = sorted(card_rids.get(card_id, set()))
        chosen, conflict = _resolve_card_org_key(card_id, tiers.get(card_id, {}), rids, existing_map, referenced)
        if conflict is not None:
            conflicts.append(conflict)
            conflicted_rids.update(rids)
            continue
        if not chosen or (card_id == chosen and all(r == chosen for r in rids)):
            continue
        freeze_map.setdefault(card_id, chosen)
        for rid in rids:
            if rid != chosen:
                freeze_map.setdefault(rid, chosen)
    for rid, legacies in sorted(rid_legacies.items()):
        if rid in conflicted_rids or rid in freeze_map or rid in existing_map:
            continue
        matched = sorted(k for k in legacies if k in referenced and k != rid)
        if len(matched) == 1:
            freeze_map.setdefault(rid, matched[0])
        elif len(matched) > 1:
            conflicts.append({"card_id": f"turn:{rid}", "tier": "chat_turns", "candidates": matched})
    return freeze_map, conflicts


def run_turn_identity_upgrade(
    state_dir: Path, *, dry_run: bool = False, force: bool = False
) -> dict[str, Any]:
    """Run the one-time idempotent native (chat_id, rid) history upgrade."""
    root = Path(state_dir).resolve()
    marker_path = root / MARKER_FILENAME
    if marker_path.is_file() and not force:
        return {"ok": True, "skipped": True, "reason": "already_applied"}

    backup_dir, backed_up = (None, []) if dry_run else _backup_state_files(root)
    transcripts_db, control_db = root / "chat_transcripts.sqlite3", root / "control.sqlite3"
    backfilled_turns, planned_rids = _backfill_chat_turns_rid(transcripts_db, dry_run=dry_run)
    backfilled_turn_cards = _backfill_control_turn_cards(control_db, dry_run=dry_run)
    by_seq, by_card = _load_activity_card_index(control_db)
    repaired_misbound, cleaned_stale, repaired_links, unproven_cards, preserved_turns = _repair_sync_tables(
        transcripts_db, by_seq, planned_rids, dry_run=dry_run
    )
    freeze_map, org_conflicts = _compute_legacy_org_key_freeze_map(root, by_card, repaired_links, planned_rids)
    if dry_run:
        existing_map = hud_org.load_hud_org(root).get("cardOrgKeyMap") or {}
        frozen_added = sum(1 for k in freeze_map if k not in existing_map)
    else:
        frozen_added = int(hud_org.freeze_card_org_keys(root, freeze_map).get("added") or 0)

    summary = {
        "frozenOrgKeys": frozen_added, "backfilledChatTurnsRid": backfilled_turns,
        "backfilledTurnCards": backfilled_turn_cards, "repairedMisboundCards": repaired_misbound,
        "cleanedStaleTurnErrors": cleaned_stale,
    }
    diagnostics = {
        "preserved_same_prefix_turns": preserved_turns,
        "unproven_misbound_cards": unproven_cards,
        "org_key_conflicts": org_conflicts,
    }
    result = {
        "ok": True, "skipped": False, "dryRun": bool(dry_run),
        "markerPath": str(marker_path), "backupPath": str(backup_dir) if backup_dir else "",
        "backedUpFiles": backed_up, "summary": summary, "diagnostics": diagnostics,
    }
    if not dry_run:
        marker_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = marker_path.parent / f".{marker_path.name}.tmp"
        payload = {
            "version": 1, "appliedAt": time.time(), "backupPath": result["backupPath"],
            "backedUpFiles": backed_up, "summary": summary, "diagnostics": diagnostics,
        }
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, marker_path)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="One-time idempotent native (chat_id, rid) upgrade.")
    parser.add_argument("--state-dir", required=True)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    print(json.dumps(run_turn_identity_upgrade(Path(args.state_dir), dry_run=args.dry_run, force=args.force), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
