"""Unit tests for minimal ProgressLeaseWatchdog, TurnUsage separation, and TurnRuntime hooks."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from gemini_bridge.gembridge_ext.multi_engine.progress_watchdog import (
    ProgressLeaseWatchdog,
    format_budget_hint,
    normalize_error_fingerprint,
)
from gemini_bridge.gembridge_ext.multi_engine.runtime import TurnRuntime
from gemini_bridge.gembridge_ext.multi_engine.usage import TurnUsage


class TestProgressWatchdog(unittest.TestCase):
    def test_error_loop_trips_after_3_identical_failures_without_file_change(self) -> None:
        fp1 = normalize_error_fingerprint(
            "2026-12-14T10:00:01Z File C:\\Users\\me\\AppData\\Local\\Temp\\run_1.py:42: TypeError: bad arg at 0x7ff1234"
        )
        fp2 = normalize_error_fingerprint(
            "2026-12-14T10:01:55Z File C:\\Users\\me\\AppData\\Local\\Temp\\run_9.py:88: TypeError: bad arg at 0x7ff9999"
        )
        self.assertEqual(fp1, fp2)

        wd = ProgressLeaseWatchdog(["a.py"])
        self.assertFalse(wd.record_command_result(1, "AssertionError: x != y at line 12", command="pytest -q").tripped)
        self.assertFalse(wd.record_command_result(1, "AssertionError: x != y at line 99", command="pytest -q").tripped)
        dec = wd.record_command_result(1, "AssertionError: x != y at line 105", command="pytest -q")
        self.assertTrue(dec.tripped)
        self.assertEqual(dec.reason, "error_loop")

    def test_error_loop_does_not_trip_when_file_changed_between_failures(self) -> None:
        wd = ProgressLeaseWatchdog(["a.py"])
        self.assertFalse(wd.record_command_result(1, "AssertionError: fail at line 10", command="pytest").tripped)
        self.assertFalse(wd.record_command_result(1, "AssertionError: fail at line 12", command="pytest").tripped)
        # File modification bumps change_revision and resets consecutive error streak
        self.assertFalse(wd.record_file_change("a.py", content_hash="h1").tripped)
        self.assertEqual(wd.change_revision, 1)
        self.assertFalse(wd.record_command_result(1, "AssertionError: fail at line 14", command="pytest").tripped)
        self.assertFalse(wd.record_command_result(1, "AssertionError: fail at line 16", command="pytest").tripped)
        self.assertEqual(wd.consecutive_same_error, 2)
        # Different command with same error text also resets streak
        self.assertFalse(wd.record_command_result(1, "AssertionError: fail at line 18", command="python -m unittest").tripped)
        self.assertEqual(wd.consecutive_same_error, 1)
        self.assertFalse(wd.tripped)

    def test_repeat_loop_trips_after_6_identical_ops_without_file_change(self) -> None:
        wd = ProgressLeaseWatchdog(["a.py"])
        for i in range(5):
            dec = wd.record_operation("read_file backend/app/mod_1.py", kind="tool")
            self.assertFalse(dec.tripped, f"should not trip on repeat {i + 1}")
        dec6 = wd.record_operation("read_file backend/app/mod_1.py", kind="tool")
        self.assertTrue(dec6.tripped)
        self.assertEqual(dec6.reason, "repeat_loop")

    def test_searching_20_different_files_does_not_false_trip(self) -> None:
        wd = ProgressLeaseWatchdog(["a.py"])
        self.assertEqual(wd.hard_step_fuse, 40)
        for i in range(1, 21):
            dec = wd.record_operation(f"read_file backend/app/mod_{i}.py", kind="tool")
            self.assertFalse(dec.tripped)
            # Reasoning events never increment steps or trip
            self.assertFalse(wd.record_operation("thinking", kind="reasoning").tripped)
        self.assertEqual(wd.steps, 20)
        self.assertFalse(wd.tripped)

    def test_loose_disaster_hard_fuse(self) -> None:
        wd_small = ProgressLeaseWatchdog(["a.py"])
        self.assertEqual(wd_small.hard_step_fuse, 40)
        wd_large = ProgressLeaseWatchdog([f"f{i}.py" for i in range(10)])
        self.assertEqual(wd_large.hard_step_fuse, 50)  # max(40, 10 + 4*10)

        for i in range(39):
            self.assertFalse(wd_small.record_operation(f"op_{i}", kind="tool").tripped)
        dec = wd_small.record_operation("op_39", kind="tool")
        self.assertTrue(dec.tripped)
        self.assertEqual(dec.reason, "hard_fuse")

    def test_explicit_edit_aba_oscillation_and_relaxed_churn_limit(self) -> None:
        # Churn limit is relaxed to 6
        wd_cnt = ProgressLeaseWatchdog(["a.py"])
        for i in range(1, 6):
            self.assertFalse(wd_cnt.record_file_change("a.py", content_hash=f"h{i}").tripped)
        dec = wd_cnt.record_file_change("a.py", content_hash="h6")
        self.assertTrue(dec.tripped)
        self.assertEqual(dec.reason, "churn")

        # A -> B -> A oscillation trips on explicit file change
        wd_osc = ProgressLeaseWatchdog(["a.py"])
        self.assertFalse(wd_osc.record_file_change("a.py", content_hash="hash_A").tripped)
        self.assertFalse(wd_osc.record_file_change("a.py", content_hash="hash_B").tripped)
        dec_osc = wd_osc.record_file_change("a.py", content_hash="hash_A")
        self.assertTrue(dec_osc.tripped)
        self.assertEqual(dec_osc.reason, "churn")
        self.assertIn("A -> B -> A", dec_osc.detail)

    def test_budget_hint_and_removed_legacy_attrs(self) -> None:
        hint = format_budget_hint(["a.py", "b.py"])
        self.assertIn("2 declared target file(s)", hint)
        wd = ProgressLeaseWatchdog(["a.py"])
        self.assertFalse(hasattr(wd, "observe_stderr_lines"))
        self.assertFalse(hasattr(wd, "read_grace_steps"))

    def test_turn_usage_separates_last_call_and_turn_consumed_input_tokens(self) -> None:
        prev = {"lastCumulativeUsage": {"inputTokens": 20_000, "cachedInputTokens": 5_000, "outputTokens": 500, "totalTokens": 20_500}}
        tu_codex = TurnUsage("codex", prev)
        tu_codex.update(
            {"inputTokens": 18_000, "cachedInputTokens": 10_000, "outputTokens": 400, "totalTokens": 18_400},
            {"inputTokens": 80_000, "cachedInputTokens": 40_000, "outputTokens": 1_500, "totalTokens": 81_500},
        )
        fields = tu_codex.session_fields()
        self.assertEqual(fields["lastCallInputTokens"], 18_000)
        self.assertEqual(fields["turnConsumedInputTokens"], 60_000)

        # Cumulative-only sample must NOT impersonate live prefix
        tu_cum_only = TurnUsage("codex", prev)
        tu_cum_only.update(None, {"inputTokens": 80_000, "cachedInputTokens": 40_000, "outputTokens": 1_500, "totalTokens": 81_500})
        fields_cum = tu_cum_only.session_fields()
        self.assertIsNone(fields_cum["lastCallInputTokens"])
        self.assertEqual(fields_cum["turnConsumedInputTokens"], 60_000)

        # AGY cumulative usage has no single-call last sample -> lastCallInputTokens is None
        tu_agy = TurnUsage("agy", None)
        agy_raw = {"input_tokens": 12_000, "cache_read_tokens": 30_000, "output_tokens": 600}
        tu_agy.update(agy_raw, agy_raw)
        fields_agy = tu_agy.session_fields()
        self.assertIsNone(fields_agy["lastCallInputTokens"])
        self.assertEqual(fields_agy["turnConsumedInputTokens"], 42_000)

    def test_turn_runtime_structured_hooks_independent_of_ui_progress(self) -> None:
        tool_events: list[dict] = []
        file_events: list[dict] = []
        progress_msgs: list[str] = []
        turn = TurnRuntime(
            "codex",
            "sess_1",
            "gpt-5",
            on_text=None,
            on_progress=progress_msgs.append,
            on_event=None,
            on_token_usage=None,
            on_tool_result=tool_events.append,
            on_file_changed=file_events.append,
        )
        turn.tool_result(kind="command", name="pytest", command="pytest -q", exit_code=1, output="AssertionError")
        turn.file_changed("backend/app/mod_1.py", content_hash="abc123")
        self.assertEqual(len(tool_events), 1)
        self.assertEqual(tool_events[0]["exitCode"], 1)
        self.assertEqual(tool_events[0]["command"], "pytest -q")
        self.assertEqual(file_events, [{"path": "backend/app/mod_1.py", "contentHash": "abc123"}])
        self.assertEqual(progress_msgs, [])


    def test_powershell_long_wrapper_different_commands_do_not_trip_repeat_loop(self) -> None:
        from gemini_bridge.gembridge_ext.multi_engine.prompt_hygiene import _summarize_command

        wd = ProgressLeaseWatchdog(declared_targets=[], repeat_loop_limit=6)
        wrapper = '"C:\\Users\\008\\AppData\\Local\\Microsoft\\WindowsApps\\Microsoft.PowerShell_8wekyb3d8bbwe\\pwsh.exe" -NoLogo -NoProfile -Command '
        shared_prefix = "python -c \"import fitz, json; doc = fitz.open(r'E:\\job\\references\\sample_magazine_2018_2019.pdf'); "
        for idx in range(8):
            cmd = f'{wrapper}"{shared_prefix}print(doc[{idx}].get_text())\""'
            msg = f"运行命令: {_summarize_command(cmd)}"
            self.assertNotIn("microsoft.powersh", msg.lower())
            dec = wd.observe_progress_message(msg)
            self.assertFalse(dec.tripped, f"Unexpected trip on distinct command #{idx}: {dec.detail}")

        # Truly identical PowerShell command repeated 6x must still trip repeat_loop.
        same_cmd = f'{wrapper}"python -c \"print(123)\""'
        same_msg = f"运行命令: {_summarize_command(same_cmd)}"
        for _ in range(5):
            self.assertFalse(wd.observe_progress_message(same_msg).tripped)
        self.assertEqual(wd.observe_progress_message(same_msg).reason, "repeat_loop")

    def test_token_warning_once_without_tripping(self) -> None:
        wd = ProgressLeaseWatchdog(["a.py"])
        dec1, warn1 = wd.record_token_usage(119_999)
        self.assertFalse(dec1.tripped)
        self.assertEqual(warn1, "")
        self.assertFalse(wd.token_warned)

        dec2, warn2 = wd.record_token_usage(120_000)
        self.assertFalse(dec2.tripped)
        self.assertIn("[Token 预警]", warn2)
        self.assertIn("120,000", warn2)
        self.assertTrue(wd.token_warned)

        # Second call above 120K must NOT emit duplicate warning
        dec3, warn3 = wd.record_token_usage(150_000)
        self.assertFalse(dec3.tripped)
        self.assertEqual(warn3, "")
        self.assertEqual(wd.last_input_tokens, 150_000)

    def test_token_stall_trips_at_200k_with_5_steps_and_zero_edits(self) -> None:
        wd = ProgressLeaseWatchdog(["a.py"])
        for i in range(4):
            self.assertFalse(wd.record_operation(f"read_file mod_{i}.py", kind="tool").tripped)
        # 4 steps is below stall_steps_limit (5) -> should not trip yet
        dec_pre, warn_pre = wd.record_token_usage(205_000, now=100.0)
        self.assertFalse(dec_pre.tripped)
        self.assertIn("[Token 预警]", warn_pre)

        # 5th step with 0 file edits -> trips token_stall
        self.assertFalse(wd.record_operation("read_file mod_4.py", kind="tool").tripped)
        self.assertEqual(wd.steps_since_change, 5)
        dec_trip, warn_trip = wd.record_token_usage(210_000, now=105.0)
        self.assertTrue(dec_trip.tripped)
        self.assertEqual(dec_trip.reason, "token_stall")
        self.assertEqual(warn_trip, "")

    def test_token_stall_edit_grace_period_then_trips_after_30s(self) -> None:
        wd = ProgressLeaseWatchdog(["a.py"])
        self.assertFalse(wd.record_file_change("a.py", content_hash="h1", now=100.0).tripped)
        self.assertEqual(wd.steps_since_change, 0)
        for i in range(5):
            self.assertFalse(wd.record_operation(f"search_step_{i}", kind="tool").tripped)
        self.assertEqual(wd.steps_since_change, 5)

        # Within 30s grace window after recent file edit -> does not trip
        dec_grace, _ = wd.record_token_usage(220_000, now=129.5)
        self.assertFalse(dec_grace.tripped)

        # Once 30s grace period has elapsed -> trips token_stall
        dec_after, _ = wd.record_token_usage(225_000, now=130.1)
        self.assertTrue(dec_after.tripped)
        self.assertEqual(dec_after.reason, "token_stall")

    def test_token_hard_cap_trips_at_300k_even_with_recent_edit(self) -> None:
        wd = ProgressLeaseWatchdog(["a.py"])
        self.assertFalse(wd.record_file_change("a.py", content_hash="h1", now=200.0).tripped)
        self.assertEqual(wd.steps_since_change, 0)

        dec, warn = wd.record_token_usage(300_000, now=201.0)
        self.assertTrue(dec.tripped)
        self.assertEqual(dec.reason, "token_hard_cap")
        self.assertIn("[Token 预警]", warn)

    def test_format_efficiency_summary_with_and_without_duplicate_reads(self) -> None:
        wd = ProgressLeaseWatchdog(["a.py"])
        wd.record_operation("read_file a.py", kind="tool")
        wd.record_operation("read_file b.py", kind="tool")
        wd.record_operation("read_file a.py", kind="tool")
        wd.record_operation("grep foo a.py", kind="tool")
        wd.record_operation("read_file a.py", kind="tool")

        summary = wd.format_efficiency_summary(
            duration_s=124.5,
            token_usage={
                "inputTokens": 145_200,
                "cachedInputTokens": 126_800,
                "cacheHitPct": 87.3,
            },
            quota_delta_5h=2,
        )
        self.assertIn("[效率体检]", summary)
        self.assertIn("耗时 124.5s", summary)
        self.assertIn("累计输入 145,200（净增 18,400，缓存 87.3%）", summary)
        self.assertIn("工具步数 5", summary)
        self.assertIn("重复读取率 40.0% (2/5)", summary)
        self.assertIn("5h额度参考 -2%", summary)

        # AGY disjoint cache format
        wd_agy = ProgressLeaseWatchdog(["a.py"])
        summary_agy = wd_agy.format_efficiency_summary(
            duration_s=10.0,
            token_usage={
                "inputTokens": 12_000,
                "cachedInputTokens": 30_000,
                "cacheHitPct": 71.4,
            },
        )
        self.assertIn("累计输入 42,000（净增 12,000，缓存 71.4%）", summary_agy)
        self.assertNotIn("重复读取率", summary_agy)

if __name__ == "__main__":
    unittest.main()
