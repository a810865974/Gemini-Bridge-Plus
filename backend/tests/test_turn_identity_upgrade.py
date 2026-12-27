"""Tests for one-time idempotent native (chat_id, rid) history upgrade."""
from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from gemini_bridge.gembridge_ext import hud_card_marks, hud_org, turn_identity_upgrade


def _init_control_db(db_path: Path, activity_rows: list[tuple[int, str, str, str, str]]) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            """
            CREATE TABLE activity(
                seq INTEGER PRIMARY KEY,
                action TEXT,
                chat_id TEXT,
                turn_id TEXT,
                turn_prompt TEXT
            )
            """
        )
        conn.executemany(
            "INSERT INTO activity(seq, action, chat_id, turn_id, turn_prompt) VALUES (?, ?, ?, ?, ?)",
            activity_rows,
        )
        conn.commit()


def _init_transcripts_db(
    db_path: Path,
    *,
    turns: list[tuple[int, str, str, str, str, str, str]],
    sync_rows: list[tuple[str, str, str, str, str]],
    include_rid_col: bool = True,
) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        rid_ddl = "rid TEXT NOT NULL DEFAULT ''," if include_rid_col else ""
        conn.execute(
            f"""
            CREATE TABLE chat_turns(
                id INTEGER PRIMARY KEY,
                chat_id TEXT NOT NULL,
                chat_title TEXT NOT NULL DEFAULT '',
                task_group_id TEXT NOT NULL DEFAULT '',
                turn_id TEXT NOT NULL DEFAULT '',
                {rid_ddl}
                turn_hash TEXT NOT NULL,
                user_text TEXT NOT NULL,
                assistant_text TEXT NOT NULL,
                ai_summary TEXT NOT NULL DEFAULT '',
                media_json TEXT NOT NULL DEFAULT '[]',
                created_ts REAL NOT NULL
            )
            """
        )
        conn.execute("CREATE TABLE chat_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.execute("INSERT INTO chat_meta(key, value) VALUES ('chat_revision', '1')")
        conn.execute(
            """
            CREATE TABLE card_sync(
                chat_id TEXT NOT NULL,
                chat_title TEXT NOT NULL DEFAULT '',
                card_id TEXT NOT NULL,
                target_turn_id TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL,
                reason TEXT NOT NULL DEFAULT '',
                attempt_count INTEGER NOT NULL DEFAULT 0,
                next_attempt_at REAL NOT NULL DEFAULT 0,
                lease_until REAL NOT NULL DEFAULT 0,
                attempt_id TEXT NOT NULL DEFAULT '',
                revision INTEGER NOT NULL DEFAULT 1,
                updated_ts REAL NOT NULL DEFAULT 100.0,
                manual INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(chat_id, card_id)
            )
            """
        )
        if include_rid_col:
            conn.executemany(
                """
                INSERT INTO chat_turns(
                    id, chat_id, task_group_id, turn_id, rid, turn_hash, user_text, assistant_text, created_ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'reply', 100.0)
                """,
                turns,
            )
        else:
            conn.executemany(
                """
                INSERT INTO chat_turns(
                    id, chat_id, task_group_id, turn_id, turn_hash, user_text, assistant_text, created_ts
                ) VALUES (?, ?, ?, ?, ?, ?, 'reply', 100.0)
                """,
                [(i, c, g, tid, h, u) for i, c, g, tid, _rid, h, u in turns],
            )
        conn.executemany(
            """
            INSERT INTO card_sync(chat_id, card_id, target_turn_id, status, reason)
            VALUES (?, ?, ?, ?, ?)
            """,
            sync_rows,
        )
        conn.commit()


class TestTurnIdentityUpgrade(unittest.TestCase):
    def test_wal_safe_backup_and_idempotent_second_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            _init_control_db(
                state / "control.sqlite3",
                [
                    (10, "policy.save", "chat_a", "1111222233334444", "ignored hidden"),
                    (12, "read_file", "chat_a", "1111222233334444", "inspect repo status and logs"),
                    (15, "edit_file", "chat_a", "1111222233334444", "inspect repo status and logs"),
                ],
            )
            _init_transcripts_db(
                state / "chat_transcripts.sqlite3",
                turns=[
                    (1, "chat_a", "ops_12", "1111222233334444", "", "h1", "inspect repo status and logs"),
                    (2, "chat_a", "", "1111222233334444", "", "h2", "duplicate rid row must not fail"),
                    (3, "chat_a", "", "aabbccddeeff1122", "", "h3", "valid second turn"),
                ],
                sync_rows=[],
                include_rid_col=False,
            )
            hud_card_marks.set_card_note(state, card_key="legacy_key@1", note="important note")
            hud_org.rename_hud_item(state, scope="card", key="legacy_key@1", title="Custom Title")

            res1 = turn_identity_upgrade.run_turn_identity_upgrade(state)
            self.assertTrue(res1["ok"])
            self.assertFalse(res1["skipped"])
            self.assertEqual(res1["summary"]["backfilledChatTurnsRid"], 2)
            self.assertEqual(res1["summary"]["backfilledTurnCards"], 1)

            backup_dir = Path(res1["backupPath"])
            self.assertTrue(backup_dir.is_dir())
            for name in ("control.sqlite3", "chat_transcripts.sqlite3", hud_card_marks.DB_FILENAME):
                bk = backup_dir / name
                self.assertTrue(bk.is_file(), f"missing backup {name}")
                with closing(sqlite3.connect(bk)) as conn:
                    self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertTrue((backup_dir / "hud_org.json").is_file())

            # Verify live DB upgrades
            with closing(sqlite3.connect(state / "chat_transcripts.sqlite3")) as conn:
                rids = dict(conn.execute("SELECT id, rid FROM chat_turns").fetchall())
                self.assertEqual(rids, {1: "1111222233334444", 2: "", 3: "aabbccddeeff1122"})
            with closing(sqlite3.connect(state / "control.sqlite3")) as conn:
                rows = conn.execute("SELECT chat_id, rid, first_visible_seq, card_id FROM turn_cards").fetchall()
                self.assertEqual(rows, [("chat_a", "1111222233334444", 12, "ops_12")])

            marker = json.loads((state / turn_identity_upgrade.MARKER_FILENAME).read_text(encoding="utf-8"))
            self.assertEqual(marker["version"], 1)
            self.assertEqual(marker["backupPath"], str(backup_dir))

            # Second run must be idempotent and skip without creating another backup
            before_backups = sorted((state / "backups").iterdir())
            res2 = turn_identity_upgrade.run_turn_identity_upgrade(state)
            self.assertEqual(res2, {"ok": True, "skipped": True, "reason": "already_applied"})
            self.assertEqual(sorted((state / "backups").iterdir()), before_backups)

    def test_dry_run_makes_zero_mutations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            prompt_16056 = "请修复历史卡片误绑以及 orgKey 迁移稳定性问题"
            _init_control_db(
                state / "control.sqlite3",
                [
                    (16050, "read_file", "chat_d", "deadbeef0001@1", "另一条完全不相关的历史轮次提示词文本内容"),
                    (16056, "edit_file", "chat_d", "deadbeef0002@1", prompt_16056),
                    (16060, "read_file", "chat_d", "0123456789abcdef", "原生 RID 轮次用于测试 turn_cards 回填"),
                ],
            )
            _init_transcripts_db(
                state / "chat_transcripts.sqlite3",
                turns=[
                    (210, "chat_d", "ops_16050", "1122334455667788", "", "h210", prompt_16056),
                ],
                sync_rows=[
                    ("chat_d", "ops_16056", "deadbeef0002@1", "error", "retry_exhausted:target_turn_missing"),
                    ("chat_d", "ops_16060", "abcdef123456@2", "done", ""),
                    ("chat_d", "turn:abcdef123456@2", "abcdef123456@2", "error", "retry_exhausted"),
                ],
                include_rid_col=False,
            )
            hud_card_marks.set_card_starred(state, card_key="deadbeef0002@1", starred=True)
            hud_org.rename_hud_item(state, scope="card", key="deadbeef0002@1", title="Pinned")
            org_before = (state / "hud_org.json").read_text(encoding="utf-8")

            res = turn_identity_upgrade.run_turn_identity_upgrade(state, dry_run=True)
            self.assertTrue(res["ok"])
            self.assertFalse(res["skipped"])
            self.assertTrue(res["dryRun"])
            self.assertEqual(res["backupPath"], "")
            self.assertEqual(res["backedUpFiles"], [])
            self.assertEqual(res["summary"]["backfilledChatTurnsRid"], 1)
            self.assertEqual(res["summary"]["backfilledTurnCards"], 1)
            self.assertEqual(res["summary"]["repairedMisboundCards"], 1)
            self.assertEqual(res["summary"]["cleanedStaleTurnErrors"], 1)
            self.assertGreaterEqual(res["summary"]["frozenOrgKeys"], 2)

            # Assert zero mutations on disk
            self.assertFalse((state / "backups").exists())
            self.assertFalse((state / turn_identity_upgrade.MARKER_FILENAME).exists())
            self.assertEqual((state / "hud_org.json").read_text(encoding="utf-8"), org_before)
            with closing(sqlite3.connect(state / "chat_transcripts.sqlite3")) as conn:
                cols = {r[1] for r in conn.execute("PRAGMA table_info(chat_turns)").fetchall()}
                self.assertNotIn("rid", cols)
                grp = conn.execute("SELECT task_group_id FROM chat_turns WHERE id=210").fetchone()[0]
                self.assertEqual(grp, "ops_16050")
                sync_count = conn.execute("SELECT COUNT(*) FROM card_sync").fetchone()[0]
                self.assertEqual(sync_count, 3)
            with closing(sqlite3.connect(state / "control.sqlite3")) as conn:
                has_tc = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='turn_cards'"
                ).fetchone()
                self.assertIsNone(has_tc)

    def test_targeted_repair_fixes_misbound_ops_16056_without_corrupting_unrelated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            p_16056 = "请排查并修复 Batch 3 的历史轮次误绑与 orgKey 稳定性以及高置信度前缀校验相关问题"
            p_16050 = "这是一轮完全不同的数据库查询优化任务提示词内容"
            p_16040 = "这是一个正常已绑定的无关卡片，迁移绝不能改动它"
            p_ambig = "这条重复提示词会出现两次，因为不唯一所以绝不能误修"
            _init_control_db(
                state / "control.sqlite3",
                [
                    (16040, "read_file", "chat_1", "aaaa1111bbbb2222", p_16040),
                    (16050, "read_file", "chat_1", "cccc3333dddd4444", p_16050),
                    (16056, "edit_file", "chat_1", "feed1234abcd@1", p_16056),
                    (16070, "read_file", "chat_1", "eeee5555ffff6666", p_ambig),
                ],
            )
            _init_transcripts_db(
                state / "chat_transcripts.sqlite3",
                turns=[
                    (205, "chat_1", "ops_16040", "aaaa1111bbbb2222", "aaaa1111bbbb2222", "h205", p_16040),
                    (
                        210,
                        "chat_1",
                        "ops_16050",
                        "1122334455667788",
                        "1122334455667788",
                        "h210",
                        f"@Gemini Bridge {p_16056}，并补充额外上下文说明",
                    ),
                    (220, "chat_1", "", "7777888899990001", "", "h220", p_ambig),
                    (221, "chat_1", "", "7777888899990002", "", "h221", p_ambig),
                ],
                sync_rows=[
                    ("chat_1", "ops_16040", "aaaa1111bbbb2222", "done", ""),
                    ("chat_1", "ops_16056", "feed1234abcd@1", "error", "retry_exhausted:target_turn_missing"),
                    ("chat_1", "ops_16070", "eeee5555ffff6666", "error", "retry_exhausted:target_turn_missing"),
                ],
            )
            hud_card_marks.set_card_note(state, card_key="feed1234abcd@1", note="重点排查卡片")

            res = turn_identity_upgrade.run_turn_identity_upgrade(state)
            self.assertTrue(res["ok"])
            self.assertEqual(res["summary"]["repairedMisboundCards"], 1)

            with closing(sqlite3.connect(state / "chat_transcripts.sqlite3")) as conn:
                groups = dict(conn.execute("SELECT id, task_group_id FROM chat_turns").fetchall())
                self.assertEqual(groups[210], "ops_16056")
                self.assertEqual(groups[205], "ops_16040")
                self.assertEqual(groups[220], "")
                self.assertEqual(groups[221], "")

                sync_state = {
                    r[0]: (r[1], r[2])
                    for r in conn.execute("SELECT card_id, status, reason FROM card_sync").fetchall()
                }
                self.assertEqual(sync_state["ops_16056"], ("done", "repaired_misbound_turn"))
                self.assertEqual(sync_state["ops_16040"], ("done", ""))
                self.assertEqual(sync_state["ops_16070"], ("error", "retry_exhausted:target_turn_missing"))

            org = hud_org.load_hud_org(state)
            self.assertEqual(org["cardOrgKeyMap"].get("ops_16056"), "feed1234abcd@1")
            self.assertEqual(org["cardOrgKeyMap"].get("1122334455667788"), "feed1234abcd@1")

    def test_cleans_stale_turn_duplicate_error_only_when_same_chat_ops_done(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            _init_transcripts_db(
                state / "chat_transcripts.sqlite3",
                turns=[
                    (1, "chat_x", "ops_201", "fedcba654321@3", "fedcba6543210001", "h1", "same rid turn"),
                ],
                sync_rows=[
                    ("chat_x", "ops_200", "abcdef123456@2", "done", ""),
                    ("chat_x", "turn:abcdef123456@2", "abcdef123456@2", "error", "retry_exhausted"),
                    ("chat_x", "turn:abcdef123456@9", "abcdef123456@9", "error", "retry_exhausted"),
                    ("chat_x", "ops_201", "fedcba6543210001", "done", ""),
                    ("chat_x", "turn:fedcba654321@3", "fedcba654321@3", "error", "retry_exhausted"),
                    ("chat_x", "turn:999988887777@1", "999988887777@1", "error", "retry_exhausted"),
                    ("chat_y", "turn:abcdef123456@2", "abcdef123456@2", "error", "retry_exhausted"),
                    ("chat_y", "ops_300", "abcdef123456@2", "error", "still_failed"),
                ],
            )
            res = turn_identity_upgrade.run_turn_identity_upgrade(state)
            self.assertTrue(res["ok"])
            self.assertEqual(res["summary"]["cleanedStaleTurnErrors"], 2)

            with closing(sqlite3.connect(state / "chat_transcripts.sqlite3")) as conn:
                remaining = {
                    (r[0], r[1]) for r in conn.execute("SELECT chat_id, card_id FROM card_sync").fetchall()
                }
            # Exact target match and confirmed same 16-hex RID match are deleted.
            self.assertNotIn(("chat_x", "turn:abcdef123456@2"), remaining)
            self.assertNotIn(("chat_x", "turn:fedcba654321@3"), remaining)
            # Same 12-hex prefix with different epoch is PRESERVED and logged in diagnostics.
            self.assertIn(("chat_x", "turn:abcdef123456@9"), remaining)
            preserved = res["diagnostics"]["preserved_same_prefix_turns"]
            self.assertEqual([p["card_id"] for p in preserved], ["turn:abcdef123456@9"])
            self.assertIn(("chat_x", "ops_200"), remaining)
            self.assertIn(("chat_x", "turn:999988887777@1"), remaining)
            self.assertIn(("chat_y", "turn:abcdef123456@2"), remaining)
            self.assertIn(("chat_y", "ops_300"), remaining)

    def test_repair_updates_card_turn_members_from_empty_owner_and_cleans_stale_turn_same_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            p_target = "请修复空 owner 历史轮次的 card_turn_members 并在同次运行清理过期错误"
            _init_control_db(
                state / "control.sqlite3",
                [
                    (16050, "read_file", "chat_m", "1111000022220000", "无关的更早卡片提示词内容文本"),
                    (16056, "edit_file", "chat_m", "aabbccddeeff0011", p_target),
                ],
            )
            _init_transcripts_db(
                state / "chat_transcripts.sqlite3",
                turns=[
                    (301, "chat_m", "", "aabbccddeeff0011", "aabbccddeeff0011", "h301", p_target),
                ],
                sync_rows=[
                    ("chat_m", "ops_16056", "aabbccddeeff0011", "error", "retry_exhausted:target_turn_missing"),
                    ("chat_m", "turn:aabbccddeeff0011", "aabbccddeeff0011", "error", "retry_exhausted"),
                    ("chat_m", "turn:aabbccddeeff@2", "aabbccddeeff@2", "error", "retry_exhausted"),
                ],
            )
            with closing(sqlite3.connect(state / "chat_transcripts.sqlite3")) as conn:
                conn.executescript(
                    """
                    CREATE TABLE card_turn_members (
                        chat_id TEXT NOT NULL, card_id TEXT NOT NULL, turn_row_id INTEGER NOT NULL,
                        rid TEXT NOT NULL DEFAULT '', seq_order INTEGER NOT NULL,
                        PRIMARY KEY(chat_id, card_id, turn_row_id)
                    );
                    INSERT INTO card_turn_members VALUES ('chat_m', 'ops_16050', 301, 'aabbccddeeff0011', 0);
                    """
                )
                conn.commit()

            dry = turn_identity_upgrade.run_turn_identity_upgrade(state, dry_run=True)
            self.assertEqual(dry["summary"]["repairedMisboundCards"], 1)
            self.assertEqual(dry["summary"]["cleanedStaleTurnErrors"], 1)
            self.assertEqual([p["card_id"] for p in dry["diagnostics"]["preserved_same_prefix_turns"]], ["turn:aabbccddeeff@2"])

            res = turn_identity_upgrade.run_turn_identity_upgrade(state)
            self.assertEqual(res["summary"]["repairedMisboundCards"], 1)
            self.assertEqual(res["summary"]["cleanedStaleTurnErrors"], 1)

            with closing(sqlite3.connect(state / "chat_transcripts.sqlite3")) as conn:
                self.assertEqual(conn.execute("SELECT task_group_id FROM chat_turns WHERE id=301").fetchone()[0], "ops_16056")
                members = conn.execute(
                    "SELECT chat_id, card_id, turn_row_id, rid, seq_order FROM card_turn_members ORDER BY card_id"
                ).fetchall()
                self.assertEqual(members, [("chat_m", "ops_16056", 301, "aabbccddeeff0011", 0)])
                sync_cards = {r[0] for r in conn.execute("SELECT card_id FROM card_sync").fetchall()}
                self.assertEqual(sync_cards, {"ops_16056", "turn:aabbccddeeff@2"})

    def test_ops_16056_real_incident_with_list_markers_repairs_while_loose_prefix_and_rid_conflict_rejected(self) -> None:
        for user_text in (
            "1. 请检查问题\n2. 修复卡片归属并更新测试",
            "请检查问题 修复卡片归属并更新测试",
        ):
            with tempfile.TemporaryDirectory() as tmp:
                state = Path(tmp)
                real_cid = "68a18f6e4c329829"
                loose_25 = "请帮我查看当前项目的构建状态日志以及完整测试报告结果"
                _init_control_db(
                    state / "control.sqlite3",
                    [
                        (16075, "read_file", real_cid, "bbbb111122223333", "完全不同的另一轮任务提示词内容"),
                        (16056, "edit_file", real_cid, "fa53723aed12", "请检查问题 修复卡片归属..."),
                        (16080, "read_file", real_cid, "cccc11112222@1", loose_25),
                        (16090, "read_file", real_cid, "1111111111111111", "完全一致的精确正文但是原生 RID 冲突绝不能误修"),
                    ],
                )
                _init_transcripts_db(
                    state / "chat_transcripts.sqlite3",
                    turns=[
                        (210, real_cid, "ops_16075", "fa53723aed12", "", "h210", user_text),
                        (211, real_cid, "ops_16075", "dddd11112222@1", "", "h211", f"{loose_25}以及附加的部署流水线输出"),
                        (212, real_cid, "", "2222222222222222", "2222222222222222", "h212", "完全一致的精确正文但是原生 RID 冲突绝不能误修"),
                    ],
                    sync_rows=[
                        (real_cid, "ops_16056", "fa53723aed12", "error", "retry_exhausted:target_turn_missing"),
                        (real_cid, "ops_16080", "cccc11112222@1", "error", "retry_exhausted:target_turn_missing"),
                        (real_cid, "ops_16090", "1111111111111111", "error", "retry_exhausted:target_turn_missing"),
                    ],
                )
                res = turn_identity_upgrade.run_turn_identity_upgrade(state)
                self.assertEqual(res["summary"]["repairedMisboundCards"], 1)
                with closing(sqlite3.connect(state / "chat_transcripts.sqlite3")) as conn:
                    groups = dict(conn.execute("SELECT id, task_group_id FROM chat_turns").fetchall())
                    self.assertEqual(groups[210], "ops_16056")
                    self.assertEqual(groups[211], "ops_16075")
                    self.assertEqual(groups[212], "")
                    statuses = dict(conn.execute("SELECT card_id, status FROM card_sync").fetchall())
                    self.assertEqual(statuses["ops_16056"], "done")
                    self.assertEqual(statuses["ops_16080"], "error")
                    self.assertEqual(statuses["ops_16090"], "error")
                unproven = {u["card_id"]: u["reason"] for u in res["diagnostics"]["unproven_misbound_cards"]}
                self.assertEqual(unproven["ops_16080"], "no_high_confidence_match")
                self.assertEqual(unproven["ops_16090"], "conflicting_native_rid")

    def test_allowlist_requires_all_evidence_and_normal_exact_requires_independent_proof(self) -> None:
        real_cid = "68a18f6e4c329829"
        # 1. Allowlist rejects empty owner, mismatched turn_id, or mismatched row_id.
        for row_id, owner, tid in (
            (210, "", "fa53723aed12"),
            (210, "ops_16075", "deadbeef9999"),
            (219, "ops_16075", "fa53723aed12"),
        ):
            with tempfile.TemporaryDirectory() as tmp:
                state = Path(tmp)
                _init_control_db(
                    state / "control.sqlite3",
                    [
                        (16075, "read_file", real_cid, "bbbb111122223333", "完全不同的另一轮任务提示词内容"),
                        (16056, "edit_file", real_cid, "fa53723aed12", "请检查问题 修复卡片归属..."),
                    ],
                )
                _init_transcripts_db(
                    state / "chat_transcripts.sqlite3",
                    turns=[(row_id, real_cid, owner, tid, "", "h210", "请检查问题 修复卡片归属并更新测试")],
                    sync_rows=[(real_cid, "ops_16056", "fa53723aed12", "error", "retry_exhausted:target_turn_missing")],
                )
                res = turn_identity_upgrade.run_turn_identity_upgrade(state)
                self.assertEqual(res["summary"]["repairedMisboundCards"], 0)
                unproven = {u["card_id"]: u["reason"] for u in res["diagnostics"]["unproven_misbound_cards"]}
                self.assertEqual(unproven["ops_16056"], "no_high_confidence_match")

        # 2. Normal exact a==b (>=20 chars) WITHOUT native RID match or misbound+tight-ts is rejected.
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            p_pure = "普通聊天精确重合长文本但没有任何原生RID或错绑证据"
            p_far = "被其他卡片错绑但时间间隔远超窗口且没有原生RID的长文本"
            _init_control_db(
                state / "control.sqlite3",
                [
                    (16050, "read_file", "chat_n", "aaaa00001111@1", "另一张卡片的原始提示词完全不同"),
                    (16060, "edit_file", "chat_n", "bbbb00002222@1", p_pure),
                    (16061, "edit_file", "chat_n", "cccc00003333@1", p_far),
                ],
            )
            _init_transcripts_db(
                state / "chat_transcripts.sqlite3",
                turns=[
                    (10, "chat_n", "", "dddd00004444@1", "", "h10", p_pure),
                    (11, "chat_n", "ops_16050", "eeee00005555@1", "", "h11", p_far),
                ],
                sync_rows=[
                    ("chat_n", "ops_16060", "bbbb00002222@1", "error", "retry_exhausted:target_turn_missing"),
                    ("chat_n", "ops_16061", "cccc00003333@1", "error", "retry_exhausted:target_turn_missing"),
                ],
            )
            with closing(sqlite3.connect(state / "chat_transcripts.sqlite3")) as conn:
                conn.execute("UPDATE card_sync SET updated_ts=10000.0 WHERE card_id='ops_16061'")
                conn.commit()
            res = turn_identity_upgrade.run_turn_identity_upgrade(state)
            self.assertEqual(res["summary"]["repairedMisboundCards"], 0)
            unproven = {u["card_id"]: u["reason"] for u in res["diagnostics"]["unproven_misbound_cards"]}
            self.assertEqual(unproven["ops_16060"], "no_high_confidence_match")
            self.assertEqual(unproven["ops_16061"], "no_high_confidence_match")

    def test_done_ops_card_misbound_member_does_not_delete_other_rid_failed_turn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            rid_a = "aaaa111122223333"
            rid_b = "bbbb111122223333"
            rid_c = "cccc111122223333"
            _init_transcripts_db(
                state / "chat_transcripts.sqlite3",
                turns=[
                    (1, "chat_m2", "ops_500", rid_b, rid_b, "hb", "real owner of ops_500"),
                    (2, "chat_m2", "ops_500", rid_a, rid_a, "ha", "misbound rid_a hung under ops_500"),
                ],
                sync_rows=[
                    ("chat_m2", "ops_500", rid_b, "done", ""),
                    ("chat_m2", f"turn:{rid_a}", rid_a, "error", "retry_exhausted"),
                    ("chat_m2", f"turn:{rid_c}", rid_c, "error", "retry_exhausted"),
                ],
            )
            with closing(sqlite3.connect(state / "chat_transcripts.sqlite3")) as conn:
                conn.execute(
                    "CREATE TABLE turn_sync_jobs ("
                    "chat_id TEXT NOT NULL, rid TEXT NOT NULL, status TEXT NOT NULL, "
                    "PRIMARY KEY(chat_id, rid))"
                )
                conn.execute("INSERT INTO turn_sync_jobs VALUES (?, ?, 'done')", ("chat_m2", rid_c))
                conn.commit()

            res = turn_identity_upgrade.run_turn_identity_upgrade(state)
            self.assertEqual(res["summary"]["cleanedStaleTurnErrors"], 1)
            with closing(sqlite3.connect(state / "chat_transcripts.sqlite3")) as conn:
                remaining = {r[0] for r in conn.execute("SELECT card_id FROM card_sync").fetchall()}
            self.assertIn(f"turn:{rid_a}", remaining)
            self.assertNotIn(f"turn:{rid_c}", remaining)

    def test_allowlist_rejects_epoch_suffix_and_owner_protected_on_legacy_match_or_missing_evidence(self) -> None:
        real_cid = "68a18f6e4c329829"
        # 1. Allowlist requires strict equality on turn_id (fa53723aed12@1 must NOT match fa53723aed12).
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            _init_control_db(
                state / "control.sqlite3",
                [
                    (16075, "read_file", real_cid, "bbbb111122223333", "完全不同的另一轮任务提示词内容"),
                    (16056, "edit_file", real_cid, "fa53723aed12", "请检查问题 修复卡片归属..."),
                ],
            )
            _init_transcripts_db(
                state / "chat_transcripts.sqlite3",
                turns=[(210, real_cid, "ops_16075", "fa53723aed12@1", "", "h210", "请检查问题 修复卡片归属并更新测试")],
                sync_rows=[(real_cid, "ops_16056", "fa53723aed12", "error", "retry_exhausted:target_turn_missing")],
            )
            res = turn_identity_upgrade.run_turn_identity_upgrade(state)
            self.assertEqual(res["summary"]["repairedMisboundCards"], 0)
            unproven = {u["card_id"]: u["reason"] for u in res["diagnostics"]["unproven_misbound_cards"]}
            self.assertEqual(unproven["ops_16056"], "no_high_confidence_match")

        # 2. Owner card missing prompt but matching full legacy turn_id OR lacking all falsifiable evidence
        #    must NOT have its turn stolen by another card even with identical prompt and tight timestamp.
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            shared_p = "这是一段精确重合且在紧密时间窗内但原卡缺少提示词或缺少证据的正文"
            _init_control_db(
                state / "control.sqlite3",
                [
                    (16070, "read_file", "chat_p11", "deadbeef1234@2", ""),
                    (16071, "read_file", "chat_p11", "", ""),
                    (16080, "edit_file", "chat_p11", "aaaa00001111@1", shared_p),
                    (16081, "edit_file", "chat_p11", "bbbb00002222@1", shared_p),
                ],
            )
            _init_transcripts_db(
                state / "chat_transcripts.sqlite3",
                turns=[
                    (10, "chat_p11", "ops_16070", "DEADBEEF1234@2", "", "h10", shared_p),
                    (11, "chat_p11", "ops_16071", "cccc00003333@1", "", "h11", shared_p),
                ],
                sync_rows=[
                    ("chat_p11", "ops_16080", "aaaa00001111@1", "error", "retry_exhausted:target_turn_missing"),
                    ("chat_p11", "ops_16081", "bbbb00002222@1", "error", "retry_exhausted:target_turn_missing"),
                ],
            )
            res = turn_identity_upgrade.run_turn_identity_upgrade(state)
            self.assertEqual(res["summary"]["repairedMisboundCards"], 0)
            with closing(sqlite3.connect(state / "chat_transcripts.sqlite3")) as conn:
                groups = dict(conn.execute("SELECT id, task_group_id FROM chat_turns").fetchall())
            self.assertEqual(groups, {10: "ops_16070", 11: "ops_16071"})
            unproven = {u["card_id"]: u["reason"] for u in res["diagnostics"]["unproven_misbound_cards"]}
            self.assertEqual(unproven["ops_16080"], "no_high_confidence_match")
            self.assertEqual(unproven["ops_16081"], "no_high_confidence_match")

    def test_ambiguous_one_to_many_legacy_turn_id_never_deletes_unrelated_failed_turn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            rid_a = "aaaa111122223333"
            rid_b = "bbbb111122223333"
            rid_a2 = "aaaa222233334444"
            rid_b2 = "bbbb222233334444"
            rid_c = "cccc111122223333"
            ambig_tid = "abcd12345678@1"
            ambig_tid_2 = "bcde12345678@1"
            unique_tid = "ef0011223344@1"
            _init_transcripts_db(
                state / "chat_transcripts.sqlite3",
                turns=[
                    (1, "chat_amb", "ops_600", ambig_tid, rid_a, "h1", "turn A sharing legacy hash"),
                    (2, "chat_amb", "", ambig_tid, rid_b, "h2", "turn B sharing legacy hash"),
                    (3, "chat_amb", "ops_601", ambig_tid_2, rid_a2, "h3", "turn A2"),
                    (4, "chat_amb", "", ambig_tid_2, rid_b2, "h4", "turn B2"),
                    (5, "chat_amb", "ops_602", unique_tid, rid_c, "h5", "unique 1-to-1 legacy turn"),
                ],
                sync_rows=[
                    # Case A: ops_600 done on 1-to-many legacy tid -> must NOT mark rid_b done or delete turn:rid_b.
                    ("chat_amb", "ops_600", ambig_tid, "done", ""),
                    ("chat_amb", f"turn:{rid_b}", rid_b, "error", "retry_exhausted"),
                    # Case B: ops_601 done on rid_a2 -> pending turn:ambig_tid_2 maps to {rid_a2, rid_b2}, must preserve & diagnose.
                    ("chat_amb", "ops_601", rid_a2, "done", ""),
                    ("chat_amb", f"turn:{ambig_tid_2}", ambig_tid_2, "error", "retry_exhausted"),
                    # Case C: unique 1-to-1 legacy tid still cleaned cleanly.
                    ("chat_amb", "ops_602", rid_c, "done", ""),
                    ("chat_amb", f"turn:{unique_tid}", unique_tid, "error", "retry_exhausted"),
                ],
            )
            res = turn_identity_upgrade.run_turn_identity_upgrade(state)
            self.assertEqual(res["summary"]["cleanedStaleTurnErrors"], 1)
            with closing(sqlite3.connect(state / "chat_transcripts.sqlite3")) as conn:
                remaining = {r[0] for r in conn.execute("SELECT card_id FROM card_sync").fetchall()}
            self.assertIn(f"turn:{rid_b}", remaining)
            self.assertIn(f"turn:{ambig_tid_2}", remaining)
            self.assertNotIn(f"turn:{unique_tid}", remaining)
            preserved = {p["card_id"]: p for p in res["diagnostics"]["preserved_same_prefix_turns"]}
            self.assertEqual(preserved[f"turn:{ambig_tid_2}"].get("reason"), "ambiguous_legacy_turn_id")

    def test_misbound_repairs_prioritize_native_rid_tier_and_reject_same_tier_ties(self) -> None:
        shared_p = "这是一段长度足够的重复测试提示词用于验证按证据优先级分配"
        rid_r = "deadbeef11112222"
        # 1. ops_100 (earlier card_id, legacy hash Tier 3) vs ops_101 (exact native RID Tier 1):
        #    Tier 1 native RID MUST win instead of first-come-first-served ops_100.
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            _init_control_db(
                state / "control.sqlite3",
                [
                    (90, "read_file", "chat_tier", "9999000011112222", "完全无关的另一段较长提示词内容文本"),
                    (100, "edit_file", "chat_tier", "aaaa00001111@1", shared_p),
                    (101, "edit_file", "chat_tier", rid_r, shared_p),
                ],
            )
            _init_transcripts_db(
                state / "chat_transcripts.sqlite3",
                turns=[(50, "chat_tier", "ops_90", rid_r, rid_r, "h50", shared_p)],
                sync_rows=[
                    ("chat_tier", "ops_100", "aaaa00001111@1", "error", "retry_exhausted:target_turn_missing"),
                    ("chat_tier", "ops_101", rid_r, "error", "retry_exhausted:target_turn_missing"),
                ],
            )
            res = turn_identity_upgrade.run_turn_identity_upgrade(state)
            self.assertEqual(res["summary"]["repairedMisboundCards"], 1)
            with closing(sqlite3.connect(state / "chat_transcripts.sqlite3")) as conn:
                owner = conn.execute("SELECT task_group_id FROM chat_turns WHERE id=50").fetchone()[0]
                sync_map = dict(conn.execute("SELECT card_id, status FROM card_sync").fetchall())
            self.assertEqual(owner, "ops_101")
            self.assertEqual(sync_map, {"ops_100": "error", "ops_101": "done"})
            unproven = {u["card_id"]: u["reason"] for u in res["diagnostics"]["unproven_misbound_cards"]}
            self.assertIn("ops_100", unproven)

        # 2. Same-tier tie (ops_200 & ops_201 both Tier 3 on same row) -> both rejected as ambiguous_candidates.
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            _init_control_db(
                state / "control.sqlite3",
                [
                    (190, "read_file", "chat_tie", "8888000011112222", "完全无关的另一段较长提示词内容文本"),
                    (200, "edit_file", "chat_tie", "bbbb00001111@1", shared_p),
                    (201, "edit_file", "chat_tie", "cccc00001111@1", shared_p),
                ],
            )
            _init_transcripts_db(
                state / "chat_transcripts.sqlite3",
                turns=[(60, "chat_tie", "ops_190", "dddd00001111@1", "", "h60", shared_p)],
                sync_rows=[
                    ("chat_tie", "ops_200", "bbbb00001111@1", "error", "retry_exhausted:target_turn_missing"),
                    ("chat_tie", "ops_201", "cccc00001111@1", "error", "retry_exhausted:target_turn_missing"),
                ],
            )
            res = turn_identity_upgrade.run_turn_identity_upgrade(state)
            self.assertEqual(res["summary"]["repairedMisboundCards"], 0)
            with closing(sqlite3.connect(state / "chat_transcripts.sqlite3")) as conn:
                owner = conn.execute("SELECT task_group_id FROM chat_turns WHERE id=60").fetchone()[0]
            self.assertEqual(owner, "ops_190")
            unproven = {u["card_id"]: u["reason"] for u in res["diagnostics"]["unproven_misbound_cards"]}
            self.assertEqual(unproven, {"ops_200": "ambiguous_candidates", "ops_201": "ambiguous_candidates"})

    def test_one_to_many_legacy_done_card_does_not_bypass_ambiguity_via_exact_hit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            legacy_h = "face12345678@1"
            rid_1, rid_2 = "1111222233334444", "5555666677778888"
            _init_transcripts_db(
                state / "chat_transcripts.sqlite3",
                turns=[
                    (1, "chat_exact_amb", "ops_700", legacy_h, rid_1, "h1", "first turn with legacy hash"),
                    (2, "chat_exact_amb", "", legacy_h, rid_2, "h2", "second turn sharing legacy hash"),
                ],
                sync_rows=[
                    ("chat_exact_amb", "ops_700", legacy_h, "done", ""),
                    ("chat_exact_amb", f"turn:{legacy_h}", legacy_h, "error", "retry_exhausted"),
                ],
            )
            res = turn_identity_upgrade.run_turn_identity_upgrade(state)
            self.assertEqual(res["summary"]["cleanedStaleTurnErrors"], 0)
            with closing(sqlite3.connect(state / "chat_transcripts.sqlite3")) as conn:
                remaining = {r[0] for r in conn.execute("SELECT card_id FROM card_sync").fetchall()}
            self.assertIn(f"turn:{legacy_h}", remaining)
            preserved = {p["card_id"]: p for p in res["diagnostics"]["preserved_same_prefix_turns"]}
            self.assertEqual(preserved[f"turn:{legacy_h}"].get("reason"), "ambiguous_legacy_turn_id")

    def test_exact_native_rid_enters_tier1_even_with_short_or_mismatched_prompt(self) -> None:
        long_p = "这是一段足够长的完整历史提示词用于被旧哈希弱证据卡片匹配并尝试抢占"
        rid_r1, rid_r2 = "cafe000011112222", "cafe000033334444"
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            _init_control_db(
                state / "control.sqlite3",
                [
                    (290, "read_file", "chat_p1_rid", "9999000011112222", "完全无关的旧归属卡片长提示词内容文本"),
                    # Card B (earlier id, legacy hash + exact long prompt) vs Card A (exact native RID + 4-char prompt).
                    (300, "edit_file", "chat_p1_rid", "aaaa00001111@1", long_p),
                    (301, "edit_file", "chat_p1_rid", rid_r1, "继续修吧"),
                    # Card B2 (legacy hash + exact long prompt) vs Card A2 (exact native RID + truncated/mismatched prompt).
                    (400, "edit_file", "chat_p1_rid", "bbbb00002222@1", long_p),
                    (401, "edit_file", "chat_p1_rid", rid_r2, "截断不匹配..."),
                ],
            )
            _init_transcripts_db(
                state / "chat_transcripts.sqlite3",
                turns=[
                    (70, "chat_p1_rid", "ops_290", rid_r1, rid_r1, "h70", long_p),
                    (71, "chat_p1_rid", "ops_290", rid_r2, rid_r2, "h71", long_p),
                ],
                sync_rows=[
                    ("chat_p1_rid", "ops_300", "aaaa00001111@1", "error", "retry_exhausted:target_turn_missing"),
                    ("chat_p1_rid", "ops_301", rid_r1, "error", "retry_exhausted:target_turn_missing"),
                    ("chat_p1_rid", "ops_400", "bbbb00002222@1", "error", "retry_exhausted:target_turn_missing"),
                    ("chat_p1_rid", "ops_401", rid_r2, "error", "retry_exhausted:target_turn_missing"),
                ],
            )
            res = turn_identity_upgrade.run_turn_identity_upgrade(state)
            self.assertEqual(res["summary"]["repairedMisboundCards"], 2)
            with closing(sqlite3.connect(state / "chat_transcripts.sqlite3")) as conn:
                owners = dict(conn.execute("SELECT id, task_group_id FROM chat_turns").fetchall())
                sync_map = dict(conn.execute("SELECT card_id, status FROM card_sync").fetchall())
            self.assertEqual(owners, {70: "ops_301", 71: "ops_401"})
            self.assertEqual(
                sync_map,
                {"ops_300": "error", "ops_301": "done", "ops_400": "error", "ops_401": "done"},
            )
            unproven = {u["card_id"]: u["reason"] for u in res["diagnostics"]["unproven_misbound_cards"]}
            self.assertIn("ops_300", unproven)
            self.assertIn("ops_400", unproven)
            self.assertNotIn("ops_301", unproven)
            self.assertNotIn("ops_401", unproven)


if __name__ == "__main__":
    unittest.main()
