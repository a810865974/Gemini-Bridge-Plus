"""Unit tests for scripts/migrate_legacy_state.py."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

_SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "migrate_legacy_state.py"
_SPEC = importlib.util.spec_from_file_location("migrate_legacy_state", _SCRIPT_PATH)
assert _SPEC and _SPEC.loader
migrate = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(migrate)


class MigrateLegacyStateTests(unittest.TestCase):
    def _seed_state(self, state_dir: Path) -> str:
        db_path = state_dir / "control.sqlite3"
        conn = sqlite3.connect(str(db_path))
        # Pre-compute the un-salted candidate ID for gwb_abc123_01 so we also test collision avoidance!
        collide_digest = hashlib.sha256(b"gwb_abc123_01").hexdigest()[:6]
        colliding_existing = f"me_{int(1797171171.25 * 1000)}_{collide_digest}"
        with conn:
            conn.execute(
                "CREATE TABLE engine_usage_records ("
                "job_id TEXT PRIMARY KEY, started_ts REAL, engine TEXT, model TEXT, status TEXT)"
            )
            conn.execute(
                "CREATE TABLE activity ("
                "seq INTEGER PRIMARY KEY, aid TEXT, action TEXT, summary TEXT, log TEXT, job_id TEXT, created REAL)"
            )
            conn.execute(
                "CREATE TABLE engine_live_prompts (job_id TEXT PRIMARY KEY, prompt TEXT)"
            )
            conn.execute(
                "CREATE TABLE active_tool_calls (instance TEXT NOT NULL, id TEXT NOT NULL, job_id TEXT, PRIMARY KEY(instance, id))"
            )
            conn.execute(
                "CREATE TABLE last_tool_calls (instance TEXT PRIMARY KEY, id TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE local_job_controls (instance TEXT, id TEXT, PRIMARY KEY(instance, id))"
            )
            conn.execute(
                "INSERT INTO engine_usage_records VALUES (?, ?, ?, ?, ?)",
                ("gwb_abc123_01", 1797171171.25, "gemini_web", "4 Neon", "completed"),
            )
            conn.execute(
                "INSERT INTO engine_usage_records VALUES (?, ?, ?, ?, ?)",
                (colliding_existing, 1797200000.0, "codex", "gpt-5", "completed"),
            )
            conn.execute(
                "INSERT INTO activity VALUES (?, ?, ?, ?, ?, ?, ?)",
                (1, "gwb_abc123_01", "mcp_hub_call", "GEMINI_WEB:submit_gemini_web_task (gwb_abc123_01)", "log gwb_abc123_01", "gwb_abc123_01", 1797171171.0),
            )
            conn.execute(
                "INSERT INTO activity VALUES (?, ?, ?, ?, ?, ?, ?)",
                (2, "aid_2", "mcp_hub_call", "分身轮询进度 (gwb_abc123_01)", None, "gwb_abc123_01", 1797171180.0),
            )
            conn.execute(
                "INSERT INTO activity VALUES (?, ?, ?, ?, ?, ?, ?)",
                (3, "aid_3", "mcp_hub_call", "mcp_hub_call · gemini_web:list_gemini_web_models", None, None, 1797171190.0),
            )
            conn.execute("INSERT INTO engine_live_prompts VALUES (?, ?)", ("gwb_abc123_01", "hello"))
            conn.execute("INSERT INTO active_tool_calls VALUES (?, ?, ?)", ("inst1", "gwb_abc123_01", "gwb_abc123_01"))
            conn.execute("INSERT INTO last_tool_calls VALUES (?, ?)", ("inst1", "gwb_abc123_01"))
            conn.execute("INSERT INTO local_job_controls VALUES (?, ?)", ("inst1", "gwb_abc123_01"))
        conn.close()

        (state_dir / "multi_engine_config.json").write_text(
            json.dumps({
                "mode": "auto",
                "allowAgyInAuto": False,
                "agyDailyModel": "old-model",
                "geminiWebEffortPolicy": "follow_web",
                "geminiWebClosedLoopReview": True,
            }),
            encoding="utf-8",
        )
        (state_dir / "multi_engine_quota_cache.json").write_text(
            json.dumps({"agy5h": 90, "allowAgyInAuto": True}),
            encoding="utf-8",
        )
        (state_dir / "hud_org.json").write_text(
            json.dumps({"archivedChats": [], "deletedChats": ["chat_1", "chat_2"]}),
            encoding="utf-8",
        )
        (state_dir / "task_progress.json").write_text(
            json.dumps({"title": "Legacy Task", "items": [{"text": "step 1", "done": True}]}),
            encoding="utf-8",
        )
        return colliding_existing

    def test_dry_run_apply_collision_and_idempotence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            colliding_existing = self._seed_state(state_dir)

            # 1. Dry-run makes zero mutations and creates no backup dir
            dry = migrate.run_migration(state_dir, dry_run=True)
            self.assertTrue(dry["dryRun"])
            self.assertEqual(dry["backupDir"], "")
            self.assertEqual(dry["sqlite"]["gwbIdsMapped"], 1)
            self.assertEqual(dry["sqlite"]["routeAActionsConverted"], 2)
            self.assertEqual(dry["sqlite"]["activityRowsRewritten"], 2)
            self.assertEqual(dry["sqlite"]["extraTableUpdates"]["active_tool_calls"], 2)
            self.assertEqual(dry["sqlite"]["extraTableUpdates"]["last_tool_calls"], 1)
            self.assertEqual(dry["sqlite"]["extraTableUpdates"]["local_job_controls"], 1)
            self.assertFalse((state_dir / "backups").exists())

            # 2. Real apply creates backup and converts everything without PK collision
            applied = migrate.run_migration(state_dir, dry_run=False)
            self.assertFalse(applied["dryRun"])
            backup_dir = Path(applied["backupDir"])
            self.assertTrue((backup_dir / "control.sqlite3").exists())
            self.assertTrue((backup_dir / "multi_engine_config.json").exists())
            self.assertTrue((backup_dir / "multi_engine_quota_cache.json").exists())

            conn = sqlite3.connect(str(state_dir / "control.sqlite3"))
            try:
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 1)
                usage_ids = [r[0] for r in conn.execute("SELECT job_id FROM engine_usage_records ORDER BY job_id")]
                self.assertEqual(len(usage_ids), 2)
                self.assertIn(colliding_existing, usage_ids)
                mapped_id = [jid for jid in usage_ids if jid != colliding_existing][0]
                self.assertTrue(mapped_id.startswith("me_"))

                acts = conn.execute("SELECT seq, aid, action, summary, log, job_id FROM activity ORDER BY seq").fetchall()
                self.assertEqual(acts[0][1], mapped_id)
                self.assertEqual(acts[0][2], "agent_consult")
                self.assertIn(mapped_id, acts[0][3])
                self.assertIn(mapped_id, acts[0][4])
                self.assertEqual(acts[0][5], mapped_id)
                self.assertEqual(acts[1][2], "agent_job_status")
                self.assertIn(mapped_id, acts[1][3])
                self.assertEqual(acts[1][5], mapped_id)
                self.assertEqual(acts[2][2], "mcp_hub_call")

                self.assertEqual([r[0] for r in conn.execute("SELECT job_id FROM engine_live_prompts")], [mapped_id])
                self.assertEqual(conn.execute("SELECT id, job_id FROM active_tool_calls").fetchall(), [(mapped_id, mapped_id)])
                self.assertEqual(conn.execute("SELECT id FROM last_tool_calls").fetchall(), [(mapped_id,)])
                self.assertEqual(conn.execute("SELECT id FROM local_job_controls").fetchall(), [(mapped_id,)])
            finally:
                conn.close()

            cfg = json.loads((state_dir / "multi_engine_config.json").read_text(encoding="utf-8"))
            self.assertIs(cfg["agyEnabled"], False)
            self.assertNotIn("allowAgyInAuto", cfg)
            self.assertNotIn("agyDailyModel", cfg)
            self.assertEqual(cfg["geminiWebEffortPolicy"], "auto")
            self.assertEqual(cfg["geminiWebClosedLoopReview"], "smart")

            qc = json.loads((state_dir / "multi_engine_quota_cache.json").read_text(encoding="utf-8"))
            self.assertNotIn("allowAgyInAuto", qc)
            self.assertEqual(qc["agy5h"], 90)

            ho = json.loads((state_dir / "hud_org.json").read_text(encoding="utf-8"))
            self.assertIsInstance(ho["deletedChats"], dict)
            self.assertEqual(set(ho["deletedChats"].keys()), {"chat_1", "chat_2"})

            tp = json.loads((state_dir / "task_progress.json").read_text(encoding="utf-8"))
            self.assertIsInstance(tp["tasks"], list)
            self.assertEqual(len(tp["tasks"]), 1)
            self.assertEqual(tp["tasks"][0]["id"], tp["activeTaskId"])
            self.assertEqual(tp["tasks"][0]["title"], "Legacy Task")
            self.assertEqual(tp["tasks"][0]["status"], "completed")
            self.assertEqual(tp["tasks"][0]["todos"][0]["content"], "step 1")
            self.assertEqual(tp["tasks"][0]["todos"][0]["status"], "completed")

            # 3. Second run is completely idempotent (0 changes, no new backup)
            second = migrate.run_migration(state_dir, dry_run=False)
            self.assertEqual(second["totalChanges"], 0)
            self.assertEqual(second["backupDir"], "")


if __name__ == "__main__":
    unittest.main()
