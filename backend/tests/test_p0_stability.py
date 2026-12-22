import asyncio
import contextlib
import socket
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from gemini_bridge import cli, desktop_ui
from gemini_bridge.gembridge_ext import hub_bridge, hub_runtime
from gemini_bridge.gembridge_ext.gemini_web.chrome_pool import (
    ChromePoolConfig,
    ChromeTabPool,
    RateLimitedError,
)


class _DummyCDP:
    is_connected = True

    async def close(self):
        return None


class _FakeSessionManager:
    async def acquire(self, tab_id: str, ws_url: str):
        return _DummyCDP()

    async def close_tab(self, tab_id: str):
        return None

    async def close_all(self):
        return None


class TestP0StrictAffinity(unittest.IsolatedAsyncioTestCase):
    def _make_pool(self, max_tabs: int = 2) -> ChromeTabPool:
        cfg = ChromePoolConfig(max_tabs=max_tabs, min_send_interval_s=0.0)
        pool = ChromeTabPool(cfg)
        pool._sessions = _FakeSessionManager()
        return pool

    async def test_strict_affinity_waits_for_busy_preferred_tab(self):
        pool = self._make_pool(max_tabs=2)
        tabs = [
            {"id": "tab-1", "wsUrl": "ws://1", "url": "https://gemini.google.com/app/aaa"},
            {"id": "tab-2", "wsUrl": "ws://2", "url": "https://gemini.google.com/app/bbb"},
        ]

        with (
            patch(
                "gemini_bridge.gembridge_ext.gemini_web.chrome_pool.ensure_chrome_running",
                new=AsyncMock(return_value=False),
            ),
            patch(
                "gemini_bridge.gembridge_ext.gemini_web.chrome_pool.list_gemini_tabs",
                new=AsyncMock(return_value=tabs),
            ),
        ):
            first = await pool.acquire_tab(preferred_tab_id="tab-1")
            self.assertEqual(first.tab_id, "tab-1")

            waiter = asyncio.create_task(
                pool.acquire_tab(preferred_tab_id="tab-1", new_chat=False, strict_affinity=True)
            )
            await asyncio.sleep(0.05)
            # Must still be waiting for tab-1 rather than grabbing free tab-2
            self.assertFalse(waiter.done())

            await pool.release_tab(first)
            second = await asyncio.wait_for(waiter, timeout=1.0)
            self.assertEqual(second.tab_id, "tab-1")
            await pool.release_tab(second)

    async def test_strict_affinity_prevents_concurrent_new_chat_hijack(self):
        pool = self._make_pool(max_tabs=2)
        tabs = [
            {"id": "tab-1", "wsUrl": "ws://1", "url": "https://gemini.google.com/app/aaa"},
            {"id": "tab-2", "wsUrl": "ws://2", "url": "https://gemini.google.com/app/bbb"},
        ]

        with (
            patch(
                "gemini_bridge.gembridge_ext.gemini_web.chrome_pool.ensure_chrome_running",
                new=AsyncMock(return_value=False),
            ),
            patch(
                "gemini_bridge.gembridge_ext.gemini_web.chrome_pool.list_gemini_tabs",
                new=AsyncMock(return_value=tabs),
            ),
        ):
            first = await pool.acquire_tab(preferred_tab_id="tab-1")
            waiter = asyncio.create_task(
                pool.acquire_tab(preferred_tab_id="tab-1", new_chat=False, strict_affinity=True)
            )
            await asyncio.sleep(0.03)
            # Concurrent new_chat request must not steal tab-1 reserved by strict waiter
            other = await pool.acquire_tab(preferred_tab_id=None, new_chat=True, strict_affinity=False)
            self.assertEqual(other.tab_id, "tab-2")

            await pool.release_tab(first)
            second = await asyncio.wait_for(waiter, timeout=1.0)
            self.assertEqual(second.tab_id, "tab-1")
            await pool.release_tab(second)
            await pool.release_tab(other)

    async def test_non_strict_affinity_uses_other_free_tab(self):
        pool = self._make_pool(max_tabs=2)
        tabs = [
            {"id": "tab-1", "wsUrl": "ws://1", "url": "https://gemini.google.com/app/aaa"},
            {"id": "tab-2", "wsUrl": "ws://2", "url": "https://gemini.google.com/app/bbb"},
        ]

        with (
            patch(
                "gemini_bridge.gembridge_ext.gemini_web.chrome_pool.ensure_chrome_running",
                new=AsyncMock(return_value=False),
            ),
            patch(
                "gemini_bridge.gembridge_ext.gemini_web.chrome_pool.list_gemini_tabs",
                new=AsyncMock(return_value=tabs),
            ),
        ):
            first = await pool.acquire_tab(preferred_tab_id="tab-1")
            second = await pool.acquire_tab(preferred_tab_id="tab-1", new_chat=True, strict_affinity=False)
            self.assertEqual(first.tab_id, "tab-1")
            self.assertEqual(second.tab_id, "tab-2")
            await pool.release_tab(second)
            await pool.release_tab(first)

    async def test_strict_affinity_wakes_and_raises_on_drain(self):
        pool = self._make_pool(max_tabs=2)
        tabs = [
            {"id": "tab-1", "wsUrl": "ws://1", "url": "https://gemini.google.com/app/aaa"},
            {"id": "tab-2", "wsUrl": "ws://2", "url": "https://gemini.google.com/app/bbb"},
        ]

        with (
            patch(
                "gemini_bridge.gembridge_ext.gemini_web.chrome_pool.ensure_chrome_running",
                new=AsyncMock(return_value=False),
            ),
            patch(
                "gemini_bridge.gembridge_ext.gemini_web.chrome_pool.list_gemini_tabs",
                new=AsyncMock(return_value=tabs),
            ),
        ):
            first = await pool.acquire_tab(preferred_tab_id="tab-1")
            waiter = asyncio.create_task(
                pool.acquire_tab(preferred_tab_id="tab-1", new_chat=False, strict_affinity=True)
            )
            await asyncio.sleep(0.05)
            self.assertFalse(waiter.done())

            drain_task = asyncio.create_task(pool.drain_and_close())
            with self.assertRaises(RuntimeError):
                await asyncio.wait_for(waiter, timeout=1.0)
            await pool.release_tab(first)
            await asyncio.wait_for(drain_task, timeout=1.0)

    async def test_strict_affinity_raises_rate_limited_on_cooldown(self):
        pool = self._make_pool(max_tabs=2)
        tabs = [
            {"id": "tab-1", "wsUrl": "ws://1", "url": "https://gemini.google.com/app/aaa"},
        ]

        with (
            patch(
                "gemini_bridge.gembridge_ext.gemini_web.chrome_pool.ensure_chrome_running",
                new=AsyncMock(return_value=False),
            ),
            patch(
                "gemini_bridge.gembridge_ext.gemini_web.chrome_pool.list_gemini_tabs",
                new=AsyncMock(return_value=tabs),
            ),
        ):
            first = await pool.acquire_tab(preferred_tab_id="tab-1")
            waiter = asyncio.create_task(
                pool.acquire_tab(preferred_tab_id="tab-1", new_chat=False, strict_affinity=True)
            )
            await asyncio.sleep(0.05)
            pool.trigger_cooldown("rate limit", 30.0)
            with self.assertRaises(RateLimitedError):
                await asyncio.wait_for(waiter, timeout=1.0)
            await pool.release_tab(first)

    async def test_strict_affinity_falls_back_when_preferred_tab_closed(self):
        pool = self._make_pool(max_tabs=2)
        tabs = [
            {"id": "tab-2", "wsUrl": "ws://2", "url": "https://gemini.google.com/app/bbb"},
        ]

        with (
            patch(
                "gemini_bridge.gembridge_ext.gemini_web.chrome_pool.ensure_chrome_running",
                new=AsyncMock(return_value=False),
            ),
            patch(
                "gemini_bridge.gembridge_ext.gemini_web.chrome_pool.list_gemini_tabs",
                new=AsyncMock(return_value=tabs),
            ),
        ):
            lease = await pool.acquire_tab(preferred_tab_id="tab-gone", new_chat=False, strict_affinity=True)
            self.assertEqual(lease.tab_id, "tab-2")
            await pool.release_tab(lease)


