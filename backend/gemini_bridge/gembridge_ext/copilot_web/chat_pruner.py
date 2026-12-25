"""Best-effort cleanup of bridge-created Copilot conversations."""
from __future__ import annotations

import json
import logging
from pathlib import Path
import re
import threading
from typing import Any
from urllib.parse import urlsplit

from ...settings import read_json, write_json
from ..web_chat_pruner import (
    DEFAULT_MAX_DELETE_PER_TURN,
    DEFAULT_MAX_OWNED_CHATS,
    MAX_REGISTRY_RECORDS,
    dismiss_popups as _dismiss_popups_base,
    get_prune_candidates_locked,
    load_url_records,
    parse_delete_eval as _parse_delete_eval,
    prune_old_owned_chats_base,
    record_owned_chat_url,
    registry_path,
    remove_owned_chats_locked,
    save_url_records,
)

logger = logging.getLogger(__name__)

_REGISTRY_PREFIX = "copilot_web_owned_chats"
COPILOT_HOSTS = frozenset({"copilot.cloud.microsoft", "m365.cloud.microsoft", "copilot.microsoft.com"})
_PATH = re.compile(r"/(?:chat/conversation|chats)/([A-Za-z0-9_-]{1,256})/?")
_LOCK = threading.Lock()


def extract_copilot_chat_id(url: str) -> str | None:
    if not isinstance(url, str) or "\\" in url:
        return None
    try:
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.netloc.lower() not in COPILOT_HOSTS:
            return None
    except ValueError:
        return None
    match = _PATH.fullmatch(parsed.path)
    return match[1] if match else None


def _path(state_dir: Path, port: int) -> Path:
    return registry_path(state_dir, port, _REGISTRY_PREFIX)


def _records(path: Path) -> dict[str, str]:
    return load_url_records(
        path, extract_id=extract_copilot_chat_id, read_json_fn=lambda p, d: read_json(p, d),
    )


def _save(path: Path, records: dict[str, str]) -> None:
    save_url_records(
        path, records, write_json_fn=lambda p, data: write_json(p, data), max_records=MAX_REGISTRY_RECORDS,
    )


def record_owned_chat(state_dir: Path, port: int, url: str, *, create_if_missing: bool = True) -> str | None:
    return record_owned_chat_url(
        state_dir,
        port,
        url,
        file_prefix=_REGISTRY_PREFIX,
        extract_id=extract_copilot_chat_id,
        lock=_LOCK,
        create_if_missing=create_if_missing,
        read_json_fn=lambda p, d: read_json(p, d),
        write_json_fn=lambda p, data: write_json(p, data),
        max_records=MAX_REGISTRY_RECORDS,
    )


def get_prune_candidates(state_dir: Path, port: int, *, keep: int = DEFAULT_MAX_OWNED_CHATS,
                         exclude_chat_id: str = "") -> list[str]:
    path = _path(state_dir, port)
    return get_prune_candidates_locked(
        _LOCK,
        lambda: list(_records(path)),
        keep=keep,
        exclude_chat_id=exclude_chat_id,
    )


def remove_owned_chats(state_dir: Path, port: int, chat_ids: list[str]) -> None:
    path = _path(state_dir, port)

    def _remove(drop: set[str]) -> None:
        records = _records(path)
        kept = {cid: url for cid, url in records.items() if cid not in drop}
        if len(kept) != len(records):
            _save(path, kept)

    remove_owned_chats_locked(_LOCK, chat_ids, _remove)


_ENSURE_SIDEBAR_JS = r"""
(async () => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const visible = (e) => !!(e && e.getClientRects && e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden');
  const chatHrefRe = /\/(?:chat\/conversation|chats)\/[A-Za-z0-9_-]{1,256}\/?$/;
  const hasItems = () => [...document.querySelectorAll('a[href*="/chats/"], a[href*="/chat/conversation/"]')].some((a) => {
    try { return visible(a) && chatHrefRe.test(new URL(a.href, location.origin).pathname); } catch (_) { return false; }
  });
  if (hasItems()) return { ok: true, opened: false };
  const toggleSelectors = [
    '[data-testid*="sidebar-toggle" i]',
    '[data-testid*="nav-toggle" i]',
    '[data-testid*="history-toggle" i]',
    'button[aria-label*="sidebar" i]',
    'button[aria-label*="navigation" i]',
    'button[aria-label*="history" i]',
    'button[aria-label*="侧边栏"]',
    'button[aria-label*="导航"]',
    'button[aria-label*="历史"]',
    'button[aria-expanded="false"][aria-controls*="nav" i]',
    'button[aria-expanded="false"][aria-controls*="sidebar" i]',
  ];
  const denyLabelRe = /\b(new|create|start)\b|新建|创建|开始|新对话|新聊天/i;
  let toggle = null;
  for (const sel of toggleSelectors) {
    const cands = [...document.querySelectorAll(sel)].filter((el) => {
      if (!visible(el) || el.closest('[role="dialog"],[role="alertdialog"],[role="menu"]')) return false;
      const lbl = (el.getAttribute?.('aria-label') || el.title || el.innerText || '').trim();
      return !denyLabelRe.test(lbl);
    });
    if (cands.length) { toggle = cands[0]; break; }
  }
  if (!toggle) return { ok: false, reason: 'no_sidebar_toggle' };
  toggle.click();
  for (let i = 0; i < 12; i++) {
    await sleep(100);
    if (hasItems()) return { ok: true, opened: true };
  }
  return { ok: false, opened: true, reason: 'sidebar_empty' };
})()
"""

