"""Asyncio Chrome DevTools Protocol (CDP) client & persistent per-tab session pool.

Strictly loopback-only (127.0.0.1 / localhost / ::1). Uses `httpx` (with
`trust_env=False` so system proxies never hijack local CDP) for HTTP discovery
endpoints and `websockets` (with `proxy=None`) for persistent CDP WebSocket
sessions without enabling intrusive inspector domains (no Runtime.enable /
Page.enable / Emulation.setDeviceMetricsOverride).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import uuid
from typing import Any, Callable
from urllib.parse import quote, urlparse

import httpx
import websockets
from websockets.exceptions import ConnectionClosed

logger = logging.getLogger(__name__)

CDP_HOST = "127.0.0.1"
DEFAULT_CDP_PORT = int(os.environ.get("GEMINI_CDP_PORT") or 9222)
_MAX_WS_SIZE = 32 * 1024 * 1024  # 32 MiB for large replies / image payloads
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_ALLOWED_GEMINI_HOSTS = frozenset({"gemini.google.com"})


class CdpError(RuntimeError):
    """Raised when a CDP HTTP or WebSocket operation fails."""


def cdp_base_url(port: int = DEFAULT_CDP_PORT) -> str:
    return f"http://{CDP_HOST}:{int(port)}"


def _validate_loopback_ws_url(ws_url: str) -> str:
    if not ws_url or not isinstance(ws_url, str):
        raise CdpError("Missing webSocketDebuggerUrl for CDP session")
    parsed = urlparse(ws_url)
    if parsed.scheme not in ("ws", "wss"):
        raise CdpError(f"Unsupported CDP WebSocket scheme: {parsed.scheme!r}")
    host = (parsed.hostname or "").lower()
    if host not in _LOOPBACK_HOSTS:
        raise CdpError(f"Refusing non-loopback CDP WebSocket host: {host!r}")
    return ws_url


_NON_CHAT_PATH_PREFIXES = (
    "/usage",
    "/settings",
    "/extensions",
    "/updates",
    "/faq",
    "/subscriptions",
    "/saved-info",
    "/scheduled",
    "/library",
)


def is_gemini_page_url(url: str) -> bool:
    """Strictly verify HTTPS scheme and exact allowed Gemini hostname."""
    if not url or not isinstance(url, str):
        return False
    parsed = urlparse(url)
    return parsed.scheme == "https" and (parsed.hostname or "").lower() in _ALLOWED_GEMINI_HOSTS


def _normalized_gemini_path(url: str) -> str:
    path = (urlparse(url).path or "/").rstrip("/").lower()
    parts = [p for p in path.split("/") if p]
    if len(parts) >= 2 and parts[0] == "u" and parts[1].isdigit():
        return "/" + "/".join(parts[2:])
    return path or "/"


def is_gemini_chat_url(url: str) -> bool:
    """Verify URL is an interactive Gemini chat page (excluding /usage, /settings, etc.)."""
    if not is_gemini_page_url(url):
        return False
    path = _normalized_gemini_path(url)
    for prefix in _NON_CHAT_PATH_PREFIXES:
        if path == prefix or path.startswith(prefix + "/"):
            return False
    return True


def is_gemini_usage_url(url: str) -> bool:
    """Verify URL is a Gemini Web /usage page (including /u/<n>/usage)."""
    if not is_gemini_page_url(url):
        return False
    path = _normalized_gemini_path(url)
    return path == "/usage" or path.startswith("/usage/")


async def get_cdp_version(port: int = DEFAULT_CDP_PORT, *, timeout: float = 3.0) -> dict[str, Any]:
    url = f"{cdp_base_url(port)}/json/version"
    async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
        res = await client.get(url)
        if res.status_code != 200:
            raise CdpError(f"CDP /json/version HTTP {res.status_code}")
        data = res.json()
        return data if isinstance(data, dict) else {}


async def list_targets(port: int = DEFAULT_CDP_PORT, *, timeout: float = 3.0) -> list[dict[str, Any]]:
    url = f"{cdp_base_url(port)}/json/list"
    async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
        res = await client.get(url)
        if res.status_code != 200:
            raise CdpError(f"CDP /json/list HTTP {res.status_code}")
        data = res.json()
        return data if isinstance(data, list) else []


async def list_gemini_tabs(port: int = DEFAULT_CDP_PORT, *, timeout: float = 3.0) -> list[dict[str, Any]]:
    targets = await list_targets(port, timeout=timeout)
    out: list[dict[str, Any]] = []
    for t in targets:
        if t.get("type") != "page":
            continue
        t_url = str(t.get("url") or "")
        ws_url = str(t.get("webSocketDebuggerUrl") or "")
        if is_gemini_chat_url(t_url) and ws_url:
            out.append({
                "id": str(t.get("id") or ""),
                "title": str(t.get("title") or ""),
                "url": t_url,
                "wsUrl": ws_url,
            })
    return out


async def create_tab(
    url: str,
    port: int = DEFAULT_CDP_PORT,
    *,
    background: bool | None = None,
    timeout: float = 5.0,
) -> dict[str, Any]:
    if background is None:
        background = os.environ.get("GEMINI_WEB_FOREGROUND") != "1"

    async def _try_browser_target() -> dict[str, Any] | None:
        version = await get_cdp_version(port, timeout=timeout)
        browser_ws = version.get("webSocketDebuggerUrl")
        if not browser_ws:
            return None
        sess = CdpSession(str(browser_ws))
        try:
            await sess.connect(timeout=timeout)
            params: dict[str, Any] = {"url": url}
            if background:
                params["background"] = True
            res = await sess.send("Target.createTarget", params, timeout=timeout)
            target_id = str(res.get("targetId") or "")
            if not target_id:
                return None
            logger.info("cdp_tab_created tab_id=%s url=%s port=%s source=Target.createTarget", target_id, url, port)
            for t in await list_targets(port, timeout=timeout):
                if str(t.get("id") or "") == target_id:
                    return t
            return {
                "id": target_id,
                "type": "page",
                "title": "",
                "url": url,
                "webSocketDebuggerUrl": f"ws://{CDP_HOST}:{int(port)}/devtools/page/{target_id}",
            }
        finally:
            await sess.close()

    if background:
        last_err: Exception | None = None
        for attempt in range(2):
            try:
                created = await _try_browser_target()
                if created:
                    return created
            except Exception as exc:
                last_err = exc
            if attempt == 0:
                await asyncio.sleep(0.2)
        detail = f": {last_err}" if last_err else ""
        raise CdpError(f"Failed to create background CDP tab for {url} on port {port}{detail}")

    endpoint = f"{cdp_base_url(port)}/json/new?{quote(url, safe='')}"
    async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
        res = await client.put(endpoint)
        if res.status_code == 405:
            res = await client.get(endpoint)
        if res.status_code == 200:
            data = res.json()
            if isinstance(data, dict):
                logger.info("cdp_tab_created tab_id=%s url=%s port=%s source=json_new", data.get("id"), url, port)
                return data

    fallback = await _try_browser_target()
    if fallback:
        return fallback
    raise CdpError(f"Failed to create CDP tab for {url} on port {port}")


async def close_tab(target_id: str, port: int = DEFAULT_CDP_PORT, *, timeout: float = 3.0) -> bool:
    url = f"{cdp_base_url(port)}/json/close/{quote(target_id, safe='')}"
    async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
        res = await client.get(url)
        return res.status_code == 200


class CdpSession:
    """Async CDP WebSocket session with generation-safe lifecycle and script dedup."""

    def __init__(self, ws_url: str) -> None:
        self.ws_url = _validate_loopback_ws_url(ws_url)
        self._ws: Any = None
        self._gen = 0
        self._next_id = 1
        self._pending: dict[int, tuple[int, asyncio.Future[dict[str, Any]]]] = {}
        self._reader_task: asyncio.Task[None] | None = None
        self._event_handlers: dict[str, list[Callable[[dict[str, Any]], Any]]] = {}
        self._event_tasks: set[asyncio.Task[Any]] = set()
        # key -> (gen, sha256, identifier)
        self._installed_scripts: dict[str, tuple[int, str, str]] = {}
        self._lifecycle_lock = asyncio.Lock()
        self._script_lock = asyncio.Lock()
        self._closed = False

    @property
    def is_connected(self) -> bool:
        if self._closed or self._ws is None:
            return False
        if self._reader_task is not None and self._reader_task.done():
            return False
        state = getattr(self._ws, "state", None)
        if state is not None and getattr(state, "name", "") not in ("", "OPEN"):
            return False
        return True

    async def connect(self, timeout: float = 8.0) -> "CdpSession":
        async with self._lifecycle_lock:
            if self.is_connected:
                return self
            await self._teardown_locked(CdpError("CDP session reconnecting"))
            self._closed = False
            try:
                ws = await asyncio.wait_for(
                    websockets.connect(
                        self.ws_url,
                        max_size=_MAX_WS_SIZE,
                        ping_interval=20,
                        ping_timeout=20,
                        close_timeout=3,
                        proxy=None,
                    ),
                    timeout=timeout,
                )
            except Exception as exc:
                self._closed = True
                raise CdpError(f"CDP WebSocket connect failed ({self.ws_url}): {exc}") from exc
            self._gen += 1
            gen = self._gen
            self._ws = ws
            self._installed_scripts.clear()
            self._reader_task = asyncio.create_task(self._read_loop(ws, gen))
            return self

    def on_event(self, method: str, handler: Callable[[dict[str, Any]], Any]) -> None:
        self._event_handlers.setdefault(method, []).append(handler)

    def off_event(self, method: str, handler: Callable[[dict[str, Any]], Any]) -> None:
        handlers = self._event_handlers.get(method)
        if not handlers:
            return
        try:
            handlers.remove(handler)
        except ValueError:
            pass
        if not handlers:
            self._event_handlers.pop(method, None)

    async def _read_loop(self, ws: Any, gen: int) -> None:
        err: Exception = CdpError("CDP WebSocket closed")
        try:
            async for raw in ws:
                try:
                    msg = json.loads(raw if isinstance(raw, str) else raw.decode("utf-8", errors="replace"))
                except Exception:
                    continue
                if not isinstance(msg, dict):
                    continue
                msg_id = msg.get("id")
                if msg_id is not None:
                    entry = self._pending.pop(int(msg_id), None)
                    if entry is not None:
                        entry_gen, fut = entry
                        if entry_gen == gen and not fut.done():
                            if "error" in msg and msg["error"]:
                                e = msg["error"]
                                detail = e.get("message") if isinstance(e, dict) else str(e)
                                fut.set_exception(CdpError(f"CDP error: {detail}"))
                            else:
                                fut.set_result(msg.get("result") or {})
                elif "method" in msg:
                    handlers = self._event_handlers.get(str(msg["method"])) or []
                    params = msg.get("params") or {}
                    for h in list(handlers):
                        try:
                            res = h(params)
                            if asyncio.iscoroutine(res):
                                task = asyncio.create_task(res)
                                self._event_tasks.add(task)
                                task.add_done_callback(self._event_tasks.discard)
                        except Exception:
                            pass
        except ConnectionClosed as exc:
            err = CdpError(f"CDP WebSocket closed: {exc}")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            err = CdpError(f"CDP WebSocket read error: {exc}")
        finally:
            self._fail_pending_for_gen(gen, err)

    def _fail_pending_for_gen(self, gen: int, err: Exception) -> None:
        to_fail: list[tuple[int, asyncio.Future[dict[str, Any]]]] = []
        for mid, (entry_gen, fut) in list(self._pending.items()):
            if entry_gen == gen:
                self._pending.pop(mid, None)
                to_fail.append((mid, fut))
        for _, fut in to_fail:
            if not fut.done():
                fut.set_exception(err)

    def fail_pending(self, err: Exception) -> None:
        self._fail_pending_for_gen(self._gen, err)

    async def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | None = 15.0,
    ) -> dict[str, Any]:
        if not self.is_connected:
            raise CdpError("CDP WebSocket is not connected")
        ws = self._ws
        gen = self._gen
        msg_id = self._next_id
        self._next_id += 1
        # Serialize BEFORE registering pending future so serialization errors never leak pending entries.
        payload = json.dumps({"id": msg_id, "method": method, "params": params or {}}, ensure_ascii=False)
        loop = asyncio.get_running_loop()
        has_timeout = timeout is not None and float(timeout) > 0.0
        deadline = (loop.time() + max(0.05, float(timeout))) if has_timeout else None
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending[msg_id] = (gen, fut)
        try:
            if deadline is not None:
                rem = max(0.01, deadline - loop.time())
                await asyncio.wait_for(ws.send(payload), timeout=rem)
                rem = max(0.01, deadline - loop.time())
                return await asyncio.wait_for(fut, timeout=rem)
            await ws.send(payload)
            return await fut
        except asyncio.TimeoutError as exc:
            raise CdpError(f"CDP {method} timed out after {float(timeout or 0.0):.1f}s") from exc
        except (ConnectionClosed, OSError) as exc:
            raise CdpError(f"CDP {method} send error: {exc}") from exc
        finally:
            self._pending.pop(msg_id, None)
            if fut.done() and not fut.cancelled():
                fut.exception()

    async def eval(
        self,
        expression: str,
        *,
        await_promise: bool = True,
        timeout: float | None = 15.0,
        user_gesture: bool = False,
    ) -> Any:
        res = await self.send(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": bool(await_promise),
                "userGesture": bool(user_gesture),
            },
            timeout=timeout,
        )
        exc_details = res.get("exceptionDetails")
        if exc_details:
            exc_obj = exc_details.get("exception") if isinstance(exc_details, dict) else None
            desc = (
                (exc_obj.get("description") if isinstance(exc_obj, dict) else None)
                or (exc_details.get("text") if isinstance(exc_details, dict) else None)
                or "Runtime evaluation exception"
            )
            raise CdpError(f"Page eval error: {desc}")
        result = res.get("result")
        return result.get("value") if isinstance(result, dict) else None

    async def set_file_input_files(
        self,
        selector: str,
        files: list[str],
        *,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        obj_group = f"lp_upload_{uuid.uuid4().hex[:12]}"
        obj_id: str | None = None
        try:
            eval_res = await self.send(
                "Runtime.evaluate",
                {
                    "expression": f"document.querySelector({json.dumps(selector)})",
                    "returnByValue": False,
                    "objectGroup": obj_group,
                },
                timeout=timeout,
            )
            exc_details = eval_res.get("exceptionDetails")
            if exc_details:
                raise CdpError(f"Invalid file input selector {selector!r}")
            obj_id = (eval_res.get("result") or {}).get("objectId")
            if not obj_id:
                return {"ok": False, "reason": "input_not_found"}
            await self.send(
                "DOM.setFileInputFiles",
                {"objectId": obj_id, "files": [str(f) for f in files]},
                timeout=timeout,
            )
            return {"ok": True}
        finally:
            if obj_id:
                try:
                    await self.send("Runtime.releaseObject", {"objectId": obj_id}, timeout=3.0)
                except Exception:
                    pass
            else:
                try:
                    if self.is_connected:
                        await self.send("Runtime.releaseObjectGroup", {"objectGroup": obj_group}, timeout=2.0)
                except Exception:
                    pass

    async def install_script_once(
        self,
        key: str,
        source: str,
        *,
        timeout: float = 5.0,
    ) -> str:
        """Register Page.addScriptToEvaluateOnNewDocument at most once per (gen, key, digest)."""
        async with self._script_lock:
            if not self.is_connected:
                raise CdpError("CDP WebSocket is not connected")
            gen = self._gen
            digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
            prev = self._installed_scripts.get(key)
            if prev and prev[0] == gen and prev[1] == digest:
                return prev[2]
            if prev and prev[0] == gen and prev[2]:
                await self.send(
                    "Page.removeScriptToEvaluateOnNewDocument",
                    {"identifier": prev[2]},
                    timeout=3.0,
                )
                # Invalidate immediately so a subsequent add failure never leaves a stale hit.
                self._installed_scripts.pop(key, None)
            reg = await self.send(
                "Page.addScriptToEvaluateOnNewDocument",
                {"source": source},
                timeout=timeout,
            )
            identifier = str(reg.get("identifier") or "")
            if not identifier:
                raise CdpError("Page.addScriptToEvaluateOnNewDocument returned empty identifier")
            self._installed_scripts[key] = (gen, digest, identifier)
            return identifier

    async def _teardown_locked(self, reason: Exception) -> None:
        ws = self._ws
        task = self._reader_task
        gen = self._gen
        event_tasks = list(self._event_tasks)
        self._ws = None
        self._reader_task = None
        self._event_tasks.clear()
        self._fail_pending_for_gen(gen, reason)
        try:
            for et in event_tasks:
                if not et.done():
                    et.cancel()
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    # Only suppress the reader task's own cancellation; re-raise if caller was cancelled.
                    cur = asyncio.current_task()
                    if cur is not None and cur.cancelling() > 0:
                        raise
                except Exception:
                    pass
            if ws is not None:
                try:
                    await ws.close()
                except Exception:
                    pass
        finally:
            self._installed_scripts.clear()

    async def close(self) -> None:
        async with self._lifecycle_lock:
            self._closed = True
            await self._teardown_locked(CdpError("CDP session closed"))


class CdpSessionPool:
    """Reuses one persistent CdpSession per tab_id with per-tab locking."""

    def __init__(self) -> None:
        self._sessions: dict[str, CdpSession] = {}
        self._tab_locks: dict[str, asyncio.Lock] = {}
        self._dict_lock = asyncio.Lock()

    async def _get_tab_lock(self, tab_id: str) -> asyncio.Lock:
        async with self._dict_lock:
            lock = self._tab_locks.get(tab_id)
            if lock is None:
                lock = asyncio.Lock()
                self._tab_locks[tab_id] = lock
            return lock

    async def acquire(self, tab_id: str, ws_url: str, *, timeout: float = 8.0) -> CdpSession:
        tab_lock = await self._get_tab_lock(tab_id)
        async with tab_lock:
            existing = self._sessions.get(tab_id)
            if existing is not None:
                if existing.ws_url == ws_url and existing.is_connected:
                    return existing
                self._sessions.pop(tab_id, None)
                await existing.close()
            sess = CdpSession(ws_url)
            await sess.connect(timeout=timeout)
            self._sessions[tab_id] = sess
            return sess

    async def close_tab(self, tab_id: str) -> None:
        tab_lock = await self._get_tab_lock(tab_id)
        async with tab_lock:
            sess = self._sessions.pop(tab_id, None)
            if sess is not None:
                await sess.close()

    async def close_all(self) -> None:
        async with self._dict_lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
            self._tab_locks.clear()
        if sessions:
            await asyncio.gather(*(s.close() for s in sessions), return_exceptions=True)
