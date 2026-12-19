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


if __name__ == "__main__":
    unittest.main()