_DISMISS_POPUPS_JS = r"""
(() => {
  const dialogs = [...document.querySelectorAll('[role="dialog"],[role="alertdialog"],dialog[open],.fui-DialogSurface')];
  for (const dlg of dialogs) {
    const cancelBtn = [...dlg.querySelectorAll('button,[role="button"]')].find((b) =>
      /取消|\bcancel\b/i.test((b.innerText || b.getAttribute?.('aria-label') || '').trim())
    );
    if (cancelBtn) { try { cancelBtn.click(); } catch (_) {} }
  }
  const target = document.activeElement || document.body || document.documentElement;
  if (target) {
    for (const type of ['keydown', 'keyup']) {
      try {
        target.dispatchEvent(new KeyboardEvent(type, {
          key: 'Escape', code: 'Escape', keyCode: 27, which: 27, bubbles: true, cancelable: true,
        }));
      } catch (_) {}
    }
  }
  return { ok: true };
})()
"""


# Only follow the exact sidebar link's own menu. Never click a global Delete button.
_DELETE = r"""
async (target) => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const visible = (e) => !!(e && e.getClientRects && e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden');
  const all = (root, selector) => [...root.querySelectorAll(selector)].filter(visible);
  const label = (e) => String(e?.getAttribute?.('aria-label') || e?.title || e?.innerText || e?.textContent || '').trim();
  const chatIdFromUrl = (raw) => {
    try {
      const p = new URL(raw, location.origin).pathname.replace(/\/$/, '');
      const m = p.match(/\/(?:chat\/conversation|chats)\/([A-Za-z0-9_-]{1,256})$/);
      return m ? m[1] : null;
    } catch (_) { return null; }
  };
  const targetId = chatIdFromUrl(target);
  const startId = chatIdFromUrl(location.href);
  const start = location.href;
  const dialogSel = '[role="dialog"],[role="alertdialog"],dialog[open],.fui-DialogSurface';
  const menuSel = '[role="menu"],.fui-MenuPopover,.fui-MenuList';
  if (!targetId || targetId === startId) return { status: 'failed', reason: 'active_or_invalid_target' };
  if (all(document, dialogSel + ',' + menuSel).length) return { status: 'failed', reason: 'dialog_or_menu_already_open' };

  const sidebarSel = 'nav,aside,[role="navigation"],[data-testid*="sidebar" i],[class*="sidebar" i],[class*="history" i]';
  const chatLinks = () => {
    const scoped = all(document, `${sidebarSel}`).flatMap((c) => all(c, 'a[href*="/chats/"],a[href*="/chat/conversation/"]'));
    const pool = scoped.length ? [...new Set(scoped)] : all(document, 'a[href*="/chats/"],a[href*="/chat/conversation/"]');
    return pool.filter((a) => Boolean(chatIdFromUrl(a.getAttribute('href') || a.href)));
  };
  const links = () => chatLinks().filter((a) => chatIdFromUrl(a.getAttribute('href') || a.href) === targetId);

  const found = links();
  if (found.length === 0) return chatLinks().length > 0 ? { status: 'already_gone' } : { status: 'failed', reason: 'sidebar_no_links' };
  const a = found[0];
  const row = a.closest('li,[role="listitem"],[role="treeitem"],[data-testid*="chat-item" i],[data-testid*="conversation" i],[class*="chat-item" i],[class*="conversation" i]') || a.parentElement;
  if (!row) return { status: 'failed', reason: 'no_row' };
  const rowIds = new Set([...row.querySelectorAll('a[href]')].map((x) => chatIdFromUrl(x.getAttribute('href') || x.href)).filter(Boolean));
  if (rowIds.size !== 1 || !rowIds.has(targetId)) return { status: 'failed', reason: 'ambiguous_row' };
  if (row.querySelector('[aria-current="page"]') || a.getAttribute('aria-current') === 'page') return { status: 'failed', reason: 'active_chat' };
  if (row.querySelector('[data-pinned="true"],[aria-label*="pinned" i],[aria-label*="置顶"]') || row.getAttribute('data-pinned') === 'true') {
    return { status: 'pinned' };
  }

  try { row.scrollIntoView({ block: 'nearest' }); } catch (_) {}
  for (const el of [row, a]) {
    for (const type of ['pointerenter', 'pointerover', 'mouseover', 'mouseenter']) {
      try { el.dispatchEvent(new MouseEvent(type, { bubbles: true, cancelable: true })); } catch (_) {}
    }
  }
  await sleep(120);

  const isMoreBtn = (b) => {
    if (!b || b === a || b.contains?.(a)) return false;
    const tid = String(b.getAttribute?.('data-testid') || '').toLowerCase();
    return b.getAttribute?.('aria-haspopup') === 'menu'
      || /more|action|menu|option/.test(tid)
      || /more|options|actions|menu|更多|选项|其他操作/i.test(label(b));
  };
  let more = all(row, 'button,[role="button"]').filter(isMoreBtn);
  if (!more.length) {
    more = [...row.querySelectorAll('button,[role="button"]')].filter(isMoreBtn);
  }
  if (more.length !== 1) return { status: 'failed', reason: more.length ? 'ambiguous_more_button' : 'no_more_button' };

  const existingMenus = new Set(all(document, menuSel));
  const button = more[0];
  button.click();

  let menu = null;
  for (let i = 0; i < 12; i++) {
    await sleep(80);
    const ctrlId = button.getAttribute?.('aria-controls');
    const byCtrl = ctrlId ? document.getElementById(ctrlId) : null;
    if (visible(byCtrl)) { menu = byCtrl; break; }
    const openMenus = all(document, menuSel);
    const newMenus = openMenus.filter((m) => !existingMenus.has(m));
    menu = openMenus.find((m) => button.id && m.getAttribute('aria-labelledby') === button.id)
      || row.querySelector(menuSel)
      || (newMenus.length === 1 ? newMenus[0] : null);
    if (visible(menu)) break;
    menu = null;
  }
  if (!menu || !row.contains(a) || location.href !== start) return { status: 'failed', reason: 'no_menu_opened' };

  const isDeleteBtn = (b) => {
    const txt = label(b);
    return /删除|\bdelete\b/i.test(txt) && !/取消|\bcancel\b/i.test(txt);
  };
  const items = all(menu, '[role="menuitem"],.fui-MenuItem,button,[role="button"]').filter(isDeleteBtn);
  if (items.length !== 1) return { status: 'failed', reason: items.length ? 'ambiguous_delete_item' : 'no_delete_item' };
  const deleteItem = items[0];
  deleteItem.click();

  let confirmed = false;
  for (let i = 0; i < 15; i++) {
    await sleep(80);
    const dialogs = all(document, dialogSel);
    if (dialogs.length) {
      const dlg = dialogs[dialogs.length - 1];
      const confirms = all(dlg, 'button,[role="button"]').filter((b) => {
        if (b === deleteItem || deleteItem.contains?.(b)) return false;
        const txt = label(b);
        return (/删除|\bdelete\b|确认|\bconfirm\b/i.test(txt)) && !/取消|\bcancel\b/i.test(txt);
      });
      if (confirms.length !== 1) return { status: 'failed', reason: confirms.length ? 'ambiguous_confirm' : 'no_confirm_button' };
      confirms[0].click();
      confirmed = true;
      break;
    }
    if (i >= 4 && !links().length) {
      return { status: 'deleted' };
    }
  }
  for (let i = 0; i < 20; i++) {
    await sleep(100);
    if (location.href === start && !links().length && !all(document, dialogSel).length) {
      return { status: 'deleted' };
    }
  }
  return { status: 'failed', reason: confirmed ? 'item_still_present' : 'no_confirm_dialog' };
}
"""


