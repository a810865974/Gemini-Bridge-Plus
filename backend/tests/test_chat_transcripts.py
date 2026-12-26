"""Unit tests for local host chat transcript storage, config switches, and sync gating."""
from __future__ import annotations

import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, patch

from gemini_bridge.gembridge_ext.chat_transcripts import (
    compute_turn_hash,
    get_card_sync_state,
    get_latest_hash,
    recent_turn_hashes,
    search_chat_log,
    list_turns_for_card,
    list_turns_for_group,
    search_turns,
    update_turn_summary,
    upsert_turns,
)
from gemini_bridge.gembridge_ext import (
    chat_sync_scheduler,
    chat_sync_store,
    gemini_chat_probe,
    host_chat_sync,
    hub_hud_ops,
)
from gemini_bridge.gembridge_ext.host_chat_sync import (
    _assign_turn_groups,
    _slice_new_turns,
    _resolve_target_chat,
    _set_host_chat_sync_hook,
)
from gemini_bridge.gembridge_ext.multi_engine.config import (
    get_multi_engine_config,
    save_multi_engine_config,
)
from gemini_bridge.gembridge_ext.multi_engine.delegate_guard import (
    trigger_host_quota_refresh_async,
)
from gemini_bridge.gembridge_ext.multi_engine.quota_models import QuotaModelsManager


