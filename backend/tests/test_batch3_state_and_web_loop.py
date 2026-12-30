"""Batch 3 regression tests: QuotaModelsManager/JobRegistry state ownership & persistent web loop."""
from __future__ import annotations

import asyncio
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from gemini_bridge.gembridge_ext.gemini_web import ChromePoolConfig, GeminiWebResult  # noqa: E402
from gemini_bridge.gembridge_ext.multi_engine import (  # noqa: E402
    gemini_web_runner as gwr,
    job_runner,
    quota_models,
)
from gemini_bridge.gembridge_ext.multi_engine.job_registry import JobRegistry  # noqa: E402
from gemini_bridge.gembridge_ext.multi_engine.manager import MultiEngineManager  # noqa: E402
from gemini_bridge.gembridge_ext.multi_engine.quota_models import QuotaModelsManager  # noqa: E402


class TestQuotaModelsOwnership(unittest.TestCase):
    def test_zero_mgr_state_back_references_in_quota_models_source(self) -> None:
        src = Path(quota_models.__file__).read_text(encoding="utf-8")
        forbidden = (
            r"self\._mgr\._quota_",
            r"self\._mgr\._models_",
            r"self\._mgr\._latest_5h_quota",
            r"self\._mgr\._save_quota_cache",
        )
        for pattern in forbidden:
            self.assertEqual(
                re.findall(pattern, src),
                [],
                f"Forbidden back-reference {pattern!r} found in quota_models.py",
            )

    def test_standalone_quota_models_manager_owns_state_and_inflight_lease(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp).resolve()
            qm = QuotaModelsManager(state=state)
            self.assertIsNone(qm._quota_cache)
            self.assertEqual(qm._latest_5h_quota, {})
            self.assertIsNone(qm._models_cache)
            self.assertIsNone(qm._models_inflight)

            qm.save_quota_cache({
                "gpt5h": {"remaining": 82},
                "agy5h": {"remaining": 64},
                "web5h": {"remaining": 91},
                "web2_5h": {"remaining": 45},
            })
            self.assertEqual(
                qm.get_latest_5h_quotas(),
                {"codex": 82, "agy": 64, "gemini_web": 91, "gemini_web_2": 45},
            )
            self.assertTrue(qm.sync_quota_cache_config({"codexEnabled": False}))
            self.assertFalse(qm._quota_cache[1]["codexEnabled"])

            # Cross-process inflight marker lease remains intact
            marker = qm._touch_inflight_marker("gemini_web")
            self.assertIsNotNone(marker)
            self.assertTrue(qm._is_quota_fetch_inflight("gemini_web"))
            qm._clear_inflight_marker(marker)
            self.assertFalse(qm._is_quota_fetch_inflight("gemini_web"))

            # Models cache + cached codex models helper
            qm._models_cache = (time.monotonic(), {"codexModels": [{"id": "gpt-5.4"}]})
            self.assertEqual(qm.get_cached_codex_models(), [{"id": "gpt-5.4"}])

    def test_manager_forwards_quota_and_models_properties_without_duplicate_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = MultiEngineManager(Path(tmp))
            for attr in (
                "_quota_cache",
                "_latest_5h_quota",
                "_quota_file_lock",
                "_models_cache",
                "_models_guard",
                "_models_inflight",
            ):
                self.assertNotIn(attr, mgr.__dict__, f"{attr} should be owned by QuotaModelsManager")
                self.assertIn(attr, mgr._quota_models.__dict__)

            mgr._latest_5h_quota["codex"] = 73
            self.assertEqual(mgr._quota_models._latest_5h_quota["codex"], 73)
            self.assertEqual(mgr._get_latest_5h_quotas()["codex"], 73)

            mgr._models_cache = (time.monotonic(), {"codexModels": [{"id": "gpt-5.4-mini"}]})
            self.assertEqual(mgr.get_cached_codex_models(), [{"id": "gpt-5.4-mini"}])
            self.assertEqual(job_runner._read_cached_codex_models(mgr), [{"id": "gpt-5.4-mini"}])

            # Compatibility with Mock mgr and SimpleNamespace(_quota_models=...)
            mock_none = Mock(_models_cache=None)
            self.assertEqual(job_runner._read_cached_codex_models(mock_none), [])
            mock_tuple = Mock(_models_cache=(1.0, {"codexModels": [{"id": "mock-m"}]}))
            self.assertEqual(job_runner._read_cached_codex_models(mock_tuple), [{"id": "mock-m"}])
            ns = SimpleNamespace(_quota_models=mgr._quota_models)
            self.assertEqual(job_runner._read_cached_codex_models(ns), [{"id": "gpt-5.4-mini"}])


