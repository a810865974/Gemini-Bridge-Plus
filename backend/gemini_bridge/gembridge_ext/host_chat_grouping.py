"""Native (chat_id, rid) task ownership resolution and natural pure-chat display batching."""
from __future__ import annotations

from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
from typing import Any

from . import chat_sync_store, turn_binding
from .chat_dom_identity import normalize_rid, normalize_turn_status, resolve_turn_identity_key
from .chat_turn_store import _db_path, _reader, _table_exists, compute_turn_hash


def load_card_id_map(
    steps: list[dict[str, Any]],
    *,
    control_db: Path | None = None,
    card_mappings: dict[Any, Any] | None = None,
) -> dict[tuple[str, str], str]:
    """Load persisted (chat_id, rid) -> card_id mappings from turn_binding for ops_groups."""
    if card_mappings is not None:
        out: dict[tuple[str, str], str] = {}
        for key, val in card_mappings.items():
            if isinstance(key, tuple) and len(key) == 2:
                cid, rid = str(key[0] or "").strip(), str(key[1] or "").strip()
                card_id = str(val.get("card_id") if isinstance(val, dict) else val or "").strip()
                if cid and rid and card_id:
                    out[(cid, rid)] = card_id
            elif isinstance(val, dict):
                cid = str(key or "").strip()
                for rid, info in val.items():
                    card_id = str(info.get("card_id") if isinstance(info, dict) else info or "").strip()
                    if cid and rid and card_id:
                        out[(cid, str(rid).strip())] = card_id
        return out

    cids = {str(s.get("chatId") or "").strip() for s in steps if not s.get("cardId") and s.get("chatId") and s.get("turnId")}
    if not cids:
        return {}
    db_path: Path | None = Path(control_db) if control_db is not None else None
    if db_path is None:
        env_dir = os.environ.get("GEMINI_BRIDGE_STATE_DIR")
        if env_dir:
            db_path = Path(env_dir).expanduser().resolve() / "control.sqlite3"
        elif "unittest" not in sys.modules and "pytest" not in sys.modules:
            from .. import settings

            db_path = settings.state_dir() / "control.sqlite3"
    if db_path is None or not db_path.is_file():
        return {}
    out = {}
    try:
        with closing(sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=0.2)) as conn:
            for cid in cids:
                for rid, info in turn_binding.get_chat_card_mappings(conn, cid).items():
                    card_id = str(info.get("card_id") or "").strip()
                    if card_id:
                        out[(cid, rid)] = card_id
    except (OSError, sqlite3.Error):
        return {}
    return out