class _FakeProc:
    def __init__(self, initial_rc=None):
        self.returncode = initial_rc

    def poll(self):
        return self.returncode


class TestP0NamedTunnelRecovery(unittest.TestCase):
    def _make_args(self, tunnel_token=None):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            free_port = s.getsockname()[1]
        return SimpleNamespace(
            command="tunnel",
            port=free_port,
            auth="oauth",
            enable_power=False,
            no_plugins=True,
            plugin=[],
            approval_wait=None,
            tunnel_token=tunnel_token,
            tunnel_hostname="bridge.example.com" if tunnel_token else None,
        )

    def test_named_tunnel_recovers_mid_run_and_keeps_service_alive(self):
        initial_proc = _FakeProc(initial_rc=None)
        recovered_proc = _FakeProc(initial_rc=None)
        recovered_event = threading.Event()
        stop_event = threading.Event()
        stopped_procs = []
        callback_procs = []

        @contextlib.contextmanager
        def fake_tunnel_ctx(*_a, **_kw):
            yield ("https://bridge.example.com", initial_proc)

        def fake_start_named(token, origin, port, directory=None):
            recovered_event.set()
            return (origin, recovered_proc)

        def fake_stop_tunnel(proc):
            stopped_procs.append(proc)

        class FakeService:
            def __init__(self):
                self.should_exit = False
                self.force_exit = False

            def run(self, sockets=None):
                initial_proc.returncode = 1
                self.recovered_ok = recovered_event.wait(timeout=5.0)
                self.should_exit_after_recovery = self.should_exit
                stop_event.set()
                deadline = threading.Event()
                for _ in range(20):
                    if self.should_exit:
                        break
                    deadline.wait(0.05)

        fake_service = FakeService()

        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch.object(cli, "_resolve_tunnel_context", side_effect=fake_tunnel_ctx),
                patch.object(cli, "start_named_tunnel_process", side_effect=fake_start_named),
                patch.object(cli, "stop_tunnel_process", side_effect=fake_stop_tunnel),
                patch("gemini_bridge.service.server", return_value=fake_service),
                patch.object(cli, "write_json", return_value=None),
            ):
                cli.run(
                    Path(tmp),
                    self._make_args(tunnel_token="tok-abc"),
                    mode="tunnel",
                    stop_event=stop_event,
                    on_tunnel_recovered=callback_procs.append,
                )

        self.assertTrue(fake_service.recovered_ok)
        self.assertFalse(fake_service.should_exit_after_recovery)
        self.assertEqual(callback_procs, [recovered_proc])
        self.assertIn(recovered_proc, stopped_procs)

    def test_named_tunnel_backoff_increases_on_failure_and_cleans_intermediate_proc(self):
        initial_proc = _FakeProc(initial_rc=1)
        proc2 = _FakeProc(initial_rc=None)
        proc3 = _FakeProc(initial_rc=None)
        attempts = []
        done_event = threading.Event()
        stop_event = threading.Event()
        stopped_procs = []

        @contextlib.contextmanager
        def fake_tunnel_ctx(*_a, **_kw):
            yield ("https://bridge.example.com", initial_proc)

        def fake_start_named(token, origin, port, directory=None):
            attempts.append(len(attempts) + 1)
            if len(attempts) == 1:
                raise RuntimeError("transient dns error")
            if len(attempts) == 2:
                # Immediately crash proc2 so proc3 is started and proc2 must be cleaned up
                proc2.returncode = 2
                return (origin, proc2)
            done_event.set()
            return (origin, proc3)

        class FakeService:
            def __init__(self):
                self.should_exit = False
                self.force_exit = False

            def run(self, sockets=None):
                self.all_recovered = done_event.wait(timeout=5.0)
                stop_event.set()
                ev = threading.Event()
                for _ in range(20):
                    if self.should_exit:
                        break
                    ev.wait(0.05)

        fake_service = FakeService()
        # Speed up monotonic clock in backoff loop by patching time.monotonic slightly faster?
        # Even simpler: patch run_finished wait indirectly? No, 2s+4s+8s = 14s is too slow;
        # use fake monotonic step so the test runs in <0.2s while exercising exact backoff logic.
        now = [0.0]

        def fake_monotonic():
            now[0] += 1.5
            return now[0]

        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch.object(cli, "_resolve_tunnel_context", side_effect=fake_tunnel_ctx),
                patch.object(cli, "start_named_tunnel_process", side_effect=fake_start_named),
                patch.object(cli, "stop_tunnel_process", side_effect=stopped_procs.append),
                patch("gemini_bridge.service.server", return_value=fake_service),
                patch.object(cli, "write_json", return_value=None),
                patch.object(cli.time, "monotonic", side_effect=fake_monotonic),
            ):
                cli.run(
                    Path(tmp),
                    self._make_args(tunnel_token="tok-abc"),
                    mode="tunnel",
                    stop_event=stop_event,
                )

        self.assertTrue(fake_service.all_recovered)
        self.assertEqual(len(attempts), 3)
        self.assertIn(proc2, stopped_procs)
        self.assertIn(proc3, stopped_procs)

    def test_quick_tunnel_exit_still_stops_service(self):
        initial_proc = _FakeProc(initial_rc=1)
        service_exited = threading.Event()

        @contextlib.contextmanager
        def fake_tunnel_ctx(*_a, **_kw):
            yield ("https://quick.trycloudflare.com", initial_proc)

        class FakeService:
            def __init__(self):
                self._should_exit = False
                self.force_exit = False

            @property
            def should_exit(self):
                return self._should_exit

            @should_exit.setter
            def should_exit(self, val):
                self._should_exit = val
                if val:
                    service_exited.set()

            def run(self, sockets=None):
                service_exited.wait(timeout=3.0)

        fake_service = FakeService()

        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch.object(cli, "_resolve_tunnel_context", side_effect=fake_tunnel_ctx),
                patch("gemini_bridge.service.server", return_value=fake_service),
                patch.object(cli, "write_json", return_value=None),
                patch.dict("os.environ", {"GEMINI_BRIDGE_TUNNEL_TOKEN": ""}, clear=False),
            ):
                cli.run(Path(tmp), self._make_args(tunnel_token=None), mode="tunnel")

        self.assertTrue(fake_service.should_exit)


