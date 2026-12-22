"""Unit tests for Phase 1-1: Cloudflare tunnel watchdog and hot reconnect."""
from __future__ import annotations

import contextlib
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from gemini_bridge import cli  # noqa: E402
from gemini_bridge.desktop_ui import DesktopBridgeApi, ServiceController  # noqa: E402
from gemini_bridge.gembridge_ext.tunnel_watchdog import TunnelLogWatchdog  # noqa: E402


class _ChunkedStdout:
    """Fake binary stdout stream yielding preset chunks then EOF."""

    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = list(chunks)
        self._idx = 0

    def read1(self, _size: int = 4096) -> bytes:
        if self._idx >= len(self._chunks):
            return b""
        data = self._chunks[self._idx]
        self._idx += 1
        return data


class _FakeProc:
    def __init__(self, *, chunks: list[bytes] | None = None, rc: int | None = None, pid: int = 43210) -> None:
        self.pid = pid
        self.returncode = rc
        self.stdout = _ChunkedStdout(chunks or [])
        self.killed = False

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.killed = True
        if self.returncode is None:
            self.returncode = -15

    def kill(self) -> None:
        self.killed = True
        if self.returncode is None:
            self.returncode = -9


class TunnelLogWatchdogTests(unittest.TestCase):
    def test_cross_chunk_line_buffering_and_crlf(self):
        wd = TunnelLogWatchdog()
        wd.feed_bytes(b"ERR there are no ")
        self.assertEqual(wd.is_dead(), (False, ""))
        wd.feed_bytes(b"free edge addresses ")
        self.assertEqual(wd.is_dead(), (False, ""))
        wd.feed_bytes(b"left\r\n")
        dead, reason = wd.is_dead()
        self.assertTrue(dead)
        self.assertIn("there are no free edge addresses left", reason)

    def test_weighted_accumulation_threshold(self):
        wd = TunnelLogWatchdog()
        # Fake-IP 198.18.x.x timeout has weight 2 (< 3)
        wd.feed_bytes(b"ERR dial tcp 198.18.0.42:443: i/o timeout\n")
        self.assertEqual(wd.is_dead(), (False, ""))

        # Unable to establish connection adds weight 1 -> total 3 -> dead
        wd.feed_bytes(b"ERR Unable to establish connection with Cloudflare edge\n")
        dead, reason = wd.is_dead()
        self.assertTrue(dead)
        self.assertIn("Unable to establish connection with Cloudflare edge", reason)

    def test_port_7844_timeout_requires_three_hits(self):
        wd = TunnelLogWatchdog()
        line = b"ERR dial tcp 198.41.192.107:7844: i/o timeout\n"
        wd.feed_bytes(line)
        self.assertEqual(wd.is_dead(), (False, ""))
        wd.feed_bytes(line)
        self.assertEqual(wd.is_dead(), (False, ""))
        wd.feed_bytes(line)
        dead, reason = wd.is_dead()
        self.assertTrue(dead)
        self.assertIn(":7844: i/o timeout", reason)

    def test_healthy_log_clears_score_and_last_error(self):
        wd = TunnelLogWatchdog()
        wd.feed_bytes(b"ERR there are no free edge addresses left\n")
        self.assertTrue(wd.is_dead()[0])

        wd.feed_bytes(b"INF Registered tunnel connection connIndex=0 location=hkg01\n")
        self.assertEqual(wd.is_dead(), (False, ""))

        # Needs full threshold again after reset
        wd.feed_bytes(b"ERR dial tcp 198.18.0.1:443: i/o timeout\n")
        self.assertEqual(wd.is_dead(), (False, ""))

    def test_reset_method_clears_state(self):
        wd = TunnelLogWatchdog()
        wd.feed_bytes(b"ERR there are no free edge addresses left\n")
        self.assertTrue(wd.is_dead()[0])
        wd.reset()
        self.assertEqual(wd.is_dead(), (False, ""))

    def test_ignores_normal_context_canceled(self):
        wd = TunnelLogWatchdog()
        for _ in range(10):
            wd.feed_bytes(b'ERR Serve tunnel error error="context canceled"\n')
            wd.feed_bytes(b'ERR Unable to establish connection with Cloudflare edge error="context canceled"\n')
        self.assertEqual(wd.is_dead(), (False, ""))

    def test_thread_safety_concurrent_feeds(self):
        wd = TunnelLogWatchdog()
        errors: list[Exception] = []

        def worker():
            try:
                for _ in range(50):
                    wd.feed_bytes(b"ERR dial tcp 198.41.192.7:7844: i/o timeout\n")
                    wd.is_dead()
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)
        self.assertEqual(errors, [])
        self.assertTrue(wd.is_dead()[0])