def _read_control_ownership(state_dir: Path, chat_id: str) -> tuple[dict[str, str], set[str], bool]:
    rid_to_card: dict[str, str] = {}
    active_tool_rids: set[str] = set()
    has_pending_bindings = False
    ctrl = Path(state_dir).resolve() / "control.sqlite3"
    if not chat_id or not ctrl.is_file():
        return rid_to_card, active_tool_rids, has_pending_bindings
    try:
        with closing(sqlite3.connect(f"{ctrl.as_uri()}?mode=ro", uri=True, timeout=1.0)) as conn:
            for rid, info in turn_binding.get_chat_card_mappings(conn, chat_id).items():
                cid = str(info.get("card_id") or "").strip()
                norm = normalize_rid(rid, chat_id=chat_id) or str(rid).strip()
                if norm and cid:
                    rid_to_card[norm] = cid
            if _table_exists(conn, "activity"):
                hide_sql, hide_params = chat_sync_store.hidden_ops_actions_sql(conn)
                cols = {r[1] for r in conn.execute("PRAGMA table_info(activity)")}
                owner = "COALESCE(MAX(NULLIF(card_id,'')), 'ops_' || MIN(seq))" if "card_id" in cols else "'ops_' || MIN(seq)"
                rows = conn.execute(
                    f"SELECT turn_id, {owner} AS card FROM activity "  # noqa: S608
                    f"WHERE chat_id=? AND turn_id!='' {hide_sql} GROUP BY turn_id ORDER BY MIN(seq) ASC",
                    (chat_id, *hide_params),
                ).fetchall()
                for tid, card in rows:
                    norm = normalize_rid(tid, chat_id=chat_id) or str(tid or "").strip()
                    if norm and card:
                        rid_to_card.setdefault(norm, str(card))
            if _table_exists(conn, "active_tool_calls"):
                cols = {r[1] for r in conn.execute("PRAGMA table_info(active_tool_calls)")}
                if "turn_id" in cols:
                    chat_filters: list[str] = []
                    chat_params: list[str] = []
                    if "observed_chat_id" in cols:
                        chat_filters.append("observed_chat_id = ?")
                        chat_params.append(chat_id)
                    if "chat_path" in cols:
                        chat_filters.append("chat_path LIKE ?")
                        chat_params.append(f"%/{chat_id}")
                    if chat_filters:
                        rows = conn.execute(
                            f"SELECT turn_id FROM active_tool_calls WHERE {' OR '.join(chat_filters)}",  # noqa: S608
                            chat_params,
                        ).fetchall()
                    else:
                        rows = conn.execute("SELECT turn_id FROM active_tool_calls").fetchall()
                    for (tid,) in rows:
                        clean = normalize_rid(tid, chat_id=chat_id) or str(tid or "").strip()
                        if clean:
                            active_tool_rids.add(clean)
                        elif chat_filters:
                            has_pending_bindings = True
            if turn_binding.has_active_pending_bindings(conn, chat_id):
                has_pending_bindings = True
    except (OSError, sqlite3.Error):
        has_pending_bindings = True
    return rid_to_card, active_tool_rids, has_pending_bindings


def _read_failed_or_owned_tool_rids(state_dir: Path, chat_id: str) -> set[str]:
    out: set[str] = set()
    db = _db_path(state_dir)
    if not chat_id or not db.is_file():
        return out
    try:
        with closing(_reader(db)) as conn:
            if _table_exists(conn, "turn_sync_jobs"):
                rows = conn.execute(
                    "SELECT rid FROM turn_sync_jobs WHERE chat_id=? AND card_id!='' "
                    "AND status IN ('error','retrying','waiting','queued','syncing')",
                    (chat_id,),
                ).fetchall()
                for row in rows:
                    norm = normalize_rid(row["rid"], chat_id=chat_id) or str(row["rid"] or "").strip()
                    if norm:
                        out.add(norm)
            if _table_exists(conn, "card_sync"):
                rows = conn.execute(
                    "SELECT target_turn_id FROM card_sync WHERE chat_id=? AND card_id LIKE 'ops_%' "
                    "AND target_turn_id!='' AND status IN ('error','retrying','waiting','queued','syncing')",
                    (chat_id,),
                ).fetchall()
                for row in rows:
                    norm = normalize_rid(row["target_turn_id"], chat_id=chat_id) or str(row["target_turn_id"] or "").strip()
                    if norm:
                        out.add(norm)
            if _table_exists(conn, "chat_turns"):
                cols = {r["name"] for r in conn.execute("PRAGMA table_info(chat_turns)")}
                rid_col = "rid" if "rid" in cols else "turn_id"
                rows = conn.execute(
                    f"SELECT {rid_col} AS rid_val FROM chat_turns "  # noqa: S608
                    f"WHERE chat_id=? AND task_group_id!='' AND {rid_col}!=''",
                    (chat_id,),
                ).fetchall()
                for row in rows:
                    norm = normalize_rid(row["rid_val"], chat_id=chat_id) or str(row["rid_val"] or "").strip()
                    if norm:
                        out.add(norm)
    except (OSError, sqlite3.Error):
        pass
    return out


