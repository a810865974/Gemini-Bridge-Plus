from __future__ import annotations

import asyncio
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from gemini_bridge.gembridge_ext.gemini_web.usage_quota import parse_usage_page_text  # noqa: E402
from gemini_bridge.gembridge_ext.multi_engine.config import save_multi_engine_config  # noqa: E402
from gemini_bridge.gembridge_ext.multi_engine.manager import MultiEngineManager  # noqa: E402


class TestGeminiWebUsageQuota(unittest.TestCase):
    def test_parse_chinese_usage_page_text(self) -> None:
        sample = """
        用量限额
        PRO
        刚刚更新
        当前用量
        info
        已使用 40%
        重置时间：13:59
        每周限额
        重置时间：12月20日19:59
        已使用 25%
        使用 AI Ultra，用量限额是原来的 5 倍
        """
        parsed = parse_usage_page_text(sample)
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["web5h"], {"remaining": 60, "used": 40, "resetsAt": "13:59"})
        self.assertEqual(parsed["web7d"], {"remaining": 75, "used": 25, "resetsAt": "12月20日19:59"})

    def test_parse_english_usage_page_text(self) -> None:
        sample = """
        Usage limits
        Current usage
        35% used
        Resets at: 14:30
        Weekly limit
        Resets on: Dec 20, 19:59
        10% used
        Upgrade
        """
        parsed = parse_usage_page_text(sample)
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["web5h"], {"remaining": 65, "used": 35, "resetsAt": "14:30"})
        self.assertEqual(parsed["web7d"], {"remaining": 90, "used": 10, "resetsAt": "Dec 20, 19:59"})

    def test_parse_login_required_or_empty(self) -> None:
        self.assertFalse(parse_usage_page_text("")["ok"])
        res = parse_usage_page_text("Sign in to Google accounts.google.com")
        self.assertFalse(res["ok"])
        self.assertIn("登录", res["error"])

    def test_quota_models_force_refresh_and_post_run_have_no_120s_cooldown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            save_multi_engine_config(state, {"geminiWebEnabled": True})
            mgr = MultiEngineManager(state)
            payloads = [
                {
                    "ok": True,
                    "web5h": {"remaining": 60, "used": 40, "resetsAt": "13:59"},
                    "web7d": {"remaining": 75, "used": 25, "resetsAt": "12月20日19:59"},
                    "error": "",
                },
                {
                    "ok": True,
                    "web5h": {"remaining": 57, "used": 43, "resetsAt": "13:59"},
                    "web7d": {"remaining": 74, "used": 26, "resetsAt": "12月20日19:59"},
                    "error": "",
                },
                {
                    "ok": True,
                    "web5h": {"remaining": 55, "used": 45, "resetsAt": "13:59"},
                    "web7d": {"remaining": 73, "used": 27, "resetsAt": "12月20日19:59"},
                    "error": "",
                },
            ]
            fake_read = AsyncMock(side_effect=payloads)
            with patch.object(mgr._quota_models, "_read_gemini_web_quota", fake_read):
                snap1 = asyncio.run(mgr.get_dual_quota(force=True, engine="gemini_web"))
                self.assertTrue(snap1["webOk"])
                self.assertEqual(snap1["web5h"]["remaining"], 60)
                self.assertEqual(fake_read.await_count, 1)

                # Consecutive force=True refreshes immediately with no 120s cooldown
                snap2 = asyncio.run(mgr.get_dual_quota(force=True, engine="gemini_web"))
                self.assertEqual(snap2["web5h"]["remaining"], 57)
                self.assertEqual(fake_read.await_count, 2)

                # Non-force query within 15s still reuses short anti-burst cache
                snap_cached = asyncio.run(mgr.get_dual_quota(force=False, engine="gemini_web"))
                self.assertEqual(snap_cached["web5h"]["remaining"], 57)
                self.assertEqual(fake_read.await_count, 2)

                # Post-run quota capture always fetches fresh usage without 120s cooldown
                post = asyncio.run(mgr._capture_post_run_quota("gemini_web"))
                self.assertEqual(post, {"web5h": 55, "web7d": 73})
                self.assertEqual(fake_read.await_count, 3)


    def test_is_gemini_chat_url_excludes_usage_page(self) -> None:
        from gemini_bridge.gembridge_ext.gemini_web.cdp_client import is_gemini_chat_url, is_gemini_usage_url

        self.assertFalse(is_gemini_chat_url("https://gemini.google.com/usage"))
        self.assertFalse(is_gemini_chat_url("https://gemini.google.com/u/0/usage"))
        self.assertFalse(is_gemini_chat_url("https://gemini.google.com/settings"))
        self.assertTrue(is_gemini_chat_url("https://gemini.google.com/app"))
        self.assertTrue(is_gemini_chat_url("https://gemini.google.com/app/fd417023f750ff1e"))
        self.assertTrue(is_gemini_chat_url("https://gemini.google.com/u/1/app/abc"))

        self.assertTrue(is_gemini_usage_url("https://gemini.google.com/usage"))
        self.assertTrue(is_gemini_usage_url("https://gemini.google.com/u/0/usage"))
        self.assertFalse(is_gemini_usage_url("https://evil.example/gemini.google.com/usage"))
        self.assertFalse(is_gemini_usage_url("https://gemini.google.com/app"))

    def test_post_run_quota_retries_when_prior_web_fetch_failed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            save_multi_engine_config(state, {"geminiWebEnabled": True})
            mgr = MultiEngineManager(state)
            # Seed a recent failed web snapshot (within 120s)
            fail_snap = mgr._quota_models.merge_quota_snapshot(
                None,
                cfg={"geminiWebEnabled": True},
                web_res={"ok": False, "error": "Gemini Web Chrome 未运行"},
            )
            mgr._save_quota_cache(fail_snap)
            ok_payload = {
                "ok": True,
                "web5h": {"remaining": 80, "used": 20, "resetsAt": "14:00"},
                "web7d": {"remaining": 90, "used": 10, "resetsAt": "12月20日19:59"},
                "error": "",
            }
            fake_read = AsyncMock(return_value=ok_payload)
            with patch.object(mgr._quota_models, "_read_gemini_web_quota", fake_read):
                out = asyncio.run(mgr._capture_post_run_quota("gemini_web"))
            self.assertEqual(fake_read.await_count, 1)
            self.assertEqual(out, {"web5h": 80, "web7d": 90})


if __name__ == "__main__":
    unittest.main()
