"""Unit tests for single-tab Gemini Web chat switching via chatUrl / target_url."""
from __future__ import annotations

import asyncio
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from gemini_bridge.gembridge_ext.gemini_web import driver as gw_driver
from gemini_bridge.gembridge_ext.gemini_web.chrome_pool import ChromePoolConfig, TabLease
from gemini_bridge.gembridge_ext.multi_engine import gemini_web_runner as gw_runner
from gemini_bridge.gembridge_ext.multi_engine import job_runner
from gemini_bridge.gembridge_ext.multi_engine.session_router import SessionRouteDecision
from gemini_bridge.gembridge_ext.multi_engine.usage import TurnUsage


class _FakeCdp:
    def __init__(self, states: list[dict]):
        self._states = list(states)
        self.commands: list[tuple[str, dict]] = []

    async def send(self, method: str, params: dict | None = None, timeout: float | None = None):
        payload = dict(params or {})
        self.commands.append((method, payload))
        if method == "Page.navigate":
            return {}
        return {}

    async def next_state(self, _result):
        state = self._states.pop(0) if len(self._states) > 1 else self._states[0]
        if state.get("url"):
            _result.url = state["url"]
        return dict(state)


class _FakePool:
    def __init__(self, leased_tab_id: str, *, dirty: bool = False):
        self.config = ChromePoolConfig(idle_reload_s=0.0)
        self.leased_tab_id = leased_tab_id
        self.dirty = dirty
        self.consumed_dirty: list[str] = []
        self.lease_calls: list[tuple[str | None, bool, bool]] = []
        self.cdp = _FakeCdp([{"ready": True, "url": "https://gemini.google.com/app/other999"}])
        self.send_lock = asyncio.Lock()

    def is_dirty(self, tab_id: str) -> bool:
        return self.dirty

    def consume_dirty(self, tab_id: str) -> None:
        self.consumed_dirty.append(tab_id)
        self.dirty = False

    def decide_new_chat(self, _tab_id: str, has_explicit_conversation_id: bool) -> bool:
        return not has_explicit_conversation_id

    def mark_dirty(self, _tab_id: str) -> None:
        self.dirty = True

    def mark_sent(self) -> None:
        return None

    async def wait_pacing(self) -> None:
        return None

    def record_turn(self, _tab_id: str, _ok: bool = True) -> None:
        return None

    @asynccontextmanager
    async def lease_tab(self, tab_id=None, new_chat=False, *, strict_affinity: bool = False):
        self.lease_calls.append((tab_id, new_chat, strict_affinity))
        yield TabLease(
            self.leased_tab_id,
            f"ws://127.0.0.1:9222/{self.leased_tab_id}",
            self.cdp,
            True,
            0.0,
            0.0,
        )


