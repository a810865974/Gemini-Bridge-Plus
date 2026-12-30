"""Unit tests for Batch B: multi-engine menu refactor, host quota refresh hook, and HUD layout."""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import threading
import unittest

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from gemini_bridge.gembridge_ext.builtin_plugins import BUILTIN_PLUGIN_META
from gemini_bridge.gembridge_ext.multi_engine.config import (
    get_multi_engine_config,
    save_multi_engine_config,
)
from gemini_bridge.gembridge_ext.multi_engine.delegate_guard import (
    attach_turn_first_call_reminder,
    reset_turn_reminder_cache,
    set_host_quota_refresh_hook,
    trigger_host_quota_refresh_async,
)


class TestBatchBConfigAndLabels(unittest.TestCase):
    def test_builtin_plugin_and_shared_labels_title(self) -> None:
        self.assertEqual(BUILTIN_PLUGIN_META["builtin_multi_engine"]["name"], "多模型协作")
        labels_js = (REPO_ROOT / "desktop_ui_v2" / "shared_labels.js").read_text(encoding="utf-8")
        self.assertIn('zh: "多模型协作"', labels_js)
        self.assertIn('en: "Multi-model collaboration"', labels_js)
        self.assertNotIn("多模型协作 (${engineNames})", labels_js)

    def test_new_config_defaults_and_save(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            cfg = get_multi_engine_config(state_dir, include_env=False)
            self.assertIs(cfg["codexAutoCall"], True)
            self.assertIs(cfg["agyAutoCall"], True)
            self.assertEqual(cfg["copilotWebModelPolicy"], "auto")

            saved = save_multi_engine_config(
                state_dir,
                {
                    "codexAutoCall": False,
                    "agyAutoCall": False,
                    "copilotWebModelPolicy": "deep",
                },
            )
            self.assertIs(saved["codexAutoCall"], False)
            self.assertIs(saved["agyAutoCall"], False)
            self.assertEqual(saved["copilotWebModelPolicy"], "deep")

            reloaded = get_multi_engine_config(state_dir, include_env=False)
            self.assertIs(reloaded["codexAutoCall"], False)
            self.assertIs(reloaded["agyAutoCall"], False)
            self.assertEqual(reloaded["copilotWebModelPolicy"], "deep")

            # Partial save preserves existing values and sanitizes invalid choices
            patched = save_multi_engine_config(state_dir, {"copilotWebModelPolicy": "fast"})
            self.assertIs(patched["codexAutoCall"], False)
            self.assertIs(patched["agyAutoCall"], False)
            self.assertEqual(patched["copilotWebModelPolicy"], "fast")

            sanitized = save_multi_engine_config(state_dir, {"copilotWebModelPolicy": "invalid_mode"})
            self.assertEqual(sanitized["copilotWebModelPolicy"], "auto")


class TestBatchBHostQuotaTurnTrigger(unittest.TestCase):
    def setUp(self) -> None:
        reset_turn_reminder_cache()
        set_host_quota_refresh_hook(None)

    def tearDown(self) -> None:
        set_host_quota_refresh_hook(None)
        reset_turn_reminder_cache()

    def test_turn_first_call_triggers_once_per_turn_when_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            save_multi_engine_config(state_dir, {"geminiWeb2Enabled": True})

            calls: list[Path] = []
            first_done = threading.Event()
            second_done = threading.Event()

            def _hook(base: Path) -> None:
                calls.append(base)
                if len(calls) == 1:
                    first_done.set()
                elif len(calls) == 2:
                    second_done.set()

            set_host_quota_refresh_hook(_hook)

            res1 = attach_turn_first_call_reminder(state_dir, raw={"ok": True}, turn_key="turn:alpha")
            self.assertIn("dispatchReminder", res1)
            self.assertTrue(first_done.wait(timeout=2.0), "expected async host quota refresh on first turn call")
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0], state_dir.resolve())

            # Same turn_key must deduplicate and not re-trigger
            res1_dup = attach_turn_first_call_reminder(state_dir, raw={"ok": True}, turn_key="turn:alpha")
            self.assertNotIn("dispatchReminder", res1_dup)
            self.assertEqual(len(calls), 1)

            # New turn_key triggers once more
            res2 = attach_turn_first_call_reminder(state_dir, raw={"ok": True}, turn_key="turn:beta")
            self.assertIn("dispatchReminder", res2)
            self.assertTrue(second_done.wait(timeout=2.0), "expected async host quota refresh on new turn")
            self.assertEqual(len(calls), 2)

    def test_turn_first_call_skips_when_host_quota_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            save_multi_engine_config(state_dir, {"geminiWeb2Enabled": False})

            triggered = threading.Event()
            set_host_quota_refresh_hook(lambda _base: triggered.set())

            res = attach_turn_first_call_reminder(state_dir, raw={"ok": True}, turn_key="turn:off")
            self.assertIn("dispatchReminder", res)
            self.assertFalse(triggered.wait(timeout=0.2), "should skip refresh when geminiWeb2Enabled is False")

    def test_single_flight_prevents_concurrent_reentry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            save_multi_engine_config(state_dir, {"geminiWeb2Enabled": True})

            entered = threading.Event()
            release = threading.Event()
            exited = threading.Event()
            count = 0

            def _blocking_hook(_base: Path) -> None:
                nonlocal count
                count += 1
                entered.set()
                release.wait(timeout=2.0)
                exited.set()

            set_host_quota_refresh_hook(_blocking_hook)
            self.assertTrue(trigger_host_quota_refresh_async(state_dir))
            self.assertTrue(entered.wait(timeout=2.0))
            self.assertFalse(trigger_host_quota_refresh_async(state_dir))
            release.set()
            self.assertTrue(exited.wait(timeout=2.0))
            self.assertEqual(count, 1)

    def test_thread_start_failure_releases_inflight_guard(self) -> None:
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            save_multi_engine_config(state_dir, {"geminiWeb2Enabled": True})
            called = threading.Event()
            set_host_quota_refresh_hook(lambda _base: called.set())
            with patch("threading.Thread.start", side_effect=RuntimeError("thread_fail")):
                self.assertFalse(trigger_host_quota_refresh_async(state_dir))
            self.assertTrue(trigger_host_quota_refresh_async(state_dir))
            self.assertTrue(called.wait(timeout=2.0))

    def test_auto_call_and_copilot_model_policy_runtime_wiring(self) -> None:
        import asyncio
        from unittest.mock import AsyncMock, patch
        from gemini_bridge.gembridge_ext.multi_engine.manager import MultiEngineManager
        from gemini_bridge.gembridge_ext.multi_engine.copilot_web_runner import run_copilot_web_consult
        from gemini_bridge.gembridge_ext.copilot_web.driver import CopilotWebDriver, CopilotWebResult

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            mgr = MultiEngineManager(state_dir)
            cfg = save_multi_engine_config(state_dir, {"codexEnabled": True, "codexAutoCall": False, "agyEnabled": True, "agyAutoCall": True})
            picked, _, _ = mgr.resolve_engine_route(engine="auto", readonly=False, cfg=cfg)
            self.assertEqual(picked, "agy")
            with self.assertRaises(ValueError):
                mgr.resolve_engine_route(engine="codex", readonly=False, cfg=cfg, explicit_override=False)
            picked_ov, _, _ = mgr.resolve_engine_route(engine="codex", readonly=False, cfg=cfg, explicit_override=True)
            self.assertEqual(picked_ov, "codex")

            seen_models: list[str] = []

            async def _fake_ask(self, prompt, **kwargs):
                seen_models.append(str(kwargs.get("model") or ""))
                return CopilotWebResult(status="ok", text="ok", tab_id="t1")

            with patch("gemini_bridge.gembridge_ext.multi_engine.copilot_web_runner._ensure_copilot_chrome", new=AsyncMock(return_value=(False, 60.0))), \
                 patch.object(CopilotWebDriver, "ask", new=_fake_ask):
                asyncio.run(run_copilot_web_consult(prompt="hi", model="auto", config={"copilotWebModelPolicy": "fast"}))
            self.assertEqual(seen_models, ["fast"])

            save_multi_engine_config(state_dir, {"copilotWebEnabled": True, "copilotWebModelPolicy": "fast"})
            _, resolved_fast, _, _ = mgr._resolve_params(
                engine="copilot_web", readonly=True, effort="", model="", explicit_override=False,
            )
            self.assertEqual(resolved_fast, "fast")
            _, resolved_explicit, _, _ = mgr._resolve_params(
                engine="copilot_web", readonly=True, effort="", model="deep", explicit_override=False,
            )
            self.assertEqual(resolved_explicit, "deep")


