"""Unit tests for dual Gemini Web clone (gemini_web + gemini_web_2) support."""
from __future__ import annotations

import asyncio
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from gemini_bridge.gembridge_ext.multi_engine import gemini_web_runner as runner  # noqa: E402
from gemini_bridge.gembridge_ext.multi_engine.common import GEMINI_WEB_ENGINES, VALID_ENGINES, is_gemini_web_engine  # noqa: E402
from gemini_bridge.gembridge_ext.multi_engine.config import get_multi_engine_config, save_multi_engine_config  # noqa: E402
from gemini_bridge.gembridge_ext.multi_engine.manager import MultiEngineManager  # noqa: E402


class DualGeminiWebCloneTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self._tmp.name)
        self.mgr = MultiEngineManager(self.state_dir)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_config_defaults_and_sanitization(self) -> None:
        self.assertIn("gemini_web_2", VALID_ENGINES)
        self.assertEqual(GEMINI_WEB_ENGINES, ("gemini_web", "gemini_web_2"))
        self.assertTrue(is_gemini_web_engine("gemini_web"))
        self.assertTrue(is_gemini_web_engine("gemini_web_2"))
        self.assertFalse(is_gemini_web_engine("codex"))

        cfg = get_multi_engine_config(self.state_dir)
        self.assertFalse(cfg["geminiWeb2Enabled"])
        self.assertEqual(cfg["geminiWeb2Port"], 9223)
        self.assertEqual(cfg["geminiWeb2ProfileDir"], "")
        self.assertEqual(cfg["geminiWebSwitchThresholdPct"], 15)

        saved = save_multi_engine_config(
            self.state_dir,
            {
                "geminiWeb2Enabled": True,
                "geminiWeb2Port": 9233,
                "geminiWeb2ProfileDir": "C:/tmp/gw2",
                "geminiWebSwitchThresholdPct": 20,
            },
        )
        self.assertTrue(saved["geminiWeb2Enabled"])
        self.assertEqual(saved["geminiWeb2Port"], 9233)
        self.assertEqual(saved["geminiWeb2ProfileDir"], "C:/tmp/gw2")
        self.assertEqual(saved["geminiWebSwitchThresholdPct"], 20)

        # Out-of-range / bool / non-numeric threshold snaps back to default 15 (strict whitelist 10/15/20)
        with tempfile.TemporaryDirectory() as fresh_dir:
            bad_num = save_multi_engine_config(Path(fresh_dir), {"geminiWebSwitchThresholdPct": 99})
            self.assertEqual(bad_num["geminiWebSwitchThresholdPct"], 15)
            bad_bool = save_multi_engine_config(Path(fresh_dir), {"geminiWebSwitchThresholdPct": True})
            self.assertEqual(bad_bool["geminiWebSwitchThresholdPct"], 15)
            invalid = save_multi_engine_config(Path(fresh_dir), {"geminiWebSwitchThresholdPct": "bad"})
            self.assertEqual(invalid["geminiWebSwitchThresholdPct"], 15)
            # Duplicate ports auto-offset Clone 2 port
            dup_port = save_multi_engine_config(Path(fresh_dir), {"geminiWebPort": 9222, "geminiWeb2Port": 9222})
            self.assertEqual(dup_port["geminiWeb2Port"], 9223)

    def test_chrome_pool_config_isolation(self) -> None:
        cfg = get_multi_engine_config(self.state_dir)
        c1 = runner.build_chrome_pool_config(cfg, engine="gemini_web")
        c2 = runner.build_chrome_pool_config(cfg, engine="gemini_web_2")
        self.assertEqual(c1.port, 9222)
        self.assertEqual(c2.port, 9223)
        self.assertNotEqual(c1.profile_dir, c2.profile_dir)
        self.assertTrue(str(c2.profile_dir).endswith(".gemini-web-profile-2"))

    def test_auto_failover_below_threshold_cooldown_and_busy(self) -> None:
        save_multi_engine_config(
            self.state_dir,
            {
                "geminiWebEnabled": True,
                "geminiWeb2Enabled": True,
                "geminiWebSwitchThresholdPct": 15,
            },
        )
        # 1. Clone 1 below threshold (12% < 15%) -> switch to Clone 2
        self.mgr._latest_5h_quota["gemini_web"] = 12
        self.mgr._latest_5h_quota["gemini_web_2"] = 95
        eng, auto, note = self.mgr.resolve_engine_route(engine="gemini_web", readonly=True)
        self.assertEqual(eng, "gemini_web_2")
        self.assertTrue(auto)
        self.assertIn("12%", note)

        # 2. explicit_override=True stays pinned to Clone 1
        eng_pin, auto_pin, _ = self.mgr.resolve_engine_route(
            engine="gemini_web", readonly=True, explicit_override=True,
        )
        self.assertEqual(eng_pin, "gemini_web")
        self.assertFalse(auto_pin)

        # 3. Clone 1 healthy (80%), busy with running job -> load-balance to idle Clone 2
        self.mgr._latest_5h_quota["gemini_web"] = 80
        self.mgr._jobs["j1"] = {"jobId": "j1", "engine": "gemini_web", "status": "running"}
        eng_lb, auto_lb, note_lb = self.mgr.resolve_engine_route(engine="gemini_web", readonly=True)
        self.assertEqual(eng_lb, "gemini_web_2")
        self.assertTrue(auto_lb)
        self.assertIn("执行中", note_lb)
        self.mgr._jobs.clear()

        # 4. Clone 1 in cooldown -> switch to Clone 2
        self.mgr._record_cooldown("gemini_web", time.time() + 120, "rate limit")
        eng_cd, auto_cd, note_cd = self.mgr.resolve_engine_route(engine="gemini_web", readonly=True)
        self.assertEqual(eng_cd, "gemini_web_2")
        self.assertTrue(auto_cd)
        self.assertIn("冷却", note_cd)

    def test_conversation_id_stickiness(self) -> None:
        save_multi_engine_config(
            self.state_dir,
            {"geminiWebEnabled": True, "geminiWeb2Enabled": True, "geminiWebSwitchThresholdPct": 15},
        )
        self.mgr._save_session_entry("tab-clone2", {"engine": "gemini_web_2", "projectRoot": "E:/proj"})
        self.mgr._latest_5h_quota["gemini_web"] = 90
        self.mgr._latest_5h_quota["gemini_web_2"] = 50
        eng, _, note = self.mgr.resolve_engine_route(
            engine="gemini_web", readonly=True, conversation_id="tab-clone2",
        )
        self.assertEqual(eng, "gemini_web_2")
        self.assertIn("沿用", note)

    def test_write_allowed_and_auto_write_falls_back_to_gemini_web(self) -> None:
        save_multi_engine_config(
            self.state_dir,
            {"codexEnabled": False, "agyEnabled": False, "geminiWebEnabled": True, "geminiWeb2Enabled": True},
        )
        # Auto write falls back to gemini_web when all CLI engines are disabled
        eng_auto, auto_flag, _ = self.mgr.resolve_engine_route(engine="auto", readonly=False)
        self.assertEqual(eng_auto, "gemini_web")
        self.assertTrue(auto_flag)

        # Direct write on gemini_web and gemini_web_2 is allowed without explicit_override
        eng1, _, _ = self.mgr.resolve_engine_route(
            engine="gemini_web", readonly=False, explicit_override=False,
        )
        self.assertEqual(eng1, "gemini_web")

        eng2, _, _ = self.mgr.resolve_engine_route(
            engine="gemini_web_2", readonly=False, explicit_override=False,
        )
        self.assertEqual(eng2, "gemini_web_2")

    def test_quota_merge_tracks_web2_independently(self) -> None:
        save_multi_engine_config(
            self.state_dir,
            {"geminiWebEnabled": True, "geminiWeb2Enabled": True},
        )
        async def fake_read(cfg, *, force_reload: bool = False, engine: str = "gemini_web"):
            if engine == "gemini_web_2":
                return {"ok": True, "web5h": {"remaining": 88}, "web7d": {"remaining": 95}, "error": None}
            return {"ok": True, "web5h": {"remaining": 12}, "web7d": {"remaining": 69}, "error": None}

        with patch.object(self.mgr._quota_models, "_read_gemini_web_quota", fake_read):
            snap = asyncio.run(self.mgr.get_dual_quota(force=True, engine="gemini_web_2"))
        self.assertTrue(snap["geminiWeb2Enabled"])
        self.assertEqual(snap["web2_5h"]["remaining"], 88)
        self.assertEqual(snap["web2_7d"]["remaining"], 95)
        self.assertEqual(self.mgr._get_latest_5h_quotas()["gemini_web_2"], 88)


if __name__ == "__main__":
    unittest.main()