def load_chat_turn_ownership(state_dir: Path, chat_id: str) -> dict[str, Any]:
    """Load authoritative (chat_id, rid) -> card_id map and barrier sets for safe natural batching."""
    cid = str(chat_id or "").strip()
    rid_to_card, active_tool_rids, has_pending_bindings = _read_control_ownership(state_dir, cid)
    failed_tool_rids = _read_failed_or_owned_tool_rids(state_dir, cid)
    barrier_rids = set(rid_to_card.keys()) | active_tool_rids | failed_tool_rids
    return {
        "rid_to_card": rid_to_card,
        "active_tool_rids": active_tool_rids,
        "has_pending_bindings": has_pending_bindings,
        "failed_tool_rids": failed_tool_rids,
        "barrier_rids": barrier_rids,
    }


def is_barrier_turn(
    turn: dict[str, Any],
    ownership: dict[str, Any],
    *,
    chat_id: str = "",
    include_pending_defer: bool = True,
) -> bool:
    """Return True if a turn must NEVER be swallowed as pure chat into a later tool card."""
    gid = str(turn.get("task_group_id") or "").strip()
    if gid and not gid.startswith("turn:"):
        return True
    if turn.get("pending") or normalize_turn_status(turn.get("turn_status")) == "streaming":
        return True
    tid = resolve_turn_identity_key(turn, chat_id=chat_id)
    if tid and tid in (ownership.get("barrier_rids") or ()):
        return True
    if include_pending_defer and ownership.get("has_pending_bindings"):
        return True
    return False


def turn_display_card(chat_id: str, turn: dict[str, Any]) -> str:
    """Return the card responsible for displaying or tracking attachments for this turn."""
    gid = str(turn.get("task_group_id") or turn.get("_display_card_id") or "").strip()
    if gid:
        return gid
    tid = resolve_turn_identity_key(turn, chat_id=chat_id)
    return f"turn:{tid}" if tid else ""


