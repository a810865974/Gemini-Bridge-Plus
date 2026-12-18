"""Regression tests for Batch 2 infrastructure performance optimizations."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from gemini_bridge.control_store import Store
from gemini_bridge.gembridge_ext.multi_engine.git_baseline import _read_blobs_batch
from gemini_bridge.gembridge_ext.power_pack import project_inspect_impl
from gemini_bridge.git_tools import git_ship_sync


class TestPerfBatch2Infra(unittest.TestCase):
    def test_read_blobs_batch_reads_multiple_and_missing_in_one_process(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
            (repo / "a.txt").write_bytes(b"alpha\n123")
            (repo / "b.txt").write_bytes(b"beta\x00bin")
            subprocess.run(["git", "add", "a.txt", "b.txt"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)
            tree = subprocess.check_output(["git", "rev-parse", "HEAD^{tree}"], cwd=repo, text=True).strip()

            out = _read_blobs_batch(repo, tree, ["a.txt", "missing.txt", "b.txt"])
            self.assertEqual(out["a.txt"], b"alpha\n123")
            self.assertIsNone(out["missing.txt"])
            self.assertEqual(out["b.txt"], b"beta\x00bin")

    def test_git_ship_batched_preflight_commits_cleanly(self) -> None:
        git_bin = shutil.which("git") or "git"
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            subprocess.run([git_bin, "init", "-q", "-b", "main"], cwd=repo, check=True)
            subprocess.run([git_bin, "config", "user.email", "t@example.com"], cwd=repo, check=True)
            subprocess.run([git_bin, "config", "user.name", "Test"], cwd=repo, check=True)
            (repo / "f1.txt").write_text("v1\n", encoding="utf-8")
            subprocess.run([git_bin, "add", "f1.txt"], cwd=repo, check=True)
            subprocess.run([git_bin, "commit", "-q", "-m", "init"], cwd=repo, check=True)

            (repo / "f1.txt").write_text("v2\n", encoding="utf-8")
            res = git_ship_sync(git_bin, repo, ["f1.txt"], "update f1", branch="main", push=False)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["commit"], "completed")

    def test_windows_direct_exec_parser_safety_and_bypass(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows-only test")
        from gemini_bridge.windows_jobs import _try_parse_direct_exec_argv

        # Simple python command should resolve to .exe directly.
        argv = _try_parse_direct_exec_argv(f'"{sys.executable}" -V')
        self.assertIsNotNone(argv)
        self.assertTrue(argv[0].casefold().endswith(".exe"))
        self.assertEqual(argv[1:], ["-V"])

        # Shell metacharacters must fall back to PowerShell (return None).
        for unsafe in (
            "python -V && node -v",
            "python -V | findstr 3",
            "echo $env:PATH",
            "python -V > out.txt",
            "dir",
        ):
            self.assertIsNone(_try_parse_direct_exec_argv(unsafe), unsafe)

    def test_control_store_persistent_pool_reuses_thread_local_connection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "control.db"
            store = Store(db_path, persistent_pool=True)
            try:
                connect_count = 0
                orig_connect = store._connect

                def counting_connect(*, readonly: bool = False):
                    nonlocal connect_count
                    connect_count += 1
                    return orig_connect(readonly=readonly)

                with patch.object(store, "_connect", side_effect=counting_connect):
                    with store.tx() as db:
                        db.execute("INSERT INTO state_meta(k, v) VALUES ('k1', 1)")
                    with store.tx() as db:
                        db.execute("UPDATE state_meta SET v = 2 WHERE k = 'k1'")
                    with store.read_snapshot() as db:
                        val1 = db.execute("SELECT v FROM state_meta WHERE k = 'k1'").fetchone()[0]
                    with store.read_snapshot() as db:
                        val2 = db.execute("SELECT v FROM state_meta WHERE k = 'k1'").fetchone()[0]
                self.assertEqual((val1, val2), (2, 2))
                # 1 RW connection + 1 RO connection reused across 4 operations.
                self.assertEqual(connect_count, 2)
            finally:
                store.close()

    def test_project_inspect_multi_query_single_rg_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "alpha.py").write_text("TOKEN_ONE = 1\nother = 2\nTOKEN_TWO = 3\n", encoding="utf-8")
            (root / "beta.py").write_text("both = TOKEN_ONE + TOKEN_TWO\n", encoding="utf-8")

            res = project_inspect_impl(root, grep_queries=["TOKEN_ONE", "TOKEN_TWO"], grep_context=0)
            self.assertTrue(res["ok"])
            self.assertEqual(len(res["grep"]["TOKEN_ONE"]), 2)
            self.assertEqual(len(res["grep"]["TOKEN_TWO"]), 2)

    def test_git_ship_sync_expected_head_matches_commit_oid(self) -> None:
        import shutil
        from gemini_bridge.git_tools import git_ship_sync

        git_bin = shutil.which("git")
        self.assertTrue(git_bin)
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            for cmd in (
                ["git", "init", "-b", "main"],
                ["git", "config", "user.email", "test@example.com"],
                ["git", "config", "user.name", "Test User"],
            ):
                subprocess.run(cmd, cwd=repo, check=True, capture_output=True)
            (repo / "a.txt").write_text("v1\n", encoding="utf-8")
            subprocess.run(["git", "add", "a.txt"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
            head_sha = subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
            ).stdout.strip()
            (repo / "a.txt").write_text("v2\n", encoding="utf-8")
            res = git_ship_sync(git_bin, repo, ["a.txt"], "update a", push=False, expected_head=head_sha[:8])
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["branch"], "main")

    def test_control_store_reentrant_tx_and_cross_thread_close(self) -> None:
        import threading

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "control.db"
            store = Store(db_path, persistent_pool=True)
            try:
                # Re-entrant read_snapshot inside tx must not roll back the outer tx.
                with store.tx() as outer_db:
                    outer_db.execute("INSERT INTO state_meta(k, v) VALUES ('outer_k', 7)")
                    with store.read_snapshot() as inner_db:
                        self.assertIsNot(inner_db, outer_db)
                with store.read_snapshot() as check_db:
                    row = check_db.execute("SELECT v FROM state_meta WHERE k = 'outer_k'").fetchone()
                    self.assertEqual(row[0], 7)

                # Worker thread uses pool; main thread calls close(); worker reconnects cleanly via epoch.
                worker_errs: list[Exception] = []
                barrier_used = threading.Event()
                barrier_closed = threading.Event()

                def worker() -> None:
                    try:
                        with store.read_snapshot() as db:
                            db.execute("SELECT 1").fetchone()
                        barrier_used.set()
                        barrier_closed.wait(timeout=5)
                        with store.read_snapshot() as db:
                            val = db.execute("SELECT v FROM state_meta WHERE k = 'outer_k'").fetchone()[0]
                            self.assertEqual(val, 7)
                    except Exception as exc:
                        worker_errs.append(exc)

                t = threading.Thread(target=worker)
                t.start()
                self.assertTrue(barrier_used.wait(timeout=5))
                store.close()
                barrier_closed.set()
                t.join(timeout=5)
                self.assertEqual(worker_errs, [])
            finally:
                store.close()

    def test_direct_exec_rejects_escaped_inner_quotes(self) -> None:
        from gemini_bridge.windows_jobs import _try_parse_direct_exec_argv

        self.assertIsNone(_try_parse_direct_exec_argv('python -c "print(\\"hi\\")"'))
        self.assertIsNone(_try_parse_direct_exec_argv("python -c 'it\\'s'"))


if __name__ == "__main__":
    unittest.main()
