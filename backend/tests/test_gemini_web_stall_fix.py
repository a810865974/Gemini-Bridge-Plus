import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from gemini_bridge.gembridge_ext.gemini_web import driver as drv
from gemini_bridge.gembridge_ext.gemini_web.chrome_pool import ChromePoolConfig, ChromeTabPool


class _FakeCDP:
    pass


class TestGeminiWebStallFix(unittest.IsolatedAsyncioTestCase):
    def _make_driver(self, *, stall_s: float = 90.0, no_output_s: float = 150.0) -> drv.GeminiWebDriver:
        cfg = ChromePoolConfig(
            stall_timeout_s=stall_s,
            no_output_stall_s=no_output_s,
            min_send_interval_s=0.0,
        )
        return drv.GeminiWebDriver(ChromeTabPool(cfg), cfg)

    async def test_metadata_only_chunks_do_not_reset_stall_timer_and_record_snapshot(self):
        d = self._make_driver(stall_s=90.0, no_output_s=150.0)
        result = drv.GeminiWebResult(ok=False, text="")
        chunks = [0]
        clock = [1000.0]
        events: list[float] = []

        async def fake_sleep(dt: float):
            clock[0] += 10.0

        async def fake_read_turn(cdp, task_id, summary_only=True):
            if summary_only:
                chunks[0] += 1
            return {
                "found": True,
                "summaryOnly": summary_only,
                "done": False,
                "protocol": "process_session",
                "sawRequest": True,
                "sawActivity": True,
                "chunkCount": chunks[0],
                "textLength": 0,
                "thoughtsLength": 0,
                "diag": None if summary_only else ["wc_get_err:TypeError"],
            }

        async def fake_state(cdp, res):
            return {
                "count": 1,
                "media": 0,
                "generating": True,
                "loading_ui": True,
                "status_hint": "",
                "last_text_len": 0,
                "retry_visible": False,
                "nonempty": False,
            }

        # Disable zero-signal fast-fail via connector_activated=False to exercise the full 150s stall path
        result.connector_activated = False
        with (
            patch.object(drv, "monotonic", side_effect=lambda: clock[0]),
            patch.object(drv.asyncio, "sleep", side_effect=fake_sleep),
            patch.object(drv, "_poll_stream_snapshot", return_value=None),
            patch.object(drv, "_read_turn", side_effect=fake_read_turn),
            patch.object(drv, "_state", side_effect=fake_state),
            patch.object(drv, "_detect_mcp_approval_card", new=AsyncMock(return_value=None)),
        ):
            await asyncio.wait_for(
                d._stream(
                    _FakeCDP(),
                    "tid-1",
                    result,
                    baseline=0,
                    download_media=False,
                    cancel_event=None,
                    on_event=events.append,
                ),
                timeout=2.0,
            )

        self.assertEqual(result.status, "stalled")
        self.assertGreaterEqual(chunks[0], 10, "Metadata-only chunks grew but must not keep stall timer alive")
        # Outer watchdog keepalive must stop after 30s when there is zero real output
        self.assertTrue(events, "Expected initial keepalive events during first 30s")
        self.assertLess(max(events) - 1000.0, 30.0, f"Keepalive renewed past 30s with zero output: {events}")
        self.assertTrue(
            any(x.startswith("stall_snap:proto=process_session") and "chunks=" in x for x in result.net_tap_diag),
            f"Expected stall_snap in net_tap_diag, got {result.net_tap_diag}",
        )
        self.assertIn("wc_get_err:TypeError", result.net_tap_diag)

    async def test_failed_mcp_approval_click_does_not_emit_approved_or_reset_stall(self):
        d = self._make_driver(stall_s=90.0, no_output_s=150.0)
        result = drv.GeminiWebResult(ok=False, text="")
        progress_msgs: list[str] = []
        clock = [2000.0]

        async def fake_sleep(dt: float):
            clock[0] += 10.0

        async def fake_read_turn(cdp, task_id, summary_only=True):
            return {
                "found": True,
                "summaryOnly": summary_only,
                "done": False,
                "protocol": "process_session",
                "sawRequest": True,
                "sawActivity": True,
                "chunkCount": 1,
                "textLength": 0,
                "thoughtsLength": 0,
            }

        async def fake_state(cdp, res):
            return {
                "count": 1,
                "media": 0,
                "generating": True,
                "loading_ui": False,
                "status_hint": "",
                "last_text_len": 0,
                "retry_visible": False,
                "nonempty": False,
            }

        result.zero_signal_retried = True
        with (
            patch.object(drv, "monotonic", side_effect=lambda: clock[0]),
            patch.object(drv.asyncio, "sleep", side_effect=fake_sleep),
            patch.object(drv, "_MCP_APPROVAL_DELAY_MIN_S", 0.0),
            patch.object(drv, "_MCP_APPROVAL_DELAY_MAX_S", 0.0),
            patch.object(drv, "_poll_stream_snapshot", return_value=None),
            patch.object(drv, "_read_turn", side_effect=fake_read_turn),
            patch.object(drv, "_state", side_effect=fake_state),
            patch.object(
                drv,
                "_detect_mcp_approval_card",
                new=AsyncMock(return_value={"found": True, "fingerprint": "fp-1"}),
            ),
            patch.object(
                drv,
                "_click_mcp_approval_card",
                new=AsyncMock(return_value={"found": True, "cdpClicked": False, "domClicked": False}),
            ),
        ):
            await asyncio.wait_for(
                d._stream(
                    _FakeCDP(),
                    "tid-2",
                    result,
                    baseline=0,
                    download_media=False,
                    cancel_event=None,
                    on_progress=progress_msgs.append,
                ),
                timeout=2.0,
            )

        self.assertEqual(result.status, "stalled")
        self.assertFalse(
            any("已自动允许" in m for m in progress_msgs),
            f"Must not report approved when click failed: {progress_msgs}",
        )

    async def test_force_new_chat_and_missing_id_ignore_old_url(self):
        from gemini_bridge.gembridge_ext.multi_engine import gemini_web_runner as gwr

        calls: list[dict] = []

        class _FakeDriver:
            async def ask(self, prompt, **kwargs):
                calls.append(dict(kwargs))
                return drv.GeminiWebResult(ok=True, text="ok", tab_id="tab-1")

        with patch.object(gwr, "get_gemini_web_driver", new=AsyncMock(return_value=_FakeDriver())):
            res_force = await gwr.run_gemini_web_consult(
                prompt="fresh review",
                conversation_id="tab-old",
                target_url="https://gemini.google.com/app/old123",
                force_new_chat=True,
            )
            res_default = await gwr.run_gemini_web_consult(
                prompt="normal review",
                target_url="https://gemini.google.com/app/old123",
                force_new_chat=False,
            )

        self.assertEqual(res_force["status"], "completed")
        self.assertTrue(calls[0].get("new_chat"))
        self.assertIsNone(calls[0].get("tab_id"))
        self.assertNotIn("reuse_chat_limit", calls[0])

        self.assertEqual(res_default["status"], "completed")
        self.assertTrue(calls[1].get("new_chat"))
        self.assertNotIn("reuse_chat_limit", calls[1])
        self.assertEqual([c["target_url"] for c in calls], ["", ""])

    def test_should_stop_on_exit_preserves_post_retry_stall_only(self):
        retried_stall = drv.GeminiWebResult(ok=False, text="", status="stalled", zero_signal_retried=True)
        first_stall = drv.GeminiWebResult(ok=False, text="", status="stalled", zero_signal_retried=False)
        timed_out = drv.GeminiWebResult(ok=False, text="", status="timeout", zero_signal_retried=True)
        cancelled = drv.GeminiWebResult(ok=False, text="", status="cancelled", zero_signal_retried=True)
        self.assertFalse(drv._should_stop_on_exit(False, True, retried_stall))
        self.assertFalse(drv._should_stop_on_exit(True, False, retried_stall))
        self.assertTrue(drv._should_stop_on_exit(True, True, retried_stall))
        self.assertTrue(drv._should_stop_on_exit(True, False, first_stall))
        self.assertTrue(drv._should_stop_on_exit(True, False, timed_out))
        self.assertTrue(drv._should_stop_on_exit(True, False, cancelled))

    async def test_job_runner_propagates_force_new_chat_for_policies_and_rejected_conv(self):
        import tempfile
        from pathlib import Path
        from gemini_bridge.gembridge_ext.multi_engine.manager import MultiEngineManager
        from gemini_bridge.gembridge_ext.multi_engine import config as me_cfg

        seen: list[tuple[str, bool]] = []

        async def fake_gw(**kwargs):
            seen.append((str(kwargs.get("conversation_id") or ""), bool(kwargs.get("force_new_chat"))))
            return {
                "status": "completed",
                "output": "ok",
                "threadId": "tab-web-1",
                "error": "",
                "errorKind": "",
                "quotaAfter": None,
            }

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            state = Path(tmp) / "state"
            state.mkdir()
            me_cfg.save_multi_engine_config(state, {"geminiWebEnabled": True})
            mgr = MultiEngineManager(state)
            from gemini_bridge.gembridge_ext.multi_engine import job_runner
            with patch.object(job_runner, "run_gemini_web_consult", side_effect=fake_gw):
                # 1) Normal auto without conversation_id -> force_new_chat=False
                await mgr.start_job(
                    engine="gemini_web",
                    prompt="p1",
                    project_root=root,
                    project_id="proj",
                    readonly=True,
                    session_policy="auto",
                    wait_sec=5,
                )
                # 2) Explicit fresh_clean -> force_new_chat=True
                await mgr.start_job(
                    engine="gemini_web",
                    prompt="p2",
                    project_root=root,
                    project_id="proj",
                    readonly=True,
                    conversation_id="tab-web-1",
                    session_policy="fresh_clean",
                    wait_sec=5,
                )
                # 3) Explicit fresh_with_handoff -> force_new_chat=True
                await mgr.start_job(
                    engine="gemini_web",
                    prompt="p3",
                    project_root=root,
                    project_id="proj",
                    readonly=True,
                    conversation_id="tab-web-1",
                    session_policy="fresh_with_handoff",
                    wait_sec=5,
                )
                # 4) Unknown/rejected conversation_id under auto -> cleared + force_new_chat=True
                await mgr.start_job(
                    engine="gemini_web",
                    prompt="p4",
                    project_root=root,
                    project_id="proj",
                    readonly=True,
                    conversation_id="unknown-foreign-conv",
                    session_policy="auto",
                    wait_sec=5,
                )

        self.assertEqual(
            seen,
            [
                ("", False),
                ("", True),
                ("", True),
                ("", True),
            ],
        )

    async def test_zero_signal_early_stall_triggers_at_22s_for_hydrogen_and_32s_for_neon(self):
        for model_name, expected_s in (("4 Hydrogen", 22.0), ("4 Neon", 32.0)):
            with self.subTest(model=model_name):
                d = self._make_driver(stall_s=90.0, no_output_s=150.0)
                result = drv.GeminiWebResult(ok=False, text="", model_applied=model_name)
                clock = [5000.0]

                async def fake_sleep(dt: float):
                    clock[0] += 5.0

                async def fake_read_turn(cdp, task_id, summary_only=True):
                    return {
                        "found": True,
                        "summaryOnly": summary_only,
                        "done": False,
                        "protocol": "process_session",
                        "sawRequest": True,
                        "sawActivity": True,
                        "chunkCount": 2,
                        "textLength": 0,
                        "thoughtsLength": 0,
                    }

                async def fake_state(cdp, res):
                    res.page_visibility = "visible"
                    return {
                        "count": 1,
                        "media": 0,
                        "generating": True,
                        "loading_ui": False,
                        "status_hint": "",
                        "last_text_len": 0,
                        "retry_visible": False,
                        "nonempty": False,
                        "visibility": "visible",
                    }

                with (
                    patch.object(drv, "monotonic", side_effect=lambda: clock[0]),
                    patch.object(drv.asyncio, "sleep", side_effect=fake_sleep),
                    patch.object(drv, "_poll_stream_snapshot", return_value=None),
                    patch.object(drv, "_read_turn", side_effect=fake_read_turn),
                    patch.object(drv, "_state", side_effect=fake_state),
                    patch.object(drv, "_detect_mcp_approval_card", new=AsyncMock(return_value=None)),
                ):
                    await asyncio.wait_for(
                        d._stream(_FakeCDP(), "tid-zs", result, baseline=0, download_media=False, cancel_event=None),
                        timeout=2.0,
                    )
                self.assertEqual(result.status, "zero_signal_stall")
                self.assertEqual(result.page_visibility, "visible")
                self.assertTrue(any(x.startswith("stall_snap:") and "vis=visible" in x for x in result.net_tap_diag))
                self.assertGreaterEqual(clock[0] - 5000.0, expected_s)
                self.assertLess(clock[0] - 5000.0, expected_s + 10.0)

    async def test_ask_zero_signal_retry_and_missing_retry_button_fallback(self):
        from contextlib import asynccontextmanager

        class _MockCDP:
            def __init__(self, retry_pt):
                self._retry_pt = retry_pt

            async def eval(self, expr):
                if "return point(btn)" in expr:
                    return self._retry_pt
                if "gem-menu-item" in expr:
                    return None
                return {"ready": True, "generating": False, "count": 0}

            async def send(self, *a, **kw):
                return {}

        class _MockPool:
            def __init__(self, cdp):
                self._cdp = cdp
                self.send_lock = asyncio.Lock()
                self.dirty: list[str] = []

            def is_dirty(self, tid):
                return False

            def mark_dirty(self, tid):
                self.dirty.append(tid)

            def check_cooldown(self):
                pass

            async def wait_pacing(self):
                pass

            def mark_sent(self):
                pass

            @asynccontextmanager
            async def lease_tab(self, *a, **kw):
                yield drv.TabLease("tab-1", "ws://1", self._cdp, True, 0.0, 0.0)

        # Case 1: zero_signal_stall -> stops generation, waits until generating=False, resubmits in-place 1 time
        pool1 = _MockPool(_MockCDP(retry_pt=None))
        d1 = drv.GeminiWebDriver(pool1, ChromePoolConfig(min_send_interval_s=0.0))
        stream_calls = [0]

        async def fake_stream_ok(self_drv, cdp, tid, res, *a, **kw):
            stream_calls[0] += 1
            if stream_calls[0] == 1:
                res.status = "zero_signal_stall"
                res.net_tap_diag.append("stall_snap:proto=process_session,vis=visible")
            else:
                res.status = "ok"
                res.text = "recovered"

        state_seq = iter([
            {"count": 0, "ready": True, "generating": False},  # initial baseline
            {"count": 0, "ready": True, "generating": True},   # 1st poll after stop: still stopping
            {"count": 0, "ready": True, "generating": False},  # 2nd poll: stopped & idle
        ])
        mock_submit1 = AsyncMock()
        with (
            patch.object(drv, "_ready", new=AsyncMock(return_value={"count": 0, "ready": True, "generating": False})),
            patch.object(drv, "_state", new=AsyncMock(side_effect=lambda *a, **kw: next(state_seq))),
            patch.object(drv, "_select_mode_and_level", new=AsyncMock()),
            patch.object(drv, "_prepare_submission", return_value=None),
            patch.object(drv, "_dispatch_submission", new=mock_submit1),
            patch.object(drv, "_try_stop_generation", new=AsyncMock()) as mock_stop,
            patch.object(drv, "clear_net_tap_turn", new=AsyncMock()),
            patch.object(drv, "begin_net_tap_turn", new=AsyncMock(return_value={"ok": True})),
            patch.object(drv.asyncio, "sleep", new=AsyncMock()),
            patch.object(drv.GeminiWebDriver, "_stream", fake_stream_ok),
        ):
            r1 = await d1.ask("hello")
        self.assertTrue(r1.ok)
        self.assertEqual(r1.text, "recovered")
        self.assertTrue(r1.zero_signal_retried)
        self.assertEqual(mock_submit1.await_count, 2)
        mock_stop.assert_awaited()

        # Case 2: zero_signal_stall -> page never finishes stopping before deadline -> converts cleanly to stalled
        pool2 = _MockPool(_MockCDP(retry_pt=None))
        d2 = drv.GeminiWebDriver(pool2, ChromePoolConfig(min_send_interval_s=0.0))

        async def fake_stream_stall(self_drv, cdp, tid, res, *a, **kw):
            res.status = "zero_signal_stall"
            res.net_tap_diag.append("stall_snap:proto=process_session,vis=visible")

        clk = [100.0]

        def fake_mono():
            clk[0] += 2.0
            return clk[0]

        mock_submit2 = AsyncMock()
        with (
            patch.object(drv, "_ready", new=AsyncMock(return_value={"count": 0, "ready": True, "generating": False})),
            patch.object(drv, "_state", new=AsyncMock(return_value={"count": 0, "ready": True, "generating": True})),
            patch.object(drv, "_select_mode_and_level", new=AsyncMock()),
            patch.object(drv, "_prepare_submission", return_value=None),
            patch.object(drv, "_dispatch_submission", new=mock_submit2),
            patch.object(drv, "_try_stop_generation", new=AsyncMock()),
            patch.object(drv, "clear_net_tap_turn", new=AsyncMock()),
            patch.object(drv, "monotonic", side_effect=fake_mono),
            patch.object(drv.asyncio, "sleep", new=AsyncMock()),
            patch.object(drv.GeminiWebDriver, "_stream", fake_stream_stall),
        ):
            r2 = await d2.ask("hello")
        self.assertFalse(r2.ok)
        self.assertEqual(r2.status, "stalled")
        self.assertFalse(r2.zero_signal_retried)
        self.assertEqual(mock_submit2.await_count, 1)
        self.assertIn("tab-1", pool2.dirty)
        self.assertTrue(any(x.startswith("stall_snap:") for x in r2.net_tap_diag))

    async def test_batched_stream_poll_uses_single_cdp_eval(self) -> None:
        eval_calls: list[str] = []

        class _BatchedCdp:
            async def eval(self, expr: str, timeout: float = 5.0):
                eval_calls.append(expr)
                return {
                    "turn": {
                        "installed": True,
                        "found": True,
                        "done": True,
                        "text": "ok",
                        "textLength": 2,
                        "thoughtsLength": 0,
                        "chunkCount": 1,
                        "sawRequest": True,
                        "protocol": "process_session",
                    },
                    "state": {
                        "count": 1,
                        "generating": False,
                        "loading_ui": False,
                        "status_hint": "",
                        "media": 0,
                        "visibility": "visible",
                        "viewport": "1267x694",
                        "url": "https://gemini.google.com/app/test",
                    },
                    "mcpCard": None,
                }

        driver = drv.GeminiWebDriver()
        res = drv.GeminiWebResult(ok=False, text="")
        await driver._stream(_BatchedCdp(), "task-batch-1", res, baseline=0, download_media=False, cancel_event=None)
        self.assertEqual(len(eval_calls), 1)
        self.assertEqual(res.text, "ok")
        self.assertEqual(res.page_visibility, "visible")
        self.assertEqual(res.viewport, "1267x694")

    async def test_narrowed_send_lock_prepares_outside_lock_and_dispatches_inside(self) -> None:
        from contextlib import asynccontextmanager

        class _FakeCdp:
            async def eval(self, expr: str, timeout: float = 5.0):
                return {"count": 0, "ready": True, "generating": False}

            async def send(self, *a, **kw):
                return {}

        class _FakePool:
            def __init__(self) -> None:
                self.send_lock = asyncio.Lock()
                self.config = drv.ChromePoolConfig()
                self.dirty: list[str] = []

            def check_cooldown(self) -> None:
                pass

            def is_dirty(self, tab_id: str) -> bool:
                return False

            def consume_dirty(self, tab_id: str) -> bool:
                return False

            def mark_dirty(self, tab_id: str) -> None:
                self.dirty.append(tab_id)

            async def wait_pacing(self) -> None:
                pass

            def mark_sent(self) -> None:
                pass

            @asynccontextmanager
            async def lease_tab(self, *a, **kw):
                yield drv.TabLease(
                    tab_id="tab-1", ws_url="ws://x", cdp=_FakeCdp(),
                    reused=True, idle_seconds=0.0, created_at=0.0,
                )

        pool = _FakePool()
        driver = drv.GeminiWebDriver(pool=pool)
        lock_states: dict[str, bool] = {}

        async def fake_prepare(*a, **kw):
            lock_states["prepare_locked"] = pool.send_lock.locked()
            return None

        async def fake_dispatch(*a, **kw):
            lock_states["dispatch_locked"] = pool.send_lock.locked()

        async def fake_stream(self_drv, cdp, tid, res, *a, **kw):
            res.ok = True
            res.status = "ok"
            res.text = "done"

        with (
            patch.object(drv, "_ready", new=AsyncMock(return_value={"count": 0})),
            patch.object(drv, "install_net_tap", new=AsyncMock(return_value={"ok": True})),
            patch.object(drv, "_select_mode_and_level", new=AsyncMock()),
            patch.object(drv, "_prepare_submission", side_effect=fake_prepare),
            patch.object(drv, "_dispatch_submission", side_effect=fake_dispatch),
            patch.object(drv, "clear_net_tap_turn", new=AsyncMock()),
            patch.object(drv.GeminiWebDriver, "_stream", fake_stream),
        ):
            r = await driver.ask("hello")
        self.assertTrue(r.ok, f"unexpected error: {r.status} / {r.error}")
        self.assertFalse(lock_states["prepare_locked"])
        self.assertTrue(lock_states["dispatch_locked"])

    async def test_followup_stale_dom_text_does_not_block_zero_signal_early_stall(self) -> None:
        clock = [100.0]

        async def fake_sleep(dt: float) -> None:
            clock[0] += max(float(dt), 1.0)

        async def fake_read_turn(cdp, task_id, summary_only=True):
            return {
                "installed": True,
                "found": True,
                "done": False,
                "text": "",
                "textLength": 0,
                "thoughtsLength": 0,
                "chunkCount": 2,
                "sawRequest": True,
                "sawActivity": True,
                "protocol": "process_session",
            }

        async def fake_state(cdp, result):
            # Follow-up turn: count == baseline (fresh=False), last_text_len still reflects R1's 2892 chars!
            result.page_visibility = "visible"
            result.viewport = "1267x694"
            return {
                "count": 1,
                "generating": True,
                "loading_ui": False,
                "status_hint": "",
                "media": 0,
                "last_text_len": 2892,
                "retry_visible": False,
                "visibility": "visible",
                "viewport": "1267x694",
            }

        driver = drv.GeminiWebDriver()
        res = drv.GeminiWebResult(ok=False, text="", model_applied="4 Hydrogen")
        with (
            patch.object(drv, "monotonic", side_effect=lambda: clock[0]),
            patch.object(drv.asyncio, "sleep", side_effect=fake_sleep),
            patch.object(drv, "_poll_stream_snapshot", return_value=None),
            patch.object(drv, "_read_turn", side_effect=fake_read_turn),
            patch.object(drv, "_state", side_effect=fake_state),
            patch.object(drv, "_detect_mcp_approval_card", new=AsyncMock(return_value=None)),
        ):
            await driver._stream(object(), "task-r2-stale-dom", res, baseline=1, download_media=False, cancel_event=None)
        self.assertEqual(res.status, "zero_signal_stall")
        self.assertFalse(res.zero_signal_fresh)
        self.assertLess(clock[0] - 100.0, 30.0)

    async def test_dom_fallback_recovers_completed_reply_when_net_tap_missed_text(self) -> None:
        clock = [200.0]

        async def fake_sleep(dt: float) -> None:
            clock[0] += max(0.25, dt)

        async def fake_read_turn(_cdp, _task_id, summary_only=True):
            return {
                "installed": True,
                "found": True,
                "protocol": "process_session",
                "sawRequest": True,
                "sawActivity": True,
                "chunkCount": 6,
                "textLength": 0,
                "thoughtsLength": 201,
                "done": False,
                "end": False,
            }

        async def fake_state(_cdp, _res):
            return {
                "count": 1,
                "media": 0,
                "downloads": 0,
                "generating": False,
                "loading_ui": False,
                "retry_visible": True,
                "last_text_len": 636,
                "status_hint": "Gemini 说",
                "nonempty": False,
            }

        fake_cdp = AsyncMock()
        fake_cdp.eval = AsyncMock(return_value="结论：PASS（无 P0 / P1 / P2 问题）")

        driver = drv.GeminiWebDriver()
        res = drv.GeminiWebResult(ok=False, text="", model_applied="Neon")
        with (
            patch.object(drv, "monotonic", side_effect=lambda: clock[0]),
            patch.object(drv.asyncio, "sleep", side_effect=fake_sleep),
            patch.object(drv, "_poll_stream_snapshot", return_value=None),
            patch.object(drv, "_read_turn", side_effect=fake_read_turn),
            patch.object(drv, "_state", side_effect=fake_state),
            patch.object(drv, "_detect_mcp_approval_card", new=AsyncMock(return_value=None)),
        ):
            await driver._stream(fake_cdp, "task-dom-fb", res, baseline=0, download_media=False, cancel_event=None)
        self.assertEqual(res.text, "结论：PASS（无 P0 / P1 / P2 问题）")
        self.assertEqual(res.source, "dom_fallback")
        self.assertNotEqual(res.status, "stalled")
        self.assertLess(clock[0] - 200.0, 10.0)

    async def test_mid_thinking_stall_exits_early_instead_of_waiting_360s(self) -> None:
        clock = [300.0]

        async def fake_sleep(dt: float) -> None:
            clock[0] += 5.0

        async def fake_read_turn(_cdp, _task_id, summary_only=True):
            return {
                "installed": True,
                "found": True,
                "protocol": "process_session",
                "sawRequest": True,
                "sawActivity": True,
                "chunkCount": 5,
                "textLength": 0,
                "thoughtsLength": 201,
                "done": False,
                "end": False,
            }

        async def fake_state(_cdp, _res):
            return {
                "count": 1,
                "media": 0,
                "downloads": 0,
                "generating": True,
                "loading_ui": False,
                "retry_visible": False,
                "last_text_len": 0,
                "status_hint": "Reviewing code changes",
                "nonempty": False,
            }

        driver = drv.GeminiWebDriver()
        res = drv.GeminiWebResult(ok=False, text="", model_applied="Neon")
        with (
            patch.object(drv, "monotonic", side_effect=lambda: clock[0]),
            patch.object(drv.asyncio, "sleep", side_effect=fake_sleep),
            patch.object(drv, "_poll_stream_snapshot", return_value=None),
            patch.object(drv, "_read_turn", side_effect=fake_read_turn),
            patch.object(drv, "_state", side_effect=fake_state),
            patch.object(drv, "_detect_mcp_approval_card", new=AsyncMock(return_value=None)),
        ):
            await driver._stream(object(), "task-think-stall", res, baseline=0, download_media=False, cancel_event=None)
        self.assertEqual(res.status, "zero_signal_stall")
        self.assertTrue(res.zero_signal_fresh)
        self.assertIn("思考阶段停滞", res.error)
        self.assertLess(clock[0] - 300.0, 110.0)

    async def test_empty_shell_with_generic_hint_triggers_empty_response_quickly(self) -> None:
        clock = [500.0]

        async def fake_sleep(dt: float):
            clock[0] += 2.0

        async def fake_read_turn(_cdp, _tid, summary_only=True):
            return {
                "found": True,
                "summaryOnly": summary_only,
                "protocol": "process_session",
                "sawRequest": True,
                "sawActivity": True,
                "chunkCount": 5,
                "textLength": 0,
                "thoughtsLength": 0,
                "done": False,
                "end": False,
            }

        async def fake_state(_cdp, _res):
            return {
                "count": 1,
                "media": 0,
                "downloads": 0,
                "generating": False,
                "loading_ui": False,
                "retry_visible": False,
                "last_text_len": 0,
                "status_hint": "Gemini 说",
                "nonempty": False,
            }

        driver = drv.GeminiWebDriver()
        res = drv.GeminiWebResult(ok=False, text="", model_applied="Neon")
        with (
            patch.object(drv, "monotonic", side_effect=lambda: clock[0]),
            patch.object(drv.asyncio, "sleep", side_effect=fake_sleep),
            patch.object(drv, "_poll_stream_snapshot", return_value=None),
            patch.object(drv, "_read_turn", side_effect=fake_read_turn),
            patch.object(drv, "_state", side_effect=fake_state),
            patch.object(drv, "_detect_mcp_approval_card", new=AsyncMock(return_value=None)),
        ):
            await driver._stream(object(), "task-empty-shell", res, baseline=0, download_media=False, cancel_event=None)
        self.assertEqual(res.status, "empty_response")
        self.assertIn("空壳", res.error)
        self.assertLess(clock[0] - 500.0, 20.0)

    async def test_heartbeat_chunks_after_thoughts_do_not_extend_stall_timer(self) -> None:
        clock = [600.0]
        chunks = [3]

        async def fake_sleep(dt: float):
            clock[0] += 10.0

        async def fake_read_turn(_cdp, _tid, summary_only=True):
            chunks[0] += 1
            return {
                "found": True,
                "summaryOnly": summary_only,
                "protocol": "process_session",
                "sawRequest": True,
                "sawActivity": True,
                "chunkCount": chunks[0],
                "textLength": 0,
                "thoughtsLength": 201,
                "done": False,
                "end": False,
            }

        async def fake_state(_cdp, _res):
            return {
                "count": 1,
                "media": 0,
                "downloads": 0,
                "generating": True,
                "loading_ui": False,
                "retry_visible": False,
                "last_text_len": 0,
                "status_hint": "",
                "nonempty": False,
            }

        driver = drv.GeminiWebDriver()
        res = drv.GeminiWebResult(ok=False, text="", model_applied="Neon")
        with (
            patch.object(drv, "monotonic", side_effect=lambda: clock[0]),
            patch.object(drv.asyncio, "sleep", side_effect=fake_sleep),
            patch.object(drv, "_poll_stream_snapshot", return_value=None),
            patch.object(drv, "_read_turn", side_effect=fake_read_turn),
            patch.object(drv, "_state", side_effect=fake_state),
            patch.object(drv, "_detect_mcp_approval_card", new=AsyncMock(return_value=None)),
        ):
            await driver._stream(object(), "task-hb-stall", res, baseline=0, download_media=False, cancel_event=None)
        self.assertEqual(res.status, "zero_signal_stall")
        self.assertIn("思考阶段停滞", res.error)
        self.assertLess(clock[0] - 600.0, 115.0)

    async def test_empty_shell_does_not_fire_during_active_tool_hint(self) -> None:
        clock = [700.0]
        step = [0]

        async def fake_sleep(dt: float):
            clock[0] += 3.0

        async def fake_read_turn(_cdp, _tid, summary_only=True):
            step[0] += 1
            if step[0] >= 6:
                return {
                    "found": True,
                    "summaryOnly": summary_only,
                    "protocol": "process_session",
                    "sawRequest": True,
                    "sawActivity": True,
                    "chunkCount": 6,
                    "text": "工具执行完毕后的回复",
                    "textLength": 10,
                    "thoughtsLength": 0,
                    "done": True,
                    "end": True,
                }
            return {
                "found": True,
                "summaryOnly": summary_only,
                "protocol": "process_session",
                "sawRequest": True,
                "sawActivity": True,
                "chunkCount": 2,
                "textLength": 0,
                "thoughtsLength": 0,
                "done": False,
                "end": False,
            }

        async def fake_state(_cdp, _res):
            return {
                "count": 1,
                "media": 0,
                "downloads": 0,
                "generating": False,
                "loading_ui": False,
                "retry_visible": False,
                "last_text_len": 0,
                "status_hint": "正在连接 ArcPilot",
                "nonempty": False,
            }

        driver = drv.GeminiWebDriver()
        res = drv.GeminiWebResult(ok=False, text="", model_applied="Neon")
        with (
            patch.object(drv, "monotonic", side_effect=lambda: clock[0]),
            patch.object(drv.asyncio, "sleep", side_effect=fake_sleep),
            patch.object(drv, "_poll_stream_snapshot", return_value=None),
            patch.object(drv, "_read_turn", side_effect=fake_read_turn),
            patch.object(drv, "_state", side_effect=fake_state),
            patch.object(drv, "_detect_mcp_approval_card", new=AsyncMock(return_value=None)),
        ):
            await driver._stream(object(), "task-tool-wait", res, baseline=0, download_media=False, cancel_event=None)
        self.assertEqual(res.status, "ok")
        self.assertEqual(res.text, "工具执行完毕后的回复")

    async def test_empty_shell_does_not_fire_after_mcp_card_click_with_empty_hint(self) -> None:
        clock = [800.0]
        step = [0]

        async def fake_sleep(dt: float):
            clock[0] += 8.0

        async def fake_read_turn(_cdp, _tid, summary_only=True):
            step[0] += 1
            if step[0] >= 8:
                return {
                    "found": True,
                    "summaryOnly": summary_only,
                    "protocol": "process_session",
                    "sawRequest": True,
                    "sawActivity": True,
                    "chunkCount": 4,
                    "text": "MCP 审批后正常回复",
                    "textLength": 10,
                    "thoughtsLength": 0,
                    "done": True,
                    "end": True,
                }
            return {
                "found": True,
                "summaryOnly": summary_only,
                "protocol": "process_session",
                "sawRequest": True,
                "sawActivity": True,
                "chunkCount": 2,
                "textLength": 0,
                "thoughtsLength": 0,
                "done": False,
                "end": False,
            }

        async def fake_state(_cdp, _res):
            return {
                "count": 1,
                "media": 0,
                "downloads": 0,
                "generating": False,
                "loading_ui": False,
                "retry_visible": False,
                "last_text_len": 0,
                "status_hint": "",
                "nonempty": False,
            }

        async def fake_detect_card(_cdp, include_last=False):
            if step[0] <= 2:
                return {"found": True, "fingerprint": "tool-fp-1", "choice": "allow_once", "buttonText": "允许"}
            return None

        driver = drv.GeminiWebDriver()
        res = drv.GeminiWebResult(ok=False, text="", model_applied="Neon")
        with (
            patch.object(drv, "monotonic", side_effect=lambda: clock[0]),
            patch.object(drv.asyncio, "sleep", side_effect=fake_sleep),
            patch.object(drv, "_poll_stream_snapshot", return_value=None),
            patch.object(drv, "_read_turn", side_effect=fake_read_turn),
            patch.object(drv, "_state", side_effect=fake_state),
            patch.object(drv, "_detect_mcp_approval_card", side_effect=fake_detect_card),
            patch.object(drv, "_click_mcp_approval_card", new=AsyncMock(return_value={"cdpClicked": True})),
        ):
            await driver._stream(object(), "task-mcp-click-wait", res, baseline=0, download_media=False, cancel_event=None)
        self.assertEqual(res.status, "ok")
        self.assertEqual(res.text, "MCP 审批后正常回复")


if __name__ == "__main__":
    unittest.main()
