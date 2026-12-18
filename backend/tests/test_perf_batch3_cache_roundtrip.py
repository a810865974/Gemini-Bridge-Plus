"""Regression tests for Batch 3 shared cache, enclosing_symbol grep, verify_cmds, and run_checks."""
from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from gemini_bridge.gembridge_ext.power_pack import project_inspect_impl
from gemini_bridge.gembridge_ext.workspace_index import WorkspaceFileIndex
from gemini_bridge.project_edit import _parse_safe_verify_cmd, _run_safe_verify_cmds


class TestPerfBatch3CacheAndRoundtrip(unittest.TestCase):
    def test_workspace_file_index_caches_and_invalidates_on_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "sample.py"
            p.write_text("def foo():\n    return 1\n", encoding="utf-8")
            idx = WorkspaceFileIndex(max_entries=16, max_total_bytes=1024 * 1024)
            reads = 0

            def fake_reader(path: Path, limit: int):
                nonlocal reads
                reads += 1
                txt = path.read_text(encoding="utf-8")
                return txt, f"sha-{reads}"

            t1, s1, l1 = idx.get_or_read(p, 1024, fake_reader)
            t2, s2, l2 = idx.get_or_read(p, 1024, fake_reader)
            self.assertEqual((t1, s1, l1), (t2, s2, l2))
            self.assertEqual(reads, 1)
            self.assertEqual(idx.hits, 1)

            # Mutating file size/mtime invalidates cache automatically.
            time.sleep(0.02)
            p.write_text("def foo():\n    return 42\n", encoding="utf-8")
            t3, s3, _ = idx.get_or_read(p, 1024, fake_reader)
            self.assertIn("return 42", t3)
            self.assertEqual(s3, "sha-2")
            self.assertEqual(reads, 2)

    def test_grep_expand_enclosing_symbol_attaches_body_and_sha256(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = (
                "def helper():\n"
                "    x = 1\n"
                "    return x\n\n"
                "def target_fn(val):\n"
                "    marker = 'UNIQUE_ENCLOSING_TOKEN'\n"
                "    return val + len(marker)\n"
            )
            (root / "mod.py").write_text(src, encoding="utf-8")
            res = project_inspect_impl(
                root,
                grep_queries=["UNIQUE_ENCLOSING_TOKEN"],
                grep_context=0,
                grep_expand="enclosing_symbol",
            )
            self.assertTrue(res["ok"])
            hits = res["grep"]["UNIQUE_ENCLOSING_TOKEN"]
            self.assertEqual(len(hits), 1)
            enc = hits[0].get("enclosing_symbol")
            self.assertIsNotNone(enc)
            self.assertIn("target_fn", enc["name"])
            self.assertEqual(enc["start_line"], 5)
            self.assertEqual(enc["end_line"], 7)
            self.assertEqual(len(enc["sha256"]), 64)
            self.assertIn("def target_fn(val):", enc["content"])

    def test_safe_verify_cmds_whitelist_and_execution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ok_py = root / "ok.py"
            ok_py.write_text("x = 1 + 1\n", encoding="utf-8")

            # Unsafe commands must be rejected by whitelist (including flag & path escapes).
            for bad in (
                "rm -rf /",
                f'"{sys.executable}" -c "print(1)"',
                f'"{sys.executable}" -m py_compile ok.py && echo hi',
                "powershell -Command Get-Date",
                "node --check -e \"console.log(1)\"",
                "node --check -r ./evil.js ok.js",
                "node --check ../outside.js",
                "pytest -p evil_plugin",
                "pytest -pevil_plugin",
                "pytest -c../evil.ini",
                "pytest -oaddopts=-x",
                "pytest --basetemp=/outside/tmp",
                r"pytest --junitxml=C:\outside\report.xml",
                "python -m unittest discover -s/outside",
                "python -m py_compile C:../outside.py",
                f'"{sys.executable}" -m py_compile ../outside.py',
                "C:/Windows/System32/python.exe -m pytest",
            ):
                self.assertIsNone(_parse_safe_verify_cmd(bad, root), bad)

            # Safe py_compile verifier executes and reports all_passed=True.
            res = _run_safe_verify_cmds(root, [f'"{sys.executable}" -m py_compile ok.py'])
            self.assertTrue(res["all_passed"], res)
            self.assertEqual(res["results"][0]["exit_code"], 0)

            # Mixing a disallowed command marks skipped and all_passed=False.
            res2 = _run_safe_verify_cmds(root, ["echo nope"])
            self.assertFalse(res2["all_passed"])
            self.assertTrue(res2["results"][0]["skipped"])

    def test_dynamic_repo_map_ranks_focus_and_query_relevant_files_first(self) -> None:
        from gemini_bridge.gembridge_ext.multi_engine.prompt_hygiene import _build_repo_symbol_map

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "aaa_config.py").write_text("def load_cfg():\n    return 1\n", encoding="utf-8")
            (root / "zzz_virtual_desktop.py").write_text("def move_desktop():\n    return 2\n", encoding="utf-8")
            (root / "mmm_other.py").write_text("def other_fn():\n    return 3\n", encoding="utf-8")

            rmap = _build_repo_symbol_map(
                root,
                focus_files=["zzz_virtual_desktop.py"],
                query_text="fix virtual_desktop window movement",
            )
            lines = [ln for ln in rmap.splitlines() if ln.startswith("  - ") and ":" in ln and not ln.startswith("  - Layout:")]
            self.assertTrue(lines, rmap)
            self.assertIn("zzz_virtual_desktop.py", lines[0])

    def test_workspace_index_cache_enforces_max_bytes_ceiling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "big.txt"
            p.write_text("x" * 200, encoding="utf-8")
            cache = WorkspaceFileIndex()
            calls: list[int] = []

            def reader(path: Path, limit: int) -> tuple[str, str]:
                calls.append(limit)
                data = path.read_text(encoding="utf-8")
                if len(data) > limit:
                    raise ValueError("too large")
                return data, "sha"

            cache.get_or_read(p, 500, reader)
            self.assertEqual(calls, [500])
            # Smaller max_bytes than file size must miss cache and let reader enforce size limit.
            with self.assertRaises(ValueError):
                cache.get_or_read(p, 100, reader)
            self.assertEqual(calls, [500, 100])

    def test_run_checks_approval_read_includes_commands_and_risk(self) -> None:
        import json
        import time
        from gemini_bridge.control_store import Store

        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "control.db", persistent_pool=False)
            try:
                now = time.time()
                with store.tx() as db:
                    db.execute("INSERT INTO connections(id, label) VALUES (?,?)", ("c1", "TestClient"))
                    db.execute(
                        """INSERT INTO approvals(id, cid, project, action, targets, args, diff, impact, snapshot, created, expires, status)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            "a1", "c1", "p1", "run_checks",
                            json.dumps([tmp]),
                            json.dumps({"commands": ["python -m unittest tests/test_a.py"]}),
                            None, "run_checks ...", json.dumps({"allowOptions": []}),
                            now, now + 60, "pending",
                        ),
                    )
                res = store.approvals()
                self.assertEqual(len(res["items"]), 1)
                item = res["items"][0]
                self.assertEqual(item["commands"], ["python -m unittest tests/test_a.py"])
                self.assertIn("python -m unittest", item["command"])
                self.assertIn(item["risk"], ("normal", "high"))
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