class TestP0HubShutdown(unittest.TestCase):
    def test_get_hub_constructs_once_across_threads(self):
        barrier = threading.Barrier(8, timeout=5)

        def construct(*, home_dir):
            time.sleep(0.02)  # Allow competing callers to reach the cache lookup.
            return SimpleNamespace(call_timeout_sec=5)

        def lookup(_):
            barrier.wait()
            return hub_bridge.get_hub(Path.cwd())

        with (
            patch.object(hub_runtime, "_HUB_CACHE", {}),
            patch.object(hub_runtime, "McpHub", side_effect=construct) as factory,
            ThreadPoolExecutor(max_workers=8) as pool,
        ):
            hubs = list(pool.map(lookup, range(8)))
        factory.assert_called_once()
        self.assertTrue(all(hub is hubs[0] for hub in hubs))

    def test_close_cached_hubs_drains_once_despite_failure(self):
        failed = SimpleNamespace(close_all=AsyncMock(side_effect=RuntimeError("closed")))
        good = SimpleNamespace(close_all=AsyncMock())
        with patch.object(hub_runtime, "_HUB_CACHE", {"a": failed, "b": good}):
            hub_runtime.close_cached_hubs()
            hub_runtime.close_cached_hubs()
            self.assertEqual(hub_runtime._HUB_CACHE, {})
        failed.close_all.assert_awaited_once()
        good.close_all.assert_awaited_once()

    def test_desktop_cleanup_runs_once_even_if_shutdown_raises(self):
        calls = []
        timer = Mock()

        def shutdown():
            calls.append("shutdown")
            raise RuntimeError("shutdown failed")

        cleanup = desktop_ui._make_desktop_cleanup(shutdown, timer)
        with patch.object(hub_runtime, "close_cached_hubs", side_effect=lambda: calls.append("close")):
            cleanup()
            cleanup()
        timer.cancel.assert_called_once_with()
        self.assertEqual(calls, ["shutdown", "close"])


