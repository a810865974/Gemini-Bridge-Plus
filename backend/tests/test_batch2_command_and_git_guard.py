from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from gemini_bridge.command_runtime import (  # noqa: E402
    LOG_LIMIT,
    STATUS_WAIT_MAX,
    CommandJobs,
    Job,
    _slice_and_redact,
    register_commands,
)
from gemini_bridge.gembridge_ext.git_guard import (  # noqa: E402
    validate_git_checkout,
    validate_git_init,
)
from gemini_bridge.gembridge_ext.raw_log import RawLog  # noqa: E402
from gemini_bridge.git_tools import add_git_tools  # noqa: E402


class _FakeProc:
    def __init__(self, returncode: int | None = 0):
        self.returncode = returncode
        self.pid = 42424
        self.stdin = None
        self.stdout = None
        self.stderr = None


def _make_job(
    tmp_dir: Path,
    *,
    job_id: str = "job1",
    cid: str = "cid1",
    project: str = "demo",
    returncode: int | None = 0,
    done: bool = False,
) -> Job:
    logs_dir = tmp_dir / "cmd_logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    job = Job(
        id=job_id,
        cid=cid,
        project=project,
        cwd=tmp_dir,
        proc=_FakeProc(returncode=returncode),
        command="echo test",
        log=RawLog(directory=logs_dir, cid=cid, project=project),
    )
    if done:
        job.done.set()
    return job


