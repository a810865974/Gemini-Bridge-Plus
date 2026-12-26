"""Chat attachments and catch-up eligibility for HUD cards."""
from __future__ import annotations

from contextlib import closing, ExitStack
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from typing import Any
import webbrowser

from .chat_sync_store import hidden_ops_actions_sql
from .chat_transcripts import (
    _ATTACHMENT_REL_RE, get_card_sync_state, list_card_sync_states, list_turns_for_card,
)


def _can_catch_up(status, recorded):
    return status in {"partial", "error"} or (not recorded and status == "missing")


def open_chat_file(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    path = request.get("path")
    if not isinstance(path, str) or not _ATTACHMENT_REL_RE.fullmatch(path):
        return {"ok": False, "error": "Invalid attachment path"}
    try:
        base = directory.resolve()
        folder = base / "chat_media"
        resolved = (base / path).resolve(strict=True)
        if folder.resolve() != folder or resolved != base / path or not resolved.is_file():
            return {"ok": False, "error": "Invalid attachment target"}
        ext = resolved.suffix.lower()
        if ext in {".py", ".js", ".ts", ".css"}:
            if sys.platform == "win32":
                subprocess.Popen(["explorer", f"/select,{resolved}"])
            else:
                webbrowser.open(folder.as_uri())
        elif ext == ".html" or sys.platform != "win32":
            if not webbrowser.open(resolved.as_uri()):
                return {"ok": False, "error": "Unable to open browser"}
        else:
            os.startfile(str(resolved))
    except (OSError, RuntimeError, webbrowser.Error):
        return {"ok": False, "error": "Unable to open attachment"}
    return {"ok": True}


def _chat_sync_enabled(directory: Path) -> bool:
    from .multi_engine.config import get_multi_engine_config

    cfg = get_multi_engine_config(directory, include_env=False)
    return bool(cfg.get("geminiWeb2Enabled") and cfg.get("hostChatSyncEnabled"))


def _recent_chat_groups(conn: sqlite3.Connection, chat: str) -> set[str]:
    hide_sql, hide_params = hidden_ops_actions_sql(conn)
    rows = conn.execute(f"""
        SELECT MIN(seq) AS first_seq FROM activity
        WHERE chat_id = ? AND turn_id != ''
          AND turn_id NOT IN (SELECT turn_id FROM active_tool_calls WHERE turn_id IS NOT NULL){hide_sql}
        GROUP BY turn_id ORDER BY first_seq DESC LIMIT 10
    """, (chat, *hide_params))  # noqa: S608
    return {f"ops_{seq}" for (seq,) in rows}


def _read_chat_db(path: Path):
    return closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=0.1))


def _annotate_chat_catch_up(directory: Path, cards: list[dict[str, Any]]) -> None:
    for card in cards:
        card.pop("chatCanCatchUp", None)
        card.pop("chatSyncState", None)
    ctrl, db = directory / "control.sqlite3", directory / "chat_transcripts.sqlite3"
    try:
        if not cards or not ctrl.is_file() or not _chat_sync_enabled(directory):
            return
        card_ids_by_chat: dict[str, set[str]] = {}
        for card in cards:
            chat = card.get("chatId")
            gid = card.get("id")
            if chat and gid and not card.get("isActive"):
                card_ids_by_chat.setdefault(chat, set()).add(gid)
        by_chat = {}
        with ExitStack() as stack:
            control = stack.enter_context(_read_chat_db(ctrl))
            transcript = stack.enter_context(_read_chat_db(db)) if db.is_file() else None
            for card in cards:
                chat = card.get("chatId")
                if not chat or card.get("isActive"):
                    continue
                if chat not in by_chat:
                    recent = _recent_chat_groups(control, chat)
                    query_ids = recent | card_ids_by_chat.get(chat, set())
                    states = {s["card_id"]: s for s in list_card_sync_states(directory, chat, query_ids)}
                    recorded = set()
                    if recent and transcript:
                        params = ",".join("?" for _ in recent)
                        rows = transcript.execute(
                            f"SELECT DISTINCT task_group_id FROM chat_turns WHERE chat_id=? AND task_group_id IN ({params})",  # noqa: S608
                            (chat, *recent),
                        )
                        recorded.update(row[0] for row in rows)
                    by_chat[chat] = recent, states, recorded
                recent, states, recorded = by_chat[chat]
                group = card.get("id")
                st = states.get(group, {})
                has_more = bool(st.get("has_more_history"))
                if group in recent:
                    status = st.get("status", "missing")
                    card["chatSyncState"] = {
                        "status": status, "revision": st.get("revision", 0), "hasMoreHistory": has_more,
                    }
                    if _can_catch_up(status, group in recorded):
                        card["chatCanCatchUp"] = True
                elif has_more:
                    card["chatSyncState"] = {
                        "status": st.get("status", "missing"), "revision": st.get("revision", 0),
                        "hasMoreHistory": True,
                    }
    except (OSError, sqlite3.Error, ValueError):
        return


def _handle_detail_chat_action(directory: Path, card: dict[str, Any], request: dict[str, Any]) -> None:
    if not _chat_sync_enabled(directory):
        return
    from .chat_sync_scheduler import enqueue_card_sync

    st = get_card_sync_state(directory, card["chatId"], card["id"])
    busy = st.get("status") in {"waiting", "queued", "syncing", "retrying"}
    if request.get("loadOlder") is True:
        if st.get("has_more_history") and not busy:
            enqueue_card_sync(directory, chat_id=card["chatId"], card_id=card["id"], manual=True, load_older=True)
    elif request.get("catchUp") is True and not busy:
        enqueue_card_sync(directory, chat_id=card["chatId"], card_id=card["id"], manual=True)


def _detail_chat_payload(directory: Path, card: dict[str, Any] | None) -> dict[str, Any]:
    group = str((card or {}).get("id") or "").strip()
    chat = str((card or {}).get("chatId") or "").strip()
    enabled = can_catch_up = False
    turns = []
    try:
        enabled = _chat_sync_enabled(directory)
        st = get_card_sync_state(directory, chat, group)
        turns = list_turns_for_card(directory, task_group_id=group, chat_id=chat)
        if enabled and chat and group and _can_catch_up(st["status"], bool(turns)):
            ctrl = directory / "control.sqlite3"
            if ctrl.is_file() and not card.get("isActive"):
                with _read_chat_db(ctrl) as conn:
                    can_catch_up = group in _recent_chat_groups(conn, chat)
    except Exception as exc:
        st = {"status": "error", "reason": type(exc).__name__, "has_more_history": 0}
    return {"chatTurns": turns, "chatSyncState": {
        "enabled": enabled,
        "status": st["status"],
        "revision": st.get("revision", 0),
        "reason": st["reason"],
        "canCatchUp": can_catch_up,
        "hasMoreHistory": bool(enabled and st.get("has_more_history")),
    }}
