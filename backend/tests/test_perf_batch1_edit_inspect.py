from __future__ import annotations

import hashlib
from pathlib import Path
import tempfile
import unittest

from gemini_bridge.gembridge_ext.power_pack import project_inspect_impl
from gemini_bridge.project_edit import Edit, PatchFile, patch_at, plan_patches


class TestPerfBatch1EditInspect(unittest.TestCase):
    def test_patch_at_syntax_check_warn_strict_and_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            py_file = root / "sample.py"
            py_file.write_text("def greet(name):\n    return f'hi {name}'\n", encoding="utf-8")

            # warn mode (default): writes file and attaches candidate ±5 line syntax diagnostic
            res_warn = patch_at(
                py_file,
                "sample.py",
                None,
                [Edit(old_text="def greet(name):", new_text="def greet(name)")],
                dry_run=False,
                syntax_check="warn",
            )
            self.assertTrue(res_warn["written"])
            self.assertIn("syntax", res_warn)
            self.assertEqual(res_warn["syntax"]["status"], "failed")
            self.assertEqual(res_warn["syntax"]["language"], "python")
            self.assertIn("1: def greet(name)", res_warn["syntax"]["candidate_context"])

            # Restore valid syntax
            py_file.write_text("def greet(name):\n    return f'hi {name}'\n", encoding="utf-8")
            before_text = py_file.read_text(encoding="utf-8")

            # strict mode: rejects before writing anything
            with self.assertRaises(ValueError) as ctx:
                patch_at(
                    py_file,
                    "sample.py",
                    None,
                    [Edit(old_text="def greet(name):", new_text="def greet(name)")],
                    dry_run=False,
                    syntax_check="strict",
                )
            self.assertIn("nothing written", str(ctx.exception))
            self.assertEqual(py_file.read_text(encoding="utf-8"), before_text)

            # JSON strict mode & off mode
            json_file = root / "cfg.json"
            json_file.write_text('{"ok": true}\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                patch_at(
                    json_file,
                    "cfg.json",
                    None,
                    [Edit(old_text='"ok": true', new_text='"ok": true,')],
                    dry_run=False,
                    syntax_check="strict",
                )
            self.assertEqual(json_file.read_text(encoding="utf-8"), '{"ok": true}\n')

            res_off = patch_at(
                json_file,
                "cfg.json",
                None,
                [Edit(old_text='"ok": true', new_text='"ok": true,')],
                dry_run=False,
                syntax_check="off",
            )
            self.assertTrue(res_off["written"])
            self.assertNotIn("syntax", res_off)

            # Minified single-line JSON error caps candidate_context length
            big_json = root / "minified.json"
            big_json.write_text('{"a": "' + ("x" * 5000) + '", "b": 1}\n', encoding="utf-8")
            res_big = patch_at(
                big_json,
                "minified.json",
                None,
                [Edit(old_text='"b": 1}', new_text='"b": 1,}')],
                dry_run=True,
                syntax_check="warn",
            )
            self.assertIn("syntax", res_big)
            self.assertLessEqual(len(res_big["syntax"]["candidate_context"]), 260)

            # Batch strict mode writes nothing when any file has syntax error
            a_py = root / "a.py"
            b_py = root / "b.py"
            a_py.write_text("x = 1\n", encoding="utf-8")
            b_py.write_text("y = 2\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                plan_patches(
                    [a_py, b_py],
                    [
                        PatchFile(path="a.py", edits=[Edit(old_text="x = 1", new_text="x = 2")]),
                        PatchFile(path="b.py", edits=[Edit(old_text="y = 2", new_text="def broken(")]),
                    ],
                    dry_run=False,
                    syntax_check="strict",
                )

    def test_project_inspect_read_symbols_and_whole_file_sha256(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            py_file = root / "mod.py"
            py_text = (
                "def top_fn(x):\n"
                "    return x + 1\n\n"
                "class Alpha:\n"
                "    @staticmethod\n"
                "    def compute(a, b):\n"
                "        return a * b\n\n"
                "class Beta:\n"
                "    def compute(self, v):\n"
                "        return v\n"
            )
            py_file.write_text(py_text, encoding="utf-8")
            expected_sha = hashlib.sha256(py_file.read_bytes()).hexdigest()

            js_file = root / "util.js"
            js_file.write_text("export function helper(a) {\n  return a + 2;\n}\n", encoding="utf-8")

            res = project_inspect_impl(
                root,
                read_symbols=[
                    {"path": "mod.py", "symbol": "Alpha.compute"},
                    {"path": "mod.py", "symbol": "compute"},
                    {"path": "util.js", "symbol": "helper"},
                ],
            )
            syms = res["symbols"]
            self.assertEqual(len(syms), 3)

            # Exact Class.method includes @staticmethod decorator line and whole-file sha256
            s0 = syms[0]
            self.assertEqual(s0["matched_symbol"], "Alpha.compute")
            self.assertEqual(s0["start_line"], 5)
            self.assertEqual(s0["end_line"], 7)
            self.assertEqual(s0["sha256"], expected_sha)
            self.assertIn("@staticmethod", s0["content"])
            self.assertNotIn("truncated", s0)
            self.assertNotIn("approximate", s0)

            # Truncated symbol (cap max_lines=2 on a 3-line method) sets truncated=True
            res_trunc = project_inspect_impl(
                root,
                read_symbols=[{"path": "mod.py", "symbol": "Alpha.compute", "max_lines": 2}],
            )
            self.assertTrue(res_trunc["symbols"][0].get("truncated"))

            # Ambiguous unqualified method returns candidates instead of guessing
            s1 = syms[1]
            self.assertEqual(s1["error"], "ambiguous_symbol")
            self.assertEqual([c["symbol"] for c in s1["candidates"]], ["Alpha.compute", "Beta.compute"])

            # Non-Python file uses approximate fallback marked approximate=True
            s2 = syms[2]
            self.assertTrue(s2.get("approximate"))
            self.assertIn("export function helper", s2["content"])

    def test_project_inspect_adaptive_grep_context(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lines = [f"line_{i:02d} = {i}" for i in range(1, 40)]
            lines[19] = "UNIQUE_MARKER_ALPHA = 20"
            (root / "a.py").write_text("\n".join(lines) + "\n", encoding="utf-8")

            # Sparse hit (1 hit) with omitted grep_context -> auto-expands ±5 lines
            res_auto = project_inspect_impl(root, grep_queries=["UNIQUE_MARKER_ALPHA"])
            rows = res_auto["grep"]["UNIQUE_MARKER_ALPHA"]
            ctx_rows = [r for r in rows if r.get("context")]
            self.assertEqual(len(ctx_rows), 10)  # 5 before + 5 after
            self.assertEqual(min(r["line"] for r in rows), 15)
            self.assertEqual(max(r["line"] for r in rows), 25)

            # Explicit grep_context=0 disables context expansion
            res_zero = project_inspect_impl(root, grep_queries=["UNIQUE_MARKER_ALPHA"], grep_context=0)
            rows_zero = res_zero["grep"]["UNIQUE_MARKER_ALPHA"]
            self.assertEqual(len(rows_zero), 1)
            self.assertFalse(rows_zero[0].get("context"))

            # >10 hits keeps 0 context lines automatically
            (root / "many.py").write_text("\n".join(f"MANY_TAG_{i}" for i in range(15)) + "\n", encoding="utf-8")
            res_many = project_inspect_impl(root, grep_queries=["MANY_TAG_"])
            rows_many = res_many["grep"]["MANY_TAG_"]
            self.assertEqual(len(rows_many), 15)
            self.assertFalse(any(r.get("context") for r in rows_many))


if __name__ == "__main__":
    unittest.main()