async def _dismiss_popups(cdp: Any, timeout: float = 1.0) -> None:
    await _dismiss_popups_base(
        cdp, _DISMISS_POPUPS_JS, timeout=timeout, log=logger, log_prefix="Copilot chat_pruner",
    )


async def prune_old_owned_chats(
    cdp: Any,
    state_dir: Path,
    port: int,
    *,
    keep: int = DEFAULT_MAX_OWNED_CHATS,
    max_delete_per_turn: int = DEFAULT_MAX_DELETE_PER_TURN,
    exclude_chat_id: str = "",
    timeout_s: float = 12.0,
) -> dict[str, Any]:
    path = _path(state_dir, port)

    def _build_expr(cid: str) -> str | None:
        with _LOCK:
            records = _records(path)
            if cid not in list(records)[max(0, keep):]:
                return None
            target = records[cid]
        return f"({_DELETE})({json.dumps(target)})"

    return await prune_old_owned_chats_base(
        cdp,
        state_dir,
        port,
        keep=keep,
        max_delete_per_turn=max_delete_per_turn,
        exclude_chat_id=exclude_chat_id,
        timeout_s=timeout_s,
        min_timeout_s=1.0,
        cap_limit_to_default=True,
        include_recorded_key=False,
        candidates_fn=get_prune_candidates,
        remove_fn=remove_owned_chats,
        ensure_sidebar_js=_ENSURE_SIDEBAR_JS,
        dismiss_popups_fn=_dismiss_popups,
        build_delete_expr_fn=_build_expr,
        sidebar_budget_cap=4.0,
        delete_budget_cap=6.0,
        min_eval_budget=0.3,
        min_remaining_s=0.3,
        reject_sidebar_empty=False,
        dismiss_on_sidebar_opened_fail=True,
        already_gone_counts_as_action=False,
        parse_eval_fn=_parse_delete_eval,
        log=logger,
        log_prefix="Copilot chat_pruner",
        warn_on_errors=True,
    )
