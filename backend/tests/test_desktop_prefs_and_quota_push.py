"""Regression tests for desktop prefs persistence across service restarts and Web quota push routing."""
from __future__ import annotations

from pathlib import Path
import sqlite3
import tempfile
import unittest

from gemini_bridge.control_store import Store
from gemini_bridge.desktop_ui import (
    ApprovalWatcher,
    ServiceController,
    load_desktop_prefs,
    save_desktop_prefs,
)


class DesktopPrefsAndQuotaPushTests(unittest.TestCase):
    def test_service_start_preserves_notify_and_hud_dock_prefs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            ctrl = ServiceController(state_dir, runner=lambda *a, **kw: None)
            prefs = load_desktop_prefs(state_dir)
            prefs["desktopNotify"] = False
            prefs["hudDockEnabled"] = False
            prefs["hudFollowMinimize"] = False
            save_desktop_prefs(state_dir, prefs)

            res = ctrl.start({"mode": "serve", "authMode": "secret-url", "port": 48123})
            self.assertTrue(res.get("ok", True))
            ctrl.stop()

            after = load_desktop_prefs(state_dir)
            self.assertFalse(after["desktopNotify"])
            self.assertFalse(after["hudDockEnabled"])
            self.assertFalse(after["hudFollowMinimize"])

    def test_approval_watcher_quota_push_handles_web_engines_and_skips_copilot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            db_path = state_dir / "control.sqlite3"
            store = Store(db_path)
            store.close()

            events: list[dict] = []
            watcher = ApprovalWatcher(
                state_dir,
                on_new_pending=lambda _ids: None,
                on_all_cleared=lambda: None,
                on_state_change=events.append,
            )
            try:
                watcher.poll_once()
                self.assertEqual(events, [])

                def _insert_usage(engine: str) -> None:
                    c = sqlite3.connect(str(db_path))
                    try:
                        c.execute(
                            "INSERT INTO engine_usage_records(job_id, started_ts, finished_ts, engine, status) "
                            "VALUES (?, ?, ?, ?, ?)",
                            (f"job_{engine}", 1.0, 2.0, engine, "completed"),
                        )
                        c.commit()
                    finally:
                        c.close()

                _insert_usage("gemini_web")
                watcher.poll_once()
                self.assertEqual(events[-1], {"reason": "quota", "engine": "gemini_web"})

                _insert_usage("gemini_web_2")
                watcher.poll_once()
                self.assertEqual(events[-1], {"reason": "quota", "engine": "gemini_web_2"})

                _insert_usage("copilot_web")
                watcher.poll_once()
                self.assertEqual(events[-1], {"reason": "state"})

                # Same poll window: quota engine followed by copilot_web must still push the quota engine
                _insert_usage("codex")
                _insert_usage("copilot_web_2")
                c = sqlite3.connect(str(db_path))
                try:
                    c.execute(
                        "UPDATE engine_usage_records SET engine = 'copilot_web' WHERE job_id = 'job_copilot_web_2'"
                    )
                    c.commit()
                finally:
                    c.close()
                watcher.poll_once()
                self.assertEqual(events[-1], {"reason": "quota", "engine": "codex"})
            finally:
                watcher.stop()

    def test_cross_process_inflight_marker_prevents_duplicate_gemini_web_quota_fetch(self) -> None:
        import asyncio
        from unittest.mock import AsyncMock, patch
        from gemini_bridge.gembridge_ext.multi_engine.manager import MultiEngineManager

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            mgr_backend = MultiEngineManager(state_dir)
            mgr_ui = MultiEngineManager(state_dir)
            entered = asyncio.Event()
            release = asyncio.Event()
            fetch_calls = 0

            async def _slow_fetch(_cfg, *, force_reload=True, engine="gemini_web"):
                nonlocal fetch_calls
                fetch_calls += 1
                entered.set()
                await release.wait()
                return {"ok": True, "web5h": {"remaining": 75}, "web7d": {"remaining": 10}}

            async def _scenario() -> None:
                with (
                    patch.object(mgr_backend._quota_models, "_read_gemini_web_quota", side_effect=_slow_fetch),
                    patch.object(mgr_ui._quota_models, "_read_gemini_web_quota", new_callable=AsyncMock) as ui_fetch,
                ):
                    backfill_task = asyncio.create_task(mgr_backend._capture_post_run_quota("gemini_web"))
                    await entered.wait()

                    # Desktop UI receives quota push while backend backfill is still in flight -> must NOT fetch again
                    snap_mid = await mgr_ui.get_dual_quota(force=False, engine="gemini_web")
                    self.assertIsInstance(snap_mid, dict)
                    ui_fetch.assert_not_called()

                    # Backend finishes and writes quota_cache.json + clears marker
                    release.set()
                    out = await backfill_task
                    self.assertEqual(out, {"web5h": 75, "web7d": 10})
                    self.assertEqual(fetch_calls, 1)
                    self.assertFalse(mgr_ui._quota_models._is_quota_fetch_inflight("gemini_web"))

                    # Subsequent UI passive poll reads fresh disk cache within 15s TTL with 0 CDP calls
                    snap_after = await mgr_ui.get_dual_quota(force=False, engine="gemini_web")
                    self.assertEqual((snap_after.get("web5h") or {}).get("remaining"), 75)
                    ui_fetch.assert_not_called()

                    # Exception cleanup & token protection + expired TTL fallback
                    with patch.object(mgr_backend._quota_models, "_read_gemini_web_quota", side_effect=RuntimeError("cdp fail")):
                        await mgr_backend._capture_post_run_quota("gemini_web")
                    self.assertFalse(mgr_ui._quota_models._is_quota_fetch_inflight("gemini_web"))

                    m1 = mgr_backend._quota_models._touch_inflight_marker("gemini_web")
                    m2 = mgr_ui._quota_models._touch_inflight_marker("gemini_web")
                    mgr_backend._quota_models._clear_inflight_marker(m1)
                    self.assertTrue(mgr_ui._quota_models._is_quota_fetch_inflight("gemini_web"))
                    mgr_ui._quota_models._clear_inflight_marker(m2)
                    self.assertFalse(mgr_ui._quota_models._is_quota_fetch_inflight("gemini_web"))

                    stale = mgr_ui._quota_models._inflight_marker_path("gemini_web")
                    stale.write_text("stale", encoding="utf-8")
                    import os, time
                    old_ts = time.time() - 30.0
                    os.utime(stale, (old_ts, old_ts))
                    self.assertFalse(mgr_ui._quota_models._is_quota_fetch_inflight("gemini_web"))

            asyncio.run(_scenario())


if __name__ == "__main__":
    unittest.main()
