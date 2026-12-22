"""Background pruner for Gemini Web conversations owned by this bridge."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .cdp_client import is_gemini_page_url

logger = logging.getLogger(__name__)

DEFAULT_MAX_OWNED_CHATS = 5
DEFAULT_MAX_DELETE_PER_TURN = 2
MAX_REGISTRY_RECORDS = 200
_REGISTRY_VERSION = 1

_CHAT_PATH_RE = re.compile(r"^/(?:u/\d+/)?app/([A-Za-z0-9_-]{4,128})/?$")
_REGISTRY_LOCK = threading.Lock()


def extract_gemini_chat_id(url: str) -> str | None:
    """Extract `<chat_id>` from a Gemini Web `/app/<chat_id>` or `/u/<n>/app/<chat_id>` URL."""
    if not url or not isinstance(url, str):
        return None
    if not is_gemini_page_url(url):
        return None
    path = urlparse(url).path or ""
    match = _CHAT_PATH_RE.match(path)
    return match.group(1) if match else None


def _registry_path(state_dir: Path, port: int) -> Path:
    return Path(state_dir) / f"gemini_web_owned_chats_{int(port)}.json"


def _normalize_records(raw: Any) -> list[dict[str, Any]]:
    items = raw.get("chats", []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
    by_id: dict[str, dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        chat_id = str(item.get("id") or "").strip()
        if not chat_id or not _CHAT_PATH_RE.match(f"/app/{chat_id}"):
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
    return records[:MAX_REGISTRY_RECORDS]


def _load_records_unlocked(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return []
    return _normalize_records(data)


def _save_records_unlocked(path: Path, port: int, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": _REGISTRY_VERSION,
        "port": int(port),
        "chats": records[:MAX_REGISTRY_RECORDS],
    }
    encoded = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(path.parent),
            prefix=f"{path.stem}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = fh.name
            fh.write(encoded)
            fh.flush()
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError as exc:
                logger.debug("chat_pruner temp cleanup failed: %s", exc)


def record_owned_chat(
    state_dir: Path,
    port: int,
    url: str,
    *,
    create_if_missing: bool = True,
) -> str | None:
    """Record a chat owned by this Gemini Web clone and return its chat_id.

    When `create_if_missing` is False (continuing an explicit conversation_id without a
    fresh chat reset), only updates `lastUsedTs` if already owned; never claims ownership
    of a pre-existing manual user conversation.
    """
    chat_id = extract_gemini_chat_id(url)
    if not chat_id:
        return None
    now = time.time()
    path = _registry_path(state_dir, port)
    with _REGISTRY_LOCK:
        records = _load_records_unlocked(path)
        existing = next((r for r in records if r["id"] == chat_id), None)
        if existing is None and not create_if_missing:
            return None
        created_ts = float(existing["createdTs"]) if existing is not None else now
        rest = [r for r in records if r["id"] != chat_id]
        updated = [{"id": chat_id, "lastUsedTs": now, "createdTs": created_ts}, *rest]
        updated.sort(key=lambda r: (r["lastUsedTs"], r["createdTs"]), reverse=True)
        _save_records_unlocked(path, port, updated[:MAX_REGISTRY_RECORDS])
    return chat_id


def get_prune_candidates(
    state_dir: Path,
    port: int,
    *,
    keep: int = DEFAULT_MAX_OWNED_CHATS,
    exclude_chat_id: str = "",
) -> list[str]:
    """Return owned chat IDs outside the newest `keep` entries, oldest first."""
    keep_n = max(0, int(keep))
    excluded = str(exclude_chat_id or "").strip()
    path = _registry_path(state_dir, port)
    with _REGISTRY_LOCK:
        records = _load_records_unlocked(path)
    overflow = records[keep_n:]
    return [r["id"] for r in reversed(overflow) if r["id"] != excluded]


def remove_owned_chats(state_dir: Path, port: int, chat_ids: list[str]) -> None:
    """Remove deleted or already-gone chat IDs from the owned-chat registry."""
    drop = {str(cid or "").strip() for cid in chat_ids if str(cid or "").strip()}
    if not drop:
        return
    path = _registry_path(state_dir, port)
    with _REGISTRY_LOCK:
        records = _load_records_unlocked(path)
        if not records:
            return
        kept = [r for r in records if r["id"] not in drop]
        if len(kept) != len(records):
            _save_records_unlocked(path, port, kept)


_ENSURE_SIDEBAR_JS = r"""
(async () => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const hasItems = () => !!document.querySelector('bard-sidenav a[href*="/app/"], a[href*="/app/"]');
  if (hasItems()) return { ok: true, opened: false };
  const toggleSelectors = [
    '[data-test-id="side-nav-menu-button"]',
    'button[aria-label*="Main menu" i]',
    'button[aria-label*="菜单"]',
    'button[aria-label*="侧边栏"]',
    'button[aria-label*="sidebar" i]',
  ];
  let toggle = null;
  for (const sel of toggleSelectors) {
    const el = document.querySelector(sel);
    if (el) { toggle = el; break; }
  }
  if (!toggle) return { ok: false, reason: 'no_sidebar_toggle' };
  toggle.click();
  for (let i = 0; i < 10; i++) {
    await sleep(100);
    if (hasItems()) return { ok: true, opened: true };
  }
  return { ok: !!document.querySelector('bard-sidenav'), opened: true, reason: 'sidebar_empty' };
})()
"""

_DISMISS_POPUPS_JS = r"""
(() => {
  const dialogs = Array.from(document.querySelectorAll('mat-dialog-container, [role="dialog"], [role="alertdialog"]'));
  for (const dlg of dialogs) {
    const cancelBtn = dlg.querySelector('[data-test-id="cancel-button"]')
      || Array.from(dlg.querySelectorAll('button')).find((b) => /取消|\bcancel\b/i.test(String(b.textContent || '').trim()) || /取消|\bcancel\b/i.test(String(b.getAttribute?.('aria-label') || '').trim()));
    if (cancelBtn) {
      try { cancelBtn.click(); } catch (_e) {}
    }
  }
  const target = document.activeElement || document.body || document.documentElement;
  if (target) {
    for (const type of ['keydown', 'keyup']) {
      target.dispatchEvent(new KeyboardEvent(type, {
        key: 'Escape', code: 'Escape', keyCode: 27, which: 27, bubbles: true, cancelable: true,
      }));
    }
  }
  return { ok: true };
})()
"""


def _build_delete_chat_js(chat_id: str) -> str:
    cid_json = json.dumps(str(chat_id))
    return f"""
