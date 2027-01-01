from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from gemini_bridge.gembridge_ext import ai_reviewer  # noqa: E402
from gemini_bridge.gembridge_ext.multi_engine.config import save_multi_engine_config  # noqa: E402
from gemini_bridge.gembridge_ext.multi_engine.delegate_review import review_delegate_request  # noqa: E402
from gemini_bridge.gembridge_ext.multi_engine.manager import MultiEngineManager  # noqa: E402


class TestEngineRoutingAndSwitches(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state = Path(self._tmp.name)
        self.mgr = MultiEngineManager(self.state)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_explicit_disabled_engine_fails_fast_even_with_override(self) -> None:
        save_multi_engine_config(self.state, {"codexEnabled": False, "agyEnabled": True, "geminiWebEnabled": True})
        for override in (False, True):
            with self.assertRaisesRegex(ValueError, r"Codex 引擎已在设置中关闭.*agy\(.*gemini_web\(只读\)"):
                self.mgr._resolve_params(
                    engine="codex", readonly=True, effort="", model="", explicit_override=override,
                )

        save_multi_engine_config(self.state, {"codexEnabled": True, "agyEnabled": False, "geminiWebEnabled": True})
        for override in (False, True):
            with self.assertRaisesRegex(ValueError, r"AGY 引擎已在设置中关闭.*codex\("):
                self.mgr._resolve_params(
                    engine="agy", readonly=False, effort="", model="", explicit_override=override,
                )

    def test_auto_routes_to_remaining_enabled_engine(self) -> None:
        # Only AGY + Web enabled -> auto routes both read and write to agy
        save_multi_engine_config(self.state, {"codexEnabled": False, "agyEnabled": True, "geminiWebEnabled": True})
        eng_r, _, _, _ = self.mgr._resolve_params(
            engine="auto", readonly=True, effort="", model="", explicit_override=False,
        )
        eng_w, _, _, _ = self.mgr._resolve_params(
            engine="", readonly=False, effort="", model="", explicit_override=False,
        )
        self.assertEqual(eng_r, "agy")
        self.assertEqual(eng_w, "agy")

        # Only Codex + Web enabled -> auto routes to codex
        save_multi_engine_config(self.state, {"codexEnabled": True, "agyEnabled": False, "geminiWebEnabled": True})
        eng_c, _, _, _ = self.mgr._resolve_params(
            engine="auto", readonly=False, effort="", model="", explicit_override=False,
        )
        self.assertEqual(eng_c, "codex")

    def test_auto_falls_back_to_gemini_web_only_for_readonly_when_cli_all_off(self) -> None:
        save_multi_engine_config(self.state, {"codexEnabled": False, "agyEnabled": False, "geminiWebEnabled": True})
        eng_r, _, _, _ = self.mgr._resolve_params(
            engine="auto", readonly=True, effort="", model="", explicit_override=False,
        )
        self.assertEqual(eng_r, "gemini_web")

        with self.assertRaisesRegex(RuntimeError, r"Codex 与 AGY 写引擎开关均已关闭.*本地文件工具"):
            self.mgr._resolve_params(
                engine="auto", readonly=False, effort="", model="", explicit_override=False,
            )

        save_multi_engine_config(self.state, {"codexEnabled": False, "agyEnabled": False, "geminiWebEnabled": False})
        with self.assertRaisesRegex(RuntimeError, r"所有协同引擎开关均已关闭"):
            self.mgr._resolve_params(
                engine="auto", readonly=True, effort="", model="", explicit_override=False,
            )

    def test_auto_prefers_non_cooldown_and_healthy_quota_when_both_cli_enabled(self) -> None:
        save_multi_engine_config(self.state, {"codexEnabled": True, "agyEnabled": True, "geminiWebEnabled": True})

        with patch.object(self.mgr, "_check_cooldown", side_effect=lambda e: "cooling" if e == "codex" else None):
            eng, routed, reason = self.mgr.resolve_engine_route(engine="auto", readonly=False)
            self.assertEqual(eng, "agy")
            self.assertTrue(routed)
            self.assertIn("冷却", reason)

        with (
            patch.object(self.mgr, "_check_cooldown", return_value=None),
            patch.object(self.mgr, "_get_latest_5h_quotas", return_value={"codex": 10, "agy": 60}),
        ):
            eng, routed, reason = self.mgr.resolve_engine_route(engine="auto", readonly=False)
            self.assertEqual(eng, "agy")
            self.assertTrue(routed)
            self.assertIn("额度偏低", reason)

        with (
            patch.object(self.mgr, "_check_cooldown", return_value=None),
            patch.object(self.mgr, "_get_latest_5h_quotas", return_value={"codex": 70, "agy": 8}),
        ):
            eng, routed, _ = self.mgr.resolve_engine_route(engine="auto", readonly=False)
            self.assertEqual(eng, "codex")
            self.assertTrue(routed)

    def test_auto_preserves_enabled_session_engine_and_switches_if_disabled(self) -> None:
        save_multi_engine_config(self.state, {"codexEnabled": True, "agyEnabled": True, "geminiWebEnabled": True})
        with patch.object(self.mgr, "_get_session_entry", return_value={"engine": "agy"}):
            eng, routed, reason = self.mgr.resolve_engine_route(
                engine="auto", readonly=False, conversation_id="conv_1",
            )
            self.assertEqual(eng, "agy")
            self.assertTrue(routed)
            self.assertIn("沿用原会话引擎", reason)

        save_multi_engine_config(self.state, {"codexEnabled": True, "agyEnabled": False, "geminiWebEnabled": True})
        with patch.object(self.mgr, "_get_session_entry", return_value={"engine": "agy"}):
            eng, routed, _ = self.mgr.resolve_engine_route(
                engine="auto", readonly=False, conversation_id="conv_1",
            )
            self.assertEqual(eng, "codex")
            self.assertTrue(routed)

    def test_pilot_guard_watermark_reflects_all_three_engines(self) -> None:
        save_multi_engine_config(self.state, {"codexEnabled": False, "agyEnabled": True, "geminiWebEnabled": True})
        self.mgr._latest_5h_quota["agy"] = 66
        self.assertEqual(
            self.mgr.get_pilot_guard_watermark(),
            "[PILOT_GUARD | codex=off | agy5h=66% | web=on | cw=on | review=smart | cwReview=smart | gitCommit=manual | planMode=off]",
        )

        save_multi_engine_config(
            self.state,
            {"codexEnabled": True, "agyEnabled": True, "geminiWebEnabled": False, "copilotWebEnabled": False},
        )
        self.mgr._latest_5h_quota["codex"] = 90
        self.assertEqual(
            self.mgr.get_pilot_guard_watermark(),
            "[PILOT_GUARD | codex5h=90% | agy5h=66% | web=off | cw=off | review=off | cwReview=off | gitCommit=manual | planMode=off]",
        )

    def test_delegate_review_filters_disabled_recommended_engine(self) -> None:
        base_reply = {
            "checklist": {
                "missing_target_or_anchor": False,
                "new_vs_existing_mismatch": False,
                "over_broad_scope": False,
                "session_reuse_risk": False,
            },
            "decision": "warn",
            "effort_suggestion": None,
            "should_fresh_session": False,
            "rework_upgrade_warn": False,
            "confidence": "high",
            "risk_note": "",
            "split_advice": "",
            "reason": "可切换引擎省额度",
            "missing_paths": [],
        }
        common_args = dict(
            state_dir=self.state,
            engine="agy",
            prompt="review auth flow",
            effort="high",
            effort_policy="auto",
            explicit_override=False,
            file_facts={"effective_files": ["auth.py"], "anchor_count": 1},
            session_facts={},
            fast_path=False,
            readonly=True,
            guard_enabled=True,
            quota_facts={"codex5h": 95, "agy5h": 10},
        )
        with (
            patch.object(ai_reviewer, "is_flash_model_ready", return_value=(True, {"model": "test"}, "")),
            patch.object(
                ai_reviewer,
                "_call_llm",
                return_value=json.dumps({**base_reply, "recommended_engine": "gemini_web"}),
            ) as call_llm,
        ):
            res = review_delegate_request(
                **common_args,
                enabled_engines={"codex": False, "agy": True, "gemini_web": False},
            )
            self.assertTrue(res["used"])
            self.assertIsNone(res["recommendedEngine"])
            self.assertFalse(res["savingsOpportunity"])
            self.assertIn('"enabled_engines": {"codex": false, "agy": true, "gemini_web": false}', call_llm.call_args.args[2])

        with (
            patch.object(ai_reviewer, "is_flash_model_ready", return_value=(True, {"model": "test"}, "")),
            patch.object(
                ai_reviewer,
                "_call_llm",
                return_value=json.dumps({**base_reply, "recommended_engine": "codex"}),
            ),
        ):
            res2 = review_delegate_request(
                **common_args,
                enabled_engines={"codex": False, "agy": True, "gemini_web": True},
            )
            self.assertIsNone(res2["recommendedEngine"])
            self.assertFalse(res2["savingsOpportunity"])

    def test_test_engine_persists_quota_cache_for_realtime_hud_sync(self) -> None:
        import asyncio
        from unittest.mock import AsyncMock

        from gemini_bridge.gembridge_ext.multi_engine import quota_models

        codex_parsed = {
            "ok": True,
            "gpt5h": {"remaining": 88, "resetsAt": 1797500000},
            "gpt7d": {"remaining": 72, "resetsAt": 1798000000},
        }
        agy_parsed = {
            "ok": True,
            "agy5h": {"remaining": 95, "resetsAt": 1797500000},
            "agy7d": {"remaining": 40, "resetsAt": 1798000000},
        }

        with (
            patch.object(quota_models, "_resolve_cli_binary", return_value="codex.exe"),
            patch.object(self.mgr, "_run_codex_probe", new=AsyncMock(return_value={"raw": True})),
            patch.object(quota_models, "_parse_codex_quota_payload", return_value=codex_parsed),
        ):
            res_c = asyncio.run(self.mgr.test_engine("codex"))
        self.assertTrue(res_c["ok"])
        self.assertIn("5h 剩余 88%", res_c["message"])
        self.assertIn("周额度剩余 72%", res_c["message"])
        cached = self.mgr._quota_models.load_quota_disk_cache()
        self.assertIsNotNone(cached)
        self.assertEqual(cached["gpt5h"]["remaining"], 88)
        self.assertEqual(cached["gpt7d"]["remaining"], 72)

        with (
            patch.object(quota_models, "_resolve_cli_binary", return_value="agy.exe"),
            patch.object(quota_models, "_fetch_agy_quota_official", new=AsyncMock(return_value=agy_parsed)),
        ):
            res_a = asyncio.run(self.mgr.test_engine("agy"))
        self.assertTrue(res_a["ok"])
        cached2 = self.mgr._quota_models.load_quota_disk_cache()
        self.assertEqual(cached2["agy5h"]["remaining"], 95)
        self.assertEqual(cached2["agy7d"]["remaining"], 40)
        self.assertEqual(cached2["gpt5h"]["remaining"], 88)
        self.assertEqual(self.mgr._latest_5h_quota["codex"], 88)
        self.assertEqual(self.mgr._latest_5h_quota["agy"], 95)

    def test_test_engine_copilot_web_ok_and_failure(self) -> None:
        import asyncio
        from unittest.mock import AsyncMock

        from gemini_bridge.gembridge_ext.multi_engine import quota_models

        ok_payload = {
            "ok": True,
            "engine": "copilot_web",
            "binary": "cdp:9222",
            "latencyMs": 120,
            "message": "Copilot Web 已就绪（120ms，模式：深度思考）",
        }
        fail_payload = {
            "ok": False,
            "engine": "copilot_web",
            "binary": "cdp:9222",
            "latencyMs": 50,
            "message": "Chrome CDP 未启动或不可达（127.0.0.1:9222）",
        }
        with patch.object(quota_models, "get_copilot_web_status", new=AsyncMock(return_value=ok_payload)) as mock_ok:
            res_ok = asyncio.run(self.mgr.test_engine("copilot_web"))
        self.assertTrue(res_ok["ok"])
        self.assertEqual(res_ok["engine"], "copilot_web")
        self.assertIn("已就绪", res_ok["message"])
        mock_ok.assert_awaited_once()

        with patch.object(quota_models, "get_copilot_web_status", new=AsyncMock(return_value=fail_payload)) as mock_fail:
            res_fail = asyncio.run(self.mgr.test_engine("copilot_web"))
        self.assertFalse(res_fail["ok"])
        self.assertIn("未启动", res_fail["message"])
        mock_fail.assert_awaited_once()

    def test_closed_loop_review_modes_classification_and_watermark(self) -> None:
        from gemini_bridge.gembridge_ext.multi_engine.config import (
            get_multi_engine_config,
            normalize_closed_loop_review_mode,
        )
        from gemini_bridge.gembridge_ext.multi_engine.delegate_guard import (
            build_write_tool_pilot_guard,
            classify_closed_loop_review,
        )

        # Canonical modes only ("off" / "smart" / "all"); non-canonical values fall back to default
        self.assertEqual(normalize_closed_loop_review_mode(False), "smart")
        self.assertEqual(normalize_closed_loop_review_mode(False, default="off"), "off")
        self.assertEqual(normalize_closed_loop_review_mode(True), "smart")
        self.assertEqual(normalize_closed_loop_review_mode("all"), "all")
        self.assertEqual(normalize_closed_loop_review_mode("off"), "off")

        # Smart tiering
        self.assertEqual(
            classify_closed_loop_review("smart", changed_files=["desktop_ui_v2/hud.css"]),
            ("smart:skip(style)", "skip"),
        )
        self.assertEqual(
            classify_closed_loop_review("smart", changed_files=["desktop_ui_v2/hud.html", "desktop_ui_v2/hud.css"], diff_lines=12),
            ("smart:skip(style)", "skip"),
        )
        self.assertEqual(
            classify_closed_loop_review("smart", changed_files=["README.md"]),
            ("smart:skip(doc)", "skip"),
        )
        self.assertEqual(
            classify_closed_loop_review("smart", changed_files=["desktop_ui_v2/hud_quota.js"]),
            ("smart:needed(logic)", "needed"),
        )
        self.assertEqual(
            classify_closed_loop_review("smart", changed_files=["backend/gemini_bridge/permission_engine.py"]),
            ("smart:needed(high)", "needed"),
        )
        self.assertEqual(
            classify_closed_loop_review("all", changed_files=["desktop_ui_v2/hud.css"]),
            ("all:needed", "needed"),
        )
        self.assertEqual(
            classify_closed_loop_review("off", changed_files=["backend/gemini_bridge/permission_engine.py"]),
            ("off", "off"),
        )
        self.assertEqual(
            classify_closed_loop_review("all", gemini_web_enabled=False, changed_files=["app.py"]),
            ("off(unavailable)", "off"),
        )

        # Live config persistence + write-tool piggyback watermark
        save_multi_engine_config(self.state, {"geminiWebClosedLoopReview": "off"})
        self.assertEqual(get_multi_engine_config(self.state, include_env=False)["geminiWebClosedLoopReview"], "off")
        wm_off = build_write_tool_pilot_guard(self.state, changed_files=["backend/app.py"])
        self.assertIn("review=off", wm_off)

        save_multi_engine_config(self.state, {"geminiWebClosedLoopReview": "smart"})
        wm_css = build_write_tool_pilot_guard(self.state, changed_files=["desktop_ui_v2/hud.css"])
        self.assertIn("review=smart:skip(style)", wm_css)
        wm_py = build_write_tool_pilot_guard(self.state, changed_files=["backend/gemini_bridge/permission_engine.py"])
        self.assertIn("review=smart:needed(high)", wm_py)

        # attach_write_tool_pilot_guard across all 4 direct write tools + dry_run + large HTML
        from types import SimpleNamespace
        from gemini_bridge.gembridge_ext.multi_engine.delegate_guard import attach_write_tool_pilot_guard

        # 1) apply_patch dry_run / written=False -> skipped
        dry = attach_write_tool_pilot_guard(
            self.state, tool_name="apply_patch", args={}, scope=None,
            raw={"path": "backend/app.py", "written": False, "changed": True, "diff": "+x\n"},
        )
        self.assertNotIn("pilotGuard", dry)

        # 2) apply_patch written=True -> attached
        real_patch = attach_write_tool_pilot_guard(
            self.state, tool_name="apply_patch", args={}, scope=None,
            raw={"path": "desktop_ui_v2/hud.css", "written": True, "changed": True, "diff": "+a:1;\n"},
        )
        self.assertIn("review=smart:skip(style)", real_patch["pilotGuard"])
        self.assertNotIn("selfAuditHint", real_patch)

        # 3) patch_project_files -> ignores unchanged files & reads top-level diff for small HTML+CSS
        batch_patch = attach_write_tool_pilot_guard(
            self.state, tool_name="patch_project_files", args={}, scope=None,
            raw={
                "written": True,
                "diff": "--- a/hud.html\n+++ b/hud.html\n-<span>A</span>\n+<span>B</span>\n",
                "diff_truncated": False,
                "files": [
                    {"path": "backend/gemini_bridge/permission_engine.py", "changed": False},
                    {"path": "desktop_ui_v2/hud.html", "changed": True},
                    {"path": "desktop_ui_v2/hud.css", "changed": True},
                ],
            },
        )
        self.assertIn("review=smart:skip(style)", batch_patch["pilotGuard"])

        # 4) write_project_files -> reads results[] where ok=True & counts content lines
        big_html = "\n".join(f"<div>{i}</div>" for i in range(40))
        wpf = attach_write_tool_pilot_guard(
            self.state,
            tool_name="write_project_files",
            args={"files": [{"path": "desktop_ui_v2/page.html", "content": big_html}]},
            scope=None,
            raw={"results": [{"path": "E:\\repo\\desktop_ui_v2\\page.html", "ok": True}]},
        )
        self.assertIn("review=smart:needed(logic)", wpf["pilotGuard"])
        self.assertIn("[自审]", wpf.get("selfAuditHint", ""))

        # 5) write_file (returns str) -> appends watermark & counts lines
        wf = attach_write_tool_pilot_guard(
            self.state,
            tool_name="write_file",
            args={"path": "desktop_ui_v2/page.html", "content": big_html},
            scope=SimpleNamespace(targets=["E:\\repo\\desktop_ui_v2\\page.html"]),
            raw="Wrote 500 bytes to E:\\repo\\desktop_ui_v2\\page.html",
        )
        self.assertIsInstance(wf, str)
        self.assertIn("[PILOT_GUARD |", wf)
        self.assertIn("review=smart:needed(logic)", wf)


if __name__ == "__main__":
    unittest.main()