def assign_turn_ownership_and_batches(
    state_dir: Path,
    chat_id: str,
    turns: list[dict[str, Any]],
    *,
    ownership: dict[str, Any] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Assign exact (chat_id, rid) task ownership and compute card_turn_members natural batches.

    Pure-chat turns keep task_group_id='' in chat_turns and are grouped into the next real
    tool card's display batch (unlimited length). Turns with active tools, pending/streaming
    state, or independent failed tool sync jobs act as strict barriers and are never swallowed.
    """
    info = ownership if ownership is not None else load_chat_turn_ownership(state_dir, chat_id)
    rid_to_card: dict[str, str] = info.get("rid_to_card") or {}
    active_tool_rids: set[str] = info.get("active_tool_rids") or set()

    for turn in turns:
        turn.pop("_display_card_id", None)
        tid = resolve_turn_identity_key(turn, chat_id=chat_id)
        norm = normalize_rid(tid, chat_id=chat_id)
        if norm:
            turn["rid"] = norm
        if tid:
            turn["turn_id"] = tid
        mapped_card = rid_to_card.get(tid, "") if tid else ""
        if mapped_card:
            turn["task_group_id"] = mapped_card
        elif not turn.get("task_group_id"):
            turn["task_group_id"] = ""

    card_members: dict[str, list[dict[str, Any]]] = {}
    pure_buf: list[dict[str, Any]] = []
    has_pending = bool(info.get("has_pending_bindings"))
    for turn in turns:
        gid = str(turn.get("task_group_id") or "").strip()
        tid = resolve_turn_identity_key(turn, chat_id=chat_id)
        if gid and not gid.startswith("turn:"):
            if tid in active_tool_rids:
                # Unresolved active tool call acts as a hard barrier.
                pure_buf.clear()
                continue
            if has_pending:
                pure_buf.clear()
            for prev in pure_buf:
                prev["_display_card_id"] = gid
            card_members.setdefault(gid, []).extend([*pure_buf, turn])
            pure_buf.clear()
        elif is_barrier_turn(turn, info, chat_id=chat_id):
            pure_buf.clear()
        else:
            pure_buf.append(turn)
    return card_members


def _turn_is_recorded(
    state_dir: Path, turn: dict[str, Any], chat_id: str,
    recorded_rids: set[str], recorded_hashes: set[str],
) -> bool:
    rid = normalize_rid(turn.get("rid") or turn.get("turn_id"), chat_id=chat_id)
    if rid:
        return rid in recorded_rids
    key = str(turn.get("image_key") or compute_turn_hash(
        turn.get("user_text", ""), turn.get("assistant_text", ""), state_dir=state_dir,
    ))
    return key in recorded_hashes


def make_load_older_probes(
    state_dir: Path,
    chat_id: str,
    target_cards: set[str],
    recorded_rids: set[str],
    recorded_hashes: set[str],
    target_recorded_rids: set[str],
    target_recorded_hashes: set[str],
    ownership: dict[str, Any],
):
    """Build stop_check and has_unrecorded probes for deep-history load_older scrolling."""
    cache: dict[int, list[dict[str, Any]]] = {}

    def classify(merged: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if (hit := cache.get(len(merged))) is not None:
            return hit
        probe = [dict(t) for t in merged]
        assign_turn_ownership_and_batches(state_dir, chat_id, probe, ownership=ownership)
        cache.clear()
        cache[len(merged)] = probe
        return probe

    def stop_check(merged: list[dict[str, Any]]) -> bool:
        if not merged or not target_cards:
            return False
        assigned = classify(merged)
        for card in target_cards:
            indices = [i for i, t in enumerate(assigned) if turn_display_card(chat_id, t) == card]
            if not indices:
                return False
            has_prior_barrier = any(
                is_barrier_turn(t, ownership, chat_id=chat_id, include_pending_defer=False)
                and turn_display_card(chat_id, t) != card
                for t in assigned[: indices[0]]
            )
            if not has_prior_barrier:
                return False
        return True

    def has_unrecorded(added: list[dict[str, Any]], merged: list[dict[str, Any]]) -> bool:
        if not target_cards:
            return any(
                not _turn_is_recorded(state_dir, t, chat_id, recorded_rids, recorded_hashes)
                for t in added
            )
        classified = classify(merged)[: len(added)]
        return any(
            turn_display_card(chat_id, t) in target_cards
            and not _turn_is_recorded(state_dir, t, chat_id, target_recorded_rids, target_recorded_hashes)
            for t in classified
        )

    return stop_check, has_unrecorded


def compute_targeted_has_more(
    chat_id: str,
    turns: list[dict[str, Any]],
    cards: tuple[str, ...],
    at_top: bool,
    ownership: dict[str, Any],
    *,
    deferred_out: set[str] | None = None,
) -> dict[str, bool]:
    """Determine whether each target card still has unreached earlier history above the DOM window."""
    targets = list(cards) if cards else list(dict.fromkeys(
        str(t.get("task_group_id") or "") for t in turns if t.get("task_group_id")
    ))
    has_pending = bool((ownership or {}).get("has_pending_bindings"))
    result: dict[str, bool] = {}
    for card in targets:
        if not card or card.startswith("turn:"):
            continue
        indices = [i for i, t in enumerate(turns) if turn_display_card(chat_id, t) == card]
        if not indices:
            continue
        prior_turns = turns[: indices[0]]
        last_barrier_idx = -1
        for i, t in enumerate(prior_turns):
            if (
                is_barrier_turn(t, ownership, chat_id=chat_id, include_pending_defer=False)
                and turn_display_card(chat_id, t) != card
            ):
                last_barrier_idx = i
        hit_prior = last_barrier_idx >= 0
        has_deferred = bool(has_pending and prior_turns[last_barrier_idx + 1 :])
        if has_deferred and deferred_out is not None:
            deferred_out.add(card)
        result[card] = has_deferred or (not hit_prior and not at_top) or (has_pending and not at_top)
    return result