(async () => {{
  const chatId = {cid_json};
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const idFromHref = (href) => {{
    if (!href) return null;
    try {{
      const path = new URL(href, location.origin).pathname || '';
      const m = path.match(/^\\/(?:u\\/\\d+\\/)?app\\/([A-Za-z0-9_-]{{4,128}})\\/?$/);
      return m ? m[1] : null;
    }} catch (_e) {{
      return null;
    }}
  }};
  const findItem = () => {{
    const root = document.querySelector('bard-sidenav') || document;
    const links = Array.from(root.querySelectorAll('a[href*="/app/"]'));
    for (const link of links) {{
      if (idFromHref(link.getAttribute('href') || link.href) === chatId) {{
        const row = link.closest('[data-test-id="conversation"], li, mat-list-item') || link.parentElement || link;
        return {{ link, row }};
      }}
    }}
    return null;
  }};
  const isPinned = (row, link) => {{
    const scope = row || link;
    if (!scope) return false;
    if (scope.getAttribute && (scope.getAttribute('data-pinned') === 'true' || scope.getAttribute('aria-pressed') === 'true')) return true;
    const cls = String(scope.className || '');
    if (/\\bpinned\\b/i.test(cls)) return true;
    const label = String((scope.getAttribute && scope.getAttribute('aria-label')) || '') + ' ' + String((link && link.getAttribute && link.getAttribute('aria-label')) || '');
    if (/pinned|已置顶|置顶/i.test(label)) return true;
    if (scope.querySelector('[data-test-id*="pin" i], [aria-label*="pinned" i], [aria-label*="置顶"], .pin-icon')) return true;
    const icons = Array.from(scope.querySelectorAll('mat-icon, [class*="icon"]'));
    for (const ic of icons) {{
      const t = String(ic.textContent || '').trim().toLowerCase();
      if (t === 'keep' || t === 'push_pin' || t === 'keep_outline') return true;
    }}
    return false;
  }};
  const found = findItem();
  if (!found) return {{ status: 'already_gone' }};
  const rowIds = new Set(
    Array.from(found.row.querySelectorAll('a[href*="/app/"]'))
      .map((a) => idFromHref(a.getAttribute('href') || a.href))
      .filter(Boolean)
  );
  if (rowIds.size !== 1 || !rowIds.has(chatId)) return {{ status: 'failed', reason: 'ambiguous_row' }};
  if (isPinned(found.row, found.link)) return {{ status: 'pinned' }};

  const clickTarget = (el) => (el && el.tagName !== 'BUTTON' ? el.querySelector('button') : null) || el;
  const menuBtnSelectors = [
    '[data-test-id="actions-menu-button"] button',
    '[data-test-id="actions-menu-button"]',
    'button[aria-label*="More" i]',
    'button[aria-label*="更多"]',
    'button[aria-label*="选项"]',
    'button[aria-label*="options" i]',
  ];
  let menuBtn = null;
  for (const sel of menuBtnSelectors) {{
    menuBtn = found.row.querySelector(sel);
    if (menuBtn) break;
  }}
  if (!menuBtn) return {{ status: 'failed', reason: 'no_actions_menu_button' }};
  clickTarget(menuBtn).click();

  const matchesDelete = (el) => {{
    const txt = String(el.textContent || '').trim();
    const aria = String((el.getAttribute && el.getAttribute('aria-label')) || '').trim();
    return /删除|\\bdelete\\b/i.test(txt) || /删除|\\bdelete\\b/i.test(aria);
  }};

  let deleteBtn = null;
  for (let i = 0; i < 12; i++) {{
    await sleep(80);
    deleteBtn = document.querySelector('[data-test-id="delete-button"]');
    if (!deleteBtn) {{
      const items = Array.from(document.querySelectorAll('[role="menuitem"], .mat-mdc-menu-item, .cdk-overlay-container button'));
      deleteBtn = items.find(matchesDelete) || null;
    }}
    if (deleteBtn) break;
  }}
  if (!deleteBtn) return {{ status: 'failed', reason: 'no_delete_button' }};
  const deleteClickEl = clickTarget(deleteBtn);
  clickTarget(deleteBtn).click();

  const isVisibleBtn = (el) => {{
    if (!el || el === deleteBtn || el === deleteClickEl) return false;
    if (deleteBtn.contains && deleteBtn.contains(el)) return false;
    if (el.disabled || (el.getAttribute && el.getAttribute('aria-disabled') === 'true')) return false;
    if (typeof el.getBoundingClientRect === 'function') {{
      const r = el.getBoundingClientRect();
      if (r.width <= 0 || r.height <= 0) return false;
    }}
    return true;
  }};

  let confirmBtn = null;
  for (let i = 0; i < 20; i++) {{
    await sleep(80);
    const dialogs = Array.from(document.querySelectorAll('mat-dialog-container, [role="dialog"], [role="alertdialog"]'));
    for (const dialog of dialogs.reverse()) {{
      const byTestId = dialog.querySelector('[data-test-id="confirm-button"]');
      if (byTestId && isVisibleBtn(clickTarget(byTestId))) {{
        confirmBtn = clickTarget(byTestId);
        break;
      }}
      const btns = Array.from(dialog.querySelectorAll('button')).filter(isVisibleBtn);
      const foundConfirm = btns.find(matchesDelete) || null;
      if (foundConfirm) {{
        confirmBtn = foundConfirm;
        break;
      }}
    }}
    if (confirmBtn) break;
  }}
  if (!confirmBtn) return {{ status: 'failed', reason: 'no_confirm_button' }};
  clickTarget(confirmBtn).click();

  for (let i = 0; i < 20; i++) {{
    await sleep(100);
    if (!findItem() && !document.querySelector('mat-dialog-container, [role="dialog"], [role="alertdialog"]')) {{
      return {{ status: 'deleted' }};
    }}
  }}
  return {{ status: 'failed', reason: 'item_still_present' }};
}})()
"""


async def _dismiss_popups(cdp: Any, timeout: float = 1.0) -> None:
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
                logger.debug("chat_pruner escape send failed: %s", exc)
    try:
        await asyncio.wait_for(cdp.eval(_DISMISS_POPUPS_JS, timeout=timeout), timeout=timeout)
    except Exception as exc:
        logger.debug("chat_pruner escape eval failed: %s", exc)


async def _eval_with_budget(cdp: Any, expr: str, remaining_s: float) -> Any:
    budget = max(0.2, float(remaining_s))
    return await asyncio.wait_for(cdp.eval(expr, timeout=budget), timeout=budget)


async def prune_old_owned_chats(
    cdp: Any,
    state_dir: Path,
    port: int,
    *,
    keep: int = DEFAULT_MAX_OWNED_CHATS,
    current_url: str = "",
    exclude_chat_id: str = "",
    max_delete_per_turn: int = DEFAULT_MAX_DELETE_PER_TURN,
    timeout_s: float = 8.0,
) -> dict[str, Any]:
    """Record current chat and prune up to `max_delete_per_turn` older owned chats in background."""
    summary: dict[str, Any] = {
        "recorded": None,
        "candidates": [],
        "deleted": [],
        "already_gone": [],
        "skipped_pinned": [],
        "failed": [],
    }
    try:
        cur_id = record_owned_chat(state_dir, port, current_url) if current_url else None
        summary["recorded"] = cur_id
        effective_exclude = str(exclude_chat_id or cur_id or "").strip()
        limit = max(0, int(max_delete_per_turn))
        if limit == 0 or cdp is None:
            return summary
        all_candidates = get_prune_candidates(
            state_dir, port, keep=keep, exclude_chat_id=effective_exclude,
        )
        if not all_candidates:
            return summary

        deadline = time.monotonic() + max(0.5, float(timeout_s))
        try:
            sb = await _eval_with_budget(cdp, _ENSURE_SIDEBAR_JS, deadline - time.monotonic())
        except Exception as exc:
            logger.debug("chat_pruner ensure sidebar failed: %s", exc)
            return summary
        if not isinstance(sb, dict) or not sb.get("ok") or sb.get("reason") == "sidebar_empty":
            logger.debug("chat_pruner sidebar not ready: %s", sb)
            return summary

        to_remove: list[str] = []
        actions_taken = 0
        for chat_id in all_candidates:
            if actions_taken >= limit:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                summary["failed"].append(chat_id)
                break
            summary["candidates"].append(chat_id)
            try:
                res = await _eval_with_budget(cdp, _build_delete_chat_js(chat_id), remaining)
                status = str(res.get("status") or "") if isinstance(res, dict) else ""
                if status == "deleted":
                    summary["deleted"].append(chat_id)
                    to_remove.append(chat_id)
                    actions_taken += 1
                elif status == "already_gone":
                    summary["already_gone"].append(chat_id)
                    to_remove.append(chat_id)
                    actions_taken += 1
                elif status == "pinned":
                    summary["skipped_pinned"].append(chat_id)
                    to_remove.append(chat_id)
                else:
                    summary["failed"].append(chat_id)
                    actions_taken += 1
                    await _dismiss_popups(cdp, timeout=min(1.0, max(0.2, deadline - time.monotonic())))
            except Exception as exc:
                logger.debug("chat_pruner delete %s failed: %s", chat_id, exc)
                summary["failed"].append(chat_id)
                actions_taken += 1
                await _dismiss_popups(cdp, timeout=min(1.0, max(0.2, deadline - time.monotonic())))

        if to_remove:
            remove_owned_chats(state_dir, port, to_remove)
    except Exception as exc:
        logger.debug("chat_pruner top-level error: %s", exc)
    return summary
