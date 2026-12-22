"""Best-effort cleanup of bridge-created Copilot conversations."""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
import re
import threading
import time
from typing import Any
from urllib.parse import urlsplit

from ...settings import read_json, write_json

logger = logging.getLogger(__name__)

DEFAULT_MAX_OWNED_CHATS = 5
DEFAULT_MAX_DELETE_PER_TURN = 2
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
    return Path(state_dir) / f"copilot_web_owned_chats_{int(port)}.json"


def _records(path: Path) -> dict[str, str]:
    raw = read_json(path, {})
    if not isinstance(raw, dict) or not isinstance(raw.get("chats"), list):
        return {}
    return {cid: url for url in raw["chats"] if (cid := extract_copilot_chat_id(url))}


def _save(path: Path, records: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, {"chats": list(records.values())[:200]})


def record_owned_chat(state_dir: Path, port: int, url: str, *, create_if_missing: bool = True) -> str | None:
    cid = extract_copilot_chat_id(url)
    if not cid:
        return None
    path = _path(state_dir, port)
    with _LOCK:
        records = _records(path)
        if cid not in records and not create_if_missing:
            return None
        if cid in records and urlsplit(records[cid]).hostname != urlsplit(url).hostname:
            return None
        records.pop(cid, None)
        _save(path, {cid: urlsplit(url)._replace(query="", fragment="").geturl(), **records})
    return cid


def get_prune_candidates(state_dir: Path, port: int, *, keep: int = DEFAULT_MAX_OWNED_CHATS,
                         exclude_chat_id: str = "") -> list[str]:
    with _LOCK:
        ids = list(_records(_path(state_dir, port)))
    return [cid for cid in reversed(ids[max(0, keep):]) if cid != exclude_chat_id]


def remove_owned_chats(state_dir: Path, port: int, chat_ids: list[str]) -> None:
    drop = {str(cid or "").strip() for cid in chat_ids if str(cid or "").strip()}
    if not drop:
        return
    path = _path(state_dir, port)
    with _LOCK:
        records = _records(path)
        kept = {cid: url for cid, url in records.items() if cid not in drop}
        if len(kept) != len(records):
            _save(path, kept)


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
                logger.debug("Copilot chat_pruner escape send failed: %s", exc)
    try:
        await asyncio.wait_for(cdp.eval(_DISMISS_POPUPS_JS, timeout=timeout), timeout=timeout)
    except Exception as exc:
        logger.debug("Copilot chat_pruner escape eval failed: %s", exc)


async def _eval_with_budget(cdp: Any, expr: str, remaining_s: float) -> Any:
    budget = max(0.3, float(remaining_s))
    return await asyncio.wait_for(cdp.eval(expr, timeout=budget), timeout=budget)


def _parse_delete_eval(eval_res: Any) -> tuple[str, str]:
    if eval_res is True:
        return "deleted", ""
    if eval_res == "already_gone":
        return "already_gone", ""
    if isinstance(eval_res, dict):
        return str(eval_res.get("status") or "failed"), str(eval_res.get("reason") or "")
    return "failed", "unexpected_eval_result"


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
    summary: dict[str, Any] = {
        "candidates": [],
        "deleted": [],
        "already_gone": [],
        "skipped_pinned": [],
        "failed": [],
    }
    try:
        path = _path(state_dir, port)
        limit = max(0, min(int(max_delete_per_turn), DEFAULT_MAX_DELETE_PER_TURN))
        if limit == 0 or cdp is None:
            return summary
        candidates = get_prune_candidates(state_dir, port, keep=keep, exclude_chat_id=exclude_chat_id)
        if not candidates:
            return summary

        deadline = time.monotonic() + max(1.0, float(timeout_s))
        try:
            sb = await _eval_with_budget(cdp, _ENSURE_SIDEBAR_JS, min(4.0, deadline - time.monotonic()))
        except Exception as exc:
            logger.warning("Copilot chat_pruner ensure sidebar failed on port %s: %s", port, exc)
            return summary
        if not isinstance(sb, dict) or not sb.get("ok"):
            logger.info("Copilot chat_pruner sidebar not ready on port %s: %s", port, sb)
            if isinstance(sb, dict) and sb.get("opened"):
                await _dismiss_popups(cdp, timeout=min(1.0, max(0.2, deadline - time.monotonic())))
            return summary

        to_remove: list[str] = []
        actions_taken = 0
        try:
            for cid in candidates:
                if actions_taken >= limit:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0.3:
                    summary["failed"].append(cid)
                    break
                with _LOCK:
                    records = _records(path)
                    if cid not in list(records)[max(0, keep):]:
                        continue
                    target = records[cid]
                summary["candidates"].append(cid)
                try:
                    eval_res = await _eval_with_budget(cdp, f"({_DELETE})({json.dumps(target)})", min(6.0, remaining))
                    status, reason = _parse_delete_eval(eval_res)
                except Exception as exc:
                    status, reason = "failed", str(exc)
                if status == "deleted":
                    summary["deleted"].append(cid)
                    to_remove.append(cid)
                    actions_taken += 1
                elif status == "already_gone":
                    summary["already_gone"].append(cid)
                    to_remove.append(cid)
                elif status == "pinned":
                    summary["skipped_pinned"].append(cid)
                    to_remove.append(cid)
                else:
                    logger.warning("Copilot chat_pruner failed to delete %s on port %s: %s", cid, port, reason)
                    summary["failed"].append(cid)
                    actions_taken += 1
                    await _dismiss_popups(cdp, timeout=min(1.0, max(0.2, deadline - time.monotonic())))
        finally:
            if to_remove:
                remove_owned_chats(state_dir, port, to_remove)
    except Exception as exc:
        logger.warning("Copilot chat cleanup failed on port %s: %s", port, exc)
    return summary