class ChatTranscriptsStorageTests(unittest.TestCase):
    def test_upsert_dedup_and_latest_hash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            self.assertIsNone(get_latest_hash(state_dir, "chat_a"))

            turns = [
                {"user_text": "你好，帮我查一下配置", "assistant_text": "好的，配置文件在 config.json"},
                {"user_text": "第二步做什么？", "assistant_text": "运行本地验证"},
            ]
            first = upsert_turns(
                state_dir,
                chat_id="chat_a",
                chat_title="配置排查",
                turns=turns,
                task_group_id="grp_1",
            )
            self.assertEqual(first["inserted"], 2)
            self.assertEqual(first["skipped"], 0)
            self.assertEqual(first["total"], 2)
            self.assertEqual(len(first["inserted_ids"]), 2)
            self.assertLess(first["inserted_ids"][0], first["inserted_ids"][1])

            expected_latest = compute_turn_hash(
                "第二步做什么？", "运行本地验证", state_dir=state_dir
            )
            self.assertEqual(get_latest_hash(state_dir, "chat_a"), expected_latest)

            second = upsert_turns(
                state_dir,
                chat_id="chat_a",
                chat_title="配置排查",
                turns=[
                    turns[0],
                    {"user_text": "第三步呢？", "assistant_text": "提交代码"},
                ],
                task_group_id="grp_1",
            )
            self.assertEqual(second["inserted"], 1)
            self.assertEqual(second["skipped"], 1)
            self.assertEqual(second["total"], 2)
            self.assertEqual(len(second["inserted_ids"]), 1)
            self.assertGreater(second["inserted_ids"][0], first["inserted_ids"][1])
            self.assertEqual(
                get_latest_hash(state_dir, "chat_a"),
                compute_turn_hash("第三步呢？", "提交代码", state_dir=state_dir),
            )

    def test_normalized_anchor_preserves_layout_and_fills_only_missing_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            original = {"user_text": "a  b", "assistant_text": "one\n\n    two", "ai_summary": "saved"}
            upsert_turns(base, chat_id="c", turns=[original])
            with closing(sqlite3.connect(base / "chat_transcripts.sqlite3")) as db:
                db.execute("UPDATE chat_turns SET turn_hash='old-layout-hash'")
                db.commit()
            changed = {"user_text": "a\tb", "assistant_text": "one two", "task_group_id": "ops_1",
                       "media": [{"role": "user", "path": "chat_media/" + "a"*32 + ".png"}]}
            self.assertIn(compute_turn_hash("a b", "one two"), recent_turn_hashes(base, "c"))
            self.assertEqual(upsert_turns(base, chat_id="c", turns=[changed])["inserted"], 0)
            upsert_turns(base, chat_id="c", turns=[dict(changed, task_group_id="ops_2", ai_summary="new")])
            row, = list_turns_for_card(base, task_group_id="ops_1", chat_id="c")
            self.assertEqual(row["assistant_text"], original["assistant_text"])
            self.assertEqual(row["ai_summary"], "saved")
            self.assertEqual(row["media"], [dict(changed["media"][0], alt="")])
            self.assertFalse(list_turns_for_card(base, task_group_id="ops_1", chat_id="other"))
            self.assertFalse(update_turn_summary(base, row["id"], "late", only_empty=True))

    def test_summary_timeout_preserves_body_and_done_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            sess = AsyncMock()
            target = ("chat123", "https://gemini.google.com/app/chat123", "title")
            save_multi_engine_config(base, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})
            with patch.object(chat_sync_scheduler, "_wake"):
                chat_sync_scheduler.enqueue_card_sync(base, chat_id="chat123", card_id="ops_3")
            with (
                patch.object(host_chat_sync, "_resolve_target_chat", AsyncMock(return_value=target)),
                patch.object(host_chat_sync, "_try_collect_live_tab", AsyncMock(return_value=None)),
                patch.object(host_chat_sync, "create_tab", AsyncMock(return_value={"id": "1", "webSocketDebuggerUrl": "ws"})) as create,
                patch.object(host_chat_sync, "CdpSession", return_value=sess),
                patch.object(host_chat_sync, "close_tab", AsyncMock()) as close,
                patch.object(host_chat_sync, "_collect_turns_from_tab", AsyncMock(return_value=(
                    [{"user_text": "q", "assistant_text": "a", "task_group_id": "ops_3"}], "title", False))),
                patch.object(host_chat_sync, "_summarize_inserted_turns", AsyncMock(side_effect=TimeoutError)),
            ):
                self.assertEqual(chat_sync_scheduler.run_due_once(base), 1)
            self.assertEqual(get_card_sync_state(base, "chat123", "ops_3")["status"], "done")
            self.assertEqual(list_turns_for_group(base, "ops_3")[0]["assistant_text"], "a")
            sess.close.assert_awaited_once()
            self.assertTrue(create.await_args.kwargs["background"])
            close.assert_awaited_once()

    def test_search_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for cid in ("a", "b"):
                upsert_turns(base, chat_id=cid, turns=[{"user_text": cid}])
            with patch.object(gemini_chat_probe, "peek_cached_gemini_chat", return_value=None):
                self.assertFalse(search_chat_log(base)["ok"])
                self.assertEqual(search_chat_log(base, chat_id="a")["count"], 1)
            with patch.object(gemini_chat_probe, "peek_cached_gemini_chat", return_value={"chatId": "b"}):
                row, = search_chat_log(base)["turns"]
                self.assertEqual(row["chat_id"], "b")
                self.assertNotIn("turn_hash", row)
                self.assertNotIn("media", row)

    def test_redaction_before_persisting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            secret_token = "super_secret_bridge_token_987654321"
            (state_dir / "config.json").write_text(
                json.dumps({"apiToken": secret_token}),
                encoding="utf-8",
            )
            res = upsert_turns(
                state_dir,
                chat_id="chat_sec",
                chat_title="凭据测试",
                turns=[
                    {
                        "user_text": f"请使用 Bearer {secret_token} 调用接口",
                        "assistant_text": f"已收到密钥 {secret_token} 和 AIzaSyAbCdEfGhIjKlMnOpQrStUvWxYz1234567",
                    }
                ],
            )
            self.assertEqual(res["inserted"], 1)
            rows = search_turns(state_dir, chat_id="chat_sec", limit=5)
            self.assertEqual(len(rows), 1)
            self.assertNotIn(secret_token, rows[0]["user_text"])
            self.assertNotIn(secret_token, rows[0]["assistant_text"])
            self.assertNotIn("AIzaSyAbCdEfGhIjKlMnOpQrStUvWxYz1234567", rows[0]["assistant_text"])
            self.assertIn("[REDACTED]", rows[0]["user_text"])
            self.assertIn("[REDACTED]", rows[0]["assistant_text"])

    def test_search_turns_filters_and_list_for_group(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            upsert_turns(
                state_dir,
                chat_id="chat_1",
                chat_title="SQLite 设计讨论",
                task_group_id="tg_alpha",
                turns=[
                    {"user_text": "需要开启 WAL 模式吗？", "assistant_text": "建议开启 WAL 模式并加锁"},
                    {"user_text": "索引怎么建？", "assistant_text": "建 chat_id 与 task_group_id 索引"},
                ],
            )
            upsert_turns(
                state_dir,
                chat_id="chat_2",
                chat_title="UI 折叠卡片",
                task_group_id="tg_beta",
                turns=[
                    {"user_text": "折叠卡片加两个子开关", "assistant_text": "已绑定 hostQuotaEnabled"},
                ],
            )

            by_kw = search_turns(state_dir, query="WAL")
            self.assertEqual(len(by_kw), 1)
            self.assertEqual(by_kw[0]["chat_id"], "chat_1")

            by_title = search_turns(state_dir, query="折叠卡片")
            self.assertEqual(len(by_title), 1)
            self.assertEqual(by_title[0]["chat_id"], "chat_2")

            by_group = search_turns(state_dir, task_group_id="tg_alpha", limit=10)
            self.assertEqual(len(by_group), 2)
            self.assertGreater(by_group[0]["id"], by_group[1]["id"])

            latest_one = search_turns(state_dir, limit=0)
            self.assertEqual(len(latest_one), 1)
            self.assertEqual(latest_one[0]["chat_id"], "chat_2")

            ordered_group = list_turns_for_group(state_dir, "tg_alpha")
            self.assertEqual(len(ordered_group), 2)
            self.assertLess(ordered_group[0]["id"], ordered_group[1]["id"])
            self.assertEqual(list_turns_for_group(state_dir, "missing_group"), [])

    def test_update_turn_summary_and_list_turns_for_card(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            secret = "secret_summary_token_1234567890"
            (state_dir / "config.json").write_text(
                json.dumps({"apiToken": secret}),
                encoding="utf-8",
            )
            res = upsert_turns(
                state_dir,
                chat_id="chat_card",
                chat_title="卡片测试",
                task_group_id="ops_42",
                turns=[
                    {"user_text": "第一问", "assistant_text": "第一答"},
                    {"user_text": "第二问", "assistant_text": "第二答"},
                ],
            )
            tid = res["inserted_ids"][0]
            self.assertTrue(update_turn_summary(state_dir, tid, f"总结包含密钥 {secret}"))
            self.assertFalse(update_turn_summary(state_dir, 999999, "不存在"))
            self.assertFalse(update_turn_summary(state_dir, 0, "非法 id"))

            self.assertEqual(list_turns_for_card(state_dir, task_group_id="", chat_id="chat_card"), [])
            card_turns = list_turns_for_card(state_dir, task_group_id="ops_42", chat_id="chat_card")
            self.assertEqual([t["id"] for t in card_turns], res["inserted_ids"])
            self.assertIn("[REDACTED]", card_turns[0]["ai_summary"])
            self.assertNotIn(secret, card_turns[0]["ai_summary"])
            self.assertEqual(card_turns[1]["ai_summary"], "")

    def test_hud_summarizer_retry_chat_turn_summary(self) -> None:
        from gemini_bridge.gembridge_ext import ai_reviewer
        from gemini_bridge.gembridge_ext.multi_engine.hud_summarizer import HudSummarizer

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            res = upsert_turns(
                state_dir,
                chat_id="chat_retry",
                chat_title="右键总结测试",
                task_group_id="ops_99",
                turns=[{"user_text": "请解释架构", "assistant_text": "这是完整的 Gemini 原始回复正文内容。"}],
            )
            tid = res["inserted_ids"][0]
            summarizer = HudSummarizer(state_dir)

            async def fake_generate(text: str, instruction: str, *, feature: str, expected_model=None, force: bool = False):
                self.assertEqual(feature, "hudChatSummary")
                self.assertTrue(force)
                self.assertIn("原始回复正文", text)
                return ("核心结论：已完成架构说明。", "gemini-2.5-flash")

            with (
                patch.object(ai_reviewer, "is_flash_model_ready", return_value=(True, {"model": "gemini-2.5-flash"}, "")),
                patch.object(summarizer, "generate_text", side_effect=fake_generate),
            ):
                out = asyncio.run(summarizer.retry_summary(f"chat_turn:{tid}", "reply", "untrusted"))
                self.assertTrue(out["ok"])
                self.assertEqual(out["summary"], "核心结论：已完成架构说明。")
                self.assertEqual(out["model"], "gemini-2.5-flash")

                bad_id = asyncio.run(summarizer.retry_summary("chat_turn:abc", "reply", "正文"))
                self.assertFalse(bad_id["ok"])
                missing_id = asyncio.run(summarizer.retry_summary("chat_turn:999999", "reply", "正文"))
                self.assertFalse(missing_id["ok"])

            rows = list_turns_for_card(state_dir, task_group_id="ops_99", chat_id="chat_retry")
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["ai_summary"], "核心结论：已完成架构说明。")

    def test_auto_and_manual_summary_share_inflight_slot(self):
        from gemini_bridge.gembridge_ext.multi_engine.hud_summarizer import HudSummarizer

        async def exercise(base):
            turn_id, = upsert_turns(base, chat_id="x", turns=[{"assistant_text": "from database"}])["inserted_ids"]
            summarizer = HudSummarizer(base)
            started, release = asyncio.Event(), asyncio.Event()

            async def generate(text, *args, **kwargs):
                self.assertEqual(text, "from database")
                started.set()
                await release.wait()
                return "auto", "flash"

            with patch.object(summarizer, "generate_text", side_effect=generate) as mock:
                task = asyncio.create_task(summarizer.summarize_chat_turn(turn_id, automatic=True))
                await asyncio.wait_for(started.wait(), 2)
                manual = await summarizer.retry_summary(f"chat_turn:{turn_id}", "reply", "untrusted")
                self.assertFalse(manual["ok"])
                release.set()
                self.assertTrue((await task)["ok"])
                mock.assert_awaited_once()

        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(exercise(Path(tmp)))

    def test_long_uia_prefix_folds_pending_chat_in_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prefix = "请分析工作区代码并给出实现建议" * 8
            short = prefix[:90] + "…"
            tid = gemini_chat_probe.compute_turn_id("chat_long", short)
            with closing(sqlite3.connect(root / "control.sqlite3")) as conn:
                conn.executescript("""
                    CREATE TABLE activity(seq INTEGER PRIMARY KEY, chat_id TEXT, turn_id TEXT, turn_prompt TEXT);
                    CREATE TABLE active_tool_calls(turn_id TEXT);
                """)
                conn.executemany("INSERT INTO activity VALUES (?, 'chat_long', ?, ?)",
                                 [(10, tid, short), (20, tid + "@again", short)])
                conn.commit()
            upsert_turns(root, chat_id="chat_long", turns=[{"user_text": "前面的聊天"}])
            turns = [{"user_text": prefix + "第一轮"}, {"user_text": "中间聊天"}, {"user_text": prefix + "第二轮"}]
            _assign_turn_groups(root, "chat_long", turns)
            upsert_turns(root, chat_id="chat_long", turns=turns)
            self.assertEqual([t["user_text"] for t in list_turns_for_group(root, "ops_10")],
                             ["前面的聊天", prefix + "第一轮"])
            self.assertEqual([t["user_text"] for t in list_turns_for_group(root, "ops_20")],
                             ["中间聊天", prefix + "第二轮"])

    def test_turn_groups_and_ops_detail_chat_turns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            ctrl_db = state_dir / "control.sqlite3"
            tid = gemini_chat_probe.compute_turn_id("chat_prev", "repeat")
            with closing(sqlite3.connect(ctrl_db)) as conn:
                conn.executescript("""
                    CREATE TABLE activity(seq INTEGER PRIMARY KEY, chat_id TEXT, turn_id TEXT, turn_prompt TEXT);
                    CREATE TABLE active_tool_calls(turn_id TEXT);
                """)
                conn.executemany("INSERT INTO activity(seq, chat_id, turn_id) VALUES (?, 'chat_prev', ?)", [(i, tid) for i in range(10, 105)])
                conn.execute("INSERT INTO activity(seq, chat_id, turn_id) VALUES (106, 'chat_prev', ?)", (tid+"@abc",))
                conn.execute("INSERT INTO activity(seq, chat_id, turn_id) VALUES (107, 'chat_prev', ?)", (tid+"@def",))
                conn.execute("INSERT INTO active_tool_calls VALUES (?)", (tid+"@def",))
                conn.commit()
            upsert_turns(state_dir, chat_id="chat_prev", turns=[{"user_text": str(i)} for i in range(7)])
            turns = [{"user_text": "repeat", "assistant_text": "first"}, {"user_text": "between"},
                     {"user_text": "repeat", "assistant_text": "second"}, {"user_text": "later"}]
            _assign_turn_groups(state_dir, "chat_prev", turns)
            upsert_turns(state_dir, chat_id="chat_prev", turns=turns)
            first = list_turns_for_group(state_dir, "ops_10")
            second = list_turns_for_group(state_dir, "ops_106")
            self.assertEqual([t["user_text"] for t in first], ["0", "1", "2", "3", "4", "5", "6", "repeat"])
            self.assertEqual([t["user_text"] for t in second], ["between", "repeat"])
            self.assertEqual(search_turns(state_dir, chat_id="chat_prev")[0]["task_group_id"], "")
            upsert_turns(state_dir, chat_id="chat_prev", turns=[
                {"user_text": "next", "task_group_id": "ops_120", "bind_pending": True}])
            self.assertEqual([r["user_text"] for r in list_turns_for_group(state_dir, "ops_120")], ["later", "next"])

            upsert_turns(state_dir, chat_id="chat_prev", turns=[{"user_text": "late"}])
            with closing(sqlite3.connect(ctrl_db)) as conn:
                late = gemini_chat_probe.compute_turn_id("chat_prev", "late")
                conn.execute("INSERT INTO activity(seq, chat_id, turn_id) VALUES (130, 'chat_prev', ?)", (late,))
                conn.commit()
            _assign_turn_groups(state_dir, "chat_prev", [])
            self.assertEqual(list_turns_for_group(state_dir, "ops_130")[0]["user_text"], "late")

            detail_dir = state_dir / "detail_state"
            detail_dir.mkdir()
            upsert_turns(
                detail_dir,
                chat_id="chat_prev",
                chat_title="上一轮归属",
                task_group_id="ops_10",
                turns=[{"user_text": "帮我看下日志", "assistant_text": "日志显示正常"}],
            )
            card_stub = {"id": "ops_10", "kind": "ops", "chatId": "chat_prev", "steps": []}
            detail = hub_hud_ops.read_ops(
                "ops.detail",
                {"groupId": "ops_10", "includeDiffs": False},
                detail_dir,
                ops_activity_fn=lambda *_a, **_kw: ([], []),
                load_hud_org_fn=lambda _d: {},
                build_ops_groups_fn=lambda *_a, **_kw: {"items": [card_stub]},
                apply_hud_org_fn=lambda items, _org, archived_only=False: ([], {}) if archived_only else (items, {}),
            )
            self.assertEqual(detail["card"]["id"], "ops_10")
            self.assertEqual(len(detail["chatTurns"]), 1)
            self.assertEqual(detail["chatTurns"][0]["user_text"], "帮我看下日志")
            self.assertEqual(detail["chatSyncState"], {
                "enabled": False, "status": "missing", "reason": "", "canCatchUp": False,
                "hasMoreHistory": False, "revision": 0,
            })

    def test_persistent_sync_status_and_ops_detail_chat_sync_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            self.assertEqual(get_card_sync_state(state_dir, "chat_1", "ops_1")["status"], "missing")
            chat_sync_store.queue_card(state_dir, "chat_1", "ops_1", "t1")
            chat_sync_store.queue_card(state_dir, "chat_1", "ops_2", "t2")
            jobs = chat_sync_store.claim_batch(state_dir, 9e12, lambda *_: "")
            self.assertEqual(get_card_sync_state(state_dir, "chat_1", "ops_1")["status"], "syncing")
            chat_sync_store.finish_attempt(state_dir, jobs[1], reason="no_sidebar_chat", retry_delays=())
            self.assertEqual(get_card_sync_state(state_dir, "chat_1", "ops_2")["status"], "error")
            self.assertEqual(get_card_sync_state(state_dir, "chat_1", "ops_2")["reason"], "retry_exhausted:no_sidebar_chat")
            self.assertEqual(get_card_sync_state(state_dir, "chat_2", "ops_2")["status"], "missing")

            save_multi_engine_config(state_dir, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})
            chat_sync_store.queue_card(state_dir, "chat_10", "ops_10", "t10")
            job10, = chat_sync_store.claim_batch(state_dir, 9e12, lambda *_: "")
            chat_sync_store.finish_attempt(state_dir, job10, reason="cdp_down", retry_delays=())
            card_stub = {"id": "ops_10", "kind": "ops", "chatId": "chat_10", "steps": []}
            detail = hub_hud_ops.read_ops(
                "ops.detail",
                {"groupId": "ops_10", "includeDiffs": False},
                state_dir,
                ops_activity_fn=lambda *_a, **_kw: ([], []),
                load_hud_org_fn=lambda _d: {},
                build_ops_groups_fn=lambda *_a, **_kw: {"items": [card_stub]},
                apply_hud_org_fn=lambda items, _org, archived_only=False: ([], {}) if archived_only else (items, {}),
            )
            self.assertEqual(
                {k: v for k, v in detail["chatSyncState"].items() if k != "revision"},
                {"enabled": True, "status": "error", "reason": "retry_exhausted:cdp_down", "canCatchUp": False, "hasMoreHistory": False},
            )
            self.assertGreater(detail["chatSyncState"]["revision"], 0)

    def test_manual_and_auto_fold_seven_pure_chat_turns_without_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cid = "chat_nolimit"
            t_prev = gemini_chat_probe.compute_turn_id(cid, "tool_prev")
            t_next = gemini_chat_probe.compute_turn_id(cid, "tool_next")
            with closing(sqlite3.connect(root / "control.sqlite3")) as conn:
                conn.executescript("""
                    CREATE TABLE activity(seq INTEGER PRIMARY KEY, chat_id TEXT, turn_id TEXT, turn_prompt TEXT, action TEXT);
                    CREATE TABLE active_tool_calls(turn_id TEXT);
                """)
                conn.executemany(
                    "INSERT INTO activity VALUES (?,?,?,?,?)",
                    [(10, cid, t_prev, "tool_prev", "read_file"), (20, cid, t_next, "tool_next", "read_file")],
                )
                conn.commit()
            dom_turns = (
                [{"user_text": "tool_prev", "assistant_text": "prev_ans"}]
                + [{"user_text": f"pure_{i}", "assistant_text": f"ans_{i}"} for i in range(7)]
                + [{"user_text": "tool_next", "assistant_text": "next_ans"}]
            )
            # Targeted/manual path folds all 7 pure-chat turns between ops_10 and ops_20 into ops_20.
            manual_turns = [dict(t) for t in dom_turns]
            _assign_turn_groups(root, cid, manual_turns, targeted=True)
            selected = [t for t in manual_turns if t.get("task_group_id") == "ops_20"]
            upsert_turns(root, chat_id=cid, turns=selected)
            expected = [f"pure_{i}" for i in range(7)] + ["tool_next"]
            self.assertEqual([t["user_text"] for t in list_turns_for_card(root, task_group_id="ops_20", chat_id=cid)], expected)
            self.assertEqual(list_turns_for_card(root, task_group_id="ops_10", chat_id=cid), [])

            # Auto path produces the exact same 8 turns for ops_20.
            auto_root = root / "auto"
            auto_root.mkdir()
            (auto_root / "control.sqlite3").write_bytes((root / "control.sqlite3").read_bytes())
            auto_turns = [dict(t) for t in dom_turns]
            _assign_turn_groups(auto_root, cid, auto_turns, targeted=False)
            upsert_turns(auto_root, chat_id=cid, turns=auto_turns)
            self.assertEqual(
                [t["user_text"] for t in list_turns_for_card(auto_root, task_group_id="ops_20", chat_id=cid)],
                expected,
            )


