"""Background pruner for Gemini Web conversations owned by this bridge."""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ..web_chat_pruner import (
    DEFAULT_MAX_DELETE_PER_TURN,
    DEFAULT_MAX_OWNED_CHATS,
    MAX_REGISTRY_RECORDS,
    REGISTRY_VERSION as _REGISTRY_VERSION,
    dismiss_popups as _dismiss_popups_base,
    get_prune_candidates_locked,
    load_timestamped_records,
    prune_old_owned_chats_base,
    record_owned_chat_timestamped,
    registry_path,
    remove_owned_chats_locked,
    save_timestamped_records,
)
from .cdp_client import is_gemini_page_url

logger = logging.getLogger(__name__)

_REGISTRY_PREFIX = "gemini_web_owned_chats"
_CHAT_PATH_RE = re.compile(r"^/(?:u/\d+/)?app/([A-Za-z0-9_-]{4,128})/?$")
_REGISTRY_LOCK = threading.Lock()


def _is_valid_chat_id(chat_id: str) -> bool:
    return bool(_CHAT_PATH_RE.match(f"/app/{chat_id}"))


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
    return registry_path(state_dir, port, _REGISTRY_PREFIX)


def _load_records_unlocked(path: Path) -> list[dict[str, Any]]:
    return load_timestamped_records(
        path, is_valid_id=_is_valid_chat_id, max_records=MAX_REGISTRY_RECORDS,
    )


def _save_records_unlocked(path: Path, port: int, records: list[dict[str, Any]]) -> None:
    save_timestamped_records(
        path, port, records, version=_REGISTRY_VERSION, max_records=MAX_REGISTRY_RECORDS,
    )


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
    return record_owned_chat_timestamped(
        state_dir,
        port,
        url,
        file_prefix=_REGISTRY_PREFIX,
        extract_id=extract_gemini_chat_id,
        is_valid_id=_is_valid_chat_id,
        lock=_REGISTRY_LOCK,
        create_if_missing=create_if_missing,
        now_fn=lambda: time.time(),
        version=_REGISTRY_VERSION,
        max_records=MAX_REGISTRY_RECORDS,
    )


def get_prune_candidates(
    state_dir: Path,
    port: int,
    *,
    keep: int = DEFAULT_MAX_OWNED_CHATS,
    exclude_chat_id: str = "",
) -> list[str]:
    """Return owned chat IDs outside the newest `keep` entries, oldest first."""
    path = _registry_path(state_dir, port)
    return get_prune_candidates_locked(
        _REGISTRY_LOCK,
        lambda: [r["id"] for r in _load_records_unlocked(path)],
        keep=keep,
        exclude_chat_id=exclude_chat_id,
    )


def remove_owned_chats(state_dir: Path, port: int, chat_ids: list[str]) -> None:
    """Remove deleted or already-gone chat IDs from the owned-chat registry."""
    path = _registry_path(state_dir, port)

    def _remove(drop: set[str]) -> None:
        records = _load_records_unlocked(path)
        if not records:
            return
        kept = [r for r in records if r["id"] not in drop]
        if len(kept) != len(records):
            _save_records_unlocked(path, port, kept)

    remove_owned_chats_locked(_REGISTRY_LOCK, chat_ids, _remove)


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
    await _dismiss_popups_base(
        cdp, _DISMISS_POPUPS_JS, timeout=timeout, log=logger, log_prefix="chat_pruner",
    )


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
    return await prune_old_owned_chats_base(
        cdp,
        state_dir,
        port,
        keep=keep,
        max_delete_per_turn=max_delete_per_turn,
        exclude_chat_id=exclude_chat_id,
        timeout_s=timeout_s,
        min_timeout_s=0.5,
        cap_limit_to_default=False,
        current_url=current_url,
        include_recorded_key=True,
        record_fn=record_owned_chat,
        candidates_fn=get_prune_candidates,
        remove_fn=remove_owned_chats,
        ensure_sidebar_js=_ENSURE_SIDEBAR_JS,
        dismiss_popups_fn=_dismiss_popups,
        build_delete_expr_fn=_build_delete_chat_js,
        min_eval_budget=0.2,
        min_remaining_s=0.0,
        reject_sidebar_empty=True,
        dismiss_on_sidebar_opened_fail=False,
        already_gone_counts_as_action=True,
        log=logger,
        log_prefix="chat_pruner",
        warn_on_errors=False,
    )
