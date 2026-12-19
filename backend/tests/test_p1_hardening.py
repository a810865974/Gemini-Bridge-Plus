"""P1 hardening tests: reparse name-surrogate check, strict_model fail-closed, retryAfterSec."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from gemini_bridge.gembridge_ext import checkpoints, compact, config
from gemini_bridge.gembridge_ext.gemini_web import driver as gw_driver
from gemini_bridge.gembridge_ext.gemini_web.cdp_client import CdpError
from gemini_bridge.gembridge_ext.gemini_web.chrome_pool import RateLimitedError
from gemini_bridge.gembridge_ext.multi_engine import gemini_web_runner


class TestReparseNameSurrogate(unittest.TestCase):
    def test_regular_and_cloud_compact_reparse_allowed(self) -> None:
        # Regular file
        self.assertFalse(config.is_name_surrogate_reparse_stat(
            SimpleNamespace(st_reparse_tag=0, st_file_attributes=0)
        ))
        # OneDrive cloud placeholder (IO_REPARSE_TAG_CLOUD_1 = 0x9000101A, bit 29 == 0)
        self.assertFalse(config.is_name_surrogate_reparse_stat(
            SimpleNamespace(st_reparse_tag=0x9000101A, st_file_attributes=0x0400)
        ))
        # CompactOS WOF (IO_REPARSE_TAG_WOF = 0x80000017, bit 29 == 0)
        self.assertFalse(config.is_name_surrogate_reparse_stat(
            SimpleNamespace(st_reparse_tag=0x80000017, st_file_attributes=0x0400)
        ))

    def test_symlink_junction_and_unknown_reparse_blocked(self) -> None:
        # IO_REPARSE_TAG_SYMLINK = 0xA000000C (bit 29 == 1)
        self.assertTrue(config.is_name_surrogate_reparse_stat(
            SimpleNamespace(st_reparse_tag=0xA000000C, st_file_attributes=0x0400)
        ))
        # IO_REPARSE_TAG_MOUNT_POINT (junction) = 0xA0000003 (bit 29 == 1)
        self.assertTrue(config.is_name_surrogate_reparse_stat(
            SimpleNamespace(st_reparse_tag=0xA0000003, st_file_attributes=0x0400)
        ))
        # Fail-closed when FILE_ATTRIBUTE_REPARSE_POINT is set but st_reparse_tag == 0
        self.assertTrue(config.is_name_surrogate_reparse_stat(
            SimpleNamespace(st_reparse_tag=0, st_file_attributes=0x0400)
        ))

    def test_is_link_or_junction_fail_closed_on_permission_error(self) -> None:
        p = Path("fake_target.txt")
        with patch.object(Path, "is_symlink", return_value=False):
            with patch("os.lstat", side_effect=PermissionError("denied")):
                self.assertTrue(config.is_link_or_junction(p))
            with patch("os.lstat", side_effect=FileNotFoundError("missing")):
                self.assertFalse(config.is_link_or_junction(p))

    def test_checkpoint_path_within_root_real_file_without_mock(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        real_file = Path(__file__).resolve()
        self.assertFalse(checkpoints.CheckpointStore._is_reparse_or_symlink(real_file))
        self.assertTrue(checkpoints.CheckpointStore._path_within_root(str(real_file), repo_root))


class TestGeminiWebStrictModelAndRetryAfter(unittest.IsolatedAsyncioTestCase):
    def _sample_models(self) -> list[dict]:
        return [
            {"testId": "hydrogen", "title": "Fast", "subtitle": "Flash", "label": "Fast", "locked": False, "selected": True, "isWebAuto": False},
            {"testId": "carbon", "title": "Pro", "subtitle": "Pro", "label": "Pro", "locked": True, "selected": False, "isWebAuto": False},
        ]

    def test_choose_model_auto_fallback_vs_strict(self) -> None:
        res_auto = gw_driver.GeminiWebResult(False, "")
        picked = gw_driver._choose_model(self._sample_models(), "carbon", res_auto, strict=False)
        self.assertIsNotNone(picked)
        self.assertEqual(picked["testId"], "hydrogen")
        self.assertIn("已自动降级", res_auto.model_warning)

        res_strict = gw_driver.GeminiWebResult(False, "")
        picked_strict = gw_driver._choose_model(self._sample_models(), "carbon", res_strict, strict=True)
        self.assertIsNone(picked_strict)
        self.assertIn("已上锁", res_strict.model_warning)
        self.assertNotIn("已自动降级", res_strict.model_warning)

    async def test_ask_strict_model_fails_closed_before_submit(self) -> None:
        pool = MagicMock()
        pool.config = MagicMock()
        pool.cooldown_remaining_s.return_value = 0.0
        fake_cdp = MagicMock()
        lease = SimpleNamespace(cdp=fake_cdp, tab_id="TAB_STRICT")

        @asynccontextmanager
        async def _lease_tab(_tab_id, _new_chat, **_kwargs):
            yield lease

        pool.lease_tab = _lease_tab
        drv = gw_driver.GeminiWebDriver(pool=pool)

        fake_menu = MagicMock()
        fake_menu.models = AsyncMock(return_value={"models": self._sample_models(), "hasThinkingSubmenu": False})
        fake_menu.close = AsyncMock()
        fake_menu.current = "Fast"

        with (
            patch.object(gw_driver, "_ready", new=AsyncMock()),
            patch.object(gw_driver, "_ModeMenu", return_value=fake_menu),
            patch.object(gw_driver, "_prepare_submission", new=AsyncMock()) as prepare,
            patch.object(gw_driver, "clear_net_tap_turn", new=AsyncMock()),
        ):
            res = await drv.ask("hello", model="carbon", thinking_level="high", complexity="heavy", strict_model=True)

        self.assertFalse(res.ok)
        self.assertEqual(res.status, "error")
        self.assertIn("已上锁", res.error)
        prepare.assert_not_awaited()

    async def test_ask_rate_limited_populates_retry_after_sec(self) -> None:
        pool = MagicMock()
        pool.config = MagicMock()
        pool.cooldown_remaining_s.return_value = 0.0

        @asynccontextmanager
        async def _lease_tab_rl(_tab_id, _new_chat, **_kwargs):
            raise RateLimitedError(42.36, "cooldown active")
            yield  # pragma: no cover

        pool.lease_tab = _lease_tab_rl
        drv = gw_driver.GeminiWebDriver(pool=pool)
        res = await drv.ask("hello")
        self.assertFalse(res.ok)
        self.assertEqual(res.status, "rate_limited")
        self.assertEqual(res.retry_after_sec, 42.4)

    async def test_runner_strict_model_and_retry_after_passthrough(self) -> None:
        fake_drv = MagicMock()
        fake_drv.ask = AsyncMock(return_value=gw_driver.GeminiWebResult(
            ok=False,
            text="",
            status="rate_limited",
            error="429 Too Many Requests",
            tab_id="TAB_RL",
            retry_after_sec=35.5,
        ))

        out = await gemini_web_runner.run_gemini_web_consult(
            prompt="test prompt",
            explicit_model="carbon",
            driver=fake_drv,
        )
        self.assertEqual(out["status"], "failed")
        self.assertEqual(out["errorKind"], "rate_limited")
        self.assertEqual(out["retryAfterSec"], 35.5)
        self.assertEqual(out["geminiWebMeta"]["retryAfterSec"], 35.5)
        self.assertTrue(fake_drv.ask.await_args.kwargs["strict_model"])

        # Auto model must NOT set strict_model=True and ok result omits top-level retryAfterSec
        fake_drv.ask = AsyncMock(return_value=gw_driver.GeminiWebResult(
            ok=True, text="ok", status="ok", tab_id="TAB_OK", retry_after_sec=None,
        ))
        out_auto = await gemini_web_runner.run_gemini_web_consult(
            prompt="test prompt",
            explicit_model="auto",
            driver=fake_drv,
        )
        self.assertEqual(out_auto["status"], "completed")
        self.assertFalse(fake_drv.ask.await_args.kwargs["strict_model"])
        self.assertNotIn("retryAfterSec", out_auto)

    async def test_strict_model_rejects_substring_testid_mismatch_and_ignores_skip(self) -> None:
        # Substring-only match rejected in strict mode
        models = [
            {"testId": "pro_preview", "title": "Pro Preview", "subtitle": "Pro Preview", "label": "Pro Preview", "locked": False, "selected": False, "isWebAuto": False},
        ]
        res = gw_driver.GeminiWebResult(False, "")
        self.assertIsNone(gw_driver._choose_model(models, "Pro", res, strict=True))

        # Same display label but different testId rejected in strict mode, even with skip_if_followup=True
        dup_models = [
            {"testId": "carbon", "title": "Pro", "subtitle": "Pro", "label": "Pro", "locked": False, "selected": False, "isWebAuto": False},
            {"testId": "other_pro", "title": "Pro", "subtitle": "Pro", "label": "Pro", "locked": False, "selected": True, "isWebAuto": False},
        ]
        fake_menu = MagicMock()
        fake_menu.models = AsyncMock(return_value={"models": dup_models, "hasThinkingSubmenu": False})
        fake_menu.pick = AsyncMock()
        fake_menu.close = AsyncMock()
        fake_menu.current = "Pro"
        with patch.object(gw_driver, "_ModeMenu", return_value=fake_menu):
            with self.assertRaises(CdpError):
                await gw_driver._select_mode_and_level(
                    MagicMock(),
                    target_model="carbon",
                    target_effort="high",
                    result=gw_driver.GeminiWebResult(False, ""),
                    skip_if_followup=True,
                    strict_model=True,
                )


class TestCompactEdgeCases(unittest.TestCase):
    def test_unclosed_clixml_preserves_trailing_plain_logs(self) -> None:
        raw = '#< CLIXML\n<Objs>\n<S S="Error">pytest unavailable_x000D__x000A_</S>\nBUILD FAILED\nexit code: 1\n'
        cleaned = compact.clean_terminal_output(raw)
        self.assertIn("pytest unavailable", cleaned)
        self.assertIn("BUILD FAILED", cleaned)
        self.assertIn("exit code: 1", cleaned)
        self.assertNotIn("<Objs>", cleaned)

        complete_multiline = '#< CLIXML\n<Objs>\n<S S="Error">Build failed_x000D__x000A_</S>\n</Objs>\n'
        cleaned_complete = compact.clean_terminal_output(complete_multiline)
        self.assertEqual(cleaned_complete.strip(), "Build failed")

    def test_long_single_and_last_line_preserve_tail_error(self) -> None:
        long_err = ("prefix_path/" * 40) + "ModuleNotFoundError: No module named foo"
        single = compact._join_head_tail_bounded([long_err], 120)
        self.assertLessEqual(len(single), 120)
        self.assertIn("No module named foo", single)

        multi = compact._join_head_tail_bounded(["start line", long_err], 140)
        self.assertLessEqual(len(multi), 140)
        self.assertIn("No module named foo", multi)

    def test_infer_hint_module_boundary_and_ps_path_not_suppressed(self) -> None:
        self.assertEqual(
            compact.infer_exec_failure_hint("ModuleNotFoundError: No module named 'pytest_mock'", 1),
            "",
        )
        hint = compact.infer_exec_failure_hint(
            "Running python -m unittest discover\nModuleNotFoundError: No module named 'pytest'",
            1,
            existing_hint="C:\\Program Files\\PowerShell\\7\\pwsh.exe failed",
        )
        self.assertIn("python -m unittest", hint)
        hint_ruff = compact.infer_exec_failure_hint(
            "ast.parse(src)\nruff: command not found",
            1,
        )
        self.assertIn("python -m py_compile", hint_ruff)


if __name__ == "__main__":
    unittest.main()
