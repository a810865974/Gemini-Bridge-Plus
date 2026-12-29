"""Stage 4 cleanup tests: token policy lock and atomic write_json reuse."""
from __future__ import annotations

from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from gemini_bridge import desktop_ui
from gemini_bridge.gembridge_ext import config, desktop_prefs, hud_org
from gemini_bridge.gembridge_ext.multi_engine.pilot_policy import format_pilot_guard_watermark
from gemini_bridge.gembridge_ext.multi_engine.prompt_hygiene import build_hygiene_prefix


class Stage4CleanupTests(unittest.TestCase):
    def test_save_token_policy_concurrent_locked_updates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            errors: list[BaseException] = []
            barrier = threading.Barrier(4)
            patches = [
                {"enabled": True},
                {"engineL0Distill": False},
                {"commandAutoCompact": False},
                {"inspectCompactLimits": False},
            ]

            def worker(payload: dict[str, object]) -> None:
                try:
                    barrier.wait(timeout=5.0)
                    for _ in range(10):
                        config.save_token_policy(state, payload)
                except BaseException as exc:  # pragma: no cover
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(p,)) for p in patches]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=15.0)

            self.assertEqual(errors, [])
            final_policy = config.get_token_policy(state)
            self.assertTrue(final_policy["enabled"])
            self.assertFalse(final_policy["engineL0Distill"])
            self.assertFalse(final_policy["commandAutoCompact"])
            self.assertFalse(final_policy["inspectCompactLimits"])
            self.assertEqual(list(state.glob("*.tmp")), [])

    def test_token_policy_lock_blocks_concurrent_read_until_release(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            config.save_token_policy(state, {"enabled": True})
            acquired = threading.Event()
            finished = threading.Event()

            def reader() -> None:
                acquired.set()
                config.get_token_policy(state)
                finished.set()

            with config._TOKEN_POLICY_LOCK:
                t = threading.Thread(target=reader)
                t.start()
                self.assertTrue(acquired.wait(timeout=2.0))
                self.assertFalse(finished.wait(timeout=0.05))
            t.join(timeout=5.0)
            self.assertTrue(finished.is_set())

    def test_hud_org_reuses_write_json_without_tmp_residue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with patch.object(hud_org, "write_json", wraps=hud_org.write_json) as spy:
                saved = hud_org._save_hud_org_locked(state, {"archivedChats": ["chat-1"]})

            self.assertEqual(saved, {"archivedChats": ["chat-1"]})
            self.assertEqual(spy.call_count, 1)
            loaded = hud_org.load_hud_org(state)
            self.assertEqual(loaded["archivedChats"], ["chat-1"])
            self.assertEqual([p.name for p in state.iterdir()], ["hud_org.json"])

    def test_desktop_ui_save_restart_state_reuses_write_json_without_tmp_residue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with patch.object(desktop_ui, "write_json", wraps=desktop_ui.write_json) as spy:
                desktop_ui.save_restart_state(state, {"reason": "stage4", "window": "hud"})

            self.assertEqual(spy.call_count, 1)
            loaded = desktop_ui.load_restart_state(state)
            self.assertIsInstance(loaded, dict)
            self.assertEqual((loaded or {}).get("reason"), "stage4")
            self.assertEqual((loaded or {}).get("window"), "hud")
            self.assertEqual([p.name for p in state.iterdir()], [desktop_ui.RESTART_STATE_FILE])

    def test_pilot_guard_watermark_formats_web5h_when_known(self) -> None:
        self.assertEqual(
            format_pilot_guard_watermark(codex_5h=90, agy_5h=95, web_5h=71),
            "[PILOT_GUARD | codex5h=90% | agy5h=95% | web5h=71%]",
        )
        self.assertEqual(
            format_pilot_guard_watermark(codex_5h=90, agy_5h=95, web_5h=None),
            "[PILOT_GUARD | codex5h=90% | agy5h=95% | web=on]",
        )
        self.assertEqual(
            format_pilot_guard_watermark(codex_5h=90, agy_5h=95, web_5h=71, gemini_web_enabled=False),
            "[PILOT_GUARD | codex5h=90% | agy5h=95% | web=off]",
        )

    def test_gemini_web_hygiene_prefix_dynamic_verify_hint(self) -> None:
        with_verify = build_hygiene_prefix(
            readonly=False,
            has_verify_cmd=True,
            verify_cmds=["node --test scripts/test_hud_cards.mjs"],
            engine="gemini_web",
            project_name="Gemini-Bridge-Plus",
        )
        self.assertIn("零额度自动运行 verify_cmds", with_verify)
        self.assertNotIn("优先使用 run_checks", with_verify)

        without_verify = build_hygiene_prefix(
            readonly=False,
            has_verify_cmd=False,
            verify_cmds=None,
            engine="gemini_web",
            project_name="Gemini-Bridge-Plus",
        )
        self.assertIn("优先使用 run_checks", without_verify)

        readonly_prefix = build_hygiene_prefix(
            readonly=True,
            engine="gemini_web",
            project_name="Gemini-Bridge-Plus",
        )
        self.assertNotIn("验证策略", readonly_prefix)

    def test_update_desktop_prefs_merges_partial_animation_prefs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            desktop_prefs.update_desktop_prefs(state, {"animationPrefs": {"enterMs": 0, "drawerMs": 450}})
            merged = desktop_prefs.update_desktop_prefs(state, {"animationPrefs": {"viewMs": 120}})
            self.assertEqual(merged["animationPrefs"]["enterMs"], 0)
            self.assertEqual(merged["animationPrefs"]["drawerMs"], 450)
            self.assertEqual(merged["animationPrefs"]["viewMs"], 120)


if __name__ == "__main__":
    unittest.main()
