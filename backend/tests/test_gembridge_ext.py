"""Unit tests for GemBridge modular extensions integrated into Gemini-Bridge-Plus."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest

from gemini_bridge import desktop_ui, native_host
from gemini_bridge.gembridge_ext.checkpoints import CheckpointStore
from gemini_bridge.gembridge_ext.compact import compact_command_output
from gemini_bridge.gembridge_ext.hub_bridge import handle_native_op


class TestGemBridgeExt(unittest.TestCase):
    def test_compact_pytest_pass_and_fail(self):
        ok_out = (
            "=== test session starts ===\n"
            "collecting ... collected 12 items\n"
            "tests/test_a.py ............\n"
            "========== 12 passed in 0.42s ==========\n"
        )
        res = compact_command_output(ok_out, "", exit_code=0)
        self.assertEqual(res["framework"], "pytest")
        self.assertIn("12 passed", res["summary"])
        self.assertNotIn("collecting", res["summary"])

        fail_out = (
            "=== test session starts ===\n"
            "FAILED tests/test_a.py::test_one - AssertionError: 1 == 2\n"
            "E   assert 1 == 2\n"
            "========== 1 failed in 0.11s ==========\n"
        )
        res_fail = compact_command_output(fail_out, "", exit_code=1)
        self.assertEqual(res_fail["framework"], "pytest")
        self.assertIn("FAILED", res_fail["summary"])
        self.assertIn("assert 1 == 2", res_fail["summary"])

    def test_checkpoints_capture_diff_and_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "sample.py"
            target.write_text("x = 1\n", encoding="utf-8")

            store = CheckpointStore(root / "checkpoints")
            cp_id = store.capture([target], action="apply_patch", project="demo")
            self.assertIsNotNone(cp_id)

            target.write_text("x = 999\n", encoding="utf-8")
            items = store.list_checkpoints()
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["id"], cp_id)

            diff = store.diff_checkpoint(cp_id)
            self.assertTrue(diff["changed"])
            self.assertIn("-x = 1", diff["diff"])
            self.assertIn("+x = 999", diff["diff"])

            restored = store.restore_checkpoint(cp_id)
            self.assertTrue(restored["ok"])
            self.assertEqual(target.read_text(encoding="utf-8"), "x = 1\n")

    def test_native_host_hub_and_checkpoints_ops(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            st = native_host.dispatch({"v": 1, "op": "hub.status"}, directory=state)
            self.assertTrue(st["ok"], st)
            self.assertIn("servers", st["data"])
            self.assertIn("presets", st["data"])
            self.assertGreaterEqual(len(st["data"]["presets"]), 1)

            add = native_host.dispatch(
                {"v": 1, "op": "hub.upsert", "server": {"preset": "memory", "mode": "catalog", "enabled": True}},
                directory=state,
            )
            self.assertTrue(add["ok"], add)
            self.assertEqual(add["data"]["status"]["enabled_servers"], 1)

            tog = native_host.dispatch(
                {"v": 1, "op": "hub.toggle", "name": "memory", "enabled": False},
                directory=state,
            )
            self.assertTrue(tog["ok"], tog)
            self.assertEqual(tog["data"]["status"]["enabled_servers"], 0)

            rem = native_host.dispatch({"v": 1, "op": "hub.remove", "name": "memory"}, directory=state)
            self.assertTrue(rem["ok"], rem)
            self.assertEqual(len(rem["data"]["status"]["servers"]), 0)

            cps = native_host.dispatch({"v": 1, "op": "checkpoints.list"}, directory=state)
            self.assertTrue(cps["ok"], cps)
            self.assertEqual(cps["data"]["items"], [])

    def test_desktop_ui_v2_resolution_and_legacy_fallback(self):
        prev_ui = os.environ.pop("GEMINI_BRIDGE_UI_DIR", None)
        prev_legacy = os.environ.pop("GEMINI_BRIDGE_UI_LEGACY", None)
        try:
            ui_dir = desktop_ui.resolve_ui_dir()
            self.assertEqual(ui_dir.name, "desktop_ui_v2")
            os.environ["GEMINI_BRIDGE_UI_LEGACY"] = "1"
            legacy_dir = desktop_ui.resolve_ui_dir()
            self.assertNotEqual(legacy_dir.name, "desktop_ui_v2")
        finally:
            if prev_ui is not None:
                os.environ["GEMINI_BRIDGE_UI_DIR"] = prev_ui
            if prev_legacy is not None:
                os.environ["GEMINI_BRIDGE_UI_LEGACY"] = prev_legacy
            else:
                os.environ.pop("GEMINI_BRIDGE_UI_LEGACY", None)


if __name__ == "__main__":
    unittest.main()
