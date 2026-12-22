"""Cloudflare Tunnel freeze/dead-link log watchdog and hot-reconnect loop."""
from __future__ import annotations

import inspect
import re
import sys
import threading
import time
from typing import Callable

_MAX_BUFFER_BYTES = 16384

_DEAD_RULES: tuple[tuple[re.Pattern[str], int], ...] = (
    (re.compile(r"dial tcp 198\.18\.\d+\.\d+:\d+:.*timeout", re.IGNORECASE), 2),
    (re.compile(r"there are no free edge addresses left", re.IGNORECASE), 3),
    (re.compile(r"Unable to establish connection with Cloudflare edge", re.IGNORECASE), 1),
    (re.compile(r"dial tcp [^:\s]+:7844:\s*i/o timeout", re.IGNORECASE), 1),
)
_HEALTHY_RE = re.compile(r"Registered tunnel connection", re.IGNORECASE)
_IGNORE_RE = re.compile(r"context canceled", re.IGNORECASE)


class TunnelLogWatchdog:
    """Thread-safe weighted log analyzer for detecting frozen Cloudflare tunnels."""

    def __init__(self, *, threshold: int = 3) -> None:
        self._threshold = max(1, int(threshold))
        self._lock = threading.Lock()
        self._buf = bytearray()
        self._score = 0
        self._last_error = ""

    def feed_bytes(self, chunk: bytes) -> None:
        if not chunk:
            return
        with self._lock:
            self._buf.extend(chunk)
            if len(self._buf) > _MAX_BUFFER_BYTES and b"\n" not in self._buf:
                del self._buf[:-_MAX_BUFFER_BYTES]
            while True:
                nl = self._buf.find(b"\n")
                if nl == -1:
                    break
                raw_line = bytes(self._buf[:nl]).rstrip(b"\r")
                del self._buf[: nl + 1]
                line = raw_line.decode("utf-8", errors="replace").strip()
                if line:
                    self._process_line_locked(line)

    def _process_line_locked(self, line: str) -> None:
        if _HEALTHY_RE.search(line):
            self._score = 0
            self._last_error = ""
            return
        if _IGNORE_RE.search(line):
            return
        weight = 0
        for pattern, rule_weight in _DEAD_RULES:
            if pattern.search(line) and rule_weight > weight:
                weight = rule_weight
        if weight > 0:
            self._score += weight
            self._last_error = line

    def is_dead(self) -> tuple[bool, str]:
        with self._lock:
            if self._score >= self._threshold:
                return True, self._last_error
            return False, ""

    def reset(self) -> None:
        with self._lock:
            self._buf.clear()
            self._score = 0
            self._last_error = ""


def attach_optional_run_kwargs(run_fn: Callable, run_kwargs: dict, **optional) -> dict:
    """Inject optional keyword arguments only when supported by ``run_fn``."""
    try:
        params = inspect.signature(run_fn).parameters
    except (TypeError, ValueError):
        return run_kwargs
    for key, value in optional.items():
        if key in params:
            run_kwargs[key] = value
    return run_kwargs


def run_tunnel_watch_loop(
    *,
    service,
    run_finished: threading.Event,
    tunnel_lock: threading.Lock,
    active_tunnel: list,
    initial_tunnel_proc,
    external_tunnel,
    can_recover_named: bool,
    stop_event: threading.Event | None,
    reconnect_event: threading.Event | None,
    start_named_tunnel: Callable,
    stop_tunnel: Callable,
    on_tunnel_recovered: Callable | None = None,
    monotonic: Callable[[], float] = time.monotonic,
    stderr=None,
) -> None:
    """Monitor active tunnel process health and hot-rebuild Named Tunnels without stopping Uvicorn."""
    out = stderr if stderr is not None else sys.stderr
    backoff = 2.0
    tunnel_started_at = monotonic()
    while not run_finished.is_set():
        if stop_event is not None and stop_event.is_set():
            service.should_exit = True
            if not run_finished.wait(timeout=2.0):
                service.force_exit = True
            return
        with tunnel_lock:
            cur_proc = active_tunnel[0]
        if cur_proc is not None:
            exited = cur_proc.poll() is not None
            manual_reconnect = bool(reconnect_event is not None and reconnect_event.is_set())
            watchdog = getattr(cur_proc, "_gb_tunnel_watchdog", None)
            dead, dead_reason = watchdog.is_dead() if (watchdog is not None and not exited) else (False, "")
            if exited or dead or manual_reconnect:
                if manual_reconnect and reconnect_event is not None:
                    reconnect_event.clear()
                if not can_recover_named:
                    service.should_exit = True
                    return
                if manual_reconnect or monotonic() - tunnel_started_at >= 30.0:
                    backoff = 2.0
                # Consume stability window so sustained recovery failures back off exponentially.
                tunnel_started_at = monotonic()
                if not exited or cur_proc is not initial_tunnel_proc or external_tunnel is not None:
                    stop_tunnel(cur_proc)
                if manual_reconnect:
                    reason_msg = "manual reconnect requested"
                elif dead:
                    reason_msg = f"watchdog detected frozen tunnel ({dead_reason})"
                else:
                    reason_msg = f"exited (code={cur_proc.returncode})"
                wait_sec = 0.0 if manual_reconnect else backoff
                print(
                    f"gemini-bridge: named tunnel {reason_msg}; "
                    f"keeping local MCP alive and retrying in {wait_sec:.0f}s...",
                    file=out,
                    flush=True,
                )
                if wait_sec > 0.0:
                    deadline = monotonic() + wait_sec
                    while monotonic() < deadline and not run_finished.is_set():
                        if stop_event is not None and stop_event.is_set():
                            break
                        if reconnect_event is not None and reconnect_event.is_set():
                            reconnect_event.clear()
                            break
                        run_finished.wait(min(0.2, max(0.0, deadline - monotonic())))
                if run_finished.is_set() or (stop_event is not None and stop_event.is_set()):
                    continue
                try:
                    _, new_proc = start_named_tunnel()
                    with tunnel_lock:
                        if run_finished.is_set() or (stop_event is not None and stop_event.is_set()):
                            stop_tunnel(new_proc)
                            continue
                        active_tunnel[0] = new_proc
                    if on_tunnel_recovered is not None:
                        try:
                            on_tunnel_recovered(new_proc)
                        except Exception:
                            pass
                    if reconnect_event is not None:
                        reconnect_event.clear()
                    tunnel_started_at = monotonic()
                    backoff = min(30.0, backoff * 2.0)
                    print("gemini-bridge: named tunnel recovered.", file=out, flush=True)
                except Exception as exc:
                    print(
                        f"gemini-bridge: named tunnel recovery failed: {exc}",
                        file=out,
                        flush=True,
                    )
                    backoff = min(30.0, backoff * 2.0)
                continue
        run_finished.wait(0.2)