class TestJobRegistryOwnership(unittest.TestCase):
    def test_manager_delegates_job_state_to_job_registry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = MultiEngineManager(Path(tmp))
            for attr in ("_jobs", "_slot_inflight", "_workers", "_cancel_events", "_done_events"):
                self.assertNotIn(attr, mgr.__dict__, f"{attr} should be owned by JobRegistry")

            self.assertIs(mgr._jobs, mgr._job_registry.jobs)
            self.assertIs(mgr._slot_inflight, mgr._job_registry.slot_inflight)
            self.assertIs(mgr._workers, mgr._job_registry.workers)
            self.assertIs(mgr._cancel_events, mgr._job_registry.cancel_events)
            self.assertIs(mgr._done_events, mgr._job_registry.done_events)

    def test_job_registry_lifecycle_prune_list_slots_and_cancel(self) -> None:
        pruned: list[str] = []
        reg = JobRegistry(max_jobs=2, on_prune_job=pruned.append)

        async def _run() -> None:
            e1_c, e1_d = asyncio.Event(), asyncio.Event()
            e2_c, e2_d = asyncio.Event(), asyncio.Event()
            e3_c, e3_d = asyncio.Event(), asyncio.Event()
            e4_c, e4_d = asyncio.Event(), asyncio.Event()

            reg.register_job("j1", {"jobId": "j1", "engine": "codex", "status": "completed", "projectId": "p1", "createdTs": 1.0}, e1_c, e1_d)
            reg.register_job("j2", {"jobId": "j2", "engine": "gemini_web", "status": "running", "projectId": "p1", "createdTs": 2.0}, e2_c, e2_d)
            reg.register_job("j3", {"jobId": "j3", "engine": "agy", "status": "completed", "projectId": "p2", "createdTs": 3.0}, e3_c, e3_d)
            reg.register_job("j4", {"jobId": "j4", "engine": "codex", "status": "completed", "projectId": "p1", "createdTs": 4.0}, e4_c, e4_d)

            # j1 pruned, j2 retained because it is still running
            self.assertNotIn("j1", reg.jobs)
            self.assertNotIn("j1", reg.cancel_events)
            self.assertNotIn("j1", reg.done_events)
            self.assertIn("j2", reg.jobs)
            self.assertEqual(pruned, ["j1"])
            self.assertEqual(reg.get_job_project_id("j3"), "p2")
            self.assertIsNone(reg.get_job_project_id("missing"))

            # list_jobs ordering, project filter, and include_running
            self.assertEqual([j["jobId"] for j in reg.list_jobs(limit=1, include_running=True)], ["j4", "j2"])
            self.assertEqual([j["jobId"] for j in reg.list_jobs(project_id="p1")], ["j4", "j2"])

            # slot reservation & load tracking
            self.assertEqual(reg.reserve_gemini_web_slot("gemini_web"), "1")
            self.assertEqual(reg.reserve_gemini_web_slot("gemini_web_2"), "2")
            self.assertEqual(reg.slot_inflight, {"1": 1, "2": 1})
            self.assertEqual(reg.gemini_web_slot_load("gemini_web"), 1)
            reg.release_gemini_web_slot("gemini_web")
            self.assertEqual(reg.gemini_web_slot_load("gemini_web"), 1)  # j2 is still running
            reg.release_gemini_web_slot("gemini_web_2")
            self.assertEqual(reg.slot_inflight, {"1": 0, "2": 0})

            # cancel_job respects project_id and triggers cancel_event
            denied = reg.cancel_job("j2", project_id="p2")
            self.assertFalse(denied["ok"])
            ok_cancel = reg.cancel_job("j2", project_id="p1")
            self.assertTrue(ok_cancel["ok"])
            self.assertTrue(e2_c.is_set())
            self.assertEqual(reg.jobs["j2"]["progress"], "正在中止...")

            # wait_for_job wakes up when done_event is set
            async def _finish_j2() -> None:
                await asyncio.sleep(0.02)
                reg.jobs["j2"]["status"] = "interrupted"
                e2_d.set()

            finisher = asyncio.create_task(_finish_j2())
            waited = await reg.wait_for_job("j2", wait_sec=2, project_id="p1")
            await finisher
            self.assertIsNotNone(waited)
            self.assertEqual(waited["status"], "interrupted")

            # cancel_and_drain_workers drains live worker tasks
            worker_cancelled = False

            async def _worker() -> None:
                nonlocal worker_cancelled
                await e3_c.wait()
                worker_cancelled = True

            task = asyncio.create_task(_worker())
            reg.workers.add(task)
            await reg.cancel_and_drain_workers()
            self.assertTrue(worker_cancelled)
            self.assertTrue(task.done())

        asyncio.run(_run())


