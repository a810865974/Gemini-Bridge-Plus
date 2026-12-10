"""Local HUD organization store: cross-tab archive, delete, and custom title aliases."""
from __future__ import annotations

import json
import os
from pathlib import Path
import threading
from typing import Any

_LOCK = threading.Lock()
_ORG_FILENAME = "hud_org.json"


def _default_state() -> dict[str, Any]:
    return {
        "archivedChats": [],
        "archivedCards": [],
        "deletedChats": [],
        "deletedCards": [],
        "chatAliases": {},
        "cardAliases": {},
    }


def _org_path(directory: Path) -> Path:
    return Path(directory).resolve() / _ORG_FILENAME


def load_hud_org(directory: Path) -> dict[str, Any]:
    p = _org_path(directory)
    if not p.is_file():
        return _default_state()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return _default_state()
    if not isinstance(raw, dict):
        return _default_state()
    out = _default_state()
    for k in ("archivedChats", "archivedCards", "deletedChats", "deletedCards"):
        vals = raw.get(k)
        if isinstance(vals, list):
            out[k] = [str(x) for x in vals if str(x).strip()]
    for k in ("chatAliases", "cardAliases"):
        mp = raw.get(k)
        if isinstance(mp, dict):
            out[k] = {
                str(mk): str(mv).strip()
                for mk, mv in mp.items()
                if str(mk).strip() and str(mv or "").strip()
            }
    return out


def _save_hud_org_locked(directory: Path, data: dict[str, Any]) -> dict[str, Any]:
    p = _org_path(directory)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.parent / f".{_ORG_FILENAME}.tmp"
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)
    return data


def chat_bucket_key(chat_id: str | None, chat_title: str | None) -> str:
    cid = str(chat_id or "").strip()
    if cid:
        return cid
    ct = str(chat_title or "").strip()
    if ct:
        return f"title:{ct}"
    return "legacy"


def card_org_key(card: dict[str, Any]) -> str:
    tid = str(card.get("turnId") or "").strip()
    if tid:
        return tid
    return str(card.get("id") or "").strip()


def rename_hud_item(directory: Path, *, scope: str, key: str, title: str) -> dict[str, Any]:
    sc = str(scope or "").strip().lower()
    k = str(key or "").strip()
    if sc not in ("chat", "card") or not k:
        raise ValueError("Invalid scope or key")
    clean = str(title or "").strip()[:80]
    with _LOCK:
        data = load_hud_org(directory)
        field = "chatAliases" if sc == "chat" else "cardAliases"
        if clean:
            data[field][k] = clean
        else:
            data[field].pop(k, None)
        _save_hud_org_locked(directory, data)
        return {"ok": True, "scope": sc, "key": k, "title": clean}


def set_hud_archived(directory: Path, *, scope: str, key: str, archived: bool) -> dict[str, Any]:
    sc = str(scope or "").strip().lower()
    k = str(key or "").strip()
    if sc not in ("chat", "card") or not k:
        raise ValueError("Invalid scope or key")
    flag = bool(archived)
    with _LOCK:
        data = load_hud_org(directory)
        field = "archivedChats" if sc == "chat" else "archivedCards"
        cur = [x for x in data[field] if x != k]
        if flag:
            cur.append(k)
        data[field] = cur
        _save_hud_org_locked(directory, data)
        return {"ok": True, "scope": sc, "key": k, "archived": flag}


def mark_hud_deleted(directory: Path, *, scope: str, key: str, extra_card_keys: list[str] | None = None) -> dict[str, Any]:
    sc = str(scope or "").strip().lower()
    k = str(key or "").strip()
    if sc not in ("chat", "card") or not k:
        raise ValueError("Invalid scope or key")
    with _LOCK:
        data = load_hud_org(directory)
        if sc == "chat":
            if k not in data["deletedChats"]:
                data["deletedChats"].append(k)
            data["archivedChats"] = [x for x in data["archivedChats"] if x != k]
            data["chatAliases"].pop(k, None)
        else:
            all_keys = [k, *(str(x).strip() for x in (extra_card_keys or []) if str(x).strip())]
            for ck in all_keys:
                if ck not in data["deletedCards"]:
                    data["deletedCards"].append(ck)
                data["archivedCards"] = [x for x in data["archivedCards"] if x != ck]
                data["cardAliases"].pop(ck, None)
        _save_hud_org_locked(directory, data)
        return {"ok": True, "scope": sc, "key": k}


def apply_hud_org(
    items: list[dict[str, Any]],
    org: dict[str, Any],
    *,
    archived_only: bool = False,
) -> tuple[list[dict[str, Any]], int]:
    """Apply aliases, filter deleted entries, and split active vs archived items.

    Returns ``(filtered_items, archived_count)``.
    """
    archived_chats = set(org.get("archivedChats") or [])
    archived_cards = set(org.get("archivedCards") or [])
    deleted_chats = set(org.get("deletedChats") or [])
    deleted_cards = set(org.get("deletedCards") or [])
    chat_aliases = org.get("chatAliases") or {}
    card_aliases = org.get("cardAliases") or {}

    active_out: list[dict[str, Any]] = []
    archived_out: list[dict[str, Any]] = []

    for raw in items:
        item = dict(raw)
        # Compute stable keys BEFORE applying aliases so keys never drift when renamed
        ckey = chat_bucket_key(item.get("chatId"), item.get("chatTitle"))
        card_id = str(item.get("id") or "").strip()
        turn_id = str(item.get("turnId") or "").strip()
        okey = turn_id or card_id

        if ckey in deleted_chats or okey in deleted_cards or (card_id and card_id in deleted_cards):
            continue

        item["chatKey"] = ckey
        item["orgKey"] = okey

        # Apply user aliases (custom names override auto-extracted titles)
        if ckey in chat_aliases:
            alias = chat_aliases[ckey]
            item["chatTitle"] = alias
            item["chatTitleFull"] = alias
        if okey in card_aliases:
            item["title"] = card_aliases[okey]
        elif card_id and card_id in card_aliases:
            item["title"] = card_aliases[card_id]

        is_arch = (
            ckey in archived_chats
            or okey in archived_cards
            or (card_id and card_id in archived_cards)
        )
        item["archived"] = bool(is_arch)
        if is_arch:
            archived_out.append(item)
        else:
            active_out.append(item)

    if archived_only:
        return archived_out, len(archived_out)
    return active_out, len(archived_out)
