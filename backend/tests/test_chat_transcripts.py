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
    get_latest_hash,
    recent_turn_hashes,
    search_chat_log,
    get_sync_status,
    list_turns_for_card,
    list_turns_for_group,
    record_sync_status,
    search_turns,
    update_turn_summary,
    upsert_turns,
)
from gemini_bridge.gembridge_ext import chat_sync_scheduler, gemini_chat_probe, host_chat_sync, hub_hud_ops
from gemini_bridge.gembridge_ext.host_chat_sync import (
    _assign_turn_groups,
    _slice_new_turns,
    _resolve_target_chat,
    _set_host_chat_sync_hook,
    trigger_host_chat_sync_async,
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
            self.assertEqual(get_sync_status(base, chat_id="chat123")["status"], "done")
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
            self.assertEqual([t["user_text"] for t in first], ["2", "3", "4", "5", "6", "repeat"])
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
            self.assertEqual(detail["chatSyncState"], {"enabled": False, "status": "missing", "reason": "", "canCatchUp": False, "revision": 0})

    def test_persistent_sync_status_and_ops_detail_chat_sync_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            self.assertEqual(get_sync_status(state_dir)["status"], "idle")
            with patch("gemini_bridge.gembridge_ext.chat_sync_store.time.time", return_value=1000.0):
                record_sync_status(state_dir, status="syncing", task_group_id="ops_1", chat_id="chat_1")
                record_sync_status(state_dir, status="error", task_group_id="ops_2", chat_id="chat_1",
                                   reason="no_sidebar_chat")
            self.assertEqual(get_sync_status(state_dir, task_group_id="ops_1", chat_id="chat_1")["status"], "syncing")
            self.assertEqual(get_sync_status(state_dir, task_group_id="ops_2", chat_id="chat_1")["reason"], "no_sidebar_chat")
            self.assertEqual(get_sync_status(state_dir, task_group_id="ops_2", chat_id="chat_2")["status"], "idle")

            save_multi_engine_config(state_dir, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True})
            record_sync_status(state_dir, status="error", task_group_id="ops_10", chat_id="chat_10", reason="cdp_down")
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
            self.assertEqual({k: v for k, v in detail["chatSyncState"].items() if k != "revision"}, {"enabled": True, "status": "error", "reason": "cdp_down", "canCatchUp": False})
            self.assertGreater(detail["chatSyncState"]["revision"], 0)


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
            self.assertFalse(trigger_host_chat_sync_async(state_dir, task_group_id="g1"))

            save_multi_engine_config(
                state_dir, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": False}
            )
            self.assertFalse(trigger_host_chat_sync_async(state_dir, task_group_id="g1"))

            save_multi_engine_config(
                state_dir, {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True}
            )
            self.assertTrue(trigger_host_chat_sync_async(state_dir, chat_id="c1", task_group_id="g1"))
            self.assertTrue(started.wait(timeout=2.0))
            for _ in range(3):
                self.assertFalse(trigger_host_chat_sync_async(state_dir, chat_id="c2", task_group_id="g2"))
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
                # Cold start without ever observing is_generating=True must not trigger.
                gemini_chat_probe.set_cached_gemini_chat(
                    "chat_cold", "冷启动会话", turn_prompt="冷启动问题",
                    is_generating=False, reply_settled=True, now=10.0,
                )
                gemini_chat_probe.set_cached_gemini_chat(
                    "chat_cold2", "冷启动二", turn_prompt="未生成问题",
                    is_generating=False, reply_settled=False, now=11.0,
                )
                gemini_chat_probe.set_cached_gemini_chat(
                    "chat_cold2", "冷启动二", turn_prompt="未生成问题",
                    is_generating=False, reply_settled=True, now=12.0,
                )
                mock_notify.assert_not_called()

                # Active generating -> reply_settled=True edge fires exactly once.
                gemini_chat_probe.set_cached_gemini_chat(
                    "chat_edge", "边沿测试", turn_prompt="帮我写代码",
                    is_generating=True, reply_settled=False, now=20.0,
                )
                mock_notify.assert_not_called()
                gemini_chat_probe.set_cached_gemini_chat(
                    "chat_edge", "边沿测试", turn_prompt="帮我写代码",
                    is_generating=False, reply_settled=True, now=22.0,
                )
                first_tid = gemini_chat_probe.peek_cached_gemini_chat()["turnId"]
                self.assertTrue(first_tid.startswith(f"{gemini_chat_probe.compute_turn_id('chat_edge', '帮我写代码')}@"))
                mock_notify.assert_called_once_with(
                    directory, chat_id="chat_edge", chat_title="边沿测试", settled=True,
                    target_turn_id=first_tid,
                )

                # Repeated reply_settled=True does not re-trigger.
                gemini_chat_probe.set_cached_gemini_chat(
                    "chat_edge", "边沿测试", turn_prompt="帮我写代码",
                    is_generating=False, reply_settled=True, now=23.0,
                )
                self.assertEqual(mock_notify.call_count, 1)

                # Idle-timeout settled edge also triggers once after TURN_IDLE_SETTLE_SECONDS.
                gemini_chat_probe.set_cached_gemini_chat(
                    "chat_edge", "边沿测试", turn_prompt="第二轮问题",
                    is_generating=True, reply_settled=False, now=30.0,
                )
                gemini_chat_probe.set_cached_gemini_chat(
                    "chat_edge", "边沿测试", turn_prompt="第二轮问题",
                    is_generating=False, reply_settled=False, now=31.0,
                )
                self.assertEqual(mock_notify.call_count, 1)
                gemini_chat_probe.set_cached_gemini_chat(
                    "chat_edge", "边沿测试", turn_prompt="第二轮问题",
                    is_generating=False, reply_settled=False, now=36.0,
                )
                self.assertEqual(mock_notify.call_count, 2)
                second_tid = gemini_chat_probe.peek_cached_gemini_chat()["turnId"]
                self.assertTrue(second_tid.startswith(f"{gemini_chat_probe.compute_turn_id('chat_edge', '第二轮问题')}@"))
                mock_notify.assert_called_with(
                    directory, chat_id="chat_edge", chat_title="边沿测试", settled=True,
                    target_turn_id=second_tid,
                )
                gemini_chat_probe.set_cached_gemini_chat(
                    "chat_edge", "边沿测试", turn_prompt="第二轮问题",
                    is_generating=False, reply_settled=False, now=37.0,
                )
                self.assertEqual(mock_notify.call_count, 2)
        finally:
            gemini_chat_probe.clear_cached_gemini_chat()

    def test_sync_host_chat_once_skip_if_recorded_short_circuits_browser(self):
        from contextlib import closing
        import sqlite3
        from gemini_bridge.gembridge_ext import host_chat_sync
        from gemini_bridge.gembridge_ext.multi_engine.config import save_multi_engine_config

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            chat_id = "skip1234567890"
            save_multi_engine_config(
                state_dir,
                {"geminiWeb2Enabled": True, "hostChatSyncEnabled": True, "geminiWeb2Port": 9223},
            )
            with closing(sqlite3.connect(state_dir / "control.sqlite3")) as conn:
                conn.execute("CREATE TABLE activity (seq INTEGER PRIMARY KEY, chat_id TEXT, turn_id TEXT, turn_prompt TEXT)")
                conn.execute("CREATE TABLE active_tool_calls (turn_id TEXT)")
                conn.execute("INSERT INTO activity VALUES (10, ?, 't1', 'q1')", (chat_id,))
                conn.execute("INSERT INTO activity VALUES (20, ?, 't2', 'q2')", (chat_id,))
                conn.execute("INSERT INTO active_tool_calls VALUES ('t2')")
                conn.commit()
            upsert_turns(
                state_dir,
                chat_id=chat_id,
                chat_title="Skip Chat",
                turns=[{"user_text": "q1", "assistant_text": "a1", "task_group_id": "ops_10"}],
            )
            cdp_touched: list[str] = []

            async def _boom(*args, **kwargs):
                cdp_touched.append("touched")
                raise AssertionError("browser should not be touched when all prior cards are recorded")

            with (
                patch.object(host_chat_sync, "list_targets", side_effect=_boom),
                patch.object(host_chat_sync, "create_tab", side_effect=_boom),
            ):
                res = asyncio.run(
                    host_chat_sync.sync_host_chat_once(state_dir, chat_id=chat_id, skip_if_recorded=True)
                )
            self.assertTrue(res["ok"])
            self.assertEqual(res.get("skipped"), "already_recorded")
            self.assertEqual(cdp_touched, [])

            # Once t2 finishes (removed from active_tool_calls), ops_20 is missing -> _has_unrecorded_task_groups is True.
            with closing(sqlite3.connect(state_dir / "control.sqlite3")) as conn:
                conn.execute("DELETE FROM active_tool_calls")
                conn.commit()
            self.assertTrue(host_chat_sync._has_unrecorded_task_groups(state_dir, chat_id))


if __name__ == "__main__":
    unittest.main()