class TestBatchBFrontendStaticAssertions(unittest.TestCase):
    def test_panel_engines_structure_and_ids(self) -> None:
        js = (REPO_ROOT / "desktop_ui_v2" / "panel_engines.js").read_text(encoding="utf-8")
        required_tokens = [
            "Antigravity CLI",
            "OpenAI Codex CLI",
            'id="me-agy-enabled"',
            'id="me-agy-model"',
            'id="me-agy-effort"',
            'id="me-agy-auto-call"',
            'data-me-test="agy"',
            'id="me-codex-enabled"',
            'id="me-codex-model"',
            'id="me-codex-effort"',
            'id="me-codex-auto-call"',
            'data-me-test="codex"',
            'id="me-web-collab-enabled"',
            'id="me-gw-state-pill"',
            'id="btn-me-gw-window-toggle"',
            'id="btn-me-gw-restart"',
            'id="me-gw-enabled"',
            'id="me-gw-model"',
            'id="me-cw-closed-loop"',
            'id="me-gw-effort"',
            'id="me-gw-closed-loop"',
            'data-me-test="gemini_web"',
            'id="me-cw-enabled"',
            'id="me-cw-mode"',
            'data-me-test="copilot_web"',
            'id="me-gw2-enabled"',
            'id="me-gw2-state-pill"',
            'id="btn-me-gw2-window-toggle"',
            'id="me-gw-window-mode"',
            'id="me-gw-port"',
            'id="me-gw2-port"',
            'id="me-gw-chrome-path"',
        ]
        for token in required_tokens:
            self.assertIn(token, js, f"Missing expected UI token: {token}")

        removed_tokens = [
            'id="me-mode"',
            'id="me-max-retry-rounds"',
            'id="me-gw-switch-threshold"',
            'id="me-gw-idle-reload"',
            'id="me-gw-max-tabs"',
            'id="me-gw-auto-approve-mcp"',
            'id="me-gw-min-interval"',
            'id="me-gw-cooldown"',
            'id="me-gw-stall-timeout"',
            'id="me-gw-profile-dir"',
            'id="me-gw2-profile-dir"',
            'id="btn-me-gw-show"',
            'id="btn-me-gw-secondary"',
            'id="btn-me-gw2-secondary"',
            'id="btn-me-gw2-restart"',
        ]
        for token in removed_tokens:
            self.assertNotIn(token, js, f"Removed UI control still present: {token}")

    def test_hud_second_row_left_host_right_clone(self) -> None:
        hud_html = (REPO_ROOT / "desktop_ui_v2" / "hud.html").read_text(encoding="utf-8")
        idx_web2 = hud_html.find('data-q-engine="gemini_web_2"')
        idx_web1 = hud_html.find('data-q-engine="gemini_web"')
        self.assertGreater(idx_web2, 0)
        self.assertGreater(idx_web1, 0)
        self.assertLess(idx_web2, idx_web1, "gemini_web_2 (主控) must precede gemini_web (分身) in hud.html")
        self.assertIn('alt="主控"', hud_html)
        self.assertIn('>主<', hud_html)
        self.assertIn('alt="分身"', hud_html)
        self.assertIn('>分<', hud_html)

        hud_js = (REPO_ROOT / "desktop_ui_v2" / "hud_quota.js").read_text(encoding="utf-8")
        js_idx_web2 = hud_js.find('{ key: "gemini_web_2"')
        js_idx_web1 = hud_js.find('{ key: "gemini_web"')
        self.assertGreater(js_idx_web2, 0)
        self.assertGreater(js_idx_web1, 0)
        self.assertLess(js_idx_web2, js_idx_web1, "gemini_web_2 must precede gemini_web in hud_quota.js groups")
        self.assertIn('name: "主控"', hud_js)
        self.assertIn('name: "分身"', hud_js)

    def test_copilot_closed_loop_review_config_and_watermark(self) -> None:
        from gemini_bridge.gembridge_ext.multi_engine.config import get_multi_engine_config, save_multi_engine_config
        from gemini_bridge.gembridge_ext.multi_engine.delegate_guard import build_write_tool_pilot_guard

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            self.assertEqual(get_multi_engine_config(state_dir, include_env=False)["copilotWebClosedLoopReview"], "smart")
            save_multi_engine_config(state_dir, {"copilotWebEnabled": True, "copilotWebClosedLoopReview": "off"})
            wm_off = build_write_tool_pilot_guard(state_dir, changed_files=["backend/app.py"])
            self.assertIn("cw=on", wm_off)
            self.assertIn("cwReview=off", wm_off)

            save_multi_engine_config(state_dir, {"copilotWebEnabled": True, "copilotWebClosedLoopReview": "all"})
            wm_all = build_write_tool_pilot_guard(state_dir, changed_files=["desktop_ui_v2/style.css"])
            self.assertIn("cwReview=all:needed", wm_all)

            save_multi_engine_config(state_dir, {"copilotWebEnabled": False, "copilotWebClosedLoopReview": "all"})
            wm_disabled = build_write_tool_pilot_guard(state_dir, changed_files=["backend/app.py"])
            self.assertIn("cw=off", wm_disabled)
            self.assertIn("cwReview=off", wm_disabled)

            from gemini_bridge.gembridge_ext.multi_engine.delegate_guard import build_review_policy
            pol = build_review_policy(
                "off", gemini_web_enabled=True, changed_files=["backend/app.py"],
                verify_exit_code=0, copilot_mode="smart", copilot_web_enabled=True,
            )
            self.assertEqual(pol["decision"], "off")
            self.assertEqual(pol["cwDecision"], "needed")
            self.assertIn("smart:needed", pol["cwTag"])


if __name__ == "__main__":
    unittest.main()
