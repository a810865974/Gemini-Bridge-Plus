"""Shared registry and CDP pruning base for bridge-owned web chats."""
from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..settings import read_json, write_json

logger = logging.getLogger(__name__)

DEFAULT_MAX_OWNED_CHATS = 5
DEFAULT_MAX_DELETE_PER_TURN = 2
MAX_REGISTRY_RECORDS = 200
REGISTRY_VERSION = 1


def registry_path(state_dir: Path, port: int, file_prefix: str) -> Path:
    return Path(state_dir) / f"{file_prefix}_{int(port)}.json"


def read_registry_json(
    path: Path,
    default: Any,
    *,
    read_json_fn: Callable[[Path, Any], Any] = read_json,
) -> Any:
    try:
        return read_json_fn(path, default)
    except (OSError, json.JSONDecodeError, ValueError):
        return default


def write_registry_json(
    path: Path,
    payload: Any,
    *,
    write_json_fn: Callable[[Path, Any], Any] = write_json,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json_fn(path, payload)


def normalize_timestamped_records(
    raw: Any,
    *,
    is_valid_id: Callable[[str], bool],
    max_records: int = MAX_REGISTRY_RECORDS,
) -> list[dict[str, Any]]:
    items = raw.get("chats", []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
    by_id: dict[str, dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        chat_id = str(item.get("id") or "").strip()
        if not chat_id or not is_valid_id(chat_id):
            continue
        try:
            last_used = float(item.get("lastUsedTs") or 0.0)
        except (TypeError, ValueError):
            last_used = 0.0
        try:
            created = float(item.get("createdTs") or last_used)
        except (TypeError, ValueError):
            created = last_used
        prev = by_id.get(chat_id)
        if prev is None or last_used >= prev["lastUsedTs"]:
            by_id[chat_id] = {
                "id": chat_id,
                "lastUsedTs": last_used,
                "createdTs": min(created, prev["createdTs"]) if prev is not None else created,
            }
    records = sorted(by_id.values(), key=lambda r: (r["lastUsedTs"], r["createdTs"]), reverse=True)
    return records[:max_records]


def load_timestamped_records(
    path: Path,
    *,
    is_valid_id: Callable[[str], bool],
    read_json_fn: Callable[[Path, Any], Any] = read_json,
    max_records: int = MAX_REGISTRY_RECORDS,
) -> list[dict[str, Any]]:
    data = read_registry_json(path, {}, read_json_fn=read_json_fn)
    return normalize_timestamped_records(data, is_valid_id=is_valid_id, max_records=max_records)


def save_timestamped_records(
    path: Path,
    port: int,
    records: list[dict[str, Any]],
    *,
    write_json_fn: Callable[[Path, Any], Any] = write_json,
    version: int = REGISTRY_VERSION,
    max_records: int = MAX_REGISTRY_RECORDS,
) -> None:
    payload = {
        "version": version,
        "port": int(port),
        "chats": records[:max_records],
    }
    write_registry_json(path, payload, write_json_fn=write_json_fn)


def load_url_records(
    path: Path,
    *,
    extract_id: Callable[[str], str | None],
    read_json_fn: Callable[[Path, Any], Any] = read_json,
) -> dict[str, str]:
    raw = read_registry_json(path, {}, read_json_fn=read_json_fn)
    if not isinstance(raw, dict) or not isinstance(raw.get("chats"), list):
        return {}
    return {cid: url for url in raw["chats"] if (cid := extract_id(url))}


def save_url_records(
    path: Path,
    records: dict[str, str],
    *,
    write_json_fn: Callable[[Path, Any], Any] = write_json,
    max_records: int = MAX_REGISTRY_RECORDS,
) -> None:
    write_registry_json(path, {"chats": list(records.values())[:max_records]}, write_json_fn=write_json_fn)


def record_owned_chat_timestamped(
    state_dir: Path,
    port: int,
    url: str,
    *,
    file_prefix: str,
    extract_id: Callable[[str], str | None],
    is_valid_id: Callable[[str], bool],
    lock: threading.Lock,
    create_if_missing: bool = True,
    now_fn: Callable[[], float] = time.time,
    read_json_fn: Callable[[Path, Any], Any] = read_json,
    write_json_fn: Callable[[Path, Any], Any] = write_json,
    version: int = REGISTRY_VERSION,
    max_records: int = MAX_REGISTRY_RECORDS,
) -> str | None:
    chat_id = extract_id(url)
    if not chat_id:
        return None
    now = now_fn()
    path = registry_path(state_dir, port, file_prefix)
    with lock:
        records = load_timestamped_records(
            path, is_valid_id=is_valid_id, read_json_fn=read_json_fn, max_records=max_records,
        )
        existing = next((r for r in records if r["id"] == chat_id), None)
        if existing is None and not create_if_missing:
            return None
        created_ts = float(existing["createdTs"]) if existing is not None else now
        rest = [r for r in records if r["id"] != chat_id]
        updated = [{"id": chat_id, "lastUsedTs": now, "createdTs": created_ts}, *rest]
        updated.sort(key=lambda r: (r["lastUsedTs"], r["createdTs"]), reverse=True)
        save_timestamped_records(
            path, port, updated[:max_records],
            write_json_fn=write_json_fn, version=version, max_records=max_records,
        )
    return chat_id


def record_owned_chat_url(
    state_dir: Path,
    port: int,
    url: str,
    *,
    file_prefix: str,
    extract_id: Callable[[str], str | None],
    lock: threading.Lock,
    create_if_missing: bool = True,
    read_json_fn: Callable[[Path, Any], Any] = read_json,
    write_json_fn: Callable[[Path, Any], Any] = write_json,
    max_records: int = MAX_REGISTRY_RECORDS,
) -> str | None:
    cid = extract_id(url)
    if not cid:
        return None
    path = registry_path(state_dir, port, file_prefix)
    with lock:
        records = load_url_records(path, extract_id=extract_id, read_json_fn=read_json_fn)
        if cid not in records and not create_if_missing:
            return None
        if cid in records and urlsplit(records[cid]).hostname != urlsplit(url).hostname:
            return None
        records.pop(cid, None)
        clean_url = urlsplit(url)._replace(query="", fragment="").geturl()
        save_url_records(
            path, {cid: clean_url, **records}, write_json_fn=write_json_fn, max_records=max_records,
        )
    return cid


def get_prune_candidates_locked(
    lock: threading.Lock,
    load_ids_unlocked: Callable[[], list[str]],
    *,
    keep: int = DEFAULT_MAX_OWNED_CHATS,
    exclude_chat_id: str = "",
) -> list[str]:
    keep_n = max(0, int(keep))
    excluded = str(exclude_chat_id or "").strip()
    with lock:
        ids = load_ids_unlocked()
    overflow = ids[keep_n:]
    return [cid for cid in reversed(overflow) if cid != excluded]


def remove_owned_chats_locked(
    lock: threading.Lock,
    chat_ids: list[str],
    remove_unlocked: Callable[[set[str]], None],
) -> None:
    drop = {str(cid or "").strip() for cid in chat_ids if str(cid or "").strip()}
    if not drop:
        return
    with lock:
        remove_unlocked(drop)


async def dismiss_popups(
    cdp: Any,
    dismiss_js: str,
    *,
    timeout: float = 1.0,
    log: logging.Logger = logger,
    log_prefix: str = "chat_pruner",
) -> None:
    if hasattr(cdp, "send"):
        for event_type in ("keyDown", "keyUp"):
            try:
                await asyncio.wait_for(
                    cdp.send(
                        "Input.dispatchKeyEvent",
                        {
                            "type": event_type,
                            "key": "Escape",
                            "code": "Escape",
                            "windowsVirtualKeyCode": 27,
                            "nativeVirtualKeyCode": 27,
                        },
                    ),
                    timeout=timeout,
                )
            except Exception as exc:
                log.debug("%s escape send failed: %s", log_prefix, exc)
    try:
        await asyncio.wait_for(cdp.eval(dismiss_js, timeout=timeout), timeout=timeout)
    except Exception as exc:
        log.debug("%s escape eval failed: %s", log_prefix, exc)


async def eval_with_budget(
    cdp: Any,
    expr: str,
    remaining_s: float,
    *,
    min_budget: float = 0.2,
) -> Any:
    budget = max(min_budget, float(remaining_s))
    return await asyncio.wait_for(cdp.eval(expr, timeout=budget), timeout=budget)


def parse_delete_eval(eval_res: Any) -> tuple[str, str]:
    if eval_res is True:
        return "deleted", ""
    if eval_res == "already_gone":
        return "already_gone", ""
    if isinstance(eval_res, dict):
        return str(eval_res.get("status") or "failed"), str(eval_res.get("reason") or "")
    return "failed", "unexpected_eval_result"


async def _ensure_sidebar_ready(
    cdp: Any,
    ensure_sidebar_js: str,
    *,
    deadline: float,
    port: int,
    sidebar_budget_cap: float | None,
    min_eval_budget: float,
    reject_sidebar_empty: bool,
    dismiss_on_sidebar_opened_fail: bool,
    dismiss_popups_fn: Callable[[Any, float], Awaitable[None]],
    log: logging.Logger,
    log_prefix: str,
    warn_on_errors: bool,
) -> bool:
    sb_budget = deadline - time.monotonic()
    if sidebar_budget_cap is not None:
        sb_budget = min(sidebar_budget_cap, sb_budget)
    try:
        sb = await eval_with_budget(cdp, ensure_sidebar_js, sb_budget, min_budget=min_eval_budget)
    except Exception as exc:
        if warn_on_errors:
            log.warning("%s ensure sidebar failed on port %s: %s", log_prefix, port, exc)
        else:
            log.debug("%s ensure sidebar failed: %s", log_prefix, exc)
        return False
    sb_bad = (
        not isinstance(sb, dict)
        or not sb.get("ok")
        or (reject_sidebar_empty and sb.get("reason") == "sidebar_empty")
    )
    if sb_bad:
        if warn_on_errors:
            log.info("%s sidebar not ready on port %s: %s", log_prefix, port, sb)
        else:
            log.debug("%s sidebar not ready: %s", log_prefix, sb)
        if dismiss_on_sidebar_opened_fail and isinstance(sb, dict) and sb.get("opened"):
            await dismiss_popups_fn(cdp, min(1.0, max(0.2, deadline - time.monotonic())))
        return False
    return True


async def prune_old_owned_chats_base(
    cdp: Any,
    state_dir: Path,
    port: int,
    *,
    keep: int = DEFAULT_MAX_OWNED_CHATS,
    max_delete_per_turn: int = DEFAULT_MAX_DELETE_PER_TURN,
    exclude_chat_id: str = "",
    timeout_s: float = 8.0,
    min_timeout_s: float = 0.5,
    cap_limit_to_default: bool = False,
    current_url: str = "",
    include_recorded_key: bool = False,
    record_fn: Callable[[Path, int, str], str | None] | None = None,
    candidates_fn: Callable[..., list[str]],
    remove_fn: Callable[[Path, int, list[str]], None],
    ensure_sidebar_js: str,
    dismiss_popups_fn: Callable[[Any, float], Awaitable[None]],
    build_delete_expr_fn: Callable[[str], str | None],
    sidebar_budget_cap: float | None = None,
    delete_budget_cap: float | None = None,
    min_eval_budget: float = 0.2,
    min_remaining_s: float = 0.0,
    reject_sidebar_empty: bool = False,
    dismiss_on_sidebar_opened_fail: bool = False,
    already_gone_counts_as_action: bool = True,
    parse_eval_fn: Callable[[Any], tuple[str, str]] = parse_delete_eval,
    log: logging.Logger = logger,
    log_prefix: str = "chat_pruner",
    warn_on_errors: bool = False,
) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "candidates": [],
        "deleted": [],
        "already_gone": [],
        "skipped_pinned": [],
        "failed": [],
    }
    if include_recorded_key:
        summary = {"recorded": None, **summary}
    try:
        cur_id = record_fn(state_dir, port, current_url) if (record_fn and current_url) else None
        if include_recorded_key:
            summary["recorded"] = cur_id
        effective_exclude = str(exclude_chat_id or cur_id or "").strip()
        raw_limit = int(max_delete_per_turn)
        limit = max(0, min(raw_limit, DEFAULT_MAX_DELETE_PER_TURN) if cap_limit_to_default else raw_limit)
        if limit == 0 or cdp is None:
            return summary
        candidates = candidates_fn(state_dir, port, keep=keep, exclude_chat_id=effective_exclude)
        if not candidates:
            return summary

        deadline = time.monotonic() + max(min_timeout_s, float(timeout_s))
        ready = await _ensure_sidebar_ready(
            cdp,
            ensure_sidebar_js,
            deadline=deadline,
            port=port,
            sidebar_budget_cap=sidebar_budget_cap,
            min_eval_budget=min_eval_budget,
            reject_sidebar_empty=reject_sidebar_empty,
            dismiss_on_sidebar_opened_fail=dismiss_on_sidebar_opened_fail,
            dismiss_popups_fn=dismiss_popups_fn,
            log=log,
            log_prefix=log_prefix,
            warn_on_errors=warn_on_errors,
        )
        if not ready:
            return summary

        to_remove: list[str] = []
        actions_taken = 0
        try:
            for chat_id in candidates:
                if actions_taken >= limit:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= min_remaining_s:
                    summary["failed"].append(chat_id)
                    break
                expr = build_delete_expr_fn(chat_id)
                if expr is None:
                    continue
                summary["candidates"].append(chat_id)
                del_budget = min(delete_budget_cap, remaining) if delete_budget_cap is not None else remaining
                try:
                    eval_res = await eval_with_budget(cdp, expr, del_budget, min_budget=min_eval_budget)
                    status, reason = parse_eval_fn(eval_res)
                except Exception as exc:
                    if not warn_on_errors:
                        log.debug("%s delete %s failed: %s", log_prefix, chat_id, exc)
                    status, reason = "failed", str(exc)
                if status == "deleted":
                    summary["deleted"].append(chat_id)
                    to_remove.append(chat_id)
                    actions_taken += 1
                elif status == "already_gone":
                    summary["already_gone"].append(chat_id)
                    to_remove.append(chat_id)
                    if already_gone_counts_as_action:
                        actions_taken += 1
                elif status == "pinned":
                    summary["skipped_pinned"].append(chat_id)
                    to_remove.append(chat_id)
                else:
                    if warn_on_errors:
                        log.warning("%s failed to delete %s on port %s: %s", log_prefix, chat_id, port, reason)
                    summary["failed"].append(chat_id)
                    actions_taken += 1
                    await dismiss_popups_fn(cdp, min(1.0, max(0.2, deadline - time.monotonic())))
        finally:
            if to_remove:
                remove_fn(state_dir, port, to_remove)
    except Exception as exc:
        if warn_on_errors:
            log.warning("%s cleanup failed on port %s: %s", log_prefix, port, exc)
        else:
            log.debug("%s top-level error: %s", log_prefix, exc)
    return summary
