from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch

from gemini_bridge import control_store
from gemini_bridge.control_store import Store
from gemini_bridge.gembridge_ext import hub_diagnostics
from gemini_bridge.gembridge_ext.multi_engine import manager, session_store


class EngineUsageTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "usage.db", persistent_pool=False)
        self.addCleanup(self.store.close)

    def test_project_window_before_limit_and_explicit_union(self):
        with self.store.tx() as db:
            db.executemany(
                "INSERT INTO engine_usage_records "
                "(job_id, project_id, started_ts, finished_ts, engine, status) "
                "VALUES (?, ?, ?, ?, 'codex', 'completed')",
                [
                    ("old", "A", 1, 2), ("a1", "A", 9, 11), ("a2", "A", 12, 25),
                    ("b1", "B", 13, 14), ("b2", "B", 14, 15), ("b3", "B", 15, 16),
                ],
            )
        options = dict(project_id="A", time_window=(10, 20), limit=2)
        rows = self.store.list_engine_usage(**options)
        self.assertEqual([r["jobId"] for r in rows], ["a2", "a1"])
        rows = self.store.list_engine_usage(**options, job_ids={"old", "a2", "b3"})
        self.assertEqual([r["jobId"] for r in rows], ["a2", "a1", "old"])

    def test_changed_files_bad_json_and_non_list(self):
        with self.store.tx() as db:
            db.executemany(
                "INSERT INTO engine_usage_records "
                "(job_id, started_ts, finished_ts, engine, status, changed_files_json) "
                "VALUES (?, 1, 2, 'codex', 'completed', ?)",
                [("broken", "["), ("object", "{}"), ("list", '["a.py", null, "", 3]')],
            )
        rows = self.store.list_engine_usage()
        self.assertEqual(
            {r["jobId"]: r["changedFiles"] for r in rows},
            {"broken": [], "object": [], "list": ["a.py", "3"]},
        )

    def test_chunked_ids_without_previews(self):
        with self.store.tx() as db:
            db.executemany(
                "INSERT INTO engine_usage_records "
                "(job_id, started_ts, finished_ts, engine, status, summary_preview, prompt_preview) "
                "VALUES (?, 1, ?, ?, 'running', ?, 'prompt')",
                [(str(i), i + 1, "gemini_web" if i else "gemini_web_2", "done" if i else " ")
                 for i in range(501)],
            )
        rows = self.store.list_engine_usage(
            job_ids={str(i) for i in range(501)}, limit=1, include_previews=False,
            include_handoff_content=True,
        )
        self.assertEqual([r["jobId"] for r in rows], [str(i) for i in reversed(range(501))])
        self.assertEqual(rows[0]["status"], "completed")
        self.assertEqual(rows[-1]["status"], "interrupted")
        self.assertIsNone(rows[0]["tokenUsage"])
        for key in ("summaryPreview", "assistantPreview", "promptPreview"):
            self.assertEqual(rows[0][key], "")

    def test_stale_reap_failure_warns_rate_limited_and_returns_rows(self):
        with self.store.tx() as db:
            db.execute(
                "INSERT INTO engine_usage_records "
                "(job_id, started_ts, finished_ts, engine, status, summary_preview) "
                "VALUES ('stale-1', 1, 2, 'gemini_web', 'running', 'done')"
            )
        with (
            patch.object(
                self.store,
                "reap_stale_gemini_web_usage",
                side_effect=RuntimeError("db locked"),
            ) as reap,
            patch.object(control_store.time, "monotonic", side_effect=[100.0, 130.0, 160.0]),
            patch.object(control_store.logger, "warning") as warn,
        ):
            first = self.store.list_engine_usage()
            second = self.store.list_engine_usage()
            self.assertEqual(len(first), 1)
            self.assertEqual(first[0]["jobId"], "stale-1")
            self.assertEqual(first[0]["status"], "completed")
            self.assertEqual(len(second), 1)
            self.assertEqual(reap.call_count, 2)
            self.assertEqual(self.store._stale_reap_failures, 2)
            warn.assert_called_once()
            self.assertEqual(warn.call_args.args[1:], ("RuntimeError", reap.side_effect, 1))

            third = self.store.list_engine_usage()
            self.assertEqual(len(third), 1)
            self.assertEqual(reap.call_count, 3)
            self.assertEqual(self.store._stale_reap_failures, 3)
            self.assertEqual(warn.call_count, 2)
            self.assertEqual(warn.call_args.args[1:], ("RuntimeError", reap.side_effect, 3))

    def test_stale_reap_failure_thread_safe_counter_and_rate_limit(self):
        with self.store.tx() as db:
            db.execute(
                "INSERT INTO engine_usage_records "
                "(job_id, started_ts, finished_ts, engine, status, summary_preview) "
                "VALUES ('stale-concurrent', 1, 2, 'gemini_web', 'running', 'done')"
            )
        worker_count = 8
        barrier = threading.Barrier(worker_count)
        results: list[list[dict]] = []
        errors: list[BaseException] = []
        result_lock = threading.Lock()

        def worker():
            try:
                barrier.wait(timeout=5.0)
                rows = self.store.list_engine_usage()
                with result_lock:
                    results.append(rows)
            except BaseException as exc:  # pragma: no cover - surfaced by assertion
                with result_lock:
                    errors.append(exc)

        with (
            patch.object(
                self.store,
                "reap_stale_gemini_web_usage",
                side_effect=RuntimeError("db locked"),
            ),
            patch.object(control_store.time, "monotonic", return_value=100.0),
            patch.object(control_store.logger, "warning") as warn,
        ):
            threads = [threading.Thread(target=worker) for _ in range(worker_count)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10.0)
                self.assertFalse(t.is_alive())

        self.assertEqual(errors, [])
        self.assertEqual(len(results), worker_count)
        self.assertTrue(all(len(rows) == 1 for rows in results))
        self.assertEqual(self.store._stale_reap_failures, worker_count)
        warn.assert_called_once()

    def test_list_engine_usage_defensive_inputs(self):
        with self.store.tx() as db:
            db.executemany(
                "INSERT INTO engine_usage_records "
                "(job_id, project_id, started_ts, finished_ts, engine, status) "
                "VALUES (?, 'P', 10, 20, 'codex', 'completed')",
                [("a",), ("5",)],
            )
        rows = self.store.list_engine_usage(job_ids={"a", None, 5})
        self.assertEqual({r["jobId"] for r in rows}, {"a", "5"})
        self.assertEqual(self.store.list_engine_usage(job_ids={None, "   "}), [])
        self.assertEqual(len(self.store.list_engine_usage(limit="abc")), 2)
        self.assertEqual(len(self.store.list_engine_usage(limit=True)), 2)
        self.assertEqual(len(self.store.list_engine_usage(time_window=("abc", 10))), 2)
        self.assertEqual(len(self.store.list_engine_usage(time_window=(float("nan"), 10))), 2)
        self.assertEqual(len(self.store.list_engine_usage(limit=float("inf"))), 2)
        self.assertEqual(len(self.store.list_engine_usage(time_window=(10**400, 20))), 2)
        self.assertEqual(len(self.store.list_engine_usage(time_window=(10, 10**400))), 2)


