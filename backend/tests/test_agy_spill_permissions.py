import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gemini_bridge.gembridge_ext.multi_engine import run_agy_headless


class TestAgySpillPermissions(unittest.TestCase):
    def _capture_argv(self, *, readonly: bool, home_dir: Path) -> list[str]:
        captured_argv: list[str] = []

        async def _fake_exec(*argv, **kwargs):
            captured_argv.extend(str(a) for a in argv)
            raise RuntimeError("stop_after_capture")

        async def _run():
            with (
                patch("pathlib.Path.home", return_value=home_dir),
                patch("gemini_bridge.gembridge_ext.multi_engine._resolve_cli_binary", return_value="agy"),
                patch("gemini_bridge.gembridge_ext.multi_engine.resolve_launch_argv", side_effect=lambda b, a: [b, *a]),
                patch("asyncio.create_subprocess_exec", side_effect=_fake_exec),
            ):
                try:
                    await run_agy_headless(cwd=Path.cwd(), prompt="test", readonly=readonly)
                except RuntimeError:
                    pass

        asyncio.run(_run())
        return captured_argv

    def test_write_mode_adds_agy_fast_spill_dir_when_present(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            spills = fake_home / ".gemini" / "cache" / "agy-fast" / "spills"
            spills.mkdir(parents=True)
            argv = self._capture_argv(readonly=False, home_dir=fake_home)
            self.assertIn("--add-dir", argv)
            self.assertEqual(argv[argv.index("--add-dir") + 1], str(spills))
            settings_obj = json.loads(argv[argv.index("--settings") + 1])
            self.assertEqual(settings_obj.get("permissions", {}).get("allow"), ["mcp(*)", "command(*)"])

    def test_write_mode_skips_missing_spill_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            argv = self._capture_argv(readonly=False, home_dir=Path(tmp))
            self.assertNotIn("--add-dir", argv)

    def test_readonly_mode_never_adds_spill_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            (fake_home / ".gemini" / "cache" / "agy-fast" / "spills").mkdir(parents=True)
            argv = self._capture_argv(readonly=True, home_dir=fake_home)
            self.assertNotIn("--add-dir", argv)
            settings_obj = json.loads(argv[argv.index("--settings") + 1])
            self.assertEqual(settings_obj.get("permissions", {}).get("allow"), [])


if __name__ == "__main__":
    unittest.main()
