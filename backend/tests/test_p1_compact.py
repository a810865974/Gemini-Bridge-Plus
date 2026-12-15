"""Focused unit tests for P1 compact.py upgrades."""
from __future__ import annotations

import unittest

from gemini_bridge.gembridge_ext.compact import (
    _cap_line,
    _join_bounded,
    _join_head_tail_bounded,
    clean_terminal_output,
    compact_command_output,
    infer_exec_failure_hint,
)


class TestP1Compact(unittest.TestCase):
    def test_clean_terminal_output_preserves_non_clixml_and_strips_ansi(self) -> None:
        raw = "\x1b[31mError:\x1b[0m <S S=\"Error\">not clixml</S>\nplain line"
        cleaned = clean_terminal_output(raw)
        self.assertEqual(cleaned, 'Error: <S S="Error">not clixml</S>\nplain line')

    def test_clean_terminal_output_complete_clixml(self) -> None:
        raw = (
            "#< CLIXML\r\n"
            '<Objs Version="1.1.0.1" xmlns="http://schemas.microsoft.com/powershell/2004/04">'
            '<Obj S="progress" RefId="0"><TN RefId="0"><T>System.Management.Automation.PSCustomObject</T></TN></Obj>'
            '<S S="progress">Preparing modules for first use._x000D__x000A_</S>'
            '<S S="Warning">warn &lt;a&gt; &amp; &quot;b&quot;_x000D__x000A_</S>'
            '<S S="Verbose">verbose &apos;detail&apos;_x000D__x000A_</S>'
            '<S S="Error">\x1b[31mboom line 1\x1b[0m_x000D__x000A_</S>'
            '<S S="Error">boom line 2_x000D__x000A_</S>'
            "</Objs>"
        )
        cleaned = clean_terminal_output(raw)
        self.assertNotIn("CLIXML", cleaned)
        self.assertNotIn("progress", cleaned.lower())
        self.assertNotIn("Preparing modules", cleaned)
        self.assertIn('warn <a> & "b"', cleaned)
        self.assertIn("verbose 'detail'", cleaned)
        self.assertIn("boom line 1\nboom line 2", cleaned)

    def test_clean_terminal_output_truncated_broken_clixml(self) -> None:
        # Simulate 64KB rolling truncation cutting off closing </S> and </Objs>
        raw = (
            "stdout header\n"
            "#< CLIXML\n"
            '<Objs Version="1.1.0.1" xmlns="http://schemas.microsoft.com/powershell/2004/04">'
            '<S S="progress">loading 50%...</S>'
            '<S S="Error">first error_x000D__x000A_</S>'
            '<S S="Error">truncated &lt;payload&gt; &amp; tail</'
        )
        cleaned = clean_terminal_output(raw)
        self.assertIn("stdout header", cleaned)
        self.assertIn("first error", cleaned)
        self.assertIn("truncated <payload> & tail", cleaned)
        self.assertNotIn("loading 50%", cleaned)
        self.assertNotIn("</", cleaned)

    def test_join_head_tail_bounded_preserves_head_tail_and_respects_limit(self) -> None:
        lines = [f"line-{i:03d}: " + ("x" * 20) for i in range(60)]
        lines[-1] = "FINAL SUMMARY: 60 items processed"
        res = _join_head_tail_bounded(lines, 300)
        self.assertLessEqual(len(res), 300)
        self.assertIn("line-000:", res)
        self.assertIn("lines omitted", res)
        self.assertIn("FINAL SUMMARY: 60 items processed", res)
        # Backward-compatible alias behaves identically
        self.assertEqual(_join_bounded(lines, 300), res)

    def test_compact_command_output_keeps_tail_summary_and_stderr_when_stdout_long(self) -> None:
        stdout = "\n".join(f"FAILED tests/test_mod.py::test_case_{i} - assert {i} == -1" for i in range(80))
        stdout += "\n=== 80 failed in 2.34s ==="
        stderr = "Fatal Python error: custom stderr diagnostic"
        result = compact_command_output(
            stdout,
            stderr,
            tool="pytest",
            exit_code=1,
            max_chars=450,
            enable_flash_distill=False,
        )
        summary = result["summary"]
        self.assertLessEqual(len(summary), 450)
        self.assertIn("=== 80 failed in 2.34s ===", summary)
        self.assertIn("Fatal Python error: custom stderr diagnostic", summary)

    def test_cap_line_and_join_never_split_redacted_markers(self) -> None:
        line_a = "prefix-1234567890-[REDACTED]-suffix-abcdefghijklmnopqrstuvwxyz"
        line_b = "prefix-1234567890-[REDACTED_SECRET]-suffix-abcdefghijklmnopqrstuvwxyz"
        for limit in range(15, 65):
            capped_a = _cap_line(line_a, limit)
            self.assertLessEqual(len(capped_a), limit)
            self.assertFalse("[REDACT" in capped_a and "[REDACTED]" not in capped_a, f"split at {limit}: {capped_a}")

            capped_b = _cap_line(line_b, limit)
            self.assertLessEqual(len(capped_b), limit)
            self.assertFalse(
                "[REDACT" in capped_b and "[REDACTED_SECRET]" not in capped_b,
                f"split at {limit}: {capped_b}",
            )

        joined = _join_head_tail_bounded([line_b, "middle " * 10, line_a], 90)
        self.assertLessEqual(len(joined), 90)
        self.assertFalse("[REDACT" in joined and "[REDACTED]" not in joined and "[REDACTED_SECRET]" not in joined)

    def test_infer_exec_failure_hint_missing_runners(self) -> None:
        self.assertEqual(infer_exec_failure_hint("No module named pytest", exit_code=0), "")

        pytest_hint = infer_exec_failure_hint("python.exe: No module named pytest", exit_code=1)
        self.assertIn("python -m unittest", pytest_hint)

        for tool in ("ruff", "mypy", "flake8"):
            hint = infer_exec_failure_hint(f"The term '{tool}' is not recognized as the name of a cmdlet", exit_code=1)
            self.assertIn("python -m py_compile", hint)
            self.assertIn("ast.parse", hint)

    def test_infer_exec_failure_hint_dedup_powershell_and_existing(self) -> None:
        ps_output = (
            "No module named pytest\n"
            "[Hint] Host shell is Windows PowerShell 5.1: '&&'/'||' are invalid syntax."
        )
        self.assertEqual(infer_exec_failure_hint(ps_output, exit_code=1), "")

        already_suggested = "No module named pytest\n[Hint] Try python -m unittest instead."
        self.assertEqual(infer_exec_failure_hint(already_suggested, exit_code=1), "")

        res = compact_command_output(
            "",
            "C:\\venv\\python.exe: No module named pytest",
            exit_code=1,
            max_chars=400,
            enable_flash_distill=False,
        )
        self.assertIn("python -m unittest", res["summary"])
        self.assertLessEqual(len(res["summary"]), 400)
        # Re-compacting output that already has the hint must not duplicate it
        res2 = compact_command_output(
            "",
            res["summary"],
            exit_code=1,
            max_chars=400,
            enable_flash_distill=False,
        )
        self.assertEqual(res2["summary"].count("python -m unittest"), 1)


if __name__ == "__main__":
    unittest.main()
