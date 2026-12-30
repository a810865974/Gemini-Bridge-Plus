"""Regression tests for Batch A1b workspace_index & power_pack performance optimizations."""
from __future__ import annotations

import ast
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from gemini_bridge.gembridge_ext import power_pack
from gemini_bridge.gembridge_ext.power_pack import (
    _expand_adaptive_grep_context,
    _grep_multi_python,
    _grep_python,
    _numbered_slice,
    project_inspect_impl,
)
from gemini_bridge.gembridge_ext.workspace_index import WorkspaceFileIndex, get_shared_workspace_index


class TestPowerPackPerf(unittest.TestCase):
    def setUp(self) -> None:
        get_shared_workspace_index().clear()

    def test_workspace_index_higher_max_bytes_hits_cache_without_reread(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "module.py"
            p.write_text("def hello():\n    return 'world'\n", encoding="utf-8")
            idx = WorkspaceFileIndex(max_entries=16, max_total_bytes=4 * 1024 * 1024)
            reads = 0

            def reader(path: Path, limit: int) -> tuple[str, str]:
                nonlocal reads
                reads += 1
                data = path.read_text(encoding="utf-8")
                if len(data.encode("utf-8")) > limit:
                    raise ValueError("file_too_large")
                return data, f"sha-{reads}"

            t1, s1, l1 = idx.get_or_read(p, 2 * 1024 * 1024, reader)
            t2, s2, l2 = idx.get_or_read(p, 4 * 1024 * 1024, reader)
            self.assertEqual((t1, s1, l1), (t2, s2, l2))
            self.assertIs(t1, t2)
            self.assertEqual(reads, 1)
            self.assertEqual(idx.hits, 1)
            self.assertEqual(idx.misses, 1)

            # Still enforces smaller max_bytes ceiling when file exceeds requested limit.
            with self.assertRaises(ValueError):
                idx.get_or_read(p, 4, reader)
            self.assertEqual(reads, 2)

    def test_project_inspect_reuses_ast_parse_across_outline_and_read_symbols(self) -> None:
        src = (
            "def shared_name():\n"
            "    return 'top'\n\n"
            "class Alpha:\n"
            "    @staticmethod\n"
            "    async def compute(x):\n"
            "        return x + 1\n\n"
            "    def shared_name(self):\n"
            "        return 'alpha'\n\n"
            "    def dup_method(self):\n"
            "        return 1\n\n"
            "class Beta:\n"
            "    def dup_method(self):\n"
            "        return 2\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "mod.py").write_text(src, encoding="utf-8")
            real_parse = ast.parse
            parse_calls = 0

            def counting_parse(*args, **kwargs):
                nonlocal parse_calls
                parse_calls += 1
                return real_parse(*args, **kwargs)

            with mock.patch.object(power_pack.ast, "parse", side_effect=counting_parse):
                res = project_inspect_impl(
                    root,
                    outline_files=["mod.py"],
                    read_symbols=[
                        {"path": "mod.py", "symbol": "Alpha.compute"},
                        {"path": "mod.py", "symbol": "shared_name"},
                        {"path": "mod.py", "symbol": "dup_method"},
                    ],
                )

            self.assertTrue(res["ok"])
            self.assertEqual(parse_calls, 1)
            outline = res["outlines"][0]
            self.assertIn("class Alpha:L4-L13", outline["symbols"])
            self.assertIn("  async Alpha.compute:L6-L7", outline["symbols"])

            syms = res["symbols"]
            self.assertEqual(len(syms), 3)
            # Decorated async method includes @staticmethod decorator line (L5).
            self.assertEqual(syms[0]["matched_symbol"], "Alpha.compute")
            self.assertEqual(syms[0]["start_line"], 5)
            self.assertEqual(syms[0]["end_line"], 7)
            self.assertIn("@staticmethod", syms[0]["content"])
            # Top-level symbol takes precedence over class method of the same name.
            self.assertEqual(syms[1]["matched_symbol"], "shared_name")
            self.assertEqual(syms[1]["start_line"], 1)
            self.assertEqual(syms[1]["end_line"], 2)
            # Duplicate unqualified class methods report ambiguous_symbol.
            self.assertEqual(syms[2]["error"], "ambiguous_symbol")
            self.assertEqual(
                [c["symbol"] for c in syms[2]["candidates"]],
                ["Alpha.dup_method", "Beta.dup_method"],
            )

    def test_syntax_error_python_symbol_fallback_parses_once(self) -> None:
        bad_src = "def broken(:\n    pass\n\ndef fallback_fn():\n    return 1\n"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "bad.py").write_text(bad_src, encoding="utf-8")
            real_parse = ast.parse
            parse_calls = 0

            def counting_parse(*args, **kwargs):
                nonlocal parse_calls
                parse_calls += 1
                return real_parse(*args, **kwargs)

            with mock.patch.object(power_pack.ast, "parse", side_effect=counting_parse):
                res = project_inspect_impl(
                    root,
                    outline_files=["bad.py"],
                    read_symbols=[{"path": "bad.py", "symbol": "fallback_fn"}],
                )

            self.assertEqual(parse_calls, 1)
            self.assertTrue(res["outlines"][0].get("syntax_error"))
            self.assertTrue(res["symbols"][0].get("approximate"))
            self.assertEqual(res["symbols"][0]["start_line"], 4)

    def test_expand_adaptive_grep_context_reuses_cached_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "app.py"
            target.write_text(
                "\n".join(f"line_{i} = {i}" for i in range(1, 21)) + "\n",
                encoding="utf-8",
            )
            idx = WorkspaceFileIndex(max_entries=16, max_total_bytes=4 * 1024 * 1024)
            disk_reads = 0

            def counting_reader(path: Path, limit: int) -> tuple[str, str]:
                nonlocal disk_reads
                disk_reads += 1
                return power_pack._DEFAULT_READ_INSPECT_TEXT(path, limit)

            def cached_read(path: Path, limit: int):
                return idx.get_or_read(path, limit, counting_reader)

            m1 = _expand_adaptive_grep_context(
                [{"path": "app.py", "line": 4, "text": "line_4 = 4"}],
                line_len=240,
                resolve_candidate=lambda rel: root / rel,
                cached_read=cached_read,
            )
            m2 = _expand_adaptive_grep_context(
                [{"path": "app.py", "line": 15, "text": "line_15 = 15"}],
                line_len=240,
                resolve_candidate=lambda rel: root / rel,
                cached_read=cached_read,
            )

            self.assertEqual(disk_reads, 1)
            self.assertEqual(idx.hits, 1)
            self.assertTrue(any(r.get("context") for r in m1))
            self.assertTrue(any(r.get("context") for r in m2))

    def test_python_multi_grep_matches_single_pass_and_reads_each_file_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.py").write_text(
                "ALPHA_ONE = 1\ncommon line\nBeta_Two = 2\nalpha_again = 3\n",
                encoding="utf-8",
            )
            (root / "b.py").write_text(
                "gamma_hit = True\nbeta_second = 4\nno match here\n",
                encoding="utf-8",
            )
            (root / "bin.dat").write_bytes(b"\x00\x01ALPHA_ONE\x00")
            queries = ["alpha", "beta", "gamma"]
            resolve = lambda rel: (root / rel) if (root / rel).is_file() else None  # noqa: E731

            # Compare multi-pass vs per-query _grep_python across modes.
            for kwargs in (
                dict(regex=False, case_sensitive=False, context_lines=0, files_only=False, max_matches=10, file_hit_limit=8),
                dict(regex=False, case_sensitive=False, context_lines=1, files_only=False, max_matches=1, file_hit_limit=1),
                dict(regex=False, case_sensitive=True, context_lines=0, files_only=True, max_matches=10, file_hit_limit=8),
                dict(regex=True, case_sensitive=False, context_lines=0, files_only=False, max_matches=10, file_hit_limit=8),
            ):
                expected = [
                    _grep_python(
                        root, q, max_files=100, line_len=240, globs=[], blocked_roots=(),
                        resolve_candidate=resolve, **kwargs,
                    )
                    for q in queries
                ]
                actual = _grep_multi_python(
                    root, queries, max_files=100, line_len=240, globs=[], blocked_roots=(),
                    resolve_candidate=resolve, **kwargs,
                )
                self.assertEqual(actual, expected, msg=f"mismatch for {kwargs}")

            # Verify project_inspect_impl with rg unavailable reads each file at most once.
            read_counts: dict[str, int] = {}
            real_read = power_pack._DEFAULT_READ_INSPECT_TEXT

            def spy_read(path: Path, limit: int, *, hash_content: bool = True):
                read_counts[path.name] = read_counts.get(path.name, 0) + 1
                return real_read(path, limit, hash_content=hash_content)

            with (
                mock.patch.object(power_pack.shutil, "which", return_value=None),
                mock.patch.object(power_pack, "_read_inspect_text", side_effect=spy_read),
            ):
                res = project_inspect_impl(
                    root,
                    grep_queries=queries,
                    grep_context=0,
                )

            self.assertTrue(res["ok"])
            self.assertEqual(len(res["grep"]["alpha"]), 2)
            self.assertEqual(len(res["grep"]["beta"]), 2)
            self.assertEqual(len(res["grep"]["gamma"]), 1)
            self.assertEqual(read_counts.get("a.py"), 1)
            self.assertEqual(read_counts.get("b.py"), 1)
            self.assertEqual(read_counts.get("bin.dat"), 1)

    def test_numbered_slice_end_line_matches_prefix_slice(self) -> None:
        lines = [f"row {i}" for i in range(1, 31)]
        for start, count, max_chars, end_line in (
            (5, 10, 500, 12),
            (5, 20, 500, 8),
            (1, 5, 25, 10),
            (10, 5, 500, 50),
        ):
            self.assertEqual(
                _numbered_slice(lines, start, count, max_chars, end_line=end_line),
                _numbered_slice(lines[:end_line], start, count, max_chars),
            )

    def test_python_multi_grep_isolates_regex_recursion_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "sample.py").write_text("valid_target = 123\nother = 456\n", encoding="utf-8")
            resolve = lambda rel: (root / rel) if (root / rel).is_file() else None  # noqa: E731
            deep_nested = "(" * 5000 + "a" + ")" * 5000

            results = _grep_multi_python(
                root,
                [deep_nested, "valid_target"],
                regex=True,
                max_matches=10,
                max_files=100,
                file_hit_limit=8,
                line_len=240,
                globs=[],
                context_lines=0,
                files_only=False,
                blocked_roots=(),
                resolve_candidate=resolve,
                case_sensitive=False,
            )
            self.assertEqual(len(results), 2)
            bad_matches, bad_reason, bad_err = results[0]
            ok_matches, ok_reason, ok_err = results[1]
            self.assertEqual(bad_matches, [])
            self.assertIsNone(bad_reason)
            self.assertTrue(bad_err)
            self.assertIsNone(ok_err)
            self.assertIsNone(ok_reason)
            self.assertEqual(len(ok_matches), 1)
            self.assertEqual(ok_matches[0]["path"], "sample.py")

            # Also verify explicit RecursionError during re.compile is isolated per query.
            real_compile = power_pack.re.compile

            def boom_on_first(pattern, flags=0):
                if pattern == "trigger_recursion":
                    raise RecursionError("maximum recursion depth exceeded")
                return real_compile(pattern, flags)

            with mock.patch.object(power_pack.re, "compile", side_effect=boom_on_first):
                res_mock = _grep_multi_python(
                    root,
                    ["trigger_recursion", "valid_target"],
                    regex=True,
                    max_matches=10,
                    max_files=100,
                    file_hit_limit=8,
                    line_len=240,
                    globs=[],
                    context_lines=0,
                    files_only=False,
                    blocked_roots=(),
                    resolve_candidate=resolve,
                    case_sensitive=False,
                )
            self.assertEqual(res_mock[0][0], [])
            self.assertIn("recursion", str(res_mock[0][2]).lower())
            self.assertIsNone(res_mock[1][2])
            self.assertEqual(len(res_mock[1][0]), 1)

    def test_python_grep_redos_long_line_and_windows_path_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            long_line = ("x" * (power_pack.MAX_REGEX_LINE_CHARS + 64)) + "giant_only"
            (root / "sample.py").write_text(f"{long_line}\nshort_target = 1\n", encoding="utf-8")
            resolve = lambda rel: (root / rel) if (root / rel).is_file() else None  # noqa: E731
            common = dict(
                regex=True, max_matches=10, max_files=100, file_hit_limit=8, line_len=240,
                globs=[], context_lines=0, files_only=False, blocked_roots=(),
                resolve_candidate=resolve, case_sensitive=False,
            )

            with self.assertRaises(ValueError):
                _grep_python(root, "(a+)+$", **common)

            multi = _grep_multi_python(root, ["(a+)+$", "short_target", "giant_only"], **common)
            self.assertEqual(multi[0][0], [])
            self.assertIn("nested quantifiers", str(multi[0][2]).lower())
            self.assertIsNone(multi[1][2])
            self.assertEqual(len(multi[1][0]), 1)
            self.assertEqual(multi[1][0][0]["line"], 2)
            self.assertIsNone(multi[2][2])
            self.assertEqual(multi[2][0], [])

            single_long, _, single_err = _grep_python(root, "giant_only", **common)
            self.assertEqual(single_long, [])
            self.assertIsNone(single_err)

            single_short, _, _ = _grep_python(root, "short_target", **common)
            self.assertEqual(len(single_short), 1)
            self.assertEqual(single_short[0]["line"], 2)

            with mock.patch.object(power_pack.os, "name", "nt"):
                for bad in ("CON", "sub/NUL.txt", "bad\x01.py"):
                    with self.assertRaises(PermissionError):
                        power_pack._safe_resolve_in_root(root, bad, path_guard=None)


if __name__ == "__main__":
    unittest.main()
