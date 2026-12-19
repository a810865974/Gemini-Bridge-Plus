import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gemini_bridge.gembridge_ext import power_pack
from gemini_bridge.gembridge_ext.gemini_web.driver import (
    _oversized_prompt_threshold,
    _prepare_oversized_prompt_attachment,
)
from gemini_bridge.permission_scope import scoped_git
from gemini_bridge.project_tree import files_under


class TestP1InspectCacheAndSingleFileScope(unittest.TestCase):
    def test_project_inspect_reads_same_file_once_across_outline_reads_symbols(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sample = root / "sample.py"
            sample.write_text(
                "def foo():\n    return 1\n\ndef bar():\n    return 2\n",
                encoding="utf-8",
            )
            real_read = power_pack._read_inspect_text
            calls = []

            def spy_read(p, max_bytes):
                calls.append((p, max_bytes))
                return real_read(p, max_bytes)

            with patch.object(power_pack, "_read_inspect_text", side_effect=spy_read):
                res = power_pack.project_inspect_impl(
                    root,
                    outline_files=["sample.py"],
                    read_items=[
                        {"path": "sample.py", "start_line": 1, "max_lines": 2},
                        {"path": "sample.py", "start_line": 4, "max_lines": 2},
                    ],
                    read_symbols=[
                        {"path": "sample.py", "symbol": "foo"},
                        {"path": "sample.py", "symbol": "bar"},
                    ],
                )

            self.assertTrue(res["ok"])
            self.assertEqual(len(calls), 1, f"Expected 1 disk read, got {len(calls)}")
            sha = res["outlines"][0]["sha256"]
            self.assertEqual(res["reads"][0]["sha256"], sha)
            self.assertEqual(res["reads"][1]["sha256"], sha)
            self.assertEqual(res["symbols"][0]["sha256"], sha)
            self.assertEqual(res["symbols"][1]["sha256"], sha)

    def test_files_under_accepts_single_file_and_skips_git_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            f = root / "hello.py"
            f.write_text("x = 1\n", encoding="utf-8")
            git_dir = root / ".git"
            git_dir.mkdir()
            git_cfg = git_dir / "config"
            git_cfg.write_text("[core]\n", encoding="utf-8")

            self.assertEqual(list(files_under(None, root, f)), [f])
            self.assertEqual(list(files_under(None, root, git_cfg)), [])
            with self.assertRaises(ValueError):
                list(files_under(None, root, root / "missing.py"))


class _DummyProjects:
    def path(self, checkout: Path, rel: str) -> Path:
        return (checkout / rel).resolve()


class TestP1ScopedGitArgs(unittest.TestCase):
    def test_git_read_allows_rev_ranges_and_rejects_malformed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            perms, _ = scoped_git(
                {"action": "log", "args": ["HEAD~5..HEAD", "--oneline"]},
                root,
                _DummyProjects(),
            )
            self.assertEqual(perms, ("read",))

            perms2, _ = scoped_git(
                {"action": "diff", "args": ["main...HEAD", "--stat"]},
                root,
                _DummyProjects(),
            )
            self.assertEqual(perms2, ("read",))

            with self.assertRaises(PermissionError):
                scoped_git({"action": "log", "args": ["HEAD.."]}, root, _DummyProjects())
            with self.assertRaises(PermissionError):
                scoped_git({"action": "log", "args": ["a..b..c"]}, root, _DummyProjects())
            with self.assertRaises(PermissionError):
                scoped_git({"action": "log", "args": ["-a..b"]}, root, _DummyProjects())

    def test_git_exec_allows_push_upstream_and_branch_create(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch("gemini_bridge.permission_scope.git", return_value=b"origin\n"):
                perms, _ = scoped_git(
                    {"subcommand": "push", "args": ["-u", "origin", "main"]},
                    root,
                    _DummyProjects(),
                )
                self.assertEqual(perms, ("push",))

                with self.assertRaises(PermissionError):
                    scoped_git(
                        {"subcommand": "push", "args": ["-u", "--delete", "origin", "main"]},
                        root,
                        _DummyProjects(),
                    )

            perms_co, _ = scoped_git(
                {"subcommand": "checkout", "args": ["-b", "feat/p1", "main"]},
                root,
                _DummyProjects(),
            )
            self.assertEqual(perms_co, ("write", "delete"))

            perms_sw, _ = scoped_git(
                {"subcommand": "switch", "args": ["--create", "feat/p1"]},
                root,
                _DummyProjects(),
            )
            self.assertEqual(perms_sw, ("write", "delete"))

            with self.assertRaises(PermissionError):
                scoped_git(
                    {"subcommand": "commit", "args": ["--amend", "-m", "oops"]},
                    root,
                    _DummyProjects(),
                )
            with self.assertRaises(PermissionError):
                scoped_git(
                    {"subcommand": "checkout", "args": ["-b", "--force", "main"]},
                    root,
                    _DummyProjects(),
                )
            with patch("gemini_bridge.permission_scope.git", return_value=b"origin\n"):
                with self.assertRaises(PermissionError):
                    scoped_git(
                        {"subcommand": "push", "args": ["-u", "https://evil.example/repo.git", "main"]},
                        root,
                        _DummyProjects(),
                    )


class TestP1OversizedPromptAttachment(unittest.TestCase):
    def test_under_threshold_returns_inline(self):
        with patch.dict(os.environ, {"GEMINI_WEB_ATTACH_PROMPT_CHARS": "100"}, clear=False):
            self.assertEqual(_oversized_prompt_threshold(), 100)
            prompt, path = _prepare_oversized_prompt_attachment("short prompt", "task1234567890")
            self.assertEqual(prompt, "short prompt")
            self.assertIsNone(path)

    def test_over_threshold_spills_body_and_preserves_connector_prefix(self):
        with patch.dict(os.environ, {"GEMINI_WEB_ATTACH_PROMPT_CHARS": "50"}, clear=False):
            body = "A" * 80
            full = f"@Gemini Bridge {body}"
            wrapper, path = _prepare_oversized_prompt_attachment(full, "abcdef12345678")
            self.assertIsNotNone(path)
            try:
                self.assertTrue(path.is_file())
                self.assertEqual(path.read_text(encoding="utf-8"), body)
                self.assertTrue(wrapper.startswith("@Gemini Bridge "))
                self.assertIn(path.name, wrapper)
            finally:
                path.unlink(missing_ok=True)

    def test_zero_threshold_disables_spill(self):
        with patch.dict(os.environ, {"GEMINI_WEB_ATTACH_PROMPT_CHARS": "0"}, clear=False):
            big = "B" * 25000
            prompt, path = _prepare_oversized_prompt_attachment(big, "task0000000000")
            self.assertEqual(prompt, big)
            self.assertIsNone(path)

    def test_disk_write_oserror_falls_back_inline(self):
        with (
            patch.dict(os.environ, {"GEMINI_WEB_ATTACH_PROMPT_CHARS": "20"}, clear=False),
            patch("gemini_bridge.gembridge_ext.gemini_web.driver.tempfile.mkstemp", side_effect=OSError("disk full")),
        ):
            big = "C" * 50
            prompt, path = _prepare_oversized_prompt_attachment(big, "taskerr123456")
            self.assertEqual(prompt, big)
            self.assertIsNone(path)


class TestP1OversizedUploadFallbackAndCleanup(unittest.IsolatedAsyncioTestCase):
    async def test_upload_failure_falls_back_when_no_user_files_and_cleans_temp(self):
        from contextlib import asynccontextmanager
        from unittest.mock import AsyncMock
        from gemini_bridge.gembridge_ext.gemini_web import driver as drv

        submitted_prompts = []
        created_tmp = []

        class _FakeCDP:
            async def set_file_input_files(self, selector, files):
                created_tmp.extend(files)
                return {"ok": False, "reason": "input not found"}

        class _FakePool:
            def __init__(self):
                import asyncio
                self.config = drv.ChromePoolConfig()
                self.send_lock = asyncio.Lock()

            def is_dirty(self, tab_id):
                return False

            def decide_new_chat(self, *a, **kw):
                return False

            async def wait_pacing(self):
                return None

            def mark_sent(self):
                return None

            def mark_dirty(self, tab_id):
                return None

            def record_turn(self, tab_id, new_chat):
                return None

            @asynccontextmanager
            async def lease_tab(self, *a, **kw):
                yield drv.TabLease("tab-1", "ws://1", _FakeCDP(), True, 0.0, 0.0)

        d = drv.GeminiWebDriver(_FakePool())

        async def fake_prepare(cdp, prompt, result, *, submit_state, bring_to_front):
            submitted_prompts.append(prompt)

        async def fake_stream(cdp, tid, result, baseline, *a, **kw):
            result.ok = True
            result.status = "ok"
            result.text = "done"

        big_prompt = "D" * 60
        with (
            patch.dict(os.environ, {"GEMINI_WEB_ATTACH_PROMPT_CHARS": "20"}, clear=False),
            patch.object(drv, "_ready", new=AsyncMock(return_value=None)),
            patch.object(drv, "_select_mode_and_level", new=AsyncMock(return_value=None)),
            patch.object(drv, "_state", new=AsyncMock(return_value={"count": 0})),
            patch.object(drv, "_prepare_submission", side_effect=fake_prepare),
            patch.object(drv, "_dispatch_submission") as dispatch,
            patch.object(drv, "clear_net_tap_turn", new=AsyncMock(return_value=None)),
            patch.object(d, "_stream", side_effect=fake_stream),
        ):
            res = await d.ask(big_prompt, new_chat=True)

        self.assertTrue(res.ok)
        dispatch.assert_awaited_once()
        self.assertEqual(submitted_prompts, [big_prompt])
        self.assertEqual(len(created_tmp), 1)
        self.assertFalse(Path(created_tmp[0]).exists(), "Temp prompt file must be unlinked in finally")

    async def test_upload_failure_with_user_files_still_raises_and_cleans_temp(self):
        from contextlib import asynccontextmanager
        from unittest.mock import AsyncMock
        from gemini_bridge.gembridge_ext.gemini_web import driver as drv

        created_tmp = []

        class _FakeCDP:
            async def set_file_input_files(self, selector, files):
                created_tmp.extend(files)
                return {"ok": False, "reason": "upload blocked"}

        class _FakePool:
            def __init__(self):
                import asyncio
                self.config = drv.ChromePoolConfig()
                self.send_lock = asyncio.Lock()

            def is_dirty(self, tab_id):
                return False

            def decide_new_chat(self, *a, **kw):
                return False

            def mark_dirty(self, tab_id):
                return None

            @asynccontextmanager
            async def lease_tab(self, *a, **kw):
                yield drv.TabLease("tab-1", "ws://1", _FakeCDP(), True, 0.0, 0.0)

        d = drv.GeminiWebDriver(_FakePool())
        with tempfile.TemporaryDirectory() as tmp:
            user_file = Path(tmp) / "user.txt"
            user_file.write_text("hi", encoding="utf-8")
            with (
                patch.dict(os.environ, {"GEMINI_WEB_ATTACH_PROMPT_CHARS": "20"}, clear=False),
                patch.object(drv, "_ready", new=AsyncMock(return_value=None)),
                patch.object(drv, "_select_mode_and_level", new=AsyncMock(return_value=None)),
                patch.object(drv, "clear_net_tap_turn", new=AsyncMock(return_value=None)),
            ):
                res = await d.ask("E" * 60, files=[str(user_file)], new_chat=True)

            self.assertFalse(res.ok)
            self.assertIn("upload blocked", res.error)
            # Second file in created_tmp is the auto-spilled prompt file; must be cleaned up
            self.assertEqual(len(created_tmp), 2)
            self.assertFalse(Path(created_tmp[1]).exists())


class TestP1PromptHygieneFollowupHint(unittest.TestCase):
    def test_gemini_web_followup_preserves_readonly_tool_hint(self):
        from gemini_bridge.gembridge_ext.multi_engine.prompt_hygiene import build_hygiene_prefix

        prefix = build_hygiene_prefix(
            readonly=True,
            has_verify_cmd=False,
            engine="gemini_web",
            is_followup=True,
            project_root=Path("E:/job/demo"),
            project_name="demo",
        )
        self.assertIn("@Gemini Bridge", prefix)
        self.assertIn("git_read", prefix)
        self.assertIn("project_inspect", prefix)
        self.assertIn("勿凭记忆拒答", prefix)

        # Turn-1 with anchors still emits the turn-1 fast-path instead of followup line
        # Turn-1 with mixed anchors + extra target_files emits project + combined read_items
        t1 = build_hygiene_prefix(
            readonly=True,
            has_verify_cmd=False,
            engine="gemini_web",
            is_followup=False,
            target_files=["a.py", "c.py", "c.py"],
            anchors=[
                {"path": "a.py", "lines": "#L10-L45"},
                {"path": "b.py", "start_line": 20, "end_line": 39},
                {"path": "d.py", "lines": "15"},
                {"path": "e.py", "lines": "1-500"},
            ],
            project_root=Path("E:/job/demo"),
            project_name="demo",
        )
        self.assertIn("工具快路径", t1)
        self.assertIn("禁止先调 file_access_scope", t1)
        self.assertIn("同一轮并行调用", t1)
        self.assertIn(
            'project_inspect(project="demo", read_items=['
            '{"path":"a.py","start_line":10,"max_lines":36},'
            '{"path":"b.py","start_line":20,"max_lines":20},'
            '{"path":"d.py","start_line":15,"max_lines":40},'
            '{"path":"e.py","start_line":1,"max_lines":200},'
            '{"path":"c.py","start_line":1,"max_lines":120}])',
            t1,
        )
        self.assertNotIn("续聊复核", t1)

        # Follow-up with anchors includes project + read_items
        fu = build_hygiene_prefix(
            readonly=True,
            has_verify_cmd=False,
            engine="gemini_web",
            is_followup=True,
            anchors=[{"path": "a.py", "lines": "10-20"}],
            project_root=Path("E:/job/demo"),
            project_name="demo",
        )
        self.assertIn("续聊复核", fu)
        self.assertIn('project_inspect(project="demo", read_items=[{"path":"a.py","start_line":10,"max_lines":11}])', fu)

        # target_files-only without anchors falls back to (1, 120) with dedup
        tf_only = build_hygiene_prefix(
            readonly=True,
            has_verify_cmd=False,
            engine="gemini_web",
            is_followup=False,
            target_files=["x.py", "x.py"],
            project_root=Path("E:/job/demo"),
            project_name="demo",
        )
        self.assertIn('read_items=[{"path":"x.py","start_line":1,"max_lines":120}]', tf_only)

    def test_inline_anchor_slices_supports_both_lines_and_start_end_line(self):
        from gemini_bridge.gembridge_ext.multi_engine.prompt_hygiene import _inline_anchor_slices

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.py").write_text("line1\nline2\nline3\nline4\n", encoding="utf-8")

            out1 = _inline_anchor_slices("check", [{"path": "a.py", "lines": "2-3"}], root)
            self.assertIn("2: line2", out1)
            self.assertIn("3: line3", out1)

            out2 = _inline_anchor_slices("check", [{"path": "a.py", "start_line": 2, "end_line": 3}], root)
            self.assertIn("2: line2", out2)
            self.assertIn("3: line3", out2)


if __name__ == "__main__":
    unittest.main()