class TestP0HubLoop(unittest.IsolatedAsyncioTestCase):
    async def test_sync_call_uses_live_owner_loop(self):
        live_loop = asyncio.get_running_loop()

        async def identify():
            return asyncio.get_running_loop()

        actual = await asyncio.to_thread(
            hub_bridge._run_coro_sync, identify(), target_loop=live_loop, timeout=2
        )
        self.assertIs(actual, live_loop)

    async def test_timeout_cancels_owner_loop_task(self):
        cancelled = asyncio.Event()

        async def wait():
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        with self.assertRaises(TimeoutError):
            await asyncio.to_thread(
                hub_bridge._run_coro_sync, wait(), target_loop=asyncio.get_running_loop(), timeout=0.1
            )
        await asyncio.wait_for(cancelled.wait(), timeout=2)

    async def test_sync_call_rejects_same_loop_and_bounds_fallback_timeout(self):
        live_loop = asyncio.get_running_loop()

        async def noop():
            return 1

        with self.assertRaises(RuntimeError):
            hub_bridge._run_coro_sync(noop(), target_loop=live_loop, timeout=1)

        async def never():
            await asyncio.Event().wait()

        t0 = time.monotonic()
        with self.assertRaises(TimeoutError):
            hub_bridge._run_coro_sync(never(), target_loop=None, timeout=0.1)
        self.assertLess(time.monotonic() - t0, 1.5)

    def test_hub_close_all_survives_foreign_loop_tasks(self):
        from gemini_bridge.gembridge_ext.mcp_hub import McpHub

        with tempfile.TemporaryDirectory() as tmp:
            hub = McpHub(home_dir=Path(tmp))
            old_loop = asyncio.new_event_loop()
            try:
                async def sleepy():
                    await asyncio.sleep(60)

                foreign_task = old_loop.create_task(sleepy())
                hub._reaper_task = foreign_task
                hub._runtimes["demo"] = SimpleNamespace(proc=None)
                hub.stop_server = AsyncMock(return_value=True)
                asyncio.run(hub.close_all())
                hub.stop_server.assert_awaited_once_with("demo")
            finally:
                foreign_task.cancel()
                with contextlib.suppress(BaseException):
                    old_loop.run_until_complete(foreign_task)
                old_loop.close()


if __name__ == "__main__":
    unittest.main()