class PersistenceDoctorTests(unittest.TestCase):
    def test_redaction_and_recovery(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            engine = manager.MultiEngineManager(directory)
            hub = Mock()
            hub.get_ui_summary.return_value = {}

            def check():
                report = hub_diagnostics.run_doctor(
                    directory, get_hub=lambda _: hub, probe_endpoint=Mock(),
                    resolve_launch_argv=lambda *_: ["npx"],
                )
                return next(c for c in report["checks"] if c["id"] == "session_persistence")

            with (
                patch.object(manager, "get_multi_engine_manager", return_value=engine) as get_manager,
                patch.object(hub_diagnostics, "probe_common_clis", return_value={}),
                patch.object(session_store, "write_json") as write,
                patch.object(session_store._LOG, "error"),
            ):
                self.assertEqual(check()["detail"], "正常")
                get_manager.assert_called_once_with(directory)
                write.side_effect = PermissionError(f"private message {tmp}")
                engine._save_session_entry("id", {})
                self.assertFalse(engine.persistence_status()["ok"])
                warning = check()
                self.assertEqual(warning["status"], "warn")
                self.assertEqual(warning["detail"], "sessions (PermissionError)，累计失败 1 次")
                self.assertNotIn(tmp, str(warning.values()))
                self.assertNotIn("private message", str(warning))

                write.side_effect = None
                engine._save_session_entry("id", {})
                self.assertEqual(engine.persistence_status(), {"ok": True, "failure_count": 1, "errors": {}})
                recovered = check()
                self.assertEqual(recovered["status"], "ok")
                self.assertEqual(recovered["detail"], "当前正常（进程内历史失败 1 次）")

                get_manager.side_effect = RuntimeError(tmp)
                unavailable = check()
                self.assertEqual(unavailable["status"], "warn")
                self.assertEqual(unavailable["detail"], "无法读取会话持久化状态")


class StoreCacheAndActivityIndexTests(unittest.TestCase):
    def test_get_store_reuses_instance_and_rebuilds_after_close_delete_or_replace(self):
        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "control.sqlite3"
            self.addCleanup(control_store.clear_store_cache, db_path)

            s1 = control_store.get_store(db_path)
            s2 = control_store.get_store(str(db_path))
            self.assertIs(s1, s2)

            s_other_inst = control_store.get_store(db_path, note_instance="inst-2")
            self.assertIsNot(s_other_inst, s1)
            self.assertIs(control_store.get_store(db_path, note_instance="inst-2"), s_other_inst)

            # Closing evicts self from cache and next get_store creates a fresh instance
            s1.close()
            s3 = control_store.get_store(db_path)
            self.assertIsNot(s3, s1)

            # Write marker row into s3, then delete and replace DB file externally
            with s3.tx() as db:
                db.execute("INSERT INTO connections(id, label) VALUES ('c1', 'old')")
            s3.close()
            s4 = control_store.get_store(db_path)
            with s4.read_snapshot() as db:
                self.assertEqual(
                    db.execute("SELECT label FROM connections WHERE id='c1'").fetchone()[0],
                    "old",
                )

            # Replace file with a brand-new SQLite database containing different data
            replacement = Path(tmp) / "replacement.sqlite3"
            fresh = Store(replacement, persistent_pool=False)
            with fresh.tx() as db:
                db.execute("INSERT INTO connections(id, label) VALUES ('c1', 'replaced')")
            fresh.close()

            for suffix in ("-wal", "-shm"):
                side = Path(f"{db_path}{suffix}")
                if side.exists():
                    side.unlink()
            replacement.replace(db_path)

            s5 = control_store.get_store(db_path)
            self.assertIsNot(s5, s4)
            with s5.read_snapshot() as db:
                self.assertEqual(
                    db.execute("SELECT label FROM connections WHERE id='c1'").fetchone()[0],
                    "replaced",
                )

            # Deleting the file entirely forces eviction and clean recreation
            s5.close()
            s6 = control_store.get_store(db_path)
            db_path.unlink()
            for suffix in ("-wal", "-shm"):
                side = Path(f"{db_path}{suffix}")
                if side.exists():
                    side.unlink()
            s7 = control_store.get_store(db_path)
            self.assertIsNot(s7, s6)
            self.assertTrue(db_path.is_file())
            with s7.read_snapshot() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM connections").fetchone()[0], 0)

    def test_activity_chat_seq_index_and_per_chat_null_empty_merge(self):
        with TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "activity.sqlite3", persistent_pool=False)
            self.addCleanup(store.close)
            with store.tx() as db:
                idx_row = db.execute(
                    "SELECT name FROM sqlite_master WHERE type='index' AND name='idx_activity_chat_seq'"
                ).fetchone()
                self.assertIsNotNone(idx_row)
                db.execute("INSERT INTO connections(id, label) VALUES ('conn1', 'Chrome')")
                db.executemany(
                    "INSERT INTO activity(aid, cid, project, action, status, created, summary, chat_id, turn_id) "
                    "VALUES (?, 'conn1', 'proj', 'read_file', 'ok', ?, 's', ?, ?)",
                    [
                        ("a1", 10.0, None, "t_null"),
                        ("a2", 11.0, "chat_a", "t_a1"),
                        ("a3", 12.0, "", "t_empty"),
                        ("a4", 13.0, "chat_b", "t_b1"),
                    ],
                )
            items, chat_has_more, has_more_chats = store.activity_per_chat(
                default_turns_per_chat=5, max_chats=10
            )
            self.assertFalse(has_more_chats)
            self.assertEqual(set(chat_has_more.keys()), {"", "chat_a", "chat_b"})
            self.assertEqual([it["turnId"] for it in items], ["t_b1", "t_empty", "t_a1", "t_null"])

    def test_hud_state_version_data_version_fast_path_and_mutation_invalidation(self):
        from gemini_bridge.gembridge_ext import hub_hud_ops

        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            db_path = directory / "control.sqlite3"
            store = Store(db_path, persistent_pool=True)
            try:
                req = {"limit": 10, "lang": "zh-CN"}
                with patch.object(
                    hub_hud_ops, "_query_hud_db_sig", wraps=hub_hud_ops._query_hud_db_sig
                ) as query_spy:
                    v1 = hub_hud_ops._hud_state_version(
                        directory, req, instance="inst", store=store, active_chat=None
                    )
                    self.assertEqual(query_spy.call_count, 1)

                    # Unchanged DB + unchanged non-DB dims hits PRAGMA data_version fast path
                    v2 = hub_hud_ops._hud_state_version(
                        directory, req, instance="inst", store=store, active_chat=None
                    )
                    self.assertEqual(v1, v2)
                    self.assertEqual(query_spy.call_count, 1)

                    # Non-DB change recomputes hash without re-querying DB tables
                    v_en = hub_hud_ops._hud_state_version(
                        directory, {"limit": 10, "lang": "en"}, instance="inst", store=store, active_chat=None
                    )
                    self.assertNotEqual(v_en, v1)
                    self.assertEqual(query_spy.call_count, 1)

                    # Cross-connection write (rw slot) bumps data_version and invalidates cache
                    store.record_engine_usage({
                        "jobId": "me_fastpath_1",
                        "engine": "codex",
                        "model": "gpt-5.4",
                        "status": "completed",
                        "startedTs": 100.0,
                        "finishedTs": 101.0,
                    })
                    v3 = hub_hud_ops._hud_state_version(
                        directory, req, instance="inst", store=store, active_chat=None
                    )
                    self.assertNotEqual(v3, v1)
                    self.assertEqual(query_spy.call_count, 2)
            finally:
                store.close()
                control_store.clear_store_cache(db_path)

    def test_sync_links_rename_bumps_hud_version_and_noop_preserves_cache(self):
        from gemini_bridge.gembridge_ext import hub_hud_ops

        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            db_path = directory / "control.sqlite3"
            store = Store(db_path, persistent_pool=True)
            try:
                req = {"limit": 10, "lang": "zh-CN"}
                store.sync_links("inst", {"c1": "Chrome"})
                with store.read_snapshot() as db:
                    meta_1 = int(db.execute("SELECT v FROM state_meta WHERE k='ui_meta'").fetchone()[0])

                with patch.object(
                    hub_hud_ops, "_query_hud_db_sig", wraps=hub_hud_ops._query_hud_db_sig
                ) as query_spy:
                    v1 = hub_hud_ops._hud_state_version(
                        directory, req, instance="inst", store=store, active_chat=None
                    )
                    self.assertEqual(query_spy.call_count, 1)

                    # Repeating identical sync_links must not bump state_meta or invalidate HUD cache.
                    store.sync_links("inst", {"c1": "Chrome"})
                    v2 = hub_hud_ops._hud_state_version(
                        directory, req, instance="inst", store=store, active_chat=None
                    )
                    self.assertEqual(v2, v1)
                    self.assertEqual(query_spy.call_count, 1)
                    with store.read_snapshot() as db:
                        meta_2 = int(db.execute("SELECT v FROM state_meta WHERE k='ui_meta'").fetchone()[0])
                    self.assertEqual(meta_2, meta_1)

                    # Equal-count rename must bump state_meta and invalidate old ETag.
                    store.sync_links("inst", {"c1": "Edge"})
                    v3 = hub_hud_ops._hud_state_version(
                        directory, req, instance="inst", store=store, active_chat=None
                    )
                    self.assertNotEqual(v3, v1)
                    self.assertEqual(query_spy.call_count, 2)
                    with store.read_snapshot() as db:
                        meta_3 = int(db.execute("SELECT v FROM state_meta WHERE k='ui_meta'").fetchone()[0])
                    self.assertEqual(meta_3, meta_1 + 1)

                    # Equal-count member switch must also bump state_meta and invalidate ETag.
                    store.sync_links("inst", {"c2": "Edge"})
                    v4 = hub_hud_ops._hud_state_version(
                        directory, req, instance="inst", store=store, active_chat=None
                    )
                    self.assertNotEqual(v4, v3)
                    self.assertEqual(query_spy.call_count, 3)
                    with store.read_snapshot() as db:
                        meta_4 = int(db.execute("SELECT v FROM state_meta WHERE k='ui_meta'").fetchone()[0])
                    self.assertEqual(meta_4, meta_1 + 2)
            finally:
                store.close()
                control_store.clear_store_cache(db_path)


class CorruptApprovalIsolationTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "approvals.db", persistent_pool=False)
        self.addCleanup(self.store.close)

    def test_approvals_isolates_corrupt_targets_args_and_snapshot(self):
        now = 2_000_000_000.0
        with self.store.tx() as db:
            db.execute("INSERT INTO connections(id, label) VALUES ('c1', 'Chrome')")
            db.executemany(
                "INSERT INTO approvals(id, instance, cid, project, action, targets, impact, diff, args, snapshot, "
                "revision, created, expires, status) VALUES (?, 'i1', 'c1', 'p1', ?, ?, 'imp', '', ?, ?, 1, ?, ?, 'pending')",
                [
                    ("a_cmd_bad", "run_command", "{bad-json", "{bad-args", "{bad-snap", now - 3, now + 600),
                    ("a_chk_bad", "run_checks", "[]", '{"commands": "not-a-list"}', '{"allowOptions": "bad"}', now - 2, now + 600),
                    ("a_ok", "write_file", '["src/a.py"]', None, '{"allowOptions": ["allow_once"]}', now - 1, now + 600),
                ],
            )
        page = self.store.approvals()
        by_id = {it["id"]: it for it in page["items"]}
        self.assertEqual(set(by_id), {"a_cmd_bad", "a_chk_bad", "a_ok"})
        self.assertEqual(by_id["a_cmd_bad"]["targets"], [])
        self.assertEqual(by_id["a_cmd_bad"]["cwd"], "")
        self.assertEqual(by_id["a_cmd_bad"]["risk"], "high")
        self.assertEqual(by_id["a_chk_bad"]["cwd"], "")
        self.assertEqual(by_id["a_chk_bad"]["commands"], [])
        self.assertEqual(by_id["a_chk_bad"]["risk"], "high")
        self.assertEqual(by_id["a_chk_bad"]["allowOptions"], [])
        self.assertEqual(by_id["a_ok"]["targets"], ["src/a.py"])
        self.assertEqual(by_id["a_ok"]["allowOptions"], ["allow_once"])

        real_item = Store.item

        def flaky_item(row):
            if row["id"] == "a_cmd_bad":
                raise RuntimeError("boom")
            return real_item(row)

        with patch.object(Store, "item", side_effect=flaky_item):
            page2 = self.store.approvals()
        self.assertEqual({it["id"] for it in page2["items"]}, {"a_chk_bad", "a_ok"})

        denied = self.store.decide("a_cmd_bad", "deny")
        self.assertEqual(denied["status"], "denied")

        with self.store.tx() as db:
            db.execute(
                "INSERT INTO approvals(id, instance, cid, project, action, targets, impact, diff, args, snapshot, "
                "revision, created, expires, status) VALUES ('a_exp_bad', 'i1', 'c1', 'p1', 'run_command', "
                "'{bad', 'imp', '', '{bad', '{bad-snap', 1, 1.0, 2.0, 'pending')",
            )
            self.store.expire(db)
        with self.store.read_snapshot() as db:
            exp_status = db.execute("SELECT status FROM approvals WHERE id='a_exp_bad'").fetchone()["status"]
        self.assertEqual(exp_status, "expired")

    def test_native_host_dispatch_catches_index_and_attribute_errors(self):
        from gemini_bridge import native_host

        with TemporaryDirectory() as td:
            directory = Path(td)
            (directory / "control.sqlite3").write_bytes(b"")
            for exc in (IndexError("bad index"), AttributeError("bad attr")):
                fake_store = Mock()
                fake_store.approvals.side_effect = exc
                with (
                    patch.object(native_host, "health", return_value=("i1", {})),
                    patch.object(native_host, "Store", return_value=fake_store),
                ):
                    reply = native_host.dispatch({"v": 1, "op": "approvals.list"}, directory=directory)
                self.assertFalse(reply["ok"])
                self.assertEqual(reply["error"]["code"], "invalid_request")
