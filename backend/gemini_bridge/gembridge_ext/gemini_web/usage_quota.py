"""Low-frequency CDP reader for Gemini Web official usage quota page (/usage)."""
from __future__ import annotations

import asyncio
import re
import weakref
from time import monotonic
from typing import Any

from .cdp_client import (
    DEFAULT_CDP_PORT,
    CdpError,
    CdpSession,
    close_tab,
    create_tab,
    get_cdp_version,
    is_gemini_usage_url,
    list_targets,
)

USAGE_URL = "https://gemini.google.com/usage"
_ACTIVE_TEMP_TABS: set[str] = set()
_PORT_LOCKS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[int, asyncio.Lock]]" = (
    weakref.WeakKeyDictionary()
)


def _get_port_lock(port: int) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    per_loop = _PORT_LOCKS.setdefault(loop, {})
    lock = per_loop.get(port)
    if lock is None:
        lock = asyncio.Lock()
        per_loop[port] = lock
    return lock

_USED_PCT_RE = re.compile(
    r"(?:已使用|已用|used)\s*(\d{1,3})\s*%|(\d{1,3})\s*%\s*(?:used|已使用|已用)",
    re.IGNORECASE,
)
_RESET_RE = re.compile(
    r"(?:重置时间|重置于|Resets?\s*(?:at|on|in)?)\s*[：:]?\s*([^\n]+)",
    re.IGNORECASE,
)
_SHORT_HEADER_RE = re.compile(r"^(?:当前用量|current\s+usage)$", re.IGNORECASE)
_WEEKLY_HEADER_RE = re.compile(r"^(?:每周限额|weekly\s+limit)$", re.IGNORECASE)
_STOP_SECTION_RE = re.compile(
    r"^(?:用量设置|额外用量|使用\s*AI\s*Ultra|升级|usage\s+settings|extra\s+usage|upgrade)",
    re.IGNORECASE,
)
_LOGIN_HINT_RE = re.compile(
    r"(?:登录\s*Google|Sign\s+in\s+to\s+Google|accounts\.google\.com)",
    re.IGNORECASE,
)


def _extract_slot(lines: list[str]) -> dict[str, Any] | None:
    used: int | None = None
    resets_at = ""
    for line in lines:
        if used is None:
            m_pct = _USED_PCT_RE.search(line)
            if m_pct:
                raw_num = m_pct.group(1) or m_pct.group(2)
                if raw_num is not None:
                    used = max(0, min(100, int(raw_num)))
        if not resets_at:
            m_rst = _RESET_RE.search(line)
            if m_rst:
                resets_at = m_rst.group(1).strip()
    if used is None:
        return None
    out: dict[str, Any] = {"remaining": max(0, min(100, 100 - used)), "used": used}
    if resets_at:
        out["resetsAt"] = resets_at
    return out


def parse_usage_page_text(text: str) -> dict[str, Any]:
    """Parse Gemini Web /usage innerText into structured web5h / web7d slots."""
    raw = str(text or "")
    if not raw.strip():
        return {"ok": False, "error": "用量页面内容为空"}
    if _LOGIN_HINT_RE.search(raw) and "用量限额" not in raw and "Usage limits" not in raw:
        return {"ok": False, "error": "Gemini Web 需要登录"}

    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    short_idx = next((i for i, ln in enumerate(lines) if _SHORT_HEADER_RE.match(ln)), -1)
    weekly_idx = next((i for i, ln in enumerate(lines) if _WEEKLY_HEADER_RE.match(ln)), -1)

    def _slice_section(start_idx: int, next_idx: int) -> list[str]:
        if start_idx < 0:
            return []
        end = next_idx if next_idx > start_idx else len(lines)
        chunk: list[str] = []
        for ln in lines[start_idx + 1 : end]:
            if _STOP_SECTION_RE.match(ln):
                break
            chunk.append(ln)
            if len(chunk) >= 8:
                break
        return chunk

    short_slot = _extract_slot(_slice_section(short_idx, weekly_idx))
    weekly_slot = _extract_slot(_slice_section(weekly_idx, -1))

    if short_slot is None and weekly_slot is None:
        return {"ok": False, "error": "未在用量页解析到额度数据"}

    return {
        "ok": True,
        "web5h": short_slot,
        "web7d": weekly_slot,
        "error": "",
    }


