import asyncio
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from gemini_bridge import git_tools, project_edit
from gemini_bridge.gembridge_ext import config as ext_config
from gemini_bridge.gembridge_ext.mcp_discovery import _normalize_server_entry
from gemini_bridge.gembridge_ext.mcp_hub import McpHub, _ServerRuntime


class TestMultiTextCoalescing(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.hub = McpHub(home_dir=Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_coalesces_adjacent_text_blocks_and_preserves_media_order(self) -> None:
        raw = {
            "content": [
                {"type": "text", "text": "part 1"},
                {"type": "text", "text": "part 2"},
                {"type": "image", "mimeType": "image/png", "data": "AAAA"},
                {"type": "text", "text": "part 3"},
                {"type": "text", "text": ""},
                {"type": "text", "text": "part 4"},
            ],
            "isError": False,
        }
        out = self.hub._sanitize_tool_result(raw, extra_secrets=())
        self.assertEqual(len(out["content"]), 3)
        self.assertEqual(out["content"][0], {"type": "text", "text": "part 1\n\npart 2"})
        self.assertEqual(out["content"][1]["type"], "image")
        self.assertEqual(out["content"][2], {"type": "text", "text": "part 3\n\npart 4"})

    def test_coalesce_preserves_redaction_and_matching_metadata(self) -> None:
        secret = "SUPER_SECRET_TOKEN_987654321"
        raw = {
            "content": [
                {"type": "text", "text": f"first {secret}", "annotations": {"audience": ["user"]}},
                {"type": "text", "text": "second line", "annotations": {"audience": ["user"]}},
            ],
            "isError": False,
        }
        out = self.hub._sanitize_tool_result(raw, extra_secrets=(secret,))
        self.assertEqual(len(out["content"]), 1)
        blk = out["content"][0]
        self.assertNotIn(secret, blk["text"])
        self.assertIn("[REDACTED_SECRET]", blk["text"])
        self.assertIn("second line", blk["text"])
        self.assertEqual(blk.get("annotations"), {"audience": ["user"]})

    def test_coalesce_drops_conflicting_annotations(self) -> None:
        raw = {
            "content": [
                {"type": "text", "text": "a", "annotations": {"priority": 1}},
                {"type": "text", "text": "b", "annotations": {"priority": 2}},
            ],
            "isError": False,
        }
        out = self.hub._sanitize_tool_result(raw, extra_secrets=())
        self.assertEqual(len(out["content"]), 1)
        self.assertEqual(out["content"][0], {"type": "text", "text": "a\n\nb"})


class TestSwrCachedToolsRefresh(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.script = self.tmp_path / "dummy_srv.py"
        self.script.write_text("print('v1')\n", encoding="utf-8")
        self.hub = McpHub(home_dir=self.tmp_path / "home", cache_ttl_sec=60.0)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_normalize_server_entry_swr_fields(self) -> None:
        entry = _normalize_server_entry(
            {
                "command": "python",
                "args": [str(self.script)],
                "refresh_cached_tools_on_start": True,
                "cached_tools_updated_at": 1700000000.5,
                "cached_tools_source_mtime": float("nan"),
            }
        )
        self.assertTrue(entry["refresh_cached_tools_on_start"])
        self.assertEqual(entry["cached_tools_updated_at"], 1700000000.5)
        self.assertIsNone(entry["cached_tools_source_mtime"])

    def test_swr_triggers_atomic_swap_zero_churn_and_rollback(self) -> None:
        self.hub.upsert_server("demo", command=sys.executable, args=[str(self.script)])
        gen_before = self.hub.get_tools_generation()
        tools_v1 = [{"name": "ping", "description": "v1", "inputSchema": {"type": "object"}}]
        tools_v2 = [
            {"name": "ping", "description": "v1", "inputSchema": {"type": "object"}},
            {"name": "pong", "description": "v2", "inputSchema": {"type": "object"}},
        ]
        now = time.time()

        # Cold cache needs refresh
        with self.hub._config_lock:
            self.assertTrue(self.hub._is_cache_refresh_needed_locked(self.hub._servers["demo"], now))
            changed = self.hub._replace_cached_tools_locked("demo", tools_v1, probed_at=now)
            self.assertTrue(changed)
            self.assertEqual(self.hub.get_tools_generation(), gen_before + 1)
            # Fresh cache does not need refresh
            self.assertFalse(self.hub._is_cache_refresh_needed_locked(self.hub._servers["demo"], now + 5.0))
            # Expired TTL needs refresh
            self.assertTrue(self.hub._is_cache_refresh_needed_locked(self.hub._servers["demo"], now + 120.0))
            # Identical tools -> zero churn (no generation bump)
            gen_same = self.hub.get_tools_generation()
            changed_same = self.hub._replace_cached_tools_locked("demo", tools_v1, probed_at=now + 1.0)
            self.assertFalse(changed_same)
            self.assertEqual(self.hub.get_tools_generation(), gen_same)

        # Script mtime drift triggers refresh
        new_mtime = self.script.stat().st_mtime + 10.0
        os.utime(self.script, (new_mtime, new_mtime))
        with self.hub._config_lock:
            self.assertTrue(self.hub._is_cache_refresh_needed_locked(self.hub._servers["demo"], now + 2.0))

        # Rollback on persistence failure leaves previous cached_tools intact
        with mock.patch.object(self.hub, "_save_config_locked", side_effect=OSError("disk full")):
            with self.hub._config_lock:
                with self.assertRaises(OSError):
                    self.hub._replace_cached_tools_locked("demo", tools_v2, probed_at=now + 3.0)
                self.assertEqual(self.hub._servers["demo"]["cached_tools"], tools_v1)

    def test_debounced_refresh_and_diagnostics(self) -> None:
        events: list[int] = []
        self.hub.set_on_tools_changed(lambda: events.append(1))
        self.hub.upsert_server("demo", command=sys.executable, args=[str(self.script)])
        events.clear()

        tools_v1 = [{"name": "ping", "description": "v1", "inputSchema": {"type": "object"}}]
        tools_v2 = [{"name": "ping", "description": "v2", "inputSchema": {"type": "object"}}]

        async def _run() -> None:
            rt = _ServerRuntime(name="demo", initialized=True, generation=1)
            rt.process = mock.MagicMock(returncode=None)
            self.hub._runtimes["demo"] = rt

            with mock.patch("gemini_bridge.gembridge_ext.mcp_hub.TOOLS_CHANGED_DEBOUNCE_SEC", 0.01):
                with mock.patch.object(self.hub, "_fetch_tools_list", new=mock.AsyncMock(return_value=tools_v1)):
                    rt.tools_refresh_pending = True
                    await self.hub._debounced_refresh_tools(rt, 1)
                self.assertEqual(len(events), 1)
                self.assertEqual(rt.last_live_tool_count, 1)
                self.assertIsNotNone(rt.last_live_tools_at)

                # Second refresh with identical list -> zero-churn (no new callback)
                with mock.patch.object(self.hub, "_fetch_tools_list", new=mock.AsyncMock(return_value=tools_v1)):
                    rt.tools_refresh_pending = True
                    await self.hub._debounced_refresh_tools(rt, 1)
                self.assertEqual(len(events), 1)

                # Third refresh with updated list -> emits tools_changed
                with mock.patch.object(self.hub, "_fetch_tools_list", new=mock.AsyncMock(return_value=tools_v2)):
                    rt.tools_refresh_pending = True
                    await self.hub._debounced_refresh_tools(rt, 1)
                self.assertEqual(len(events), 2)

        asyncio.run(_run())
        with self.hub._config_lock:
            masked = self.hub._mask_server_entry("demo", self.hub._servers["demo"])
        self.assertEqual(masked["cached_tool_count"], 1)
        self.assertEqual(masked["live_tool_count"], 1)
        self.assertFalse(masked["cached_tools_stale"])
        self.assertIsNotNone(masked["cached_tools_updated_at"])
        self.assertIsNotNone(masked["cached_tools_age_sec"])
        self.assertIsNotNone(masked["last_live_tools_at"])


class TestHardlinkAndGitHardening(unittest.TestCase):
    def test_is_hardlinked_file_and_link_or_junction(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            normal = base / "normal.txt"
            normal.write_text("hello", encoding="utf-8")
            self.assertFalse(ext_config.is_hardlinked_file(normal))
            self.assertFalse(ext_config.is_link_or_junction(normal, check_hardlink=True))
            self.assertFalse(ext_config.is_hardlinked_file(base))
            self.assertFalse(ext_config.is_hardlinked_file(base / "missing.txt"))

            hardlink = base / "hardlink.txt"
            os.link(normal, hardlink)
            self.assertTrue(ext_config.is_hardlinked_file(normal))
            self.assertTrue(ext_config.is_hardlinked_file(hardlink))
            self.assertFalse(ext_config.is_link_or_junction(hardlink))
            self.assertTrue(ext_config.is_link_or_junction(hardlink, check_hardlink=True))

    def test_git_validate_args_blocks_dangerous_flags_and_allows_normal(self) -> None:
        dangerous_cases = [
            ("fetch", ["--upload-pack=evil"]),
            ("push", ["--receive-pack=evil"]),
            ("rebase", ["--exec=calc"]),
            ("rebase", ["-x", "calc"]),
            ("diff", ["--ext-diff"]),
            ("diff", ["--textconv"]),
            ("diff", ["--output=/tmp/out.patch"]),
            ("diff", ["-o", "/tmp/out.patch"]),
            ("diff", ["--no-index", "/etc/passwd", "/dev/null"]),
            ("init", ["--separate-git-dir=/tmp/escape"]),
            ("status", ["-v"]),
            ("status", ["-vv"]),
            ("status", ["--verbose"]),
            ("status", ["--ver"]),
        ]
        for subcmd, args in dangerous_cases:
            with self.subTest(subcmd=subcmd, args=args):
                with self.assertRaises(ValueError):
                    git_tools._validate_args(args, (), subcommand=subcmd)

        safe_cases = [
            ("diff", ["--stat", "-U3", "HEAD~1"]),
            ("diff", ["--", "-output.txt"]),
            ("log", ["--oneline", "-n", "10", "-p"]),
            ("status", ["-sb", "--porcelain"]),
            ("commit", ["-m", "fix --output -o -v --exec in docs"]),
            ("push", ["-u", "origin", "main"]),
        ]
        for subcmd, args in safe_cases:
            with self.subTest(subcmd=subcmd, args=args):
                git_tools._validate_args(args, (), subcommand=subcmd)

        self.assertIn("--no-ext-diff", git_tools._READ_SUBCOMMANDS["log"])
        self.assertIn("--no-textconv", git_tools._READ_SUBCOMMANDS["log"])
        self.assertIn("--no-textconv", git_tools._READ_SUBCOMMANDS["blame"])


class TestFirstDivergingLineHint(unittest.TestCase):
    def test_strict_rejection_with_first_diverging_line_hint(self) -> None:
        original = (
            "def compute(x):\n"
            "    total = x + 1\n"
            "    if total > 10:\n"
            "        return total * 2\n"
            "    return total\n"
        )
        edit = project_edit.Edit(
            old_text=(
                "def compute(x):\n"
                "    total = x + 1\n"
                "    if total > 10:\n"
                "        return total * 3\n"
            ),
            new_text="def compute(x):\n    return x\n",
        )
        with self.assertRaises(ValueError) as ctx:
            project_edit.make_edit(original, [edit])
        msg = str(ctx.exception)
        self.assertIn("First mismatch at L4:", msg)
        self.assertIn("expected", msg)
        self.assertIn("return total * 3", msg)
        self.assertIn("actual", msg)
        self.assertIn("return total * 2", msg)
        self.assertIn("Closest lines (", msg)

    def test_escapes_invisible_chars_and_keeps_strict_matching(self) -> None:
        original = "alpha\n\tbeta\u00a0gamma\nomega\n"
        # Extra spaces / NBSP mismatch must NOT be loosely accepted
        edit = project_edit.Edit(
            old_text="alpha\n\tbeta gamma\nomega\n",
            new_text="alpha\nchanged\nomega\n",
        )
        with self.assertRaises(ValueError) as ctx:
            project_edit.make_edit(original, [edit])
        msg = str(ctx.exception)
        self.assertIn("First mismatch at L2:", msg)
        self.assertIn("\\t", msg)
        self.assertIn("\\u00a0", msg)


class TestPipelineRollbackOnVerifyFail(unittest.TestCase):
    def test_rollback_on_verify_fail_restores_original_file(self) -> None:
        from gemini_bridge.gembridge_ext.checkpoints import CheckpointStore
        from gemini_bridge.gembridge_ext.power_pack import project_pipeline_impl

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            state = Path(tmp) / "state"
            state.mkdir()
            target = root / "hello.py"
            target.write_text("VALUE = 1\n", encoding="utf-8")
            cp_store = CheckpointStore(state)

            res = project_pipeline_impl(
                root,
                edits=[{"path": "hello.py", "old_text": "VALUE = 1", "new_text": "def broken(:"}],
                commands=[{"name": "syntax", "command": "python hello.py"}],
                rollback_on_verify_fail=True,
                cp_store=cp_store,
                project_id="proj",
            )
            self.assertFalse(res["ok"])
            self.assertTrue(res.get("rolled_back"))
            self.assertEqual(target.read_text(encoding="utf-8"), "VALUE = 1\n")

    def test_rollback_not_triggered_when_verify_passes_or_disabled(self) -> None:
        from gemini_bridge.gembridge_ext.power_pack import project_pipeline_impl

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            target = root / "hello.py"
            target.write_text("VALUE = 1\n", encoding="utf-8")

            res = project_pipeline_impl(
                root,
                edits=[{"path": "hello.py", "old_text": "VALUE = 1", "new_text": "def broken(:"}],
                commands=[{"name": "syntax", "command": "python hello.py"}],
                rollback_on_verify_fail=False,
                project_id="proj",
            )
            self.assertFalse(res["ok"])
            self.assertNotIn("rolled_back", res)
            self.assertEqual(target.read_text(encoding="utf-8"), "def broken(:\n")


if __name__ == "__main__":
    unittest.main()
