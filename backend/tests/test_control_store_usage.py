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
