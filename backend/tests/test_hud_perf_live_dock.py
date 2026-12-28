"""Unit tests for SQLite index/query optimizations, liveChangedFiles pipeline, and Win32 dock main-window filter."""
from __future__ import annotations

import asyncio
import ctypes
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from gemini_bridge.control_store import Store, clear_store_cache
from gemini_bridge.gembridge_ext import hub_hud_ops, win32_dock
from gemini_bridge.gembridge_ext.checkpoints import CheckpointStore
from gemini_bridge.gembridge_ext.multi_engine.agy_runner import _agy_event
from gemini_bridge.gembridge_ext.multi_engine.codex_rpc import _codex_item
from gemini_bridge.gembridge_ext.multi_engine.job_registry import JobRegistry
from gemini_bridge.gembridge_ext.multi_engine.job_runner import _JobRunState
from gemini_bridge.gembridge_ext.multi_engine.runtime import TurnRuntime, _friendly_tool_name, tool_label


class TestControlStoreIndexesAndQueries(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.db_path = self.root / "control.sqlite3"

    def tearDown(self) -> None:
        clear_store_cache()
        self._tmp.cleanup()

    def test_v1_to_v2_migration_drops_redundant_and_creates_new_indexes(self) -> None:
        # Simulate a v1 database with legacy idx_activity_chat_id.
        conn = sqlite3.connect(self.db_path)
        conn.executescript(
            """
            CREATE TABLE activity(
                seq INTEGER PRIMARY KEY AUTOINCREMENT, aid TEXT, cid TEXT, project TEXT,
                action TEXT, status TEXT, created REAL, summary TEXT, log TEXT,
                job_id TEXT, chat_id TEXT, chat_title TEXT, turn_id TEXT,
                turn_prompt TEXT, call_id TEXT, started REAL
            );
            CREATE INDEX idx_activity_chat_id ON activity(chat_id);
            PRAGMA user_version = 1;
            """
        )
        conn.close()

        store = Store(self.db_path, persistent_pool=False)
        with store.read_snapshot() as db:
            user_ver = db.execute("PRAGMA user_version").fetchone()[0]
            self.assertEqual(user_ver, 2)
            self.assertEqual(db.execute("PRAGMA cache_size").fetchone()[0], -16384)
            self.assertEqual(db.execute("PRAGMA temp_store").fetchone()[0], 2)
            idx_names = {
                row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
            }
            self.assertNotIn("idx_activity_chat_id", idx_names)
            for expected in (
                "idx_activity_chat_seq",
                "idx_activity_turn_id",
                "idx_activity_aid",
                "idx_activity_call_id",
                "idx_engine_usage_started_ts",
                "idx_engine_usage_running",
                "idx_approvals_created",
            ):
                self.assertIn(expected, idx_names)

    def test_activity_for_detail_by_call_id_and_per_chat_null_empty(self) -> None:
        store = Store(self.db_path, persistent_pool=False)
        with store.tx() as db:
            db.execute("INSERT INTO connections(id, label) VALUES ('c1', 'Gemini')")
            db.execute(
                "INSERT INTO activity(aid,cid,project,action,status,created,summary,log,job_id,chat_id,turn_id,call_id,started) "
                "VALUES (NULL,'c1','p1','agent_consult','completed',100.0,'s1','','me_1,me_2','chatA','turn1','call_abc',95.0)"
            )
            db.execute(
                "INSERT INTO activity(aid,cid,project,action,status,created,summary,log,job_id,chat_id,turn_id,call_id,started) "
                "VALUES (NULL,'c1','p1','read_file','succeeded',101.0,'s2','',NULL,NULL,NULL,NULL,100.5)"
            )
            db.execute(
                "INSERT INTO activity(aid,cid,project,action,status,created,summary,log,job_id,chat_id,turn_id,call_id,started) "
                "VALUES (NULL,'c1','p1','read_file','succeeded',102.0,'s3','',NULL,'',NULL,NULL,101.5)"
            )
        rows, win = store.activity_for_detail(call_id="call_abc")
        self.assertIsNotNone(win)
        self.assertTrue(any(r.get("callId") == "call_abc" for r in rows))

        per_rows, _has_more, _more_chats = store.activity_per_chat(default_turns_per_chat=10)
        summaries = [r["summary"] for r in per_rows]
        self.assertIn("s2", summaries)
        self.assertIn("s3", summaries)
        self.assertLess(summaries.index("s3"), summaries.index("s2"))

    def test_list_engine_usage_time_window_matches_started_and_finished(self) -> None:
        store = Store(self.db_path, persistent_pool=False)
        store.record_engine_usage({"jobId": "j_fin", "engine": "codex", "startedTs": 50.0, "finishedTs": 200.0, "status": "completed"})
        store.record_engine_usage({"jobId": "j_sta", "engine": "agy", "startedTs": 210.0, "finishedTs": 500.0, "status": "completed"})
        store.record_engine_usage({"jobId": "j_out", "engine": "agy", "startedTs": 10.0, "finishedTs": 20.0, "status": "completed"})

        found = store.list_engine_usage(time_window=(190.0, 220.0))
        jids = {r["jobId"] for r in found}
        self.assertEqual(jids, {"j_fin", "j_sta"})

    def test_ops_live_zero_scan_fast_path_and_comma_job_id_split(self) -> None:
        store = Store(self.db_path, persistent_pool=False)
        store.record_engine_usage({"jobId": "me_1", "engine": "codex", "startedTs": 10.0, "finishedTs": 20.0, "status": "completed"})
        store.record_engine_usage({"jobId": "me_2", "engine": "agy", "startedTs": 11.0, "finishedTs": 21.0, "status": "completed"})
        active_calls = [{"id": "call_live_1", "action": "agent_consult", "jobId": "me_1,me_2", "turnId": "t_new"}]

        dq = hub_hud_ops._build_ops_detail_query("ops_live_call_live_1", {}, active_calls)
        self.assertIsNotNone(dq)
        self.assertTrue(dq["inActiveCalls"])
        self.assertEqual(dq["jobIds"], ["me_1", "me_2"])

        fake_mgr = SimpleNamespace(list_jobs=lambda **kw: [])
        meta: dict = {}
        with mock.patch.object(store, "activity", side_effect=AssertionError("should not fall back to full scan")):
            act, usage = hub_hud_ops._ops_activity(
                self.root,
                store,
                get_multi_engine_manager=lambda _d: fake_mgr,
                include_heavy=True,
                card_limit=0,
                meta=meta,
                detail_query=dq,
            )
        self.assertEqual(act, [])
        self.assertTrue(meta.get("detailFastPath"))
        self.assertEqual({u["jobId"] for u in usage}, {"me_1", "me_2"})

    def test_archive_list_zero_query_when_empty_and_checkpoint_dir_cache(self) -> None:
        cp_store = CheckpointStore(self.root / "checkpoints")
        f1 = self.root / "a.txt"
        f1.write_text("v1", encoding="utf-8")
        with mock.patch("gemini_bridge.gembridge_ext.gemini_chat_probe.get_active_gemini_chat", return_value={}) as probe:
            cid = cp_store.capture([f1], action="edit", project="p1")
            probe.assert_called_once_with()
        self.assertIsNotNone(cid)
        first = cp_store.list_checkpoints(limit=10, copy=False)
        self.assertEqual(len(first), 1)
        with mock.patch.object(cp_store, "_checkpoint_summary", side_effect=AssertionError("cache should hit")):
            second = cp_store.list_checkpoints(limit=10, copy=False)
        self.assertEqual(len(second), 1)
        cp_store.delete_checkpoints([cid])
        self.assertEqual(cp_store.list_checkpoints(limit=10, copy=False), [])


class TestLiveChangedFilesPipeline(unittest.TestCase):
    def test_agy_and_codex_emit_editing_then_edited(self) -> None:
        agy_events: list[dict] = []
        turn_agy = TurnRuntime(
            "agy", "", "m", on_text=None, on_progress=None, on_event=None,
            on_token_usage=None, on_file_changed=agy_events.append,
        )
        _agy_event(turn_agy, {
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "state": "RUNNING",
                "tool_name": "mcp_agy-fast_fast_apply_edits",
                "tool_info": {"parameters": {"edits": [{"path": "src/a.py"}, {"path": "src/b.py"}]}},
            },
        })
        _agy_event(turn_agy, {
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "state": "COMPLETED",
                "tool_name": "mcp_agy-fast_fast_apply_edits",
                "tool_info": {"parameters": {"edits": [{"path": "src/a.py"}, {"path": "src/b.py"}]}},
            },
        })
        self.assertEqual(
            [(e["path"], e["state"]) for e in agy_events],
            [("src/a.py", "editing"), ("src/b.py", "editing"), ("src/a.py", "edited"), ("src/b.py", "edited")],
        )

        codex_events: list[dict] = []
        turn_codex = TurnRuntime(
            "codex", "", "m", on_text=None, on_progress=None, on_event=None,
            on_token_usage=None, on_file_changed=codex_events.append,
        )
        _codex_item(turn_codex, {"type": "fileChange", "changes": [{"path": "src/c.py"}]}, "item/started", "1")
        _codex_item(turn_codex, {"type": "fileChange", "status": "completed", "changes": [{"path": "src/c.py"}]}, "item/completed", "1")
        self.assertEqual(
            [(e["path"], e["state"]) for e in codex_events],
            [("src/c.py", "editing"), ("src/c.py", "edited")],
        )

    def test_job_runner_records_live_files_without_watchdog_and_passthrough(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "backend" / "x.py"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("new = 1\n", encoding="utf-8")
            state = object.__new__(_JobRunState)
            state.readonly = False
            state.project_root = root
            state.active_watchdog = None
            state.cancel_ev = asyncio.Event()
            state.job = {
                "jobId": "me_live",
                "engine": "codex",
                "status": "running",
                "_liveBaselineCache": {"backend/x.py": ("old = 0\n", "present", False)},
                "changedFiles": [],
                "liveChangedFiles": [],
            }

            state._on_file_changed({"path": str(target), "state": "editing"})
            state._on_file_changed({"path": "../outside.py", "state": "editing"})
            self.assertEqual(len(state.job["liveChangedFiles"]), 1)
            self.assertEqual(state.job["liveChangedFiles"][0]["path"], "backend/x.py")
            self.assertEqual(state.job["liveChangedFiles"][0]["state"], "editing")
            self.assertGreater(state.job["liveChangedFiles"][0]["rev"], 0)
            self.assertEqual(state.job["changedFiles"], [])

            state._on_file_changed({"path": "backend/x.py", "state": "edited"})
            self.assertEqual(state.job["liveChangedFiles"][0]["path"], "backend/x.py")
            self.assertEqual(state.job["liveChangedFiles"][0]["state"], "edited")

            reg = JobRegistry()
            reg.register_job("me_live", state.job, asyncio.Event(), asyncio.Event())
            listed = reg.list_jobs(limit=10, include_running=True)
            self.assertEqual(listed[0]["liveChangedFiles"][0]["path"], "backend/x.py")
            self.assertEqual(listed[0]["liveChangedFiles"][0]["state"], "edited")

            live_res = hub_hud_ops.read_ops_live(root, {"jobIds": ["me_live"]}, get_multi_engine_manager=lambda _d: reg)
            self.assertEqual(live_res["jobs"][0]["liveChangedFiles"][0]["path"], "backend/x.py")
            self.assertEqual(live_res["jobs"][0]["liveChangedFiles"][0]["state"], "edited")

    def test_friendly_tool_name_and_progress_chinese(self) -> None:
        self.assertEqual(_friendly_tool_name("mcp_agy-fast_fast_batch_search"), "批量搜索代码")
        self.assertEqual(_friendly_tool_name("mcp_agy-fast_fast_quick_outline"), "读取符号大纲")
        self.assertEqual(_friendly_tool_name("mcp_agy-fast_fast_apply_edits"), "批量修改文件")
        self.assertEqual(_friendly_tool_name("replace_file_content"), "修改文件")
        self.assertEqual(_friendly_tool_name("run_command"), "执行命令")
        self.assertEqual(_friendly_tool_name("mcp_custom_my_tool"), "my_tool")
        self.assertEqual(tool_label("read_file", {"Path": "src/demo.py"}), "读取文件 demo.py")

        seen: list[str] = []
        rt = TurnRuntime("agy", "", "m", on_text=None, on_progress=seen.append, on_event=None, on_token_usage=None)
        rt.progress("tool", name="mcp_agy-fast_fast_batch_search", params={"Query": "foo"})
        rt.progress("tool_done", name="mcp_agy-fast_fast_batch_search")
        self.assertEqual(seen[0], "AGY: 批量搜索代码 foo")
        self.assertEqual(seen[1], "已完成批量搜索代码，模型思考中...")

    def test_live_file_stats_and_ops_live_file_diff_security(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "src" / "hello.py"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("line1\nline2\nline3\n", encoding="utf-8")

            state = object.__new__(_JobRunState)
            state.readonly = False
            state.project_root = root
            state.active_watchdog = None
            state.cancel_ev = asyncio.Event()
            state.live_baseline_cache = {"src/hello.py": ("line1\nold2\n", True)}
            state.job = {
                "jobId": "me_diff",
                "engine": "agy",
                "status": "running",
                "projectRoot": str(root),
                "_liveBaselineCache": state.live_baseline_cache,
                "changedFiles": [],
                "liveChangedFiles": [],
            }

            state._on_file_changed({"path": "src/hello.py", "state": "edited"})
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and "added" not in (state.job["liveChangedFiles"][0] if state.job["liveChangedFiles"] else {}):
                time.sleep(0.01)
            entry = state.job["liveChangedFiles"][0]
            self.assertEqual(entry["path"], "src/hello.py")
            self.assertEqual(entry["state"], "edited")
            self.assertEqual(entry["added"], 2)
            self.assertEqual(entry["removed"], 1)
            self.assertGreater(entry["rev"], 0)

            reg = JobRegistry()
            reg.register_job("me_diff", state.job, asyncio.Event(), asyncio.Event())

            diff_res = hub_hud_ops.read_ops_live_file_diff(
                root, {"jobId": "me_diff", "path": "src/hello.py"}, get_multi_engine_manager=lambda _d: reg,
            )
            self.assertEqual(diff_res["status"], "modified")
            self.assertEqual(diff_res["added"], 2)
            self.assertEqual(diff_res["removed"], 1)
            self.assertIn("-old2", diff_res["diff"])
            self.assertIn("+line2", diff_res["diff"])

            # New file (confirmed missing from baseline) produces all-green unified diff.
            new_file = root / "src" / "fresh.py"
            new_file.write_text("a = 1\nb = 2\n", encoding="utf-8")
            state.live_baseline_cache["src/fresh.py"] = ("", "missing", False)
            state._on_file_changed({"path": "src/fresh.py", "state": "edited"})
            new_res = hub_hud_ops.read_ops_live_file_diff(
                root, {"jobId": "me_diff", "path": "src/fresh.py"}, get_multi_engine_manager=lambda _d: reg,
            )
            self.assertEqual(new_res["status"], "created")
            self.assertEqual(new_res["added"], 2)
            self.assertEqual(new_res["removed"], 0)
            self.assertIn("+++ b/src/fresh.py", new_res["diff"])

            # Non-Git unknown baseline does not fabricate all-added line stats.
            existing = root / "src" / "unknown.txt"
            existing.write_text("lineA\nlineB\n", encoding="utf-8")
            from gemini_bridge.gembridge_ext.multi_engine.live_file_diff import (
                MAX_LIVE_DIFF_BYTES,
                build_live_file_diff,
                compute_live_file_stats,
            )
            self.assertEqual(compute_live_file_stats(root, "src/unknown.txt"), (0, 0, False))

            # Binary and >512KiB files are skipped safely without reading unbounded memory.
            bin_file = root / "src" / "blob.bin"
            bin_file.write_bytes(b"abc\x00def")
            self.assertEqual(
                compute_live_file_stats(root, "src/blob.bin", baseline_cache={"src/blob.bin": ("", "missing", False)}),
                (0, 0, False),
            )
            big_file = root / "src" / "big.txt"
            big_file.write_bytes(b"a" * (MAX_LIVE_DIFF_BYTES + 16))
            self.assertEqual(
                compute_live_file_stats(root, "src/big.txt", baseline_cache={"src/big.txt": ("", "missing", False)}),
                (0, 0, False),
            )

            # Deleted file reports status="deleted".
            del_res = build_live_file_diff(
                root, "src/gone.py", baseline_cache={"src/gone.py": ("x = 1\ny = 2\n", "present", False)},
            )
            self.assertEqual(del_res["status"], "deleted")
            self.assertEqual((del_res["added"], del_res["removed"]), (0, 2))

            # Unlisted sensitive file and readonly job are rejected.
            (root / ".env").write_text("SECRET=1\n", encoding="utf-8")
            with self.assertRaises(PermissionError):
                hub_hud_ops.read_ops_live_file_diff(
                    root, {"jobId": "me_diff", "path": ".env"}, get_multi_engine_manager=lambda _d: reg,
                )
            ro_job = dict(state.job, jobId="me_ro", readonly=True)
            reg.register_job("me_ro", ro_job, asyncio.Event(), asyncio.Event())
            with self.assertRaises(PermissionError):
                hub_hud_ops.read_ops_live_file_diff(
                    root, {"jobId": "me_ro", "path": "src/hello.py"}, get_multi_engine_manager=lambda _d: reg,
                )

            # Terminal job is rejected so stale requests cannot fall back to current HEAD.
            done_job = dict(state.job, jobId="me_done", status="completed")
            reg.register_job("me_done", done_job, asyncio.Event(), asyncio.Event())
            with self.assertRaises(ValueError):
                hub_hud_ops.read_ops_live_file_diff(
                    root, {"jobId": "me_done", "path": "src/hello.py"}, get_multi_engine_manager=lambda _d: reg,
                )

            # Path traversal outside project_root is rejected.
            with self.assertRaises(PermissionError):
                hub_hud_ops.read_ops_live_file_diff(
                    root, {"jobId": "me_diff", "path": "../escape.py"}, get_multi_engine_manager=lambda _d: reg,
                )

    def test_delete_file_exempt_from_redaction_and_live_file_status(self) -> None:
        from gemini_bridge.gembridge_ext.live_file_index import TaskFileIndex

        # Ensure permission_engine exempts delete_file so confirmation_token is never masked.
        src = (Path(__file__).resolve().parents[1] / "gemini_bridge" / "permission_engine.py").read_text(encoding="utf-8")
        self.assertIn('"delete_file"', src[src.index("_REDACT_EXEMPT_TOOLS"):src.index("should_redact")])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            idx = TaskFileIndex(root)
            self.addCleanup(idx.close)
            f = root / "fresh.py"
            idx.track([f])
            f.write_text("x = 1\n", encoding="utf-8")
            idx.hint(f, "edited")
            snap = idx.snapshot()
            self.assertEqual(snap[0]["fileStatus"], "created")


class TestWin32DockMainWindowFilter(unittest.TestCase):
    def test_filters_popups_dialogs_and_prefers_foreground_over_larger_bg(self) -> None:
        windows = [
            # 1: System exit dialog (#32770) on top
            {"hwnd": 101, "title": "Quit Gemini", "proc": "gemini.exe", "cls": "#32770", "owner": 0, "style": 0, "ex": 0, "cloaked": 0, "min": False, "rect": (1400, 800, 1880, 1020)},
            # 2: Electron frameless popup without WS_THICKFRAME
            {"hwnd": 102, "title": "Gemini", "proc": "gemini.exe", "cls": "Chrome_WidgetWin_1", "owner": 0, "style": win32_dock._WS_POPUP, "ex": 0, "cloaked": 0, "min": False, "rect": (1200, 500, 1700, 900)},
            # 3: Toolwindow
            {"hwnd": 103, "title": "Gemini", "proc": "gemini.exe", "cls": "Chrome_WidgetWin_1", "owner": 0, "style": win32_dock._WS_THICKFRAME, "ex": win32_dock._WS_EX_TOOLWINDOW, "cloaked": 0, "min": False, "rect": (0, 0, 800, 600)},
            # 4: Cloaked hidden window
            {"hwnd": 104, "title": "Gemini", "proc": "gemini.exe", "cls": "Chrome_WidgetWin_1", "owner": 0, "style": win32_dock._WS_THICKFRAME, "ex": 0, "cloaked": 1, "min": False, "rect": (0, 0, 1920, 1080)},
            # 5: DevTools window
            {"hwnd": 105, "title": "DevTools - Gemini", "proc": "gemini.exe", "cls": "Chrome_WidgetWin_1", "owner": 0, "style": win32_dock._WS_THICKFRAME, "ex": 0, "cloaked": 0, "min": False, "rect": (0, 0, 1000, 800)},
            # 6: Large background main window (higher Z-order than #7, larger area)
            {"hwnd": 201, "title": "Gemini", "proc": "gemini.exe", "cls": "Chrome_WidgetWin_1", "owner": 0, "style": win32_dock._WS_THICKFRAME, "ex": 0, "cloaked": 0, "min": False, "rect": (0, 0, 1600, 1000)},
            # 7: Smaller foreground main window
            {"hwnd": 202, "title": "Gemini", "proc": "gemini.exe", "cls": "Chrome_WidgetWin_1", "owner": 0, "style": win32_dock._WS_THICKFRAME, "ex": 0, "cloaked": 0, "min": False, "rect": (100, 100, 900, 700)},
        ]
        by_hwnd = {w["hwnd"]: w for w in windows}
        fg_box = [202]

        class _FakeUser32:
            def GetForegroundWindow(self):
                return fg_box[0]

            def IsWindowVisible(self, hw):
                return int(getattr(hw, "value", hw) or 0) in by_hwnd

            def GetWindowTextLengthW(self, hw):
                return len(by_hwnd[int(hw.value)]["title"])

            def GetWindowTextW(self, hw, buf, _n):
                buf.value = by_hwnd[int(hw.value)]["title"]
                return len(buf.value)

            def GetWindowThreadProcessId(self, hw, pid_ptr):
                pid_ptr._obj.value = int(hw.value)
                return 1

            def IsIconic(self, hw):
                ih = int(getattr(hw, "value", hw) or 0)
                return 1 if by_hwnd[ih]["min"] else 0

            def GetClassNameW(self, hw, buf, _n):
                buf.value = by_hwnd[int(hw.value)]["cls"]
                return len(buf.value)

            def GetWindow(self, hw, cmd):
                return by_hwnd[int(hw.value)]["owner"] if cmd == win32_dock._GW_OWNER else 0

            def GetWindowLongW(self, hw, idx):
                w = by_hwnd[int(hw.value)]
                return w["style"] if idx == win32_dock._GWL_STYLE else w["ex"]

            def EnumWindows(self, cb, lparam):
                for w in windows:
                    if not cb(w["hwnd"], lparam):
                        break
                return 1

        class _FakeDwmapi:
            def DwmGetWindowAttribute(self, hw, attr, ptr, _sz):
                if attr.value == win32_dock._DWMWA_CLOAKED:
                    ptr._obj.value = by_hwnd[int(hw.value)]["cloaked"]
                    return 0
                return 1

        fake_windll = SimpleNamespace(user32=_FakeUser32(), dwmapi=_FakeDwmapi())
        with (
            mock.patch.object(win32_dock, "_win32_ready", return_value=True),
            mock.patch.object(win32_dock, "_get_process_basename", side_effect=lambda pid: by_hwnd[pid]["proc"]),
            mock.patch.object(win32_dock, "get_window_rect", side_effect=lambda h: by_hwnd[h]["rect"]),
            mock.patch.object(ctypes, "windll", fake_windll, create=True),
        ):
            # Foreground smaller window (202) beats larger background window (201).
            res_fg = win32_dock.find_gemini_target_hwnd()
            self.assertIsNotNone(res_fg)
            self.assertEqual(res_fg["hwnd"], 202)

            # When neither is foreground, top Z-order (201) wins over lower Z-order (202).
            fg_box[0] = 9999
            res_z = win32_dock.find_gemini_target_hwnd()
            self.assertIsNotNone(res_z)
            self.assertEqual(res_z["hwnd"], 201)


if __name__ == "__main__":
    unittest.main()