class NamedTunnelProtocolAndWatchdogTests(unittest.TestCase):
    def test_start_named_tunnel_passes_http2_protocol_and_attaches_watchdog(self):
        captured_cmds: list[list[str]] = []
        fake_proc = _FakeProc(chunks=[b"ERR there are no free edge addresses left\n"])

        def fake_popen(cmd, **_kwargs):
            captured_cmds.append(list(cmd))
            return fake_proc

        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch.dict(os.environ, {}, clear=False),
                patch.object(cli, "_find_cloudflared", return_value="cloudflared"),
                patch.object(cli, "_cleanup_stale_managed_tunnel"),
                patch.object(cli, "_find_external_cloudflared_pids", return_value=[]),
                patch.object(cli, "_attach_windows_kill_on_close_job"),
                patch.object(cli, "_record_managed_tunnel"),
                patch.object(cli.subprocess, "Popen", side_effect=fake_popen),
                patch.object(cli.threading.Event, "wait", return_value=False),
            ):
                os.environ.pop("GEMINI_BRIDGE_TUNNEL_PROTOCOL", None)
                origin, proc = cli.start_named_tunnel_process(
                    "tok-xyz", "https://mcp.example.com", 8765, directory=Path(tmp),
                )

        self.assertEqual(origin, "https://mcp.example.com")
        self.assertIs(proc, fake_proc)
        self.assertEqual(
            captured_cmds[0],
            ["cloudflared", "tunnel", "--no-autoupdate", "--protocol", "http2", "run"],
        )
        watchdog = getattr(proc, "_gb_tunnel_watchdog", None)
        self.assertIsInstance(watchdog, TunnelLogWatchdog)
        # Wait briefly for daemon drain thread to consume the preset chunk
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not watchdog.is_dead()[0]:
            time.sleep(0.02)
        self.assertTrue(watchdog.is_dead()[0])

    @staticmethod
    def _make_args(**overrides):
        base = {
            "command": "tunnel",
            "port": 18765,
            "origin": "https://mcp.example.com",
            "tunnel_token": "tok-abc",
            "tunnel_provider": None,
            "auth": "oauth",
            "enable_power": False,
            "no_plugins": True,
            "plugin": [],
            "approval_wait": None,
        }
        base.update(overrides)
        return SimpleNamespace(**base)

    def test_watch_rebuilds_alive_but_frozen_named_tunnel(self):
        frozen_proc = _FakeProc(rc=None, pid=1001)
        frozen_wd = TunnelLogWatchdog()
        frozen_wd.feed_bytes(b"ERR there are no free edge addresses left\n")
        frozen_proc._gb_tunnel_watchdog = frozen_wd

        recovered_proc = _FakeProc(rc=None, pid=1002)
        recovered_proc._gb_tunnel_watchdog = TunnelLogWatchdog()

        stopped_procs: list[_FakeProc] = []
        recovered_callbacks: list[_FakeProc] = []
        stop_event = threading.Event()
        recovered_signal = threading.Event()

        @contextlib.contextmanager
        def fake_tunnel_ctx(*_a, **_kw):
            yield "https://mcp.example.com", frozen_proc

        def fake_start_named(*_a, **_kw):
            return "https://mcp.example.com", recovered_proc

        def fake_stop(proc):
            stopped_procs.append(proc)
            proc.terminate()

        def on_recovered(proc):
            recovered_callbacks.append(proc)
            recovered_signal.set()

        class FakeService:
            def __init__(self):
                self.should_exit = False
                self.force_exit = False
                self.should_exit_after_recovery = None

            def run(self, sockets=None):
                recovered_signal.wait(timeout=4.0)
                self.should_exit_after_recovery = self.should_exit
                stop_event.set()
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and not self.should_exit:
                    time.sleep(0.02)

        fake_service = FakeService()
        now = [0.0]

        def fake_monotonic():
            now[0] += 1.5
            return now[0]

        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch.object(cli, "_resolve_tunnel_context", side_effect=fake_tunnel_ctx),
                patch.object(cli, "start_named_tunnel_process", side_effect=fake_start_named),
                patch.object(cli, "stop_tunnel_process", side_effect=fake_stop),
                patch("gemini_bridge.service.server", return_value=fake_service),
                patch.object(cli, "write_json", return_value=None),
                patch.object(cli.time, "monotonic", side_effect=fake_monotonic),
            ):
                cli.run(
                    Path(tmp),
                    self._make_args(),
                    mode="tunnel",
                    stop_event=stop_event,
                    on_tunnel_recovered=on_recovered,
                )

        self.assertTrue(recovered_signal.is_set())
        self.assertFalse(fake_service.should_exit_after_recovery)
        self.assertIn(frozen_proc, stopped_procs)
        self.assertTrue(frozen_proc.killed)
        self.assertEqual(recovered_callbacks, [recovered_proc])

    def test_watch_manual_reconnect_event_triggers_immediate_rebuild(self):
        initial_proc = _FakeProc(rc=None, pid=2001)
        initial_proc._gb_tunnel_watchdog = TunnelLogWatchdog()
        new_proc = _FakeProc(rc=None, pid=2002)
        new_proc._gb_tunnel_watchdog = TunnelLogWatchdog()

        stopped_procs: list[_FakeProc] = []
        recovered_callbacks: list[_FakeProc] = []
        stop_event = threading.Event()
        reconnect_event = threading.Event()
        recovered_signal = threading.Event()

        @contextlib.contextmanager
        def fake_tunnel_ctx(*_a, **_kw):
            yield "https://mcp.example.com", initial_proc

        def fake_stop(proc):
            stopped_procs.append(proc)
            proc.terminate()

        def on_recovered(proc):
            recovered_callbacks.append(proc)
            recovered_signal.set()

        class FakeService:
            def __init__(self):
                self.should_exit = False
                self.force_exit = False
                self.exited_early = False

            def run(self, sockets=None):
                reconnect_event.set()
                recovered_signal.wait(timeout=3.0)
                self.exited_early = self.should_exit
                stop_event.set()
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and not self.should_exit:
                    time.sleep(0.02)

        fake_service = FakeService()

        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch.object(cli, "_resolve_tunnel_context", side_effect=fake_tunnel_ctx),
                patch.object(cli, "start_named_tunnel_process", return_value=("https://mcp.example.com", new_proc)),
                patch.object(cli, "stop_tunnel_process", side_effect=fake_stop),
                patch("gemini_bridge.service.server", return_value=fake_service),
                patch.object(cli, "write_json", return_value=None),
            ):
                cli.run(
                    Path(tmp),
                    self._make_args(),
                    mode="tunnel",
                    stop_event=stop_event,
                    on_tunnel_recovered=on_recovered,
                    reconnect_event=reconnect_event,
                )

        self.assertTrue(recovered_signal.is_set())
        self.assertFalse(fake_service.exited_early)
        self.assertFalse(reconnect_event.is_set())
        self.assertIn(initial_proc, stopped_procs)
        self.assertEqual(recovered_callbacks, [new_proc])