class TestGeminiWebPersistentLoop(unittest.TestCase):
    def tearDown(self) -> None:
        asyncio.run(gwr.close_gemini_web_driver())

    def test_deleted_multi_loop_symbols_absent_from_source(self) -> None:
        src = Path(gwr.__file__).read_text(encoding="utf-8")
        for symbol in ("_DRIVER_LOOPS", "_wait_for_owner_drain", "_get_slot_unlocked", "_set_slot_unlocked"):
            self.assertNotIn(symbol, src, f"{symbol} must be removed from gemini_web_runner.py")
            self.assertFalse(hasattr(gwr, symbol))

    def test_driver_reused_across_independent_asyncio_runs_and_threads(self) -> None:
        cfg = ChromePoolConfig(port=9581)
        drv1 = asyncio.run(gwr.get_gemini_web_driver(cfg))
        loop1 = gwr._get_web_loop()
        self.assertTrue(loop1.is_running())
        self.assertIsNotNone(gwr._WEB_LOOP_THREAD)
        self.assertTrue(gwr._WEB_LOOP_THREAD.daemon)

        drv2 = asyncio.run(gwr.get_gemini_web_driver(cfg))
        loop2 = gwr._get_web_loop()
        self.assertIs(drv1, drv2)
        self.assertIs(loop1, loop2)
        self.assertFalse(drv1.pool._closed)

        from_thread: list[object] = []

        def _worker() -> None:
            from_thread.append(asyncio.run(gwr.get_gemini_web_driver(cfg)))
            from_thread.append(asyncio.run(gwr._run_on_web_loop(self._current_loop())))

        t = threading.Thread(target=_worker)
        t.start()
        t.join(timeout=5.0)
        self.assertEqual(len(from_thread), 2)
        self.assertIs(from_thread[0], drv1)
        self.assertIs(from_thread[1], loop1)

        # close_gemini_web_driver cleans up pool and clears slot; next call creates fresh driver on same loop
        asyncio.run(gwr.close_gemini_web_driver("gemini_web"))
        self.assertTrue(drv1.pool._closed)
        self.assertIsNone(gwr._DRIVERS["gemini_web"])

        drv3 = asyncio.run(gwr.get_gemini_web_driver(cfg))
        self.assertIsNot(drv3, drv1)
        self.assertIs(gwr._get_web_loop(), loop1)

    @staticmethod
    async def _current_loop() -> asyncio.AbstractEventLoop:
        return asyncio.get_running_loop()

    def test_cancellation_propagates_to_persistent_web_loop(self) -> None:
        started = threading.Event()
        inner_cancelled = threading.Event()

        async def _blocking_on_web_loop() -> None:
            started.set()
            try:
                await asyncio.sleep(30.0)
            except asyncio.CancelledError:
                inner_cancelled.set()
                raise

        async def _run() -> None:
            task = asyncio.create_task(gwr._run_on_web_loop(_blocking_on_web_loop()))
            self.assertTrue(await asyncio.to_thread(started.wait, 3.0))
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        asyncio.run(_run())
        self.assertTrue(inner_cancelled.wait(3.0))

    def test_consult_runs_managed_driver_on_web_loop_with_cancel_and_callback_bridging(self) -> None:
        web_loop = gwr._get_web_loop()
        cfg = {"geminiWebPort": 9582}
        drv = asyncio.run(gwr.get_gemini_web_driver(gwr.build_chrome_pool_config(cfg)))

        ask_loops: list[asyncio.AbstractEventLoop] = []
        callback_loops: list[asyncio.AbstractEventLoop] = []

        async def _fake_ask(prompt: str, **kwargs) -> GeminiWebResult:
            ask_loops.append(asyncio.get_running_loop())
            cb = kwargs.get("on_model_applied")
            if callable(cb):
                cb("Neon", "medium")
            cancel_ev = kwargs.get("cancel_event")
            if prompt == "cancel-me" and cancel_ev is not None:
                await asyncio.wait_for(cancel_ev.wait(), timeout=3.0)
                return GeminiWebResult(ok=False, text="", status="cancelled", tab_id="tab-x")
            return GeminiWebResult(ok=True, text=f"reply:{prompt}", status="ok", tab_id="tab-x")

        with patch.object(drv, "ask", side_effect=_fake_ask):
            async def _turn_ok() -> dict:
                caller_loop = asyncio.get_running_loop()
                got_cb = asyncio.Event()

                def _on_model(_m: str, _e: str) -> None:
                    callback_loops.append(asyncio.get_running_loop())
                    got_cb.set()

                out = await gwr.run_gemini_web_consult(
                    prompt="first", config=cfg, on_model_applied=_on_model,
                )
                await asyncio.wait_for(got_cb.wait(), timeout=2.0)
                self.assertEqual(callback_loops[-1], caller_loop)
                return out

            async def _turn_cancel() -> dict:
                ev = asyncio.Event()

                async def _trigger() -> None:
                    await asyncio.sleep(0.03)
                    ev.set()

                trig = asyncio.create_task(_trigger())
                try:
                    return await gwr.run_gemini_web_consult(
                        prompt="cancel-me", config=cfg, cancel_event=ev,
                    )
                finally:
                    await trig

            r1 = asyncio.run(_turn_ok())
            r2 = asyncio.run(_turn_cancel())

        self.assertEqual(r1["status"], "completed")
        self.assertEqual(r1["assistantText"], "reply:first")
        self.assertEqual(r2["status"], "interrupted")
        self.assertEqual(r2["errorKind"], "cancelled")
        self.assertEqual(ask_loops, [web_loop, web_loop])

    def test_job_registry_and_session_store_copy_isolation(self) -> None:
        from gemini_bridge.gembridge_ext.multi_engine.session_store import SessionStore

        reg = JobRegistry()
        raw_job = {
            "jobId": "j_iso",
            "engine": "codex",
            "status": "completed",
            "projectId": "p1",
            "createdTs": 1.0,
            "changedFiles": ["a.py"],
            "liveChangedFiles": [{"path": "a.py", "state": "edited"}],
            "tokenUsage": {"input": 10, "nested": {"k": 1}},
        }
        reg.register_job("j_iso", raw_job, asyncio.Event(), asyncio.Event())

        listed = reg.list_jobs()
        listed[0]["changedFiles"].append("mutated.py")
        listed[0]["liveChangedFiles"][0]["state"] = "mutated_list"
        listed[0]["tokenUsage"]["nested"]["k"] = 777
        self.assertEqual(raw_job["changedFiles"], ["a.py"])
        self.assertEqual(raw_job["liveChangedFiles"][0]["state"], "edited")
        self.assertEqual(raw_job["tokenUsage"]["nested"]["k"], 1)

        snap = reg.get_job("j_iso")
        self.assertIsNotNone(snap)
        snap["changedFiles"].append("mutated2.py")
        snap["liveChangedFiles"][0]["state"] = "broken"
        snap["tokenUsage"]["nested"]["k"] = 999
        self.assertEqual(raw_job["changedFiles"], ["a.py"])
        self.assertEqual(raw_job["liveChangedFiles"][0]["state"], "edited")
        self.assertEqual(raw_job["tokenUsage"]["nested"]["k"], 1)

        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            entry = {"turnCount": 1, "meta": {"tags": ["a"]}}
            store.save_session_entry("c1", entry)
            entry["meta"]["tags"].append("external_write")

            got = store.get_session_entry("c1")
            self.assertEqual(got, {"turnCount": 1, "meta": {"tags": ["a"]}})
            got["meta"]["tags"].append("external_read")
            self.assertEqual(store.get_session_entry("c1"), {"turnCount": 1, "meta": {"tags": ["a"]}})


if __name__ == "__main__":
    unittest.main()