async def _is_cdp_ready(port: int) -> bool:
    try:
        await get_cdp_version(port, timeout=1.5)
        return True
    except Exception:
        return False


async def _poll_usage_session(
    cdp: CdpSession, *, reload_first: bool, timeout_s: float,
) -> dict[str, Any]:
    if reload_first:
        await cdp.send("Page.reload", {"ignoreCache": False}, timeout=5.0)
        await asyncio.sleep(1.5)

    deadline = monotonic() + max(4.0, float(timeout_s))
    last_parsed: dict[str, Any] = {"ok": False, "error": "等待用量页加载超时"}
    while monotonic() < deadline:
        text = await cdp.eval("document.body ? document.body.innerText : ''", timeout=4.0)
        if isinstance(text, str) and text.strip():
            parsed = parse_usage_page_text(text)
            if parsed.get("ok"):
                return parsed
            last_parsed = parsed
            if "需要登录" in str(parsed.get("error") or ""):
                return parsed
        await asyncio.sleep(0.75)
    return last_parsed


async def fetch_gemini_web_quota(
    *,
    port: int = DEFAULT_CDP_PORT,
    force_reload: bool = True,
    timeout_s: float = 12.0,
    auto_launch: bool = False,
    use_host_channel: bool | None = None,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Read Gemini Web /usage quota over local Chrome CDP; 9223 routes via HostChromeChannel."""
    from ..multi_engine.common import DEFAULT_GEMINI_WEB2_PORT

    web2_port = int((cfg or {}).get("geminiWeb2Port") or DEFAULT_GEMINI_WEB2_PORT)
    via_host = use_host_channel if use_host_channel is not None else (int(port) == web2_port or bool(auto_launch))
    if via_host:
        from .host_channel import get_host_channel

        channel = get_host_channel(int(port))
        try:
            return await channel.run_with_usage_tab(
                USAGE_URL,
                lambda cdp: _poll_usage_session(cdp, reload_first=False, timeout_s=timeout_s),
                cfg=cfg,
                auto_launch=bool(auto_launch),
                timeout_s=timeout_s,
            )
        except (CdpError, Exception) as exc:
            msg = str(exc)
            if "未运行" in msg or "未获取到" in msg:
                return {"ok": False, "error": msg}
            return {"ok": False, "error": f"读取 Gemini Web 额度失败: {exc}"}

    async with _get_port_lock(int(port)):
        if not await _is_cdp_ready(port):
            return {"ok": False, "error": "Gemini Web Chrome 未运行"}

        targets = await list_targets(port, timeout=3.0)
        usage_tab = next(
            (
                t for t in targets
                if t.get("type") == "page"
                and str(t.get("id") or "") not in _ACTIVE_TEMP_TABS
                and is_gemini_usage_url(str(t.get("url") or ""))
                and t.get("webSocketDebuggerUrl")
            ),
            None,
        )

        created_tab_id = ""
        if usage_tab is None:
            try:
                usage_tab = await create_tab(USAGE_URL, port=port, background=True, timeout=5.0)
                created_tab_id = str(usage_tab.get("id") or "")
                if created_tab_id:
                    _ACTIVE_TEMP_TABS.add(created_tab_id)
            except Exception as exc:
                return {"ok": False, "error": f"打开用量页失败: {exc}"}

        ws_url = str(usage_tab.get("webSocketDebuggerUrl") or "")
        if not ws_url:
            if created_tab_id:
                _ACTIVE_TEMP_TABS.discard(created_tab_id)
                await close_tab(created_tab_id, port=port)
            return {"ok": False, "error": "未获取到用量页 CDP 连接地址"}

        cdp = CdpSession(ws_url)
        try:
            await cdp.connect(timeout=5.0)
            return await _poll_usage_session(
                cdp, reload_first=bool(not created_tab_id and force_reload), timeout_s=timeout_s,
            )
        except (CdpError, Exception) as exc:
            return {"ok": False, "error": f"读取 Gemini Web 额度失败: {exc}"}
        finally:
            try:
                await cdp.close()
            except Exception:
                pass
            if created_tab_id:
                _ACTIVE_TEMP_TABS.discard(created_tab_id)
                try:
                    await close_tab(created_tab_id, port=port)
                except Exception:
                    pass
