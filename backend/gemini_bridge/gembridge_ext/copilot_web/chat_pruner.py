"""Best-effort cleanup of bridge-created Copilot conversations."""
from __future__ import annotations

import json
import logging
from pathlib import Path
import re
import threading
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


# Only follow the exact sidebar link's own menu. Never click a global Delete button.
_DELETE = r"""
async (target) => {
  const visible = e => e && e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden';
  const all = (root, selector) => [...root.querySelectorAll(selector)].filter(visible);
  const label = e => (e.ariaLabel || e.title || e.innerText || '').trim();
  const path = u => u.pathname.replace(/\/$/, '');
  const url = new URL(target), start = location.href;
  const matches = a => a.origin === url.origin && path(a) === path(url);
  const dialogSel = '[role=dialog],[role=alertdialog],dialog[open]';
  if (location.origin !== url.origin || matches(location) || all(document, dialogSel+', [role=menu]').length) return false;
  const navLinks = () => all(document,'nav a[href],aside a[href],[role=navigation] a[href],[data-testid*=sidebar] a[href]');
  const chatLinks = () => navLinks().filter(a => /\/(?:chat\/conversation|chats)\/[A-Za-z0-9_-]+\/?$/.test(path(a)));
  const links = () => navLinks().filter(matches);
  const found = links();
  if (found.length === 0) return chatLinks().length > 0 ? 'already_gone' : false;
  if (found.length !== 1) return false;
  const a = found[0], row = a.closest('li,[role=listitem],[role=treeitem],[data-testid*=chat-item]') || a.parentElement;
  if (row.querySelectorAll('a[href]').length !== 1 || row.querySelector('[aria-current=page],[data-pinned=true]')) return false;
  const more = all(row,'button,[role=button]').filter(b => b.getAttribute('aria-haspopup') === 'menu' ||
    /more|options|更多|其他操作/i.test(label(b)));
  if (more.length !== 1) return false;
  const wait = () => new Promise(r => setTimeout(r, 200));
  const dismiss = () => {
    try { document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', code: 'Escape', bubbles: true})); } catch (_) {}
  };
  const button = more[0], parent = row.parentElement;
  button.click();
  await wait();
  const menu = document.getElementById(button.getAttribute('aria-controls')) ||
    all(document,'[role=menu]').find(m => button.id && m.getAttribute('aria-labelledby') === button.id) ||
    row.querySelector('[role=menu]');
  if (!visible(menu) || !menu.matches('[role=menu]') || !matches(a) ||
      !row.contains(a) || !row.contains(button) || location.href !== start) { dismiss(); return false; }
  const deletes = root => all(root,'[role=menuitem],button,[role=button]').filter(b =>
    /^(delete( chat| conversation)?|删除(聊天|对话)?)$/i.test(label(b)));
  const items = deletes(menu);
  if (items.length !== 1) { dismiss(); return false; }
  items[0].click();
  await wait();
  const dialogs = all(document, dialogSel);
  if (dialogs.length) {
    if (dialogs.length !== 1 || location.href !== start || !matches(a)) { dismiss(); return false; }
    const confirm = deletes(dialogs[0]);
    if (confirm.length !== 1) { dismiss(); return false; }
    confirm[0].click();
  }
  await wait();
  return location.href === start && visible(parent) && !links().length && !all(document, dialogSel).length;
}
"""


async def prune_old_owned_chats(cdp, state_dir: Path, port: int, *, keep: int = DEFAULT_MAX_OWNED_CHATS,
                                max_delete_per_turn: int = DEFAULT_MAX_DELETE_PER_TURN,
                                exclude_chat_id: str = "") -> dict:
    deleted = []
    try:
        path = _path(state_dir, port)
        limit = max(0, min(max_delete_per_turn, DEFAULT_MAX_DELETE_PER_TURN))
        candidates = get_prune_candidates(state_dir, port, keep=keep, exclude_chat_id=exclude_chat_id)
        for cid in candidates:
            if len(deleted) >= limit:
                break
            with _LOCK:
                records = _records(path)
                if cid not in list(records)[max(0, keep):]:
                    continue
                target = records[cid]
            eval_res = await cdp.eval(f"({_DELETE})({json.dumps(target)})", timeout=4.0)
            if eval_res == "already_gone":
                with _LOCK:
                    records = _records(path)
                    if records.get(cid) == target:
                        records.pop(cid)
                        _save(path, records)
                continue
            if eval_res is not True:
                break
            with _LOCK:
                records = _records(path)
                if records.get(cid) == target:
                    records.pop(cid)
                    _save(path, records)
            deleted.append(cid)
    except Exception as exc:
        logger.debug("Copilot chat cleanup failed on port %s: %s", port, exc)
    return {"deleted": deleted}