class TestBatch2CommandStatus(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_incremental_cursor_and_rolling_log_limit(self) -> None:
        job = _make_job(self.root, done=False)
        first = b"line-1\nline-2\n"
        job.stdout.extend(first)
        job.stdout_total += len(first)

        # Initial non-incremental read (run_command behavior) advances cursor
        r0 = job.result(8000, incremental=False)
        self.assertEqual(r0.stdout_tail, "line-1\nline-2\n")
        self.assertEqual(job.stdout_sent, len(first))

        # Second incremental read with no new bytes returns empty
        r1 = job.result(8000, incremental=True)
        self.assertEqual(r1.stdout_tail, "")
        self.assertEqual(job.stdout_sent, len(first))

        # Append new bytes -> returns only the delta
        second = b"line-3\n"
        job.stdout.extend(second)
        job.stdout_total += len(second)
        r2 = job.result(8000, incremental=True)
        self.assertEqual(r2.stdout_tail, "line-3\n")
        self.assertEqual(job.stdout_sent, len(first) + len(second))

        # Repeat read -> empty again
        r3 = job.result(8000, incremental=True)
        self.assertEqual(r3.stdout_tail, "")

        # Simulate rolling truncation past LOG_LIMIT
        filler = b"A" * (LOG_LIMIT + 500)
        job.stdout.extend(filler)
        job.stdout_total += len(filler)
        del job.stdout[:-LOG_LIMIT]
        self.assertEqual(len(job.stdout), LOG_LIMIT)

        r4 = job.result(100, incremental=True)
        self.assertEqual(r4.stdout_tail, "A" * 100)
        self.assertEqual(job.stdout_sent, job.stdout_total)

        # Append small chunk after rollover -> cursor tracks exact delta
        tail_chunk = b"AFTER_ROLLOVER\n"
        job.stdout.extend(tail_chunk)
        job.stdout_total += len(tail_chunk)
        del job.stdout[:-LOG_LIMIT]
        r5 = job.result(100, incremental=True)
        self.assertEqual(r5.stdout_tail, "AFTER_ROLLOVER\n")
        self.assertEqual(job.stdout_sent, job.stdout_total)
        self.assertEqual(job.result(100, incremental=True).stdout_tail, "")

    def test_incremental_cross_boundary_secret_redaction(self) -> None:
        state_dir = self.root / "state"
        state_dir.mkdir(parents=True, exist_ok=True)
        secret_val = "mySuperSecretToken_9876543210"
        (state_dir / "desktop_prefs.json").write_text(
            json.dumps({"tunnelToken": secret_val}),
            encoding="utf-8",
        )

        # Case 1: configured secret straddling the incremental boundary
        buf = bytearray(b"prefix ok token=mySuperSec")
        total = len(buf)
        out1, sent1 = _slice_and_redact(buf, total, 0, 8000, incremental=True, state_dir=state_dir)
        self.assertEqual(out1, "prefix ok token=mySuperSec")
        self.assertEqual(sent1, total)

        part2 = b"retToken_9876543210 done\n"
        buf.extend(part2)
        total += len(part2)
        out2, sent2 = _slice_and_redact(buf, total, sent1, 8000, incremental=True, state_dir=state_dir)
        self.assertEqual(sent2, total)
        self.assertNotIn("retToken_9876543210", out2)
        self.assertIn("[REDACTED]", out2)
        self.assertTrue(out2.endswith(" done\n"))

        # Case 2: built-in regex secret (cfat_...) straddling boundary + earlier secret in prefix
        buf2 = bytearray(b"old=cfat_AAAABBBBCCCCDDDDEEEE mid cfat_12345678")
        t2 = len(buf2)
        first_out, s2 = _slice_and_redact(buf2, t2, 0, 8000, incremental=True, state_dir=state_dir)
        self.assertIn("old=[REDACTED]", first_out)
        self.assertNotIn("AAAABBBBCCCCDDDDEEEE", first_out)

        tail2 = b"90abcdef12345678 tail_ok\n"
        buf2.extend(tail2)
        t2 += len(tail2)
        second_out, s2_after = _slice_and_redact(buf2, t2, s2, 8000, incremental=True, state_dir=state_dir)
        self.assertEqual(s2_after, t2)
        self.assertNotIn("90abcdef12345678", second_out)
        self.assertIn("[REDACTED]", second_out)
        self.assertTrue(second_out.endswith(" tail_ok\n"))
        self.assertNotIn("old=", second_out)

        # Case 3: normal text after a redacted prefix must not suffer length-offset drift
        tail3 = b"plain_next_line\n"
        buf2.extend(tail3)
        t2 += len(tail3)
        third_out, _ = _slice_and_redact(buf2, t2, s2_after, 8000, incremental=True, state_dir=state_dir)
        self.assertEqual(third_out, "plain_next_line\n")

    def test_command_status_wait_seconds_early_wake_timeout_and_notes(self) -> None:
        self.assertEqual(STATUS_WAIT_MAX, 35.0)
        tools: dict = {}

        class _FakeMcp:
            def tool(self, **_kwargs):
                def _dec(fn):
                    tools[fn.__name__] = fn
                    return fn
                return _dec

        notes_flag = {"pending": False}
        ctx = types.SimpleNamespace(
            mcp=_FakeMcp(),
            projects=None,
            shutdown=[],
            current_call=lambda: ("cid1", None, None),
            register_tools=lambda _actions, _fn: None,
            has_pending_notes=lambda _cid: notes_flag["pending"],
        )

        captured_jobs: list[CommandJobs] = []
        orig_init = CommandJobs.__init__

        def _spy_init(self_jobs):
            orig_init(self_jobs)
            captured_jobs.append(self_jobs)

        with patch.object(CommandJobs, "__init__", _spy_init):
            register_commands(ctx)

        jobs = captured_jobs[0]
        cmd_status = tools["command_status"]

        async def _scenario():
            # 1. Early wake when job finishes during wait_seconds
            job_fast = _make_job(self.root, job_id="fast1", cid="cid1", returncode=0, done=False)
            jobs.jobs[job_fast.id] = job_fast

            async def _finish_soon():
                await asyncio.sleep(0.06)
                chunk = b"finished_output\n"
                job_fast.stdout.extend(chunk)
                job_fast.stdout_total += len(chunk)
                job_fast.done.set()

            finisher = asyncio.create_task(_finish_soon())
            t0 = time.monotonic()
            res = await cmd_status(job_id="fast1", wait_seconds=5.0)
            elapsed = time.monotonic() - t0
            await finisher
            self.assertLess(elapsed, 0.8)
            self.assertEqual(res.state, "succeeded")
            self.assertEqual(res.stdout_tail, "finished_output\n")

            # 2. Timeout returns running state
            job_slow = _make_job(self.root, job_id="slow1", cid="cid1", returncode=None, done=False)
            jobs.jobs[job_slow.id] = job_slow
            t1 = time.monotonic()
            res_slow = await cmd_status(job_id="slow1", wait_seconds=0.18)
            elapsed_slow = time.monotonic() - t1
            self.assertGreaterEqual(elapsed_slow, 0.12)
            self.assertLess(elapsed_slow, 0.8)
            self.assertEqual(res_slow.state, "running")

            # 3. UTF-8 multi-byte character alignment on incremental slice boundary (head & live tail split)
            utf8_buf = bytearray(("中文测试" * 200).encode("utf-8"))
            out_u, _ = _slice_and_redact(
                utf8_buf, len(utf8_buf), 0, tail_bytes=10, incremental=True, state_dir=self.root
            )
            self.assertNotIn("\ufffd", out_u)

            split_buf = bytearray(b"ok\xe4\xb8")
            p1, s1 = _slice_and_redact(
                split_buf, len(split_buf), 0, tail_bytes=8000, incremental=False, state_dir=self.root, final=False
            )
            self.assertEqual(p1, "ok")
            self.assertEqual(s1, 2)
            split_buf.extend(b"\xad!")
            p2, s2 = _slice_and_redact(
                split_buf, len(split_buf), s1, tail_bytes=8000, incremental=True, state_dir=self.root, final=False
            )
            self.assertEqual(p2, "中!")
            self.assertEqual(s2, len(split_buf))

        asyncio.run(_scenario())

    def test_terminal_compacted_and_spill_handle_compatibility(self) -> None:
        job = _make_job(self.root, job_id="done1", cid="cid1", returncode=0, done=False)
        body = ("ok test line 0123456789\n" * 250).encode("utf-8")
        job.stdout.extend(body)
        job.stdout_total += len(body)
        job.log.write(body, False)
        job.done.set()

        res = job.result(8000, compact=True, incremental=True)
        self.assertEqual(res.state, "succeeded")
        self.assertIsNotNone(res.compacted)
        self.assertEqual(res.stdout_tail, "")
        self.assertEqual(res.stderr_tail, "")
        self.assertTrue(res.full_log_path)
        self.assertIsNotNone(res.full_log_lines)
        self.assertTrue(res.spill_handle)


class TestBatch2GitGuard(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.main_root = self.root / "repo"
        self.main_root.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_blocks_dot_git_symlink_and_reparse_point(self) -> None:
        dot_git = self.main_root / ".git"
        dot_git.mkdir()

        # Simulate Windows reparse point (st_file_attributes & 0x400)
        real_lstat = os.lstat

        def _fake_lstat(path, *args, **kwargs):
            st = real_lstat(path, *args, **kwargs)
            if Path(path) == dot_git:
                return types.SimpleNamespace(
                    st_mode=st.st_mode,
                    st_file_attributes=0x0400,
                )
            return st

        with patch("gemini_bridge.gembridge_ext.git_guard.os.lstat", side_effect=_fake_lstat):
            with patch("gemini_bridge.gembridge_ext.git_guard._IS_WINDOWS", True):
                with self.assertRaises(PermissionError):
                    validate_git_checkout(self.main_root, self.main_root)

        # Simulate POSIX/Windows symlink via Path.is_symlink
        with patch.object(Path, "is_symlink", autospec=True, side_effect=lambda p: p == dot_git):
            with self.assertRaises(PermissionError):
                validate_git_checkout(self.main_root, self.main_root)

    def test_blocks_external_gitdir_pointer(self) -> None:
        external = self.root / "outside_git"
        external.mkdir()
        sub = self.main_root / "nested"
        sub.mkdir()
        (sub / ".git").write_text(f"gitdir: {external}\n", encoding="utf-8")

        with self.assertRaises(PermissionError):
            validate_git_checkout(sub, self.main_root)

        # Relative traversal escaping main_root
        (sub / ".git").write_text("gitdir: ../../outside_git\n", encoding="utf-8")
        with self.assertRaises(PermissionError):
            validate_git_checkout(sub, self.main_root)

        # Linked worktree subdirectory must still inspect worktree root .git
        ext_wt = self.root / "ext_wt"
        ext_sub = ext_wt / "pkg"
        ext_sub.mkdir(parents=True)
        (ext_wt / ".git").write_text(f"gitdir: {external}\n", encoding="utf-8")
        with self.assertRaises(PermissionError):
            validate_git_checkout(ext_sub, self.main_root, checkout_root=ext_wt)

        # Positional subdir arg to git init inside existing repo must be blocked
        empty_proj = self.root / "empty_proj"
        existing_sub = empty_proj / "existing_sub"
        (existing_sub / ".git").mkdir(parents=True)
        with self.assertRaises(PermissionError):
            validate_git_init(empty_proj, empty_proj, args=["existing_sub"])

    def test_blocks_external_commondir_pointer(self) -> None:
        outside = self.root / "outside_common"
        outside.mkdir()
        wt_meta = self.main_root / ".git" / "worktrees" / "wt_bad"
        wt_meta.mkdir(parents=True)
        (wt_meta / "commondir").write_text(f"{outside}\n", encoding="utf-8")

        wt_dir = self.root / "wt_bad_checkout"
        wt_dir.mkdir()
        (wt_dir / ".git").write_text(f"gitdir: {wt_meta}\n", encoding="utf-8")

        with self.assertRaises(PermissionError):
            validate_git_checkout(wt_dir, self.main_root)

        # Also block commondir directly inside main_root/.git pointing outside
        (self.main_root / ".git" / "commondir").write_text("../../outside_common\n", encoding="utf-8")
        with self.assertRaises(PermissionError):
            validate_git_checkout(self.main_root, self.main_root)

    def test_allows_legitimate_linked_worktree_outside_main_root(self) -> None:
        wt_meta = self.main_root / ".git" / "worktrees" / "wt1"
        wt_meta.mkdir(parents=True)
        (wt_meta / "commondir").write_text("../..\n", encoding="utf-8")

        wt_dir = self.root / "external_worktree_wt1"
        wt_dir.mkdir()
        (wt_dir / ".git").write_text(f"gitdir: {wt_meta}\n", encoding="utf-8")

        # Must pass cleanly without raising
        validate_git_checkout(wt_dir, self.main_root)

    def test_validate_git_init_blocks_nested_and_escape_allows_empty_dir(self) -> None:
        # Empty project directory without .git -> allowed
        empty_sub = self.main_root / "fresh"
        empty_sub.mkdir()
        validate_git_init(self.main_root, self.main_root)
        validate_git_init(empty_sub, self.main_root)

        # Outside main_root -> blocked
        outside = self.root / "outside_dir"
        outside.mkdir()
        with self.assertRaises(PermissionError):
            validate_git_init(outside, self.main_root)

        # Once main_root has .git, both main_root and any subdir are blocked from git init
        (self.main_root / ".git").mkdir()
        with self.assertRaises(PermissionError):
            validate_git_init(self.main_root, self.main_root)
        with self.assertRaises(PermissionError):
            validate_git_init(empty_sub, self.main_root)

    def test_git_tools_enforces_git_guard_on_read_and_init(self) -> None:
        tools: dict = {}

        class _FakeMcp:
            def tool(self, **_kwargs):
                def _dec(fn):
                    tools[fn.__name__] = fn
                    return fn
                return _dec

        class _FakeProjects:
            def __init__(self, root: Path):
                self.config = {"projects": {"demo": {"root": str(root)}}}

            def guard(self, raw: str) -> Path:
                return Path(raw).resolve()

            def file_path(self, value: str) -> Path:
                return Path(value).resolve()

        bridge_dir = self.root / "bridge_state"
        bridge_dir.mkdir()
        add_git_tools(_FakeMcp(), self.root, bridge_dir, _FakeProjects(self.main_root))

        # Nested git init blocked inside git_exec
        (self.main_root / ".git").mkdir()
        sub = self.main_root / "sub"
        sub.mkdir()
        with self.assertRaises(PermissionError):
            asyncio.run(tools["git_exec"](repo_path=str(sub), subcommand="init", args=[]))

        # External gitdir pointer blocked inside git_read
        outside = self.root / "outside_meta"
        outside.mkdir()
        (sub / ".git").write_text(f"gitdir: {outside}\n", encoding="utf-8")
        with self.assertRaises(PermissionError):
            asyncio.run(tools["git_read"](repo_path=str(sub), action="status", args=[]))


if __name__ == "__main__":
    unittest.main()