class ServiceControllerReconnectTests(unittest.TestCase):
    def test_reconnect_rejected_when_stopped(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = ServiceController(Path(tmp), {"mode": "tunnel"})
            res = ctrl.reconnect_tunnel()
            self.assertFalse(res["ok"])
            self.assertIn("not running", res["error"].lower())

    def test_reconnect_rejected_when_not_tunnel_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            ready = threading.Event()

            def fake_runner(_directory, _args, *, mode, on_ready, stop_event):
                on_ready("http://127.0.0.1:8765", SimpleNamespace(should_exit=False))
                ready.set()
                stop_event.wait(timeout=5.0)

            ctrl = ServiceController(Path(tmp), {"mode": "serve"}, runner=fake_runner)
            ctrl.start()
            try:
                self.assertTrue(ready.wait(timeout=2.0))
                res = ctrl.reconnect_tunnel()
                self.assertFalse(res["ok"])
                self.assertIn("tunnel mode", res["error"].lower())
            finally:
                ctrl.stop()

    def test_reconnect_named_tunnel_signals_event_thread_safely(self):
        with tempfile.TemporaryDirectory() as tmp:
            ready = threading.Event()
            seen_events: list[threading.Event] = []

            def fake_runner(_directory, _args, *, mode, on_ready, stop_event, reconnect_event=None):
                if reconnect_event is not None:
                    seen_events.append(reconnect_event)
                on_ready("https://mcp.example.com", SimpleNamespace(should_exit=False))
                ready.set()
                stop_event.wait(timeout=5.0)

            ctrl = ServiceController(
                Path(tmp),
                {"mode": "tunnel", "tunnelToken": "tok-secret", "origin": "https://mcp.example.com"},
                runner=fake_runner,
            )
            ctrl.start()
            try:
                self.assertTrue(ready.wait(timeout=2.0))
                results: list[dict] = []

                def call_reconnect():
                    results.append(ctrl.reconnect_tunnel())

                threads = [threading.Thread(target=call_reconnect) for _ in range(4)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=3.0)

                self.assertEqual(len(results), 4)
                self.assertTrue(all(r.get("ok") and r.get("tunnelType") == "named" for r in results))
                self.assertEqual(len(seen_events), 1)
                self.assertTrue(seen_events[0].is_set())
                # Local worker remains alive (hot reconnect without stopping Uvicorn)
                self.assertEqual(ctrl.status()["lifecycle"], "running")
            finally:
                ctrl.stop()

    def test_reconnect_quick_tunnel_restarts_and_guards_concurrency(self):
        with tempfile.TemporaryDirectory() as tmp:
            starts = 0
            ready = threading.Event()
            stop_gate = threading.Event()

            def fake_runner(_directory, _args, *, mode, on_ready, stop_event, reconnect_event=None):
                nonlocal starts
                starts += 1
                on_ready(f"https://quick-{starts}.trycloudflare.com", SimpleNamespace(should_exit=False))
                ready.set()
                stop_event.wait(timeout=5.0)

            ctrl = ServiceController(Path(tmp), {"mode": "tunnel", "tunnelToken": ""}, runner=fake_runner)
            ctrl.start()
            try:
                self.assertTrue(ready.wait(timeout=2.0))
                orig_stop = ctrl._stop_worker

                def slow_stop(*, keep_tunnel=False):
                    stop_gate.wait(timeout=3.0)
                    return orig_stop(keep_tunnel=keep_tunnel)

                with patch.object(ctrl, "_stop_worker", side_effect=slow_stop):
                    first_result: list[dict] = []
                    t1 = threading.Thread(target=lambda: first_result.append(ctrl.reconnect_tunnel()))
                    t1.start()
                    time.sleep(0.05)
                    # Second concurrent call should fail fast while first is in progress
                    second = ctrl.reconnect_tunnel()
                    self.assertFalse(second["ok"])
                    self.assertIn("already in progress", second["error"].lower())
                    stop_gate.set()
                    t1.join(timeout=5.0)

                self.assertEqual(len(first_result), 1)
                self.assertTrue(first_result[0]["ok"])
                self.assertEqual(first_result[0]["tunnelType"], "quick")
                self.assertGreaterEqual(starts, 2)
            finally:
                ctrl.stop()

    def test_desktop_bridge_api_reconnect_tunnel_delegation(self):
        with tempfile.TemporaryDirectory() as tmp:
            api_standalone = DesktopBridgeApi(Path(tmp), controller=None)
            res = api_standalone.reconnect_tunnel()
            self.assertFalse(res["ok"])

            ctrl = ServiceController(Path(tmp), {"mode": "tunnel"})
            api_managed = DesktopBridgeApi(Path(tmp), controller=ctrl)
            res2 = api_managed.reconnect_tunnel()
            self.assertFalse(res2["ok"])
            self.assertIn("not running", res2["error"].lower())


if __name__ == "__main__":
    unittest.main()