class GeminiWebChatSwitchTests(unittest.IsolatedAsyncioTestCase):
    async def test_ready_navigates_when_target_chat_id_differs(self):
        target_url = "https://gemini.google.com/app/review12345"
        cdp = _FakeCdp([
            {"ready": True, "stale_page": False, "generating": False, "url": "https://gemini.google.com/app"},
            {"ready": True, "stale_page": False, "generating": False, "url": target_url},
        ])
        lease = TabLease("tab_1", "ws://127.0.0.1:9222/tab_1", cdp, True, 0.0, 0.0)
        result = gw_driver.GeminiWebResult(False, "", url="https://gemini.google.com/app")
        cfg = ChromePoolConfig(idle_reload_s=0.0)

        with (
            patch.object(gw_driver, "_state", new=lambda _c, r: cdp.next_state(r)),
            patch.object(gw_driver, "_mark_pre_reload", new=AsyncMock()),
            patch.object(gw_driver, "_clear_mouse_pos"),
            patch.object(gw_driver, "install_net_tap", new=AsyncMock(return_value={"installed": True})),
            patch.object(gw_driver, "_POST_LOAD_SETTLE_S", 0.0),
        ):
            await gw_driver._ready(lease, cfg, result, False, target_url=target_url)

        nav_calls = [p for m, p in cdp.commands if m == "Page.navigate"]
        self.assertEqual(nav_calls, [{"url": target_url}])
        self.assertEqual(result.url, target_url)

    async def test_ready_fast_path_skips_navigate_when_chat_id_matches(self):
        target_url = "https://gemini.google.com/app/review12345"
        current_url = "https://gemini.google.com/u/0/app/review12345"
        cdp = _FakeCdp([
            {"ready": True, "stale_page": False, "generating": False, "url": current_url},
        ])
        lease = TabLease("tab_1", "ws://127.0.0.1:9222/tab_1", cdp, True, 0.0, 0.0)
        result = gw_driver.GeminiWebResult(False, "", url=current_url)
        cfg = ChromePoolConfig(idle_reload_s=0.0)

        with (
            patch.object(gw_driver, "_state", new=lambda _c, r: cdp.next_state(r)),
            patch.object(gw_driver, "_mark_pre_reload", new=AsyncMock()),
            patch.object(gw_driver, "_clear_mouse_pos"),
            patch.object(gw_driver, "install_net_tap", new=AsyncMock(return_value={"installed": True})),
            patch.object(gw_driver, "_POST_LOAD_SETTLE_S", 0.0),
        ):
            await gw_driver._ready(lease, cfg, result, False, target_url=target_url)

        nav_calls = [p for m, p in cdp.commands if m == "Page.navigate"]
        self.assertEqual(nav_calls, [])

    async def test_ready_stops_generation_before_switching_target_url(self):
        target_url = "https://gemini.google.com/app/review12345"
        cdp = _FakeCdp([
            {"ready": True, "stale_page": False, "generating": True, "url": "https://gemini.google.com/app/other999"},
            {"ready": True, "stale_page": False, "generating": False, "url": target_url},
        ])
        lease = TabLease("tab_1", "ws://127.0.0.1:9222/tab_1", cdp, True, 0.0, 0.0)
        result = gw_driver.GeminiWebResult(False, "", url="https://gemini.google.com/app/other999")
        cfg = ChromePoolConfig(idle_reload_s=0.0)
        stop_mock = AsyncMock()

        with (
            patch.object(gw_driver, "_state", new=lambda _c, r: cdp.next_state(r)),
            patch.object(gw_driver, "_try_stop_generation", new=stop_mock),
            patch.object(gw_driver, "_mark_pre_reload", new=AsyncMock()),
            patch.object(gw_driver, "_clear_mouse_pos"),
            patch.object(gw_driver, "install_net_tap", new=AsyncMock(return_value={"installed": True})),
            patch.object(gw_driver, "_POST_LOAD_SETTLE_S", 0.0),
        ):
            await gw_driver._ready(lease, cfg, result, False, target_url=target_url)

        stop_mock.assert_awaited_once_with(cdp)
        nav_calls = [p for m, p in cdp.commands if m == "Page.navigate"]
        self.assertEqual(nav_calls, [{"url": target_url}])

    async def test_driver_ask_reuses_different_tab_without_resetting_when_target_url_set(self):
        target_url = "https://gemini.google.com/app/review12345"
        pool = _FakePool(leased_tab_id="tab_current")
        drv = gw_driver.GeminiWebDriver(pool=pool, config=pool.config)
        ready_calls: list[dict] = []

        async def _fake_ready(_lease, _cfg, res, reset, *, force_reload=False, target_url=""):
            ready_calls.append({"reset": reset, "force_reload": force_reload, "target_url": target_url})
            res.url = target_url

        async def _fake_stream(_cdp, _tid, res, *_args, **_kwargs):
            res.ok = True
            res.status = "ok"
            res.text = "ok"

        with (
            patch.object(gw_driver, "_ready", side_effect=_fake_ready),
            patch.object(gw_driver, "_state", new=AsyncMock(return_value={"count": 1})),
            patch.object(gw_driver, "_select_mode_and_level", new=AsyncMock()),
            patch.object(gw_driver, "_prepare_submission", new=AsyncMock(return_value="")),
            patch.object(gw_driver, "_dispatch_submission", new=AsyncMock()),
            patch.object(drv, "_stream", side_effect=_fake_stream),
        ):
            res = await drv.ask(
                "continue review",
                new_chat=False,
                tab_id="tab_old",
                target_url=target_url,
            )

        self.assertEqual(pool.lease_calls, [("tab_old", False, False)])
        self.assertEqual(ready_calls, [{"reset": False, "force_reload": False, "target_url": target_url}])
        self.assertEqual(res.tab_reset_reason, "")

    async def test_driver_ask_dirty_tab_reloads_target_url_instead_of_blank_reset(self):
        target_url = "https://gemini.google.com/app/review12345"
        pool = _FakePool(leased_tab_id="tab_current", dirty=True)
        drv = gw_driver.GeminiWebDriver(pool=pool, config=pool.config)
        ready_calls: list[dict] = []

        async def _fake_ready(_lease, _cfg, res, reset, *, force_reload=False, target_url=""):
            ready_calls.append({"reset": reset, "force_reload": force_reload, "target_url": target_url})
            res.url = target_url

        async def _fake_stream(_cdp, _tid, res, *_args, **_kwargs):
            res.ok = True
            res.status = "ok"
            res.text = "ok"

        with (
            patch.object(gw_driver, "_ready", side_effect=_fake_ready),
            patch.object(gw_driver, "_state", new=AsyncMock(return_value={"count": 1})),
            patch.object(gw_driver, "_select_mode_and_level", new=AsyncMock()),
            patch.object(gw_driver, "_prepare_submission", new=AsyncMock(return_value="")),
            patch.object(gw_driver, "_dispatch_submission", new=AsyncMock()),
            patch.object(drv, "_stream", side_effect=_fake_stream),
        ):
            res = await drv.ask(
                "continue review",
                new_chat=False,
                tab_id="tab_old",
                target_url=target_url,
            )

        self.assertEqual(ready_calls, [{"reset": False, "force_reload": True, "target_url": target_url}])
        self.assertEqual(res.tab_reset_reason, "dirty_tab_reload")
        self.assertEqual(pool.consumed_dirty, ["tab_current"])

    async def test_run_gemini_web_consult_returns_chat_url_and_forwards_target_url(self):
        target_url = "https://gemini.google.com/app/review12345"
        captured: dict = {}

        class _FakeDriver:
            config = SimpleNamespace(port=9222)

            async def ask(self, _prompt, **kwargs):
                captured.update(kwargs)
                return gw_driver.GeminiWebResult(
                    True,
                    "reply text",
                    status="ok",
                    tab_id="tab_warm",
                    url=target_url,
                )

        out = await gw_runner.run_gemini_web_consult(
            prompt="follow up",
            conversation_id="tab_old",
            target_url=target_url,
            force_new_chat=False,
            driver=_FakeDriver(),
        )

        self.assertEqual(out["chatUrl"], target_url)
        self.assertEqual(captured["target_url"], target_url)
        self.assertFalse(captured["new_chat"])

    async def test_run_gemini_web_consult_accepts_chat_url_in_conversation_id(self):
        target_url = "https://gemini.google.com/app/review67890"
        captured: dict = {}

        class _FakeDriver:
            config = SimpleNamespace(port=9222)

            async def ask(self, _prompt, **kwargs):
                captured.update(kwargs)
                return gw_driver.GeminiWebResult(
                    True,
                    "reply",
                    status="ok",
                    tab_id="tab_warm",
                    url=target_url,
                )

        out = await gw_runner.run_gemini_web_consult(
            prompt="follow up",
            conversation_id=target_url,
            force_new_chat=False,
            driver=_FakeDriver(),
        )

        self.assertEqual(out["chatUrl"], target_url)
        self.assertEqual(captured["target_url"], target_url)
        self.assertFalse(captured["new_chat"])

    async def test_run_gemini_web_consult_does_not_register_resumed_target_url_as_new_chat(self):
        target_url = "https://gemini.google.com/app/review12345"

        class _FakeDriver:
            config = SimpleNamespace(port=9222)

            async def ask(self, _prompt, **_kwargs):
                return gw_driver.GeminiWebResult(
                    True,
                    "reply",
                    status="ok",
                    tab_id="tab_warm",
                    url=target_url,
                    tab_reset_reason="dirty_tab_reload",
                )

        prune_mock = AsyncMock()
        with (
            patch.object(gw_runner, "get_gemini_web_driver", new=AsyncMock(return_value=_FakeDriver())),
            patch.object(gw_runner, "_maybe_prune_owned_chats", new=prune_mock),
        ):
            await gw_runner.run_gemini_web_consult(
                prompt="follow up",
                conversation_id="tab_old",
                target_url=target_url,
                force_new_chat=False,
            )

        self.assertEqual(prune_mock.await_count, 1)
        self.assertFalse(prune_mock.await_args.kwargs["allow_register_new"])

    async def test_job_runner_persists_chat_url_and_forwards_target_url_on_resume(self):
        target_url = "https://gemini.google.com/app/review12345"
        saved: dict = {}

        class _FakeMgr:
            def _save_session_entry(self, tid: str, entry: dict):
                saved["tid"] = tid
                saved["entry"] = dict(entry)

        mgr = _FakeMgr()
        route = SessionRouteDecision(action="resume", effective_conv_id="tab_1")
        job_runner._persist_session_state(
            mgr,
            "tab_1",
            usage=TurnUsage("gemini_web", {}),
            active_watchdog=None,
            eng="gemini_web",
            mdl="auto",
            readonly=True,
            project_id="proj",
            project_root_key="e:/repo",
            norm_cid="cid1",
            effective_conv_id="",
            prev_sess=None,
            handoff_source_sess=None,
            session_route=route,
            quota_before_5h=None,
            tracked_files=[],
            observed_read_meta={},
            current_turn=1,
            retry_round=0,
            discuss_round=0,
            relay_clean="hello",
            job_created_ts=1.0,
            chat_url=target_url,
        )
        self.assertEqual(saved["tid"], "tab_1")
        self.assertEqual(saved["entry"]["chatUrl"], target_url)

        # Resume with empty new chat_url keeps prev_sess chatUrl
        job_runner._persist_session_state(
            mgr,
            "tab_1",
            usage=TurnUsage("gemini_web", saved["entry"]),
            active_watchdog=None,
            eng="gemini_web",
            mdl="auto",
            readonly=True,
            project_id="proj",
            project_root_key="e:/repo",
            norm_cid="cid1",
            effective_conv_id="tab_1",
            prev_sess=saved["entry"],
            handoff_source_sess=None,
            session_route=route,
            quota_before_5h=None,
            tracked_files=[],
            observed_read_meta={},
            current_turn=2,
            retry_round=0,
            discuss_round=0,
            relay_clean="follow up",
            job_created_ts=2.0,
            chat_url="",
        )
        self.assertEqual(saved["entry"]["chatUrl"], target_url)

        # _JobRunState._run forwards prev_sess["chatUrl"] as target_url
        state = job_runner._JobRunState(
            mgr=mgr,
            project_id="proj",
            project_root=Path("."),
            readonly=True,
            model="auto",
            effort="auto",
            conversation_id="tab_1",
            target_files=None,
            cp_store=None,
            norm_session_policy="auto",
            eng="gemini_web",
            mdl="auto",
            eff="auto",
            cfg={},
        )
        state.prev_sess = {"chatUrl": target_url}
        state.visible_prompt = "review again"
        state.timeout_sec = 30
        state.cancel_ev = asyncio.Event()
        state._on_progress = MagicMock()
        state._on_text = MagicMock()
        state._on_event = MagicMock()
        state._apply_resolved_model = MagicMock()

        consult_mock = AsyncMock(return_value={"status": "completed", "threadId": "tab_2", "chatUrl": target_url})
        with patch.object(job_runner, "run_gemini_web_consult", new=consult_mock):
            res = await state._run("tab_1", "review again")

        self.assertEqual(res["chatUrl"], target_url)
        self.assertEqual(consult_mock.await_args.kwargs["target_url"], target_url)
        self.assertFalse(consult_mock.await_args.kwargs["force_new_chat"])

    async def test_ready_navigates_when_account_prefix_differs_for_same_chat_id(self):
        target_url = "https://gemini.google.com/u/1/app/review12345"
        cdp = _FakeCdp([
            {"ready": True, "stale_page": False, "generating": False, "url": "https://gemini.google.com/u/0/app/review12345"},
            {"ready": True, "stale_page": False, "generating": False, "url": target_url},
        ])
        lease = TabLease("tab_1", "ws://127.0.0.1:9222/tab_1", cdp, True, 0.0, 0.0)
        result = gw_driver.GeminiWebResult(False, "", url="https://gemini.google.com/u/0/app/review12345")
        cfg = ChromePoolConfig(idle_reload_s=0.0)

        with (
            patch.object(gw_driver, "_state", new=lambda _c, r: cdp.next_state(r)),
            patch.object(gw_driver, "_mark_pre_reload", new=AsyncMock()),
            patch.object(gw_driver, "_clear_mouse_pos"),
            patch.object(gw_driver, "install_net_tap", new=AsyncMock(return_value={"installed": True})),
            patch.object(gw_driver, "_POST_LOAD_SETTLE_S", 0.0),
        ):
            did_load = await gw_driver._ready(lease, cfg, result, False, target_url=target_url)

        self.assertTrue(did_load)
        self.assertEqual([p for m, p in cdp.commands if m == "Page.navigate"], [{"url": target_url}])

    async def test_ready_fails_fast_when_target_url_redirects_to_new_chat(self):
        target_url = "https://gemini.google.com/app/deleted9999"
        cdp = _FakeCdp([
            {"ready": True, "stale_page": False, "generating": False, "url": "https://gemini.google.com/app/other1111"},
            {"ready": True, "stale_page": False, "generating": False, "url": "https://gemini.google.com/app"},
        ])
        lease = TabLease("tab_1", "ws://127.0.0.1:9222/tab_1", cdp, True, 0.0, 0.0)
        result = gw_driver.GeminiWebResult(False, "", url="https://gemini.google.com/app/other1111")
        cfg = ChromePoolConfig(idle_reload_s=0.0)

        with (
            patch.object(gw_driver, "_state", new=lambda _c, r: cdp.next_state(r)),
            patch.object(gw_driver, "_mark_pre_reload", new=AsyncMock()),
            patch.object(gw_driver, "_clear_mouse_pos"),
            patch.object(gw_driver, "_TARGET_REDIRECT_GRACE_S", 0.05),
        ):
            with self.assertRaises(gw_driver.CdpError):
                await gw_driver._ready(lease, cfg, result, False, target_url=target_url)

    async def test_driver_ask_invalidates_tab_modes_when_ready_reloads_same_tab(self):
        target_url = "https://gemini.google.com/app/review12345"
        pool = _FakePool(leased_tab_id="tab_1")
        drv = gw_driver.GeminiWebDriver(pool=pool, config=pool.config)
        drv._tab_modes["tab_1"] = ("fast", "Flash", "low")
        select_mock = AsyncMock()

        async def _fake_ready(_lease, _cfg, res, reset, *, force_reload=False, target_url=""):
            res.url = target_url
            return True

        async def _fake_stream(_cdp, _tid, res, *_args, **_kwargs):
            res.ok = True
            res.status = "ok"
            res.text = "ok"

        with (
            patch.object(gw_driver, "_ready", side_effect=_fake_ready),
            patch.object(gw_driver, "_state", new=AsyncMock(return_value={"count": 1})),
            patch.object(gw_driver, "_select_mode_and_level", new=select_mock),
            patch.object(gw_driver, "_prepare_submission", new=AsyncMock(return_value="")),
            patch.object(gw_driver, "_dispatch_submission", new=AsyncMock()),
            patch.object(drv, "_stream", side_effect=_fake_stream),
        ):
            await drv.ask(
                "continue review",
                new_chat=False,
                tab_id="tab_1",
                target_url=target_url,
                model="auto",
                thinking_level="auto",
            )

        self.assertFalse(select_mock.await_args.kwargs["skip_if_followup"])

    async def test_failed_turn_does_not_overwrite_valid_chat_url(self):
        valid_url = "https://gemini.google.com/app/review12345"
        saved: dict = {}

        class _FakeMgr:
            def _save_session_entry(self, tid: str, entry: dict):
                saved["entry"] = dict(entry)

        class _FailDriver:
            config = SimpleNamespace(port=9222)

            async def ask(self, _prompt, **_kwargs):
                return gw_driver.GeminiWebResult(
                    False,
                    "",
                    status="stalled",
                    error="stalled",
                    tab_id="tab_1",
                    url="https://gemini.google.com/app",
                )

        out = await gw_runner.run_gemini_web_consult(
            prompt="retry",
            conversation_id="tab_1",
            target_url=valid_url,
            driver=_FailDriver(),
        )
        self.assertEqual(out["chatUrl"], "")

        route = SessionRouteDecision(action="resume", effective_conv_id="tab_1")
        job_runner._persist_session_state(
            _FakeMgr(),
            "tab_1",
            usage=TurnUsage("gemini_web", {"chatUrl": valid_url}),
            active_watchdog=None,
            eng="gemini_web",
            mdl="auto",
            readonly=True,
            project_id="proj",
            project_root_key="e:/repo",
            norm_cid="cid1",
            effective_conv_id="tab_1",
            prev_sess={"chatUrl": valid_url},
            handoff_source_sess=None,
            session_route=route,
            quota_before_5h=None,
            tracked_files=[],
            observed_read_meta={},
            current_turn=2,
            retry_round=0,
            discuss_round=0,
            relay_clean="retry",
            job_created_ts=2.0,
            last_status="failed",
            chat_url="https://gemini.google.com/app",
        )
        self.assertEqual(saved["entry"]["chatUrl"], valid_url)


if __name__ == "__main__":
    unittest.main()
