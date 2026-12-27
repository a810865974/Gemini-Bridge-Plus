"""Tests for unique (chat_id, rid) jobs, hydration errors, ops_groups turn_cards, and recent-10 gating."""
from __future__ import annotations

import asyncio
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from gemini_bridge.gembridge_ext import (
    chat_dom_extract,
    chat_sync_scheduler as scheduler,
    chat_sync_store as store,
    chat_transcripts as transcripts,
    chat_turn_jobs as turn_jobs,
    gemini_client_state,
    host_chat_sync,
    hub_chat_ops,
    hub_hud_ops,
    hud_ai_summary,
    ops_groups,
    turn_binding,
)
from gemini_bridge.gembridge_ext.multi_engine.config import save_multi_engine_config


class ChatNativeJobsTests(unittest.TestCase):
    def test_pure_chat_and_late_tool_share_single_rid_job_without_double_queueing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_single_job"
            rid = "dddd000000000001"
            save_multi_engine_config(base, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})
            with closing(sqlite3.connect(base / "control.sqlite3")) as conn:
                conn.executescript("""
                    CREATE TABLE activity(seq INTEGER PRIMARY KEY, chat_id TEXT, turn_id TEXT, turn_prompt TEXT, action TEXT);
                    CREATE TABLE active_tool_calls(turn_id TEXT);
                """)
                turn_binding.ensure_tables(conn)
                conn.commit()

            with patch.object(scheduler, "_wake"):
                # 1. Pure chat settles first -> queued under (cid, rid) with empty card_id.
                scheduler.enqueue_card_sync(base, chat_id=cid, target_turn_id=rid, settled=True)
                self.assertEqual(len(turn_jobs.read_turn_jobs(base, cid)), 1)

                # 2. Late tool activity arrives for the exact same RID -> maps to ops_42.
                with closing(sqlite3.connect(base / "control.sqlite3")) as conn:
                    turn_binding.register_card_seq(conn, chat_id=cid, rid=rid, seq=42)
                    conn.commit()
                scheduler.enqueue_card_sync(base, chat_id=cid, card_id="ops_42", target_turn_id=rid)

            # Still a single job row in turn_sync_jobs, bound to ops_42; zero duplicate rows in card_sync.
            jobs = turn_jobs.read_turn_jobs(base, cid)
            self.assertEqual(len(jobs), 1)
            self.assertEqual((jobs[0]["rid"], jobs[0]["card_id"], jobs[0]["status"]), (rid, "ops_42", "queued"))
            self.assertEqual(store.get_card_sync_state(base, cid, "ops_42")["status"], "queued")
            self.assertEqual(store.get_card_sync_state(base, cid, f"turn:{rid}")["status"], "queued")

            # 3. Also test late tool binding AFTER pure chat already finished 'done'.
            rid_done = "dddd000000000002"
            with patch.object(scheduler, "_wake"):
                scheduler.enqueue_card_sync(base, chat_id=cid, target_turn_id=rid_done, settled=True)
            with patch.object(
                scheduler, "_collect",
                side_effect=lambda *_: transcripts.upsert_turns(
                    base, chat_id=cid,
                    turns=[{"rid": rid_done, "user_text": "early", "assistant_text": "reply"}],
                ),
            ):
                # Claim and finish the second job after finishing first.
                transcripts.upsert_turns(base, chat_id=cid, turns=[{"rid": rid, "user_text": "q1", "assistant_text": "a1"}])
                scheduler.run_due_once(base)
            self.assertEqual(turn_jobs.get_turn_job(base, cid, rid_done)["status"], "done")
            with closing(sqlite3.connect(base / "control.sqlite3")) as conn:
                turn_binding.register_card_seq(conn, chat_id=cid, rid=rid_done, seq=50)
                conn.commit()
            with patch.object(scheduler, "_wake"):
                scheduler.enqueue_card_sync(base, chat_id=cid, target_turn_id=rid_done)
            # Late tool card immediately sees 'done' and its persisted turn without re-queueing!
            self.assertEqual(store.get_card_sync_state(base, cid, "ops_50")["status"], "done")
            self.assertEqual(
                [t["rid"] for t in transcripts.list_turns_for_card(base, task_group_id="ops_50", chat_id=cid)],
                [rid_done],
            )

    def test_page_not_hydrated_is_reported_as_distinct_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_hydrate_err"
            rid = "eeee000000000001"
            save_multi_engine_config(base, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})
            sess = AsyncMock()
            sess.eval.return_value = {"url": f"https://gemini.google.com/u/0/app/{cid}", "turns": [], "hydrated": False}
            with (
                patch.object(chat_dom_extract.asyncio, "sleep", AsyncMock()),
                patch.object(host_chat_sync, "_try_collect_live_tab", AsyncMock(return_value=None)),
                patch.object(host_chat_sync, "create_tab", AsyncMock(return_value={"id": "t", "webSocketDebuggerUrl": "ws"})),
                patch.object(host_chat_sync, "close_tab", AsyncMock()),
                patch.object(host_chat_sync, "CdpSession", return_value=sess),
            ):
                res = asyncio.run(host_chat_sync.sync_host_chat_once(
                    base, chat_id=cid, targeted=True, timeout_s=1.0,
                    jobs=[{"card_id": "ops_1", "target_turn_id": rid}],
                ))
            self.assertFalse(res["ok"])
            self.assertEqual(res["reason"], "page_not_hydrated")

    def test_hub_chat_ops_enforces_recent_10_card_gate_on_both_catch_up_and_load_older(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_gate11"
            save_multi_engine_config(base, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})
            with closing(sqlite3.connect(base / "control.sqlite3")) as conn:
                conn.executescript("""
                    CREATE TABLE activity (seq INTEGER PRIMARY KEY, chat_id TEXT, turn_id TEXT, turn_prompt TEXT, action TEXT);
                    CREATE TABLE active_tool_calls (turn_id TEXT);
                """)
                turn_binding.ensure_tables(conn)
                for i in range(1, 12):  # 11 completed cards: ops_10 (11th oldest) .. ops_110 (newest)
                    rid = f"ffff0000000000{i:02x}"
                    conn.execute("INSERT INTO activity VALUES (?, ?, ?, ?, 'read_file')", (i * 10, cid, rid, f"q{i}"))
                    turn_binding.register_card_seq(conn, chat_id=cid, rid=rid, seq=i * 10)
                conn.commit()
            # Card #11 (oldest, ops_10) is outside recent 10; Card #10 (2nd oldest, ops_20) is inside recent 10.
            store.set_card_has_more_history(base, cid, "ops_10", True)
            store.set_card_has_more_history(base, cid, "ops_20", True)
            card_11 = {"id": "ops_10", "chatId": cid, "isActive": False}
            card_10 = {"id": "ops_20", "chatId": cid, "isActive": False}

            hub_chat_ops._annotate_chat_catch_up(base, [card_11, card_10])
            self.assertFalse(card_11.get("chatCanCatchUp"))
            self.assertNotIn("chatSyncState", card_11)
            self.assertTrue(card_10["chatSyncState"]["hasMoreHistory"])

            with patch.object(scheduler, "enqueue_card_sync") as mock_enq:
                # 11th card rejected for BOTH catchUp and loadOlder.
                hub_chat_ops._handle_detail_chat_action(base, card_11, {"catchUp": True})
                hub_chat_ops._handle_detail_chat_action(base, card_11, {"loadOlder": True})
                mock_enq.assert_not_called()

                # 10th card allowed for BOTH catchUp and loadOlder.
                hub_chat_ops._handle_detail_chat_action(base, card_10, {"catchUp": True})
                hub_chat_ops._handle_detail_chat_action(base, card_10, {"loadOlder": True})
                self.assertEqual(mock_enq.call_count, 2)
                mock_enq.assert_any_call(base, chat_id=cid, card_id="ops_20", manual=True)
                mock_enq.assert_any_call(base, chat_id=cid, card_id="ops_20", manual=True, load_older=True)

    def test_ops_groups_prefers_persisted_turn_cards_and_falls_back_for_legacy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = Path(tmp) / "control.sqlite3"
            rid = "9999000000000001"
            with closing(sqlite3.connect(ctrl)) as conn:
                turn_binding.ensure_tables(conn)
                turn_binding.register_card_seq(conn, chat_id="chat_tc", rid=rid, seq=16009)
                conn.commit()
            recent = [
                {
                    "id": "16009", "action": "project_inspect", "status": "succeeded",
                    "chatId": "chat_tc", "turnId": rid, "turnPrompt": "check",
                    "startedAt": "2026-12-27T07:17:05.050Z", "createdAt": "2026-12-27T07:17:05.100Z",
                },
                {
                    "id": "16010", "action": "project_inspect", "status": "succeeded",
                    "chatId": "chat_tc", "turnId": rid, "turnPrompt": "check",
                    "startedAt": "2026-12-27T07:17:05.010Z", "createdAt": "2026-12-27T07:17:05.150Z",
                },
            ]
            # Persisted turn_cards mapping locks card ID to ops_16009 regardless of startedAt order.
            res = ops_groups.build_ops_groups([], recent, control_db=ctrl)
            self.assertEqual(res["items"][0]["id"], "ops_16009")
            self.assertEqual([s["id"] for s in res["items"][0]["steps"]], ["16010", "16009"])

            # Legacy data without turn_cards naturally falls back to first visible step seq.
            legacy_res = ops_groups.build_ops_groups([], [{
                "id": "55", "action": "read_file", "status": "succeeded",
                "chatId": "chat_legacy", "turnId": "legacy_tid", "createdAt": "2026-12-27T07:17:05.000Z",
            }])
            self.assertEqual(legacy_res["items"][0]["id"], "ops_55")

    def test_load_older_error_cleared_and_superseded_by_newer_turn_job(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_older_err"
            rid = "aaaa000000000011"
            with store._write(base) as conn:
                store._save(
                    conn, cid, "ops_30", "error", 100.0,
                    target=rid, reason="retry_exhausted:load_older_timeout", has_more=True, load_older=False,
                )
            # Direct merge precedence rules: syncing/queued turn job and higher-revision turn job win.
            card_err = {"status": "error", "reason": "retry_exhausted:load_older_timeout", "revision": 10, "has_more_history": 1, "load_older": 0}
            self.assertEqual(
                store._merge_card_and_turn_state(card_err, {"status": "syncing", "rid": rid, "revision": 5}, cid, "ops_30")["status"],
                "syncing",
            )
            self.assertEqual(
                store._merge_card_and_turn_state(card_err, {"status": "done", "rid": rid, "revision": 11}, cid, "ops_30")["status"],
                "done",
            )
            self.assertEqual(
                store._merge_card_and_turn_state(card_err, {"status": "done", "rid": rid, "revision": 10}, cid, "ops_30")["status"],
                "error",
            )

            # Queueing a manual catch-up clears the stale load_older error while keeping has_more_history.
            store.queue_card(base, cid, "ops_30", rid, manual=True)
            state = store.get_card_sync_state(base, cid, "ops_30")
            self.assertEqual(state["status"], "queued")
            self.assertEqual(state["has_more_history"], 1)

    def test_mid_sync_late_binding_preserves_missing_attachments_as_partial(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_late_att"
            rid = "bbbb000000000022"
            rid2 = "bbbb000000000023"
            save_multi_engine_config(base, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})

            # 1. _save_attachments indexes missing attachments by BOTH turn_display_card and native 16-hex rid.
            turn = {
                "rid": rid, "task_group_id": "ops_77",
                "raw_media": [{"src": "https://img/missing.png"}], "user_text": "u", "assistant_text": "a",
            }
            async def _run_save():
                deadline = asyncio.get_running_loop().time() + 10.0
                return await host_chat_sync._save_attachments(
                    base, cid, "Title", [turn], AsyncMock(), False, 9223, f"https://gemini.google.com/app/{cid}",
                    deadline, {f"turn:{rid}": ""},
                )
            with patch.object(host_chat_sync, "materialize_turn_media", AsyncMock()):
                att_map = asyncio.run(_run_save())
            self.assertEqual(att_map["ops_77"], f"images=1:{rid[:12]}")
            self.assertEqual(att_map[rid], f"images=1:{rid[:12]}")

            # 2. Mid-sync upgrade from turn:<rid> to ops_77 preserves missing attachment as partial via rid fallback.
            with patch.object(scheduler, "_wake"):
                scheduler.enqueue_card_sync(base, chat_id=cid, target_turn_id=rid, settled=True)
            def _collect_mid_upgrade(*_):
                transcripts.upsert_turns(
                    base, chat_id=cid,
                    turns=[{"rid": rid, "task_group_id": "ops_77", "user_text": "u", "assistant_text": "a"}],
                )
                return {"ok": True, "attachments": {"ops_77": f"images=1:{rid[:12]}", rid: f"images=1:{rid[:12]}"}}
            with patch.object(scheduler, "_collect", side_effect=_collect_mid_upgrade):
                self.assertEqual(scheduler.run_due_once(base), 1)
            job_after = turn_jobs.get_turn_job(base, cid, rid)
            self.assertEqual(job_after["status"], "partial")
            self.assertEqual(job_after["pending_attachments"], f"images=1:{rid[:12]}")

            # 3. mark_turn_partial while status == 'syncing' preserves merged pending_attachments on row.
            turn_jobs.queue_turn_job(base, cid, rid2, settled=True)
            leased = store.claim_batch(base, 9_999_999_999.0, lambda *_: "")
            self.assertEqual(len(leased), 1)
            self.assertTrue(turn_jobs.mark_turn_partial(base, cid, rid2, f"canvas:{rid2[:12]}"))
            mid = turn_jobs.get_turn_job(base, cid, rid2)
            self.assertEqual(mid["status"], "syncing")
            self.assertEqual(mid["pending_attachments"], f"canvas:{rid2[:12]}")
            transcripts.upsert_turns(base, chat_id=cid, turns=[{"rid": rid2, "user_text": "u2", "assistant_text": "a2"}])
            self.assertTrue(turn_jobs.finish_turn_job(base, leased[0], missing=None))
            self.assertEqual(turn_jobs.get_turn_job(base, cid, rid2)["status"], "partial")
            self.assertEqual(turn_jobs.get_turn_job(base, cid, rid2)["pending_attachments"], f"canvas:{rid2[:12]}")

    def test_hub_hud_ops_and_hud_ai_summary_pass_control_db_to_build_ops_groups(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            expected_ctrl = base / "control.sqlite3"
            seen: list[Path | None] = []

            def fake_groups(*_args, **kwargs):
                seen.append(kwargs.get("control_db"))
                return {"items": []}

            def fake_act(*_a, **_kw):
                return [], []

            hub_hud_ops.read_ops(
                "ops.groups", {}, base,
                ops_activity_fn=fake_act, build_ops_groups_fn=fake_groups,
                load_hud_org_fn=lambda _: {}, hud_cards_fn=lambda *_a, **_kw: {"items": []},
            )
            hub_hud_ops.read_ops(
                "hud.archive.list", {}, base,
                ops_activity_fn=fake_act, build_ops_groups_fn=fake_groups,
                load_hud_org_fn=lambda _: {"archivedCards": ["ops_1"], "archivedChats": []},
                build_unified_timeline_fn=lambda *_a, **_kw: {"items": []},
                apply_hud_org_fn=lambda items, *_a, **_kw: (items, []),
            )
            hub_hud_ops.read_ops(
                "ops.detail", {"groupId": "ops_1"}, base,
                ops_activity_fn=fake_act, build_ops_groups_fn=fake_groups,
                load_hud_org_fn=lambda _: {}, apply_hud_org_fn=lambda items, *_a, **_kw: (items, []),
            )
            mgr = MagicMock()
            mgr.list_jobs.return_value = []
            with (
                patch.object(hud_ai_summary, "get_multi_engine_manager", return_value=mgr),
                patch.object(hud_ai_summary, "build_ops_groups", side_effect=fake_groups),
                patch.object(hud_ai_summary, "build_unified_timeline", return_value={"items": []}),
            ):
                hud_ai_summary._hud_ai_cards(base, "zh-CN")
            self.assertEqual(seen, [expected_ctrl, expected_ctrl, expected_ctrl, expected_ctrl])

    def test_late_binding_done_job_respects_control_and_card_sync_barriers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_barriers"
            r_ctrl = "cccc000000000001"
            r_sync = "cccc000000000002"
            r_pure = "cccc000000000003"
            r_target = "cccc000000000004"
            transcripts.upsert_turns(
                base, chat_id=cid,
                turns=[
                    {"rid": r_ctrl, "user_text": "t1", "assistant_text": "a1", "created_ts": 10.0},
                    {"rid": r_sync, "user_text": "t2", "assistant_text": "a2", "created_ts": 20.0},
                    {"rid": r_pure, "user_text": "t3", "assistant_text": "a3", "created_ts": 30.0},
                    {"rid": r_target, "user_text": "t4", "assistant_text": "a4", "created_ts": 40.0},
                ],
            )
            with closing(sqlite3.connect(base / "control.sqlite3")) as conn:
                turn_binding.ensure_tables(conn)
                turn_binding.register_card_seq(conn, chat_id=cid, rid=r_ctrl, seq=10)
                conn.commit()
            with store._write(base) as conn:
                store._save(conn, cid, "ops_20", "error", 50.0, target=r_sync, reason="timeout")
                turn_jobs._save_job(conn, cid, r_target, "done", 60.0, card_id="")
            # Late-binding r_target to ops_90 stops at r_sync (card_sync barrier) and never swallows r_sync or r_ctrl.
            turn_jobs.queue_turn_job(base, cid, r_target, card_id="ops_90")
            self.assertEqual(
                [t["rid"] for t in transcripts.list_turns_for_card(base, task_group_id="ops_90", chat_id=cid)],
                [r_pure, r_target],
            )

            # Remove card_sync barrier and bind a second done target -> must still stop at control.sqlite3 barrier r_ctrl.
            r_target2 = "cccc000000000005"
            transcripts.upsert_turns(
                base, chat_id=cid,
                turns=[{"rid": r_target2, "user_text": "t5", "assistant_text": "a5", "created_ts": 15.0}],
            )
            with store._write(base) as conn:
                conn.execute("DELETE FROM card_sync WHERE chat_id=?", (cid,))
                turn_jobs._save_job(conn, cid, r_target2, "done", 70.0, card_id="")
            turn_jobs.queue_turn_job(base, cid, r_target2, card_id="ops_15")
            self.assertEqual(
                [t["rid"] for t in transcripts.list_turns_for_card(base, task_group_id="ops_15", chat_id=cid)],
                [r_target2],
            )

    def test_enqueue_card_sync_ignores_unconfirmed_snapshot_turn_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_snap_guard"
            rid = "dddd000000000099"
            save_multi_engine_config(base, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})
            with closing(sqlite3.connect(base / "control.sqlite3")) as conn:
                conn.executescript("""
                    CREATE TABLE activity(seq INTEGER PRIMARY KEY, chat_id TEXT, turn_id TEXT, turn_prompt TEXT, action TEXT);
                    CREATE TABLE active_tool_calls(turn_id TEXT);
                """)
                conn.execute(
                    "INSERT INTO activity(seq, chat_id, turn_id, turn_prompt, action) VALUES (10, ?, ?, 'old', 'read_file')",
                    (cid, "dddd000000000010"),
                )
                conn.commit()
            with patch.object(scheduler, "_wake") as mock_wake:
                for status in ("unknown", "pending", ""):
                    with patch.object(
                        gemini_client_state, "get_chat_snapshot",
                        return_value={"chatId": cid, "turnId": rid, "identityStatus": status},
                    ):
                        self.assertFalse(scheduler.enqueue_card_sync(base, chat_id=cid, settled=True))
                mock_wake.assert_not_called()
                self.assertEqual(turn_jobs.read_turn_jobs(base, cid), [])

                with patch.object(
                    gemini_client_state, "get_chat_snapshot",
                    return_value={"chatId": cid, "turnId": rid, "identityStatus": "confirmed"},
                ):
                    scheduler.enqueue_card_sync(base, chat_id=cid, settled=True)
                self.assertEqual(len(turn_jobs.read_turn_jobs(base, cid)), 1)

    def test_late_bind_on_partial_turn_attaches_recorded_turn_to_tool_card(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_partial_bind"
            rid = "dddd000000000088"
            save_multi_engine_config(base, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})
            transcripts.upsert_turns(base, chat_id=cid, turns=[{"rid": rid, "user_text": "u", "assistant_text": "a"}])
            turn_jobs.queue_turn_job(base, cid, rid, settled=True)
            turn_jobs.mark_turn_partial(base, cid, rid, "images=1:tag_p")
            self.assertEqual(turn_jobs.get_turn_job(base, cid, rid)["status"], "partial")
            turn_jobs.queue_turn_job(base, cid, rid, card_id="ops_88", manual=False)
            self.assertEqual(
                [t["rid"] for t in transcripts.list_turns_for_card(base, task_group_id="ops_88", chat_id=cid)],
                [rid],
            )

    def test_recorded_turn_requires_exact_rid_for_native_16hex(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_rec_strict"
            rid = "eeee000000000088"
            transcripts.upsert_turns(
                base, chat_id=cid, task_group_id="ops_10",
                turns=[{"turn_id": "legacy_turn@1", "user_text": "u", "assistant_text": "a"}],
            )
            with store._write(base) as conn:
                conn.execute(
                    "INSERT INTO chat_turns(chat_id, task_group_id, turn_id, rid, turn_hash, user_text, assistant_text, created_ts) "
                    "VALUES (?, 'ops_10', ?, '', 'h_no_rid', 'u2', 'a2', 200.0)",
                    (cid, rid),
                )
                self.assertFalse(turn_jobs._recorded_turn(conn, cid, rid, "ops_10"))
                self.assertTrue(turn_jobs._recorded_turn(conn, cid, "legacy_turn@1", "ops_10"))
                conn.execute("UPDATE chat_turns SET rid=? WHERE turn_hash='h_no_rid'", (rid,))
                self.assertTrue(turn_jobs._recorded_turn(conn, cid, rid, "ops_10"))

    def test_batched_collection_settles_visible_rid_while_only_missing_or_streaming_rid_retries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_partial_batch"
            url = f"https://gemini.google.com/u/0/app/{cid}"
            rid_missing = "aaaa000000000101"
            rid_stream = "aaaa000000000102"
            rid_ok = "aaaa000000000103"
            save_multi_engine_config(base, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})
            with patch.object(scheduler, "_wake"):
                scheduler.enqueue_card_sync(base, chat_id=cid, target_turn_id=rid_missing, settled=True)
                scheduler.enqueue_card_sync(base, chat_id=cid, target_turn_id=rid_stream, settled=True)
                scheduler.enqueue_card_sync(base, chat_id=cid, target_turn_id=rid_ok, settled=True)

            sess = AsyncMock()
            sess.eval.return_value = {
                "url": url, "title": "PartialBatch", "hydrated": True, "at_top": True,
                "turns": [
                    {"rid": rid_stream, "user_text": "qs", "assistant_text": "partial", "turn_status": "streaming", "responseIndex": 0},
                    {"rid": rid_ok, "user_text": "qok", "assistant_text": "done reply", "turn_status": "settled", "responseIndex": 1},
                ],
            }
            with (
                patch.object(chat_dom_extract.asyncio, "sleep", AsyncMock()),
                patch.object(host_chat_sync, "_try_collect_live_tab", AsyncMock(return_value=None)),
                patch.object(host_chat_sync, "create_tab", AsyncMock(return_value={"id": "t", "webSocketDebuggerUrl": "ws"})),
                patch.object(host_chat_sync, "close_tab", AsyncMock()),
                patch.object(host_chat_sync, "CdpSession", return_value=sess),
                patch.object(host_chat_sync, "_trigger_chat_summary_async"),
                patch.object(host_chat_sync.collect, "_FIRST_RENDER_TIMEOUT_SEC", 0.05),
            ):
                self.assertEqual(scheduler.run_due_once(base), 3)

            j_ok = turn_jobs.get_turn_job(base, cid, rid_ok)
            j_miss = turn_jobs.get_turn_job(base, cid, rid_missing)
            j_stream = turn_jobs.get_turn_job(base, cid, rid_stream)
            self.assertEqual(j_ok["status"], "done")
            self.assertEqual((j_miss["status"], j_miss["reason"]), ("retrying", "target_rid_not_visible"))
            self.assertEqual((j_stream["status"], j_stream["reason"]), ("retrying", "turn_still_streaming"))

    def test_atomic_late_bind_attaches_card_inside_finish_and_can_skip_and_rejects_owner_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_atomic_bind"
            rid_mid = "bbbb000000000201"
            rid_skip = "bbbb000000000202"
            rid_conflict = "bbbb000000000203"
            save_multi_engine_config(base, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})

            # 1. Mid-sync late-bound ops_95 gets task_group_id + card_turn_members inside finish_turn_job.
            turn_jobs.queue_turn_job(base, cid, rid_mid, settled=True)
            leased = store.claim_batch(base, 9_999_999_999.0, lambda *_: "")
            self.assertEqual(len(leased), 1)
            transcripts.upsert_turns(base, chat_id=cid, turns=[{"rid": rid_mid, "user_text": "u1", "assistant_text": "a1"}])
            turn_jobs.queue_turn_job(base, cid, rid_mid, card_id="ops_95")
            self.assertTrue(turn_jobs.finish_turn_job(base, leased[0]))
            self.assertEqual(turn_jobs.get_turn_job(base, cid, rid_mid)["status"], "done")
            turns_95 = transcripts.list_turns_for_card(base, task_group_id="ops_95", chat_id=cid)
            self.assertEqual([(t["rid"], t["task_group_id"]) for t in turns_95], [(rid_mid, "ops_95")])

            # 2. claim_turn_job_row can_skip attaches recorded pure-chat RID to ops_96 before marking done.
            transcripts.upsert_turns(base, chat_id=cid, turns=[{"rid": rid_skip, "user_text": "u2", "assistant_text": "a2"}])
            turn_jobs.queue_turn_job(base, cid, rid_skip, card_id="ops_96")
            self.assertEqual(store.claim_batch(base, 9_999_999_999.0, lambda *_: ""), [])
            self.assertEqual(turn_jobs.get_turn_job(base, cid, rid_skip)["status"], "done")
            turns_96 = transcripts.list_turns_for_card(base, task_group_id="ops_96", chat_id=cid)
            self.assertEqual([(t["rid"], t["task_group_id"]) for t in turns_96], [(rid_skip, "ops_96")])

            # 3. Conflict: row already owned by ops_55 -> neither can_skip nor finish_turn_job marks ops_97 done.
            transcripts.upsert_turns(
                base, chat_id=cid,
                turns=[{"rid": rid_conflict, "task_group_id": "ops_55", "user_text": "u3", "assistant_text": "a3"}],
            )
            turn_jobs.queue_turn_job(base, cid, rid_conflict, card_id="ops_97")
            leased_c = store.claim_batch(base, 9_999_999_999.0, lambda *_: "")
            self.assertEqual(len(leased_c), 1)
            self.assertTrue(turn_jobs.finish_turn_job(base, leased_c[0], retry_delays=()))
            j_conf = turn_jobs.get_turn_job(base, cid, rid_conflict)
            self.assertEqual(j_conf["status"], "error")
            self.assertIn("card_attach_conflict", j_conf["reason"])

    def test_late_bind_done_job_handles_attach_conflict_and_missing_body(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_late_done_conflict"
            rid_pure_conflict = "cccc000000000301"
            rid_owned_conflict = "cccc000000000302"
            rid_missing = "cccc000000000303"

            # 1. Pure-chat 'done' job late-bound to ops_97 when row is already owned by ops_55 -> error(card_attach_conflict).
            transcripts.upsert_turns(
                base, chat_id=cid,
                turns=[{"rid": rid_pure_conflict, "task_group_id": "ops_55", "user_text": "u1", "assistant_text": "a1"}],
            )
            with store._write(base) as conn:
                turn_jobs._save_job(conn, cid, rid_pure_conflict, "done", 10.0, card_id="")
            turn_jobs.queue_turn_job(base, cid, rid_pure_conflict, card_id="ops_97", manual=False)
            j1 = turn_jobs.get_turn_job(base, cid, rid_pure_conflict)
            self.assertEqual((j1["status"], j1["reason"], j1["card_id"]), ("error", "card_attach_conflict", "ops_97"))

            # 2. Tool-owned 'done' job (ops_55) late-bound to another card (ops_98) -> preserves ops_55 and marks ops_98 conflict.
            transcripts.upsert_turns(
                base, chat_id=cid,
                turns=[{"rid": rid_owned_conflict, "task_group_id": "ops_55", "user_text": "u2", "assistant_text": "a2"}],
            )
            with store._write(base) as conn:
                turn_jobs._save_job(conn, cid, rid_owned_conflict, "done", 20.0, card_id="ops_55")
                store._save(conn, cid, "ops_98", "queued", 20.0, target=rid_owned_conflict)
            turn_jobs.queue_turn_job(base, cid, rid_owned_conflict, card_id="ops_98", manual=False)
            j2 = turn_jobs.get_turn_job(base, cid, rid_owned_conflict)
            self.assertEqual((j2["status"], j2["card_id"]), ("done", "ops_55"))
            with closing(sqlite3.connect(base / "chat_transcripts.sqlite3")) as conn:
                c98 = conn.execute("SELECT status, reason FROM card_sync WHERE chat_id=? AND card_id='ops_98'", (cid,)).fetchone()
            self.assertEqual(c98, ("error", "card_attach_conflict"))

            # 3. 'done' job whose chat_turns row is missing -> late-binding re-queues with merged card_id.
            with store._write(base) as conn:
                turn_jobs._save_job(conn, cid, rid_missing, "done", 30.0, card_id="")
            turn_jobs.queue_turn_job(base, cid, rid_missing, card_id="ops_99", manual=False)
            j3 = turn_jobs.get_turn_job(base, cid, rid_missing)
            self.assertEqual((j3["status"], j3["card_id"]), ("queued", "ops_99"))

    def test_late_bind_conflict_persists_new_card_sync_and_protects_syncing_or_other_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_conflict_guard"
            rid_a = "cccc000000000401"
            rid_other = "cccc000000000402"
            transcripts.upsert_turns(
                base, chat_id=cid,
                turns=[{"rid": rid_a, "task_group_id": "ops_55", "user_text": "u1", "assistant_text": "a1"}],
            )
            with store._write(base) as conn:
                turn_jobs._save_job(conn, cid, rid_a, "done", 10.0, card_id="ops_55")
                store._save(conn, cid, "ops_102", "syncing", 15.0, target=rid_a, token="tok_sync")
                store._save(conn, cid, "ops_103", "queued", 15.0, target=rid_other)
                store._save(conn, cid, "ops_104", "queued", 15.0, target="")

            # 1. Card B (ops_101) has no card_sync row -> inserts independent conflict error row.
            turn_jobs.queue_turn_job(base, cid, rid_a, card_id="ops_101", manual=False)
            # 2. Card C (ops_102) is currently syncing -> MUST NOT be overwritten.
            turn_jobs.queue_turn_job(base, cid, rid_a, card_id="ops_102", manual=False)
            # 3. Card D (ops_103) targets another RID -> MUST NOT be overwritten.
            turn_jobs.queue_turn_job(base, cid, rid_a, card_id="ops_103", manual=False)
            # 4. Card E (ops_104) has empty target_turn_id and is not syncing -> updated to conflict.
            turn_jobs.queue_turn_job(base, cid, rid_a, card_id="ops_104", manual=False)

            # Original owner ops_55 in turn_sync_jobs stays completely intact.
            ja = turn_jobs.get_turn_job(base, cid, rid_a)
            self.assertEqual((ja["status"], ja["card_id"]), ("done", "ops_55"))
            with closing(sqlite3.connect(base / "chat_transcripts.sqlite3")) as conn:
                rows = {
                    r[0]: (r[1], r[2], r[3])
                    for r in conn.execute(
                        "SELECT card_id, status, reason, target_turn_id FROM card_sync WHERE chat_id=?", (cid,)
                    ).fetchall()
                }
            self.assertEqual(rows["ops_101"], ("error", "card_attach_conflict", rid_a))
            self.assertEqual(rows["ops_102"], ("syncing", "", rid_a))
            self.assertEqual(rows["ops_103"], ("queued", "", rid_other))
            self.assertEqual(rows["ops_104"], ("error", "card_attach_conflict", rid_a))

    def test_conflict_card_status_not_masked_by_original_owner_done_job(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_conflict_read"
            rid_r = "cccc000000000501"
            transcripts.upsert_turns(
                base, chat_id=cid,
                turns=[{"rid": rid_r, "task_group_id": "ops_55", "user_text": "u1", "assistant_text": "a1"}],
            )
            with store._write(base) as conn:
                turn_jobs._save_job(conn, cid, rid_r, "done", 10.0, card_id="ops_55")
            with closing(sqlite3.connect(base / "control.sqlite3")) as conn:
                conn.execute("CREATE TABLE activity (seq INTEGER PRIMARY KEY, action TEXT, chat_id TEXT, turn_id TEXT)")
                conn.execute("INSERT INTO activity VALUES (105, 'edit_file', ?, ?)", (cid, rid_r))
                conn.commit()

            turn_jobs.queue_turn_job(base, cid, rid_r, card_id="ops_105", manual=False)

            state_b = store.get_card_sync_state(base, cid, "ops_105")
            self.assertEqual((state_b["status"], state_b["reason"]), ("error", "card_attach_conflict"))
            all_states = {s["card_id"]: (s["status"], s["reason"]) for s in store.list_card_sync_states(base, cid)}
            self.assertEqual(all_states["ops_105"], ("error", "card_attach_conflict"))
            self.assertEqual(all_states["ops_55"], ("done", ""))
            merged_direct = store._merge_card_and_turn_state(
                {"chat_id": cid, "card_id": "ops_105", "status": "error", "reason": "card_attach_conflict", "revision": 2},
                {"chat_id": cid, "rid": rid_r, "card_id": "ops_55", "status": "done", "reason": "", "revision": 9},
                cid, "ops_105",
            )
            self.assertEqual((merged_direct["status"], merged_direct["reason"]), ("error", "card_attach_conflict"))

    def test_stale_card_attach_conflict_cleared_when_card_binds_new_rid_and_finishes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cid = "chat_conflict_recovery"
            rid_1 = "dddd000000000601"
            rid_2 = "dddd000000000602"
            rid_3 = "dddd000000000603"
            transcripts.upsert_turns(
                base, chat_id=cid,
                turns=[{"rid": rid_1, "task_group_id": "ops_55", "user_text": "u1", "assistant_text": "a1"}],
            )
            with store._write(base) as conn:
                turn_jobs._save_job(conn, cid, rid_1, "done", 10.0, card_id="ops_55")
            store.set_card_has_more_history(base, cid, "ops_201", True)

            # 1. Card B (ops_201) tries to bind rid_1 owned by ops_55 -> card_attach_conflict while keeping has_more_history.
            turn_jobs.queue_turn_job(base, cid, rid_1, card_id="ops_201", manual=False)
            st_conflict = store.get_card_sync_state(base, cid, "ops_201")
            self.assertEqual((st_conflict["status"], st_conflict["reason"], st_conflict["has_more_history"]), ("error", "card_attach_conflict", 1))

            # Direct merge rules: same RID / non-terminal / older turn_row keep conflict; newer done on different RID wins.
            c_err = {
                "chat_id": cid, "card_id": "ops_201", "status": "error", "reason": "card_attach_conflict",
                "target_turn_id": rid_1, "updated_ts": 100.0, "has_more_history": 1, "revision": 5,
            }
            self.assertEqual(
                store._merge_card_and_turn_state(
                    c_err, {"chat_id": cid, "rid": rid_1, "card_id": "ops_201", "status": "done", "updated_ts": 120.0}, cid, "ops_201",
                )["reason"],
                "card_attach_conflict",
            )
            self.assertEqual(
                store._merge_card_and_turn_state(
                    c_err, {"chat_id": cid, "rid": rid_2, "card_id": "ops_201", "status": "queued", "reason": "", "updated_ts": 120.0}, cid, "ops_201",
                )["status"],
                "queued",
            )
            self.assertEqual(
                store._merge_card_and_turn_state(
                    c_err, {"chat_id": cid, "rid": rid_2, "card_id": "ops_201", "status": "done", "updated_ts": 90.0}, cid, "ops_201",
                )["reason"],
                "card_attach_conflict",
            )
            m_ok = store._merge_card_and_turn_state(
                c_err, {"chat_id": cid, "rid": rid_2, "card_id": "ops_201", "status": "done", "reason": "", "updated_ts": 120.0, "revision": 6},
                cid, "ops_201",
            )
            self.assertEqual((m_ok["status"], m_ok["reason"], m_ok["target_turn_id"], m_ok["has_more_history"]), ("done", "", rid_2, 1))

            # 2. Enqueueing rid_2 keeps DB card_sync conflict intact until rid_2 actually finishes done.
            store.queue_card(base, cid, "ops_201", rid_2, settled=True)
            with closing(sqlite3.connect(base / "chat_transcripts.sqlite3")) as conn:
                cs_queued = conn.execute(
                    "SELECT status, reason, target_turn_id FROM card_sync WHERE chat_id=? AND card_id=?", (cid, "ops_201"),
                ).fetchone()
            self.assertEqual(cs_queued, ("error", "card_attach_conflict", rid_1))
            leased = store.claim_batch(base, 9_999_999_999.0, lambda *_: "")
            self.assertEqual([j["rid"] for j in leased], [rid_2])
            transcripts.upsert_turns(base, chat_id=cid, turns=[{"rid": rid_2, "user_text": "u2", "assistant_text": "a2"}])
            self.assertTrue(turn_jobs.finish_turn_job(base, leased[0]))

            st_done = store.get_card_sync_state(base, cid, "ops_201")
            self.assertEqual((st_done["status"], st_done["reason"], st_done["target_turn_id"], st_done["has_more_history"]), ("done", "", rid_2, 1))
            listed = {s["card_id"]: s for s in store.list_card_sync_states(base, cid)}
            self.assertEqual((listed["ops_201"]["status"], listed["ops_201"]["target_turn_id"], listed["ops_201"]["has_more_history"]), ("done", rid_2, 1))
            self.assertEqual((listed["ops_55"]["status"], listed["ops_55"]["target_turn_id"]), ("done", rid_1))
            with closing(sqlite3.connect(base / "chat_transcripts.sqlite3")) as conn:
                cs_201 = conn.execute(
                    "SELECT status, reason, target_turn_id, has_more_history FROM card_sync WHERE chat_id=? AND card_id='ops_201'",
                    (cid,),
                ).fetchone()
            self.assertEqual(cs_201, ("done", "", rid_2, 1))

            # 3. Even if a stale conflict appears while rid_3 is syncing, finish_turn_job clears it atomically.
            store.set_card_has_more_history(base, cid, "ops_202", True)
            turn_jobs.queue_turn_job(base, cid, rid_3, card_id="ops_202", settled=True)
            leased_3 = store.claim_batch(base, 9_999_999_999.0, lambda *_: "")
            self.assertEqual([j["rid"] for j in leased_3], [rid_3])
            with store._write(base) as conn:
                conn.execute(
                    "UPDATE card_sync SET status='error', reason='card_attach_conflict', target_turn_id=? "
                    "WHERE chat_id=? AND card_id='ops_202'",
                    (rid_1, cid),
                )
            transcripts.upsert_turns(base, chat_id=cid, turns=[{"rid": rid_3, "user_text": "u3", "assistant_text": "a3"}])
            self.assertTrue(turn_jobs.finish_turn_job(base, leased_3[0]))
            st_202 = store.get_card_sync_state(base, cid, "ops_202")
            self.assertEqual((st_202["status"], st_202["reason"], st_202["target_turn_id"], st_202["has_more_history"]), ("done", "", rid_3, 1))


if __name__ == "__main__":
    unittest.main()
