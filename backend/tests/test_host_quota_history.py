"""Tests for host (gemini_web_2) 5h quota attribution history and native stats op."""
from __future__ import annotations

from contextlib import closing
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from gemini_bridge.gembridge_ext.hub_native_ops import handle_native_op  # noqa: E402
from gemini_bridge.gembridge_ext.multi_engine.host_quota_history import (  # noqa: E402
    record_host_quota_sample,
    set_pending_quota_context,
    summarize_host_quota_history,
)


def _seed_activity(state_dir: Path, rows: list[tuple[int, str, str, str]]) -> None:
    with closing(sqlite3.connect(str(state_dir / "control.sqlite3"))) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS activity("
            "seq INTEGER PRIMARY KEY, chat_id TEXT, turn_id TEXT, action TEXT)"
        )
        conn.executemany("INSERT INTO activity(seq, chat_id, turn_id, action) VALUES (?,?,?,?)", rows)
        conn.commit()


def _web2_ok(rem5h: int, *, rem7d: int = 80, resets_at: str = "18:00") -> dict:
    return {
        "ok": True,
        "web5h": {"remaining": rem5h, "used": 100 - rem5h, "resetsAt": resets_at},
        "web7d": {"remaining": rem7d, "used": 100 - rem7d, "resetsAt": "Dec 31"},
        "error": "",
    }


class TestHostQuotaHistory(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_bucket_attribution_dedup_and_summary(self) -> None:
        _seed_activity(self.state, [
            (1, "c1", "t_insp", "project_inspect"),
            (2, "c1", "t_insp", "project_inspect"),
            (3, "c1", "t_scout", "project_scout"),
            (4, "c1", "t_mix", "project_inspect"),
            (5, "c1", "t_mix", "project_scout"),
            (6, "c1", "t_other", "run_shell"),
        ])
        t0 = 1_700_000_000.0

        # First sample -> baseline, window_rolled=1, delta_5h=None, pure_chat
        r0 = record_host_quota_sample(
            self.state, _web2_ok(90), trigger="chat_sync", chat_id="c1", turn_id="t_pure0", now_ts=t0,
        )
        self.assertIsNotNone(r0)
        self.assertEqual((r0["read_bucket"], r0["window_rolled"], r0["delta_5h"]), ("pure_chat", 1, None))

        # Exact duplicate (same chat_id, turn_id, trigger, web2_5h_rem) -> skipped
        dup = record_host_quota_sample(
            self.state, _web2_ok(90), trigger="chat_sync", chat_id="c1", turn_id="t_pure0", now_ts=t0 + 10,
        )
        self.assertIsNone(dup)

        # inspect_only: 90 -> 84 (delta=6)
        r1 = record_host_quota_sample(
            self.state, _web2_ok(84), trigger="mcp_first_call", chat_id="c1", turn_id="t_insp", now_ts=t0 + 60,
        )
        self.assertEqual((r1["read_bucket"], r1["inspect_calls"], r1["delta_5h"], r1["window_rolled"]), ("inspect_only", 2, 6, 0))

        # scout_only: 84 -> 82 (delta=2)
        r2 = record_host_quota_sample(
            self.state, _web2_ok(82), trigger="mcp_first_call", chat_id="c1", turn_id="t_scout", now_ts=t0 + 120,
        )
        self.assertEqual((r2["read_bucket"], r2["scout_calls"], r2["delta_5h"]), ("scout_only", 1, 2))

        # mixed: 82 -> 77 (delta=5)
        r3 = record_host_quota_sample(
            self.state, _web2_ok(77), trigger="mcp_first_call", chat_id="c1", turn_id="t_mix", now_ts=t0 + 180,
        )
        self.assertEqual((r3["read_bucket"], r3["inspect_calls"], r3["scout_calls"], r3["delta_5h"]), ("mixed", 1, 1, 5))

        # pure_chat: 77 -> 76 (delta=1)
        r4 = record_host_quota_sample(
            self.state, _web2_ok(76), trigger="chat_sync", chat_id="c1", turn_id="t_pure1", now_ts=t0 + 240,
        )
        self.assertEqual((r4["read_bucket"], r4["delta_5h"]), ("pure_chat", 1))

        # other_tools: 76 -> 73 (delta=3)
        r5 = record_host_quota_sample(
            self.state, _web2_ok(73), trigger="mcp_first_call", chat_id="c1", turn_id="t_other", now_ts=t0 + 300,
        )
        self.assertEqual((r5["read_bucket"], r5["other_tool_calls"], r5["delta_5h"]), ("other_tools", 1, 3))

        summary = summarize_host_quota_history(self.state, days=7, limit=3, now_ts=t0 + 400)
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["rolled_excluded"], 1)
        self.assertEqual(summary["buckets"]["inspect_only"]["total_delta_5h"], 6)
        self.assertEqual(summary["buckets"]["scout_only"]["avg_delta_5h"], 2.0)
        self.assertEqual(summary["buckets"]["mixed"]["turns"], 1)
        self.assertEqual(summary["buckets"]["pure_chat"], {"turns": 1, "total_delta_5h": 1, "avg_delta_5h": 1.0, "rolled_excluded": 1})
        self.assertEqual(len(summary["recent"]), 3)

    def test_rolling_window_exclusions_and_pending_context_and_native_op(self) -> None:
        t0 = time.time() - 3600.0
        record_host_quota_sample(self.state, _web2_ok(70, resets_at="18:00"), chat_id="c1", turn_id="t1", now_ts=t0)

        # 1. Quota recovery (curr_rem > prev_rem) -> window_rolled=1
        r_rec = record_host_quota_sample(self.state, _web2_ok(85, resets_at="18:00"), chat_id="c1", turn_id="t2", now_ts=t0 + 60)
        self.assertEqual((r_rec["window_rolled"], r_rec["delta_5h"]), (1, None))

        # 2. Gap > 1800s -> window_rolled=1
        r_gap = record_host_quota_sample(self.state, _web2_ok(80, resets_at="18:00"), chat_id="c1", turn_id="t3", now_ts=t0 + 2000)
        self.assertEqual((r_gap["window_rolled"], r_gap["delta_5h"]), (1, None))

        # 3. resets_at jump -> window_rolled=1
        r_rst = record_host_quota_sample(self.state, _web2_ok(78, resets_at="23:00"), chat_id="c1", turn_id="t4", now_ts=t0 + 2060)
        self.assertEqual((r_rst["window_rolled"], r_rst["delta_5h"]), (1, None))

        # 4. Pending context consumed when caller omits explicit args
        set_pending_quota_context(self.state, trigger="chat_sync", chat_id="c1", turn_id="t5")
        r_ctx = record_host_quota_sample(self.state, _web2_ok(75, resets_at="23:00"), now_ts=t0 + 2120)
        self.assertEqual((r_ctx["trigger"], r_ctx["chat_id"], r_ctx["turn_id"], r_ctx["delta_5h"]), ("chat_sync", "c1", "t5", 3))

        # 5. Failed / malformed web2_res is ignored
        self.assertIsNone(record_host_quota_sample(self.state, {"ok": False, "error": "down"}, now_ts=t0 + 2150))

        # 6. Native op multi_engine.host_quota.stats
        op_res = handle_native_op("multi_engine.host_quota.stats", {"days": 7, "limit": 10}, self.state)
        self.assertTrue(op_res["ok"])
        self.assertEqual(op_res["rolled_excluded"], 4)
        self.assertEqual(op_res["buckets"]["pure_chat"]["total_delta_5h"], 3)


if __name__ == "__main__":
    unittest.main()
