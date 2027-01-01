"""End-to-end execution identity across Gemini observations, control storage and HUD grouping."""
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from gemini_bridge.control_store import Store
from gemini_bridge.gembridge_ext import (
    chat_turn_store,
    gemini_chat_probe,
    host_chat_grouping,
    hub_native_ops,
    hud_org,
    turn_binding,
)
from gemini_bridge.gembridge_ext.checkpoints import CheckpointStore
from gemini_bridge.gembridge_ext import gemini_client_state as state
from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups


A, B, C = "1111222233334444", "5555666677778888", "9999aaaabbbbcccc"
CHAT = "chat_execution"


class ExecutionCards(unittest.TestCase):
    def setUp(self):
        state.reset_turn_epoch_state(clear_snapshots=True)
        self.addCleanup(state.reset_turn_epoch_state, clear_snapshots=True)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.db = self.base / "control.sqlite3"
        self.store = Store(self.db, persistent_pool=False)
        self.addCleanup(self.store.close)
        probe = patch.object(gemini_chat_probe, "get_active_gemini_chat",
                             side_effect=lambda **kw: state.get_active_snapshot(None))
        probe.start()
        self.addCleanup(probe.stop)

    def observe(self, rid=A, seq=1, status="confirmed", generating=True, tick=0, prompt="好的开始吧"):
        return state.publish_observation(
            CHAT, "Execution", "/app/" + CHAT, turn_id=rid, identity_status=status,
            dom_turn_seq=seq, tab_instance_id="tab", turn_prompt=prompt,
            is_generating=generating, now=tick,
        )

    def call(self, status="succeeded", job=None, action="read_file"):
        with self.store.tx() as db:
            key = self.store.start_tool_call(db, "i", "p", action, chat_path="/app/" + CHAT, job_id=job)
            row = self.store.tool_call(db, "i", key)
            self.assertTrue(row["card_id"])
            self.assertEqual(Store._active_context(row)["cardId"], row["card_id"])
            self.store.event(db, None, "conn", "p", action, status, "step", call_id=key)
            self.store.close_tool_call(db, row, status)
            return row["card_id"]

    def rows(self):
        with self.store.tx() as db:
            return [Store._activity_row_to_dict(r) for r in db.execute(
                "SELECT *, 'local' AS label FROM activity ORDER BY seq"
            )]

    def groups(self):
        return build_ops_groups([], self.rows(), control_db=self.db)["items"]

    def test_four_confirmed_seven_unknown_never_split(self):
        owner = self.observe()["cardId"]
        for _ in range(4):
            self.assertEqual(self.call(), owner)
        self.observe("", None, "unknown", False, 80)
        for _ in range(7):
            self.assertEqual(self.call(), owner)
        self.assertEqual([r.get("turnId") for r in self.rows()], [A] * 4 + [None] * 7)
        self.assertEqual([(g["id"], g["stepCount"]) for g in self.groups()], [(owner, 11)])

    def test_pending_confirmation_survives_changed_dom_anchor(self):
        self.observe("", 1, "pending")
        owner = self.call()
        self.observe(A, 2)
        self.assertEqual(self.call(), owner)
        self.assertEqual([r["turnId"] for r in self.rows()], [A, A])
        self.assertEqual(len(self.groups()), 1)

    def test_rid_replacement_and_transcript_batch(self):
        self.observe()
        owner = self.call()
        self.observe(B)
        self.assertEqual(self.call(), owner)
        self.assertEqual(len(self.groups()), 1)
        info = host_chat_grouping.load_chat_turn_ownership(self.base, CHAT)
        self.assertEqual(info["rid_to_card"], {A: owner, B: owner})
        self.assertTrue({A, B} <= info["barrier_rids"])
        turns = [{"rid": rid, "user": "好的开始吧", "assistant": rid} for rid in (A, B)]
        batches = host_chat_grouping.assign_turn_ownership_and_batches(self.base, CHAT, turns, ownership=info)
        self.assertEqual([t["rid"] for t in batches[owner]], [A, B])
        chat_turn_store.upsert_turns(self.base, chat_id=CHAT, turns=turns)
        chat_turn_store.sync_card_turn_members(self.base, chat_id=CHAT, memberships=batches,
                                               barrier_rids=info["barrier_rids"])
        recorded = chat_turn_store.list_turns_for_card(self.base, task_group_id=owner, chat_id=CHAT)
        self.assertEqual([r["rid"] for r in recorded], [A, B])

    def test_settlement_pause_and_long_gap(self):
        self.observe()
        owner = self.call()
        self.observe(generating=False, tick=1)
        self.observe(generating=False, tick=4)
        self.observe("", None, "unknown", False, 3601)
        self.assertEqual(self.call("failed"), owner)
        rows = self.rows()
        rows[0]["startedAt"] = "2026-01-01T00:00:00Z"
        rows[1]["startedAt"] = "2026-01-01T01:00:00Z"
        self.assertEqual(build_ops_groups([], rows, card_mappings={})["count"], 1)

    def test_same_prompt_new_submission_and_old_rid_replay(self):
        self.observe()
        first = self.call()
        self.observe("", 2, "pending")
        second = self.call()
        self.assertNotEqual(first, second)
        self.observe(B, 2)
        self.assertEqual(self.call(), second)
        self.observe(A, 1)
        self.assertEqual(self.call(), second)
        self.assertEqual({g["id"] for g in self.groups()}, {first, second})

    def test_late_job_and_permission_keep_origin(self):
        self.observe()
        first = self.call(job="job_1")
        self.observe(B, 2)
        second = self.call()
        self.assertNotEqual(first, second)
        self.assertEqual(self.call("cancelled", job="job_1", action="agent_job_cancel"), first)
        self.assertEqual(self.rows()[-1]["turnId"], A)
        self.observe(C, 3, prompt="Allow once")
        with self.store.tx() as db:
            key = self.store.start_tool_call(db, "i", "p", "permission_confirm",
                                             chat_path="/app/" + CHAT, card_id=first)
            self.assertEqual(self.store.tool_call(db, "i", key)["card_id"], first)

    def test_restart_restores_known_mapping(self):
        self.observe()
        first = self.call()
        state.reset_turn_epoch_state(clear_snapshots=True)
        self.observe()
        self.assertEqual(self.call(), first)
        self.observe("", None, "unknown")
        self.assertEqual(self.call(), first)

    def test_historical_rid_aliases_group_before_render(self):
        rows = [{"id": str(i), "chatId": CHAT, "turnId": rid, "action": "read_file",
                 "createdAt": "2026-01-01T00:00:00Z"} for i, rid in enumerate((A, B), 1)]
        aliases = {(CHAT, A): "ops_1", (CHAT, B): "ops_1"}
        self.assertEqual(build_ops_groups([], rows, card_mappings=aliases)["count"], 1)
        self.assertEqual(build_ops_groups([], rows, card_mappings={})["count"], 2)

    def test_two_native_rids_may_share_one_card(self):
        with sqlite3.connect(":memory:") as db:
            for seq, rid in enumerate((A, B), 1):
                self.assertEqual(turn_binding.register_card_seq(
                    db, chat_id=CHAT, rid=rid, seq=seq, card_id="ops_stable",
                ), "ops_stable")

    def test_cold_unknown_and_new_prompt_without_seq(self):
        self.observe()
        first = self.call()
        state.reset_turn_epoch_state(clear_snapshots=True)
        self.observe("", None, "unknown")
        self.assertEqual(self.call(), first)
        self.observe()
        self.observe("", None, "pending", prompt="另外处理这个文件")
        second = self.call()
        self.assertNotEqual(first, second)
        self.observe(B, None, prompt="另外处理这个文件")
        self.assertEqual(self.call(), second)

    def test_schema_upgrade_retains_untagged_history(self):
        path = self.base / "old.sqlite3"
        with sqlite3.connect(path) as db:
            db.executescript("""
                CREATE TABLE activity(seq INTEGER PRIMARY KEY, chat_id TEXT, turn_id TEXT, call_id TEXT,
                                      aid TEXT, job_id TEXT, started REAL, created REAL);
                CREATE TABLE active_tool_calls(instance TEXT, id TEXT, PRIMARY KEY(instance,id));
                INSERT INTO activity(seq,chat_id,turn_id) VALUES (1,'old','abc');
            """)
        db.close()
        for _ in range(2):
            store = Store(path, persistent_pool=False)
            try:
                with store.tx() as db:
                    for table in ("activity", "active_tool_calls"):
                        self.assertIn("card_id", {r[1] for r in db.execute(f"PRAGMA table_info({table})")})
                    self.assertIsNone(db.execute("SELECT card_id FROM activity WHERE seq=1").fetchone()[0])
            finally:
                store.close()

    def test_same_turn_two_cards_org_hide_archive_and_delete_isolated(self):
        with self.store.tx() as db:
            db.execute("INSERT OR REPLACE INTO connections(id,label) VALUES (?,?)", ("conn", "Gemini"))
            for card_id, summary in (("card_a", "step a"), ("card_b", "step b")):
                key = self.store.start_tool_call(
                    db, "i", "p", "apply_patch", chat_path="/app/" + CHAT, card_id=card_id,
                )
                row = self.store.tool_call(db, "i", key)
                self.store.event(
                    db, None, "conn", "p", "apply_patch", "succeeded", summary,
                    chat_id=CHAT, turn_id=A, call_id=key,
                )
                self.store.close_tool_call(db, row, "succeeded")
            db.execute("UPDATE activity SET turn_id=? WHERE chat_id=?", (A, CHAT))

        self.assertEqual(hud_org.card_org_key({"id": "card_a", "cardId": "card_a", "turnId": A}), "card_a")
        self.assertEqual(hud_org.card_org_key({"id": "card_b", "turnId": A}), "card_b")

        # Archiving card_a must not hide or archive card_b sharing the same turn_id
        hud_org.set_hud_archived(self.base, scope="card", key="card_a", archived=True)
        org = hud_org.load_hud_org(self.base)
        active, arch_cnt = hud_org.apply_hud_org(self.groups(), org)
        self.assertEqual(arch_cnt, 1)
        self.assertEqual([g["id"] for g in active], ["card_b"])
        arch_rows = self.store.activity_for_archive(archived_cards={"card_a"})
        self.assertEqual({r["cardId"] for r in arch_rows}, {"card_a"})
        per_rows, _, _ = self.store.activity_per_chat(default_turns_per_chat=1, archived_cards={"card_a"})
        self.assertIn("card_b", {r["cardId"] for r in per_rows})

        # Deleting card_a must not delete card_b rows or card_b checkpoints sharing turn_id=A
        f1 = self.base / "one.py"
        f2 = self.base / "two.py"
        f1.write_text("1\n", encoding="utf-8")
        f2.write_text("2\n", encoding="utf-8")
        cp_store = CheckpointStore(self.base / "checkpoints")
        cp1 = cp_store.capture([f1], action="apply_patch", project="p", chat_id=CHAT, turn_id=A)
        cp2 = cp_store.capture([f2], action="apply_patch", project="p", chat_id=CHAT, turn_id=A)
        self.assertTrue(cp1 and cp2)

        res = hub_native_ops._op_hud_org_delete(
            {"scope": "card", "key": "card_a", "cardId": "card_a", "checkpointIds": [cp1]},
            self.base,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["deletedActivity"], 1)
        self.assertEqual(res["deletedCheckpoints"], 1)
        self.assertEqual([r["cardId"] for r in self.rows()], ["card_b"])
        remaining_cps = {cp["id"] for cp in cp_store.list_checkpoints(limit=20)}
        self.assertNotIn(cp1, remaining_cps)
        self.assertIn(cp2, remaining_cps)
        visible_after, _ = hud_org.apply_hud_org(self.groups(), hud_org.load_hud_org(self.base))
        self.assertEqual([g["id"] for g in visible_after], ["card_b"])

    def test_activity_for_detail_card_id_uses_single_index_without_temp_btree(self):
        with self.store.tx() as db:
            db.execute("INSERT OR REPLACE INTO connections(id,label) VALUES (?,?)", ("conn", "Gemini"))
            for cid, summary in (("card_target", "step 1"), ("card_neighbor", "step 2"), ("card_target", "step 3")):
                self.store.event(
                    db, None, "conn", "p", "read_file", "succeeded", summary,
                    chat_id=CHAT, turn_id=A, card_id=cid,
                )
        traced_sql: list[str] = []
        with self.store.read_snapshot() as snap:
            snap.set_trace_callback(traced_sql.append)
            rows, win = self.store.activity_for_detail(card_id="card_target", snapshot=snap)
            snap.set_trace_callback(None)
            self.assertIsNotNone(win)
            self.assertEqual([r["summary"] for r in rows], ["step 3", "step 1"])
            self.assertEqual({r["cardId"] for r in rows}, {"card_target"})
            card_queries = [q for q in traced_sql if "WHERE a.card_id=" in q]
            self.assertEqual(len(card_queries), 1, traced_sql)
            plan_rows = snap.execute(f"EXPLAIN QUERY PLAN {card_queries[0]}").fetchall()
            plan_text = " | ".join(str(r[3]) for r in plan_rows)
            self.assertIn("idx_activity_card", plan_text)
            self.assertNotIn("TEMP B-TREE", plan_text.upper())
            self.assertNotIn("MULTI-INDEX OR", plan_text.upper())

    def test_ops_detail_no_health_probe_and_missing_card_no_full_scan(self):
        import json
        from gemini_bridge.gembridge_ext import hub_hud_ops

        (self.base / "runtime.json").write_text(
            json.dumps({"origin": "http://127.0.0.1:47645", "port": 47645, "nonce": "n1"}),
            encoding="utf-8",
        )
        with self.store.tx() as db:
            db.execute("INSERT OR REPLACE INTO connections(id,label) VALUES (?,?)", ("conn", "Gemini"))
            self.store.event(
                db, None, "conn", "p", "read_file", "succeeded", "read a.py",
                chat_id=CHAT, turn_id=A, card_id="card_only",
            )
        with patch("gemini_bridge.native_host.health", side_effect=AssertionError("ops.detail must not call health()")), \
                patch.object(Store, "activity", side_effect=AssertionError("ops.detail must not full-scan Store.activity")), \
                patch.object(hub_hud_ops, "_detail_chat_payload", return_value={}):
            found = hub_hud_ops.read_ops("ops.detail", {"groupId": "card_only", "lang": "zh-CN"}, self.base)
            self.assertIsNotNone(found["card"])
            self.assertEqual(found["card"]["id"], "card_only")
            missing = hub_hud_ops.read_ops("ops.detail", {"groupId": "card_nonexistent", "lang": "zh-CN"}, self.base)
            self.assertIsNone(missing["card"])
            self.assertEqual(missing["diffs"], [])
