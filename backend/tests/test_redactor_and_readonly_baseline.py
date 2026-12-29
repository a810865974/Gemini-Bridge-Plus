"""Unit tests for Stage 1 security redaction baseline and read-only whitelist fixes."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from gemini_bridge import desktop_ui
from gemini_bridge.gembridge_ext import (
    ai_reviewer,
    ops_groups,
    redactor,
    text_question_filter,
)


class RedactorAndReadonlyBaselineTests(unittest.TestCase):
    def test_redactor_loads_custom_api_key_from_ai_review_json(self) -> None:
        self.assertIn(ai_reviewer.CONFIG_FILENAME, redactor._FILES)
        custom_val = "custom-gw-nonstandard-9f8e7d6c5b"
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            cfg_path = state_dir / ai_reviewer.CONFIG_FILENAME
            cfg_path.write_text(
                json.dumps({"provider": "openai", "apiKey": custom_val}),
                encoding="utf-8",
            )
            redactor.refresh_secret_pool(state_dir)
            masked = redactor.redact_text(
                f"gateway rejected header value {custom_val} on retry",
                state_dir=state_dir,
            )
        self.assertNotIn(custom_val, masked)
        self.assertIn("[REDACTED]", masked)

    def test_readonly_actions_whitelist_and_low_risk_evaluation(self) -> None:
        added_actions = (
            "project_inspect",
            "parse_doc",
            "inspect_visual",
            "browser_list_tabs",
            "browser_read_tab",
            "chat_log_search",
        )
        for action in added_actions:
            with self.subTest(action=action):
                self.assertIn(action, ai_reviewer._READ_ONLY_ACTIONS)
                result = ai_reviewer.rule_review_action(action=action, project="demo")
                self.assertTrue(result["ok"])
                self.assertEqual(result["risk"], "low")
                self.assertFalse(result["requireDoubleConfirm"])

    def test_text_question_filter_redact_uses_extra_rules_when_state_dir_is_none(self) -> None:
        cf_val = "cfat_AbCdEfGhIjKlMnOpQrStUvWxYz123456"
        aws_val = "ASIAIOSFODNN7EXAMPLE"
        sample = f"cf={cf_val} aws={aws_val}"
        masked = text_question_filter._redact(sample, None)
        self.assertNotIn(cf_val, masked)
        self.assertNotIn(aws_val, masked)
        self.assertIn("[REDACTED]", masked)

    def test_chat_log_search_label_registered(self) -> None:
        self.assertEqual(ops_groups.ACTION_ZH.get("chat_log_search"), "搜索对话记录")

    def test_count_pending_links_handles_hash_in_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            special_dir = Path(tmp) / "state#hash"
            special_dir.mkdir()
            db_path = special_dir / "owner.sqlite3"
            conn = sqlite3.connect(str(db_path))
            try:
                conn.execute("CREATE TABLE records (kind TEXT, expiry INTEGER, data TEXT)")
                conn.execute(
                    "INSERT INTO records (kind, expiry, data) VALUES (?, ?, ?)",
                    ("pending", int(time.time()) + 300, json.dumps(["id1", "code", False])),
                )
                conn.commit()
            finally:
                conn.close()
            self.assertEqual(desktop_ui.count_pending_links(special_dir), 1)


if __name__ == "__main__":
    unittest.main()