class HostChannelConfigAndGatingTests(unittest.TestCase):
    def tearDown(self) -> None:
        _set_host_chat_sync_hook(None)

    def test_host_channel_config_defaults_and_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            cfg = get_multi_engine_config(state_dir, include_env=False)
            self.assertIs(cfg["geminiWeb2Enabled"], False)
            self.assertIs(cfg["hostQuotaEnabled"], True)
            self.assertIs(cfg["hostChatSyncEnabled"], False)

            saved = save_multi_engine_config(
                state_dir,
                {
                    "geminiWeb2Enabled": True,
                    "hostQuotaEnabled": False,
                    "hostChatSyncEnabled": True,
                },
            )
            self.assertIs(saved["geminiWeb2Enabled"], True)
            self.assertIs(saved["hostQuotaEnabled"], False)
            self.assertIs(saved["hostChatSyncEnabled"], True)

            reloaded = get_multi_engine_config(state_dir, include_env=False)
            self.assertIs(reloaded["geminiWeb2Enabled"], True)
            self.assertIs(reloaded["hostQuotaEnabled"], False)
            self.assertIs(reloaded["hostChatSyncEnabled"], True)

    def test_host_quota_refresh_gating(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            called = threading.Event()
            with patch(
                "gemini_bridge.gembridge_ext.multi_engine.delegate_guard._run_host_quota_refresh",
                side_effect=lambda _base: called.set(),
            ):
                save_multi_engine_config(
                    state_dir, {"geminiWeb2Enabled": False, "hostQuotaEnabled": True}
                )
                self.assertFalse(trigger_host_quota_refresh_async(state_dir))
                self.assertFalse(called.is_set())

                save_multi_engine_config(
                    state_dir, {"geminiWeb2Enabled": True, "hostQuotaEnabled": False}
                )
                self.assertFalse(trigger_host_quota_refresh_async(state_dir))
                self.assertFalse(called.is_set())

                save_multi_engine_config(
                    state_dir, {"geminiWeb2Enabled": True, "hostQuotaEnabled": True}
                )
                self.assertTrue(trigger_host_quota_refresh_async(state_dir))
                self.assertTrue(called.wait(timeout=2.0))

    def test_host_chat_sync_gating_and_single_flight(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            started = threading.Event()
            release = threading.Event()
            rerun = threading.Event()
            calls: list[tuple[Path, str]] = []
            workers = []

            def _hook(base: Path, group_id: str) -> None:
                workers.append(threading.current_thread())
                calls.append((base, group_id))
                upsert_turns(base, chat_id="c2" if group_id == "g2" else "c1",
                             task_group_id=group_id, turns=[{"user_text": group_id}])
                if group_id == "g2":
                    rerun.set()
                else:
                    started.set()
                    release.wait(timeout=2.0)

            _set_host_chat_sync_hook(_hook)

            save_multi_engine_config(
                state_dir, {"geminiWeb2Enabled": False, "hostChatSyncEnabled": True}
            )
            self.assertFalse(chat_sync_scheduler.enqueue_card_sync(state_dir, chat_id="c1", card_id="g1", manual=True))

            save_multi_engine_config(
                state_dir, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": False}
            )
            self.assertFalse(chat_sync_scheduler.enqueue_card_sync(state_dir, chat_id="c1", card_id="g1", manual=True))

            save_multi_engine_config(
                state_dir, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True}
            )
            self.assertTrue(chat_sync_scheduler.enqueue_card_sync(state_dir, chat_id="c1", card_id="g1", manual=True))
            self.assertTrue(started.wait(timeout=2.0))
            for _ in range(3):
                self.assertFalse(chat_sync_scheduler.enqueue_card_sync(state_dir, chat_id="c2", card_id="g2", manual=True))
            release.set()
            self.assertTrue(rerun.wait(2))
            workers[-1].join(timeout=2)
            self.assertFalse(workers[-1].is_alive())
            self.assertEqual([group for _, group in calls], ["g1", "g2"])

    def test_host_quota_subswitch_disables_web2_snapshot_and_fetch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            cfg = save_multi_engine_config(
                state_dir,
                {"geminiWeb2Enabled": True, "hostQuotaEnabled": False},
            )
            qm = QuotaModelsManager(state=state_dir)
            snap = qm.merge_quota_snapshot(None, cfg=cfg)
            self.assertIs(snap["geminiWeb2Enabled"], False)

            with patch.object(qm, "_read_gemini_web_quota", new_callable=AsyncMock) as mock_fetch:
                res = asyncio.run(qm.get_dual_quota(force=True, engine="gemini_web_2"))
                self.assertIs(res["geminiWeb2Enabled"], False)
                mock_fetch.assert_not_called()

    def test_complete_increment_after_older_anchor(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            turns = [{"user_text": f"u{i}", "assistant_text": f"a{i}"} for i in range(9)]
            self.assertEqual(_slice_new_turns(base, turns, set()), (turns, False))
            anchors = {compute_turn_hash("u0", "a0"), "missing"}
            self.assertEqual(_slice_new_turns(base, turns, anchors), (turns[1:], True))

    def test_resolve_target_chat_priority_explicit_uia_then_visible(self) -> None:
        with (
            patch.object(
                gemini_chat_probe,
                "peek_cached_gemini_chat",
                return_value={"chatId": "cached_uia", "chatTitle": "缓存会话"},
            ) as mock_peek,
            patch(
                "gemini_bridge.gembridge_ext.host_chat_sync._read_visible_chat",
                new_callable=AsyncMock,
                return_value=("sidebar_old", "https://gemini.google.com/u/0/app/sidebar_old", "置顶旧会话"),
            ) as mock_sidebar,
        ):
            res = asyncio.run(
                _resolve_target_chat(9223, chat_id="explicit_99", chat_title="显式会话", timeout_s=2.0)
            )
            self.assertEqual(res, ("explicit_99", "https://gemini.google.com/u/0/app/explicit_99", "显式会话"))
            mock_sidebar.assert_not_called()

        with (
            patch.object(
                gemini_chat_probe,
                "peek_cached_gemini_chat",
                return_value={"chatId": "explicit_99", "url": "https://gemini.google.com/u/1/app/explicit_99"},
            ),
            patch(
                "gemini_bridge.gembridge_ext.host_chat_sync._read_visible_chat",
                new_callable=AsyncMock,
            ) as mock_sidebar,
        ):
            res = asyncio.run(
                _resolve_target_chat(9223, chat_id="explicit_99", chat_title="多账号会话", timeout_s=2.0)
            )
            self.assertEqual(res, ("explicit_99", "https://gemini.google.com/u/1/app/explicit_99", "多账号会话"))
            mock_sidebar.assert_not_called()

        with (
            patch.object(
                gemini_chat_probe,
                "peek_cached_gemini_chat",
                return_value={"chatId": "new_uia_chat", "chatTitle": "新开会话"},
            ) as mock_peek,
            patch(
                "gemini_bridge.gembridge_ext.host_chat_sync._read_visible_chat",
                new_callable=AsyncMock,
                return_value=("pinned_old", "https://gemini.google.com/u/0/app/pinned_old", "置顶旧会话"),
            ) as mock_sidebar,
        ):
            res = asyncio.run(_resolve_target_chat(9223, chat_id="", chat_title="", timeout_s=2.0))
            self.assertEqual(res, ("new_uia_chat", "https://gemini.google.com/u/0/app/new_uia_chat", "新开会话"))
            mock_peek.assert_called_once_with(max_age=30.0)
            mock_sidebar.assert_not_called()

        with (
            patch.object(gemini_chat_probe, "peek_cached_gemini_chat", return_value=None) as mock_peek,
            patch(
                "gemini_bridge.gembridge_ext.host_chat_sync._read_visible_chat",
                new_callable=AsyncMock,
                return_value=("sidebar_top", "https://gemini.google.com/u/0/app/sidebar_top", "侧边栏首条"),
            ) as mock_sidebar,
        ):
            res = asyncio.run(_resolve_target_chat(9223, chat_id="", chat_title="", timeout_s=2.0))
            self.assertEqual(res, ("sidebar_top", "https://gemini.google.com/u/0/app/sidebar_top", "侧边栏首条"))
            mock_peek.assert_called_once_with(max_age=30.0)
            mock_sidebar.assert_awaited_once_with(9223, timeout_s=2.0)

    def test_probe_settled_edge_triggers_notify_once_and_ignores_cold_start(self) -> None:
        gemini_chat_probe.clear_cached_gemini_chat()
        try:
            directory = Path("fixture")
            with (
                patch.object(gemini_chat_probe, "_is_test_or_disabled", return_value=False),
                patch("gemini_bridge.settings.state_dir", return_value=directory),
                patch.object(chat_sync_scheduler, "enqueue_card_sync") as mock_notify,
            ):
                def observe(seq, now, generating=False):
                    gemini_chat_probe.set_cached_gemini_chat(
                        "chat_edge", "边沿测试", turn_prompt="继续", is_generating=generating,
                        dom_turn_seq=seq, tab_instance_id="tab", now=now,
                    )
                    return gemini_chat_probe.peek_cached_gemini_chat()["turnId"]

                first = observe(1, 10)
                observe(1, 15)
                mock_notify.assert_not_called()
                second = observe(2, 20, True)
                self.assertNotEqual(first, second)
                mock_notify.assert_called_once_with(
                    directory, chat_id="chat_edge", chat_title="边沿测试", settled=True, target_turn_id=first,
                )
                observe(2, 21)
                observe(2, 22)
                self.assertEqual(mock_notify.call_count, 1)
                self.assertEqual(observe(2, 22.5), second)
                observe(2, 26)
                self.assertEqual(mock_notify.call_count, 2)
                mock_notify.assert_called_with(
                    directory, chat_id="chat_edge", chat_title="边沿测试", settled=True, target_turn_id=second,
                )
        finally:
            gemini_chat_probe.clear_cached_gemini_chat()

    def test_initial_batch_sets_has_more_history_and_load_older_clears_it_in_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            cid = "older12345678"
            url = f"https://gemini.google.com/u/0/app/{cid}"
            save_multi_engine_config(
                state_dir, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True, "geminiWeb2Port": 9223},
            )
            t1 = gemini_chat_probe.compute_turn_id(cid, "tool_1")
            t2 = gemini_chat_probe.compute_turn_id(cid, "tool_2")
            with closing(sqlite3.connect(state_dir / "control.sqlite3")) as conn:
                conn.executescript("""
                    CREATE TABLE activity(seq INTEGER PRIMARY KEY, chat_id TEXT, turn_id TEXT, turn_prompt TEXT, action TEXT);
                    CREATE TABLE active_tool_calls(turn_id TEXT);
                """)
                conn.executemany(
                    "INSERT INTO activity VALUES (?,?,?,?,?)",
                    [(10, cid, t1, "tool_1", "read_file"), (20, cid, t2, "tool_2", "read_file")],
                )
                conn.commit()
            # Seed ops_10 locally so it is the anchor we have not reached on the first screen.
            upsert_turns(state_dir, chat_id=cid, turns=[
                {"user_text": "tool_1", "assistant_text": "ans_t1", "task_group_id": "ops_10", "turn_id": t1},
            ])
            first_screen = [
                {"user_text": f"mid_{i}", "assistant_text": f"a_{i}", "has_feedback": True, "responseIndex": idx}
                for idx, i in enumerate(range(4, 10))
            ] + [{"user_text": "tool_2", "assistant_text": "ans_t2", "has_feedback": True, "responseIndex": 6}]
            older_loaded = (
                [{"user_text": "tool_1", "assistant_text": "ans_t1", "has_feedback": True, "responseIndex": 0}]
                + [{"user_text": f"mid_{i}", "assistant_text": f"a_{i}", "has_feedback": True, "responseIndex": idx + 1}
                   for idx, i in enumerate(range(1, 10))]
                + [{"user_text": "tool_2", "assistant_text": "ans_t2", "has_feedback": True, "responseIndex": 10}]
            )

            # 1. Auto sync: background=True, zero scroll, no anchor hit & at_top=False -> has_more_history=True.
            auto_sess = AsyncMock()
            auto_sess.eval.return_value = {"url": url, "title": "Long Chat", "turns": first_screen, "at_top": False}
            with (
                patch.object(chat_sync_scheduler, "_wake"),
                patch.object(host_chat_sync, "_try_collect_live_tab", AsyncMock(return_value=None)),
                patch.object(host_chat_sync, "create_tab", AsyncMock(return_value={"id": "t1", "webSocketDebuggerUrl": "ws1"})) as create_auto,
                patch.object(host_chat_sync, "close_tab", AsyncMock()),
                patch.object(host_chat_sync, "CdpSession", return_value=auto_sess),
                patch.object(host_chat_sync, "_trigger_chat_summary_async"),
            ):
                chat_sync_scheduler.enqueue_card_sync(state_dir, chat_id=cid, card_id="ops_20")
                self.assertEqual(chat_sync_scheduler.run_due_once(state_dir), 1)
            self.assertTrue(create_auto.await_args.kwargs["background"])
            st = get_card_sync_state(state_dir, cid, "ops_20")
            self.assertEqual((st["status"], st["has_more_history"]), ("done", 1))
            self.assertEqual(
                [t["user_text"] for t in list_turns_for_card(state_dir, task_group_id="ops_20", chat_id=cid)],
                [f"mid_{i}" for i in range(4, 10)] + ["tool_2"],
            )

            # 2. Manual loadOlder: visible tab (background=False), scrolls up, merges earlier turns in forward order & clears flag.
            older_sess = AsyncMock()
            older_sess.eval.side_effect = [
                {"url": url, "title": "Long Chat", "turns": first_screen, "at_top": False},
                {"scrolled": True, "atTop": False, "beforeTop": 800, "scrollTop": 0, "scrollHeight": 2400},
                {"url": url, "title": "Long Chat", "turns": older_loaded, "at_top": False},
            ]
            with (
                patch.object(chat_sync_scheduler, "_wake"),
                patch.object(host_chat_sync, "create_tab", AsyncMock(return_value={"id": "t2", "webSocketDebuggerUrl": "ws2"})) as create_older,
                patch.object(host_chat_sync, "close_tab", AsyncMock()),
                patch.object(host_chat_sync, "CdpSession", return_value=older_sess),
                patch.object(host_chat_sync, "_trigger_chat_summary_async"),
            ):
                res = hub_hud_ops.read_ops(
                    "ops.detail",
                    {"groupId": "ops_20", "chatId": cid, "chatOnly": True, "loadOlder": True},
                    state_dir,
                )
                self.assertEqual(res["chatSyncState"]["status"], "queued")
                self.assertTrue(res["chatSyncState"]["hasMoreHistory"])
                self.assertEqual(chat_sync_scheduler.run_due_once(state_dir), 1)
            self.assertFalse(create_older.await_args.kwargs["background"])
            st_after = get_card_sync_state(state_dir, cid, "ops_20")
            self.assertEqual((st_after["status"], st_after["has_more_history"], st_after["load_older"]), ("done", 0, 0))
            self.assertEqual(
                [t["user_text"] for t in list_turns_for_card(state_dir, task_group_id="ops_20", chat_id=cid)],
                [f"mid_{i}" for i in range(1, 10)] + ["tool_2"],
            )

    def test_legacy_card_sync_table_auto_migrates_new_columns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            db_path = base / "chat_transcripts.sqlite3"
            with closing(sqlite3.connect(db_path)) as conn:
                conn.executescript("""
                    CREATE TABLE chat_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                    INSERT INTO chat_meta VALUES ('chat_revision', '1');
                    CREATE TABLE chat_turns (
                        id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT NOT NULL,
                        chat_title TEXT NOT NULL DEFAULT '', task_group_id TEXT NOT NULL DEFAULT '',
                        turn_id TEXT NOT NULL DEFAULT '', turn_hash TEXT NOT NULL,
                        user_text TEXT NOT NULL, assistant_text TEXT NOT NULL,
                        ai_summary TEXT NOT NULL DEFAULT '', media_json TEXT NOT NULL DEFAULT '[]',
                        created_ts REAL NOT NULL, UNIQUE(chat_id, turn_hash)
                    );
                    CREATE TABLE card_sync (
                        chat_id TEXT NOT NULL, chat_title TEXT NOT NULL DEFAULT '', card_id TEXT NOT NULL,
                        target_turn_id TEXT NOT NULL DEFAULT '', status TEXT NOT NULL,
                        reason TEXT NOT NULL DEFAULT '', attempt_count INTEGER NOT NULL DEFAULT 0,
                        next_attempt_at REAL NOT NULL DEFAULT 0, lease_until REAL NOT NULL DEFAULT 0,
                        attempt_id TEXT NOT NULL DEFAULT '', revision INTEGER NOT NULL,
                        updated_ts REAL NOT NULL, manual INTEGER NOT NULL DEFAULT 0,
                        PRIMARY KEY(chat_id, card_id)
                    );
                """)
            chat_sync_store.set_card_has_more_history(base, "c1", "ops_1", True)
            st = get_card_sync_state(base, "c1", "ops_1")
            self.assertEqual((st["has_more_history"], st["load_older"]), (1, 0))


if __name__ == "__main__":
    unittest.main()
