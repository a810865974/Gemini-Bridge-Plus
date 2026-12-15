"""Unit tests for GemBridge modular extensions integrated into Gemini-Bridge-Plus."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest

from gemini_bridge import desktop_ui, files, native_host
from gemini_bridge.gembridge_ext.checkpoints import CheckpointStore
from gemini_bridge.gembridge_ext.compact import compact_command_output, spill_long_output
from gemini_bridge.gembridge_ext.hub_bridge import handle_native_op
from gemini_bridge.gembridge_ext.workspace_memory import WorkspaceMemoryStore


class TestGemBridgeExt(unittest.TestCase):
    def test_missing_root_context_live_receipt_archive_and_next_turn(self):
        from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups
        from gemini_bridge.gembridge_ext.hud_org import apply_hud_org

        jid = "me_1700000000000_abcdef"
        common = dict(projectId="p", connectionId="c", jobId=jid)
        root = dict(common, id="949", action="agent_consult", status="running",
                    startedAt="2026-01-01T00:00:00Z", createdAt="2026-01-01T00:00:45Z")
        chat = dict(chatId="68a18f6e4c329829", chatTitle="开发协同工作插件",
                    turnId="89c7b55ba0df", turnPrompt="GPT更新了6.3")
        polls = [dict(common, **chat, id=str(950+i), action="agent_job_status",
                      startedAt=f"2026-01-01T00:00:{46+i}Z", status="succeeded") for i in range(5)]
        later = {**chat, "projectId": "p", "connectionId": "c", "id": "955",
                 "action": "read_lines", "turnId": "e94a4384ffd7", "turnPrompt": "Next",
                 "createdAt": "2026-01-01T00:04:00Z"}
        org = {"archivedChats": ["legacy"]}
        for n in range(6):
            active = polls[n:n+1]
            groups = build_ops_groups(active, [root, *polls[:n]])["items"]
            shown, _ = apply_hud_org(groups, org)
            self.assertEqual([(g["id"], g["chatKey"], g["turnId"]) for g in shown],
                             [("ops_949", chat["chatId"], chat["turnId"])])
        groups = build_ops_groups([], [later, *reversed(polls), root])["items"]
        self.assertEqual([g["id"] for g in groups], ["ops_955", "ops_949"])
        self.assertEqual(groups[1]["turnPrompt"], chat["turnPrompt"])
        self.assertEqual(groups[1]["steps"][-1]["pollCount"], 5)
        self.assertNotIn("chatId", root)
        # Within the same minute another user turn queries the existing job.
        # This cannot revoke an already established origin, live or persisted.
        new_poll = {**polls[1], "turnId": later["turnId"], "turnPrompt": "Next"}
        for active, history in (([new_poll], [root, polls[0]]), ([], [new_poll, root, polls[0]])):
            visible, archived = apply_hud_org(build_ops_groups(active, history)["items"], org)
            self.assertEqual(archived, 0)
            self.assertEqual([(g["id"], g["chatKey"], g["turnId"], g["turnPrompt"]) for g in visible],
                             [("ops_949", chat["chatId"], chat["turnId"], chat["turnPrompt"])])
        # No cache mutation, no label propagation without identity.
        for extra in ([], [{**polls[0], "status": "denied"}],
                      [{**polls[0], "action": "agent_job_cancel"}],
                      [{**polls[0], "startedAt": "2026-01-01T00:03:40Z"}],
                      [polls[0], {**polls[1], "chatId": "other"}]):
            cards = build_ops_groups([], [root, *extra, later])["items"]
            old = next(g for g in cards if g["id"] == "ops_949")
            self.assertEqual((old["chatId"], old["chatTitle"], old["turnPrompt"]), ("", "", ""))
        original = {**root, **chat}
        other = {**polls[0], "turnId": "new", "turnPrompt": "new"}
        card = build_ops_groups([], [original, other])["items"][0]
        self.assertEqual(card["turnId"], chat["turnId"])
        self.assertEqual(card["steps"][-1]["turnId"], "new")

    def test_probe_coalesces_and_rejects_stale_writes(self):
        from concurrent.futures import ThreadPoolExecutor
        from unittest.mock import patch
        from gemini_bridge.gembridge_ext import gemini_chat_probe as probe

        entered, release = threading.Event(), threading.Event()
        def slow():
            entered.set()
            release.wait(3)
            return {"chatId": "stale"}

        self.addCleanup(probe.clear_cached_gemini_chat)
        probe.clear_cached_gemini_chat()
        with patch.object(probe, "probe_gemini_chat_uia", side_effect=slow), ThreadPoolExecutor(2) as pool:
            pending = pool.submit(probe.get_active_gemini_chat, force=True)
            self.assertTrue(entered.wait(2))
            probe.set_cached_gemini_chat("newer")
            release.set()
            self.assertEqual(pending.result()["chatId"], "newer")
        with patch.object(probe, "_is_test_or_disabled", return_value=False), \
                patch.object(probe, "probe_gemini_chat_uia", return_value={"chatId": "fresh"}) as fetch:
            probe.set_cached_gemini_chat()
            with patch.object(probe, "_CACHE_TS", probe.time.monotonic() - .5):
                self.assertEqual(probe.get_active_gemini_chat()["chatId"], "fresh")
                self.assertEqual(probe.get_active_gemini_chat()["chatId"], "fresh")
            fetch.assert_called_once()

    def test_start_snapshot_draft_and_context_isolation(self):
        from unittest.mock import patch
        from gemini_bridge.control_store import Store
        from gemini_bridge.gembridge_ext import gemini_chat_probe as probe
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "control.sqlite3")
            with store.tx() as db, patch.object(probe, "get_active_gemini_chat") as fetch:
                fetch.return_value = {"chatId": "original", "chatTitle": "Original", "turnId": "t1"}
                for path in ("", "draft:temp", "/app/other"):
                    cid = store.start_tool_call(db, "x", "p", "agent_consult", chat_path=path)
                    call = store.tool_call(db, "x", cid)
                    if path == "/app/other":
                        self.assertIsNone(call["turn_id"])
                        continue
                    self.assertEqual(call["chat_path"], path or "/app/original")
                    with patch.object(probe, "get_active_gemini_chat") as end_probe:
                        store.event(db, None, "c", "p", "agent_consult", "running", "", call=call, call_id=cid)
                        end_probe.assert_not_called()
            with store.read_snapshot() as db:
                self.assertEqual(db.execute("PRAGMA query_only").fetchone()[0], 1)
                self.assertEqual(db.execute("SELECT DISTINCT chat_id FROM activity").fetchone()[0], "original")

    def test_draft_promotion_wins_over_uia_in_dashboard_and_activity(self):
        from unittest.mock import patch
        from uuid import uuid4
        from gemini_bridge.control_store import Store
        from gemini_bridge.gembridge_ext import gemini_chat_probe as probe

        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "control.sqlite3")
            with store.tx() as db:
                db.execute("INSERT INTO connections(id,label) VALUES ('c','Gemini')")
                db.execute("INSERT INTO current_links VALUES ('inst','c')")
            for chat in ("actual", "original"):
                draft = f"draft:{uuid4()}"
                token = store.chat_ticket("inst", "c", draft)["sessionToken"]
                observed = dict(chatId="original", chatTitle="Title", turnId="t1", turnPrompt="First")
                with store.tx() as db, patch.object(probe, "get_active_gemini_chat", return_value=observed):
                    call_id = store.start_tool_call(db, "inst", "p", "agent_consult", chat_path=draft)
                active, = store.dashboard("inst")["activeCalls"]
                self.assertEqual((active["sessionPath"], active["chatId"]), (draft, "original"))
                path = f"/app/{chat}"
                store.chat_ticket("inst", "c", path, token)
                active, = store.dashboard("inst")["activeCalls"]
                self.assertEqual(active["sessionPath"], path)
                with store.tx() as db:
                    row = store.tool_call(db, "inst", call_id)
                    self.assertIsNone(row["observed_chat_id"])
                    if chat != observed["chatId"]:
                        for field in ("chat_title", "turn_id", "turn_prompt"):
                            self.assertIsNone(row[field])
                    store.event(db, None, "c", "p", "agent_consult", "running", "", call=row, call_id=call_id)
                    store.close_tool_call(db, row, "running")
                activity = store.activity(None)["items"][0]
                for record in (active, activity):
                    self.assertEqual(record.get("chatId") or probe.parse_gemini_chat_url(record["sessionPath"]), chat)
                    for key in ("chatTitle", "turnId", "turnPrompt"):
                        self.assertEqual(record.get(key), observed[key] if chat == "original" else None)

    def test_reversible_model_projections(self):
        from gemini_bridge.gembridge_ext.model_result import project_result, compact_response
        from gemini_bridge.gembridge_ext.multi_engine.manager import (
            MultiEngineManager, preview_delta, compact_digest, expand_digest)
        from gemini_bridge.gembridge_ext.mcp_hub import same_json
        from mcp import types

        with tempfile.TemporaryDirectory() as tmp:
            mem = WorkspaceMemoryStore(Path(tmp) / "mem")
            root = Path(tmp)
            section = next(iter(mem.read(root)["sections"]))
            mem.update(root, section, "工作内容👋" * 120)
            full = mem.read(root)
            block = types.TextContent(type="text", text=json.dumps(full, ensure_ascii=False))
            response = types.CallToolResult(content=[block], structuredContent=full)
            projected = compact_response("workspace_memory_read", response).structuredContent
            self.assertNotIn("sections", projected)
            self.assertEqual({k: projected["markdown"][a:b] for k, (a, b) in projected["sectionSlices"].items()},
                             full["sections"])
            self.assertIn("sections", response.structuredContent)
            job = dict(jobId="j", status="running", badge="Codex", threadId="tid",
                       promptPreview="p" * 1200, liveText="x" * 2400)
            first = preview_delta(job, "")
            delta = preview_delta(job, first["preview_version"])
            self.assertNotIn("liveText", delta)
            self.assertEqual(delta["unchanged"], ["promptPreview", "liveText"])
            job.update(status="completed", fullLogPath="example", changedFiles=["file1", "file2"])
            self.assertIs(preview_delta(job, first["preview_version"]), job)
            job["digest"] = MultiEngineManager(root)._build_l0_digest(
                job=job, assistant_text="answer", diff_info=job, verify_summary="OK")
            self.assertEqual(expand_digest(compact_digest(job)), job["digest"])
        rows = [{"path": "same/file", "line": i, "excerpt": "line"} for i in range(10)]
        table = project_result("search_files", {"matches": rows})["matches"]
        decoded = [dict(zip(table["columns"], row)) for row in table["rows"]]
        for row in decoded:
            row["path"] = table["pathByIndex"][row["path"]]
        self.assertEqual(rows, decoded)
        self.assertFalse(same_json('{"v":true}', {"v": 1}))
        self.assertTrue(same_json('{"v": 1}', {"v": 1}))

    def test_stream_capture_utf8_and_unique_anchors(self):
        from gemini_bridge.gembridge_ext.raw_log import RawLog, read_tail
        from gemini_bridge.gembridge_ext.multi_engine.prompt_hygiene import _inline_anchor_slices
        from gemini_bridge.gembridge_ext.power_pack import _numbered_slice
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log = RawLog(root)
            data = ("开头\r\n" + "👋中" * 50000 + "\n末尾").encode()
            for i in range(0, len(data), 8191):
                log.write(data[i:i+8191])
            path = Path(log.finish())
            self.assertIn(data, path.read_bytes())
            self.assertEqual(read_tail(path, 300), (data.decode()[-300:], True))
            self.assertEqual(log.finish(), str(path))
            self.assertEqual(len(list(root.glob("cmd_*.log"))), 1)
            p = root / "src"
            p.write_text("\n".join(f"row-{i}" for i in range(1, 101)), encoding="utf-8")
            anchors = [{"path": "src", "lines": "1-80"}, {"path": "./src", "lines": "50-100"}]
            text = _inline_anchor_slices("prompt", anchors, root)
            self.assertEqual(text.count("60: row-60"), 1)
            self.assertIn("100: row-100", text)
            self.assertEqual(
                _numbered_slice(p.read_text(encoding="utf-8").splitlines(), 99, 10, 200),
                ("99: row-99\n100: row-100", 100, False),
            )

    def test_exact_timeline_lookup_including_archive(self):
        from unittest.mock import patch
        from gemini_bridge.gembridge_ext import hub_bridge
        with tempfile.TemporaryDirectory() as tmp:
            items = [{"id": "other"}, {"id": "wanted"}]
            with patch.object(hub_bridge, "build_unified_timeline", return_value={"items": items}), \
                    patch.object(hub_bridge, "load_hud_org", return_value={"archivedCards": ["wanted"]}):
                page = handle_native_op("timeline.get", {"taskId": "wanted"}, Path(tmp))
                self.assertEqual([c["id"] for c in page["items"]], ["wanted"])
                self.assertTrue(page["items"][0]["archived"])
                self.assertFalse(handle_native_op("timeline.get", {"taskId": "missing"}, Path(tmp))["items"])

    def test_compact_pytest_pass_and_fail(self):
        ok_out = (
            "=== test session starts ===\n"
            "collecting ... collected 12 items\n"
            "tests/test_a.py ............\n"
            "========== 12 passed in 0.42s ==========\n"
        )
        res = compact_command_output(ok_out, "", exit_code=0)
        self.assertEqual(res["framework"], "pytest")
        self.assertIn("12 passed", res["summary"])
        self.assertNotIn("collecting", res["summary"])

        fail_out = (
            "=== test session starts ===\n"
            "FAILED tests/test_a.py::test_one - AssertionError: 1 == 2\n"
            "E   assert 1 == 2\n"
            "========== 1 failed in 0.11s ==========\n"
        )
        res_fail = compact_command_output(fail_out, "", exit_code=1)
        self.assertEqual(res_fail["framework"], "pytest")
        self.assertIn("FAILED", res_fail["summary"])
        self.assertIn("assert 1 == 2", res_fail["summary"])

    def test_checkpoints_capture_diff_and_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "sample.py"
            target.write_text("x = 1\n", encoding="utf-8")

            store = CheckpointStore(root / "checkpoints")
            cp_id = store.capture([target], action="apply_patch", project="demo")
            self.assertIsNotNone(cp_id)

            target.write_text("x = 999\n", encoding="utf-8")
            items = store.list_checkpoints()
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["id"], cp_id)

            diff = store.diff_checkpoint(cp_id)
            self.assertTrue(diff["changed"])
            self.assertIn("-x = 1", diff["diff"])
            self.assertIn("+x = 999", diff["diff"])

            restored = store.restore_checkpoint(cp_id)
            self.assertTrue(restored["ok"])
            self.assertEqual(target.read_text(encoding="utf-8"), "x = 1\n")

    def test_checkpoint_summary_cache_refreshes_and_rechecks_scope(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            project = root / "project"
            project.mkdir()
            target = project / "sample.py"
            outside = root / "outside.py"
            for path in (target, outside):
                path.write_text("x = 1\n", encoding="utf-8")

            store = CheckpointStore(root / "checkpoints")
            scoped_id = store.capture([target], project="demo", turn_id="turn_in")
            outside_id = store.capture([outside], project="other", turn_id="turn_out")
            scoped_json = store.root / f"{scoped_id}.json"
            outside_json = store.root / f"{outside_id}.json"
            expected = store.list_checkpoints()
            self.assertEqual([item["id"] for item in expected], sorted([scoped_id, outside_id], reverse=True))
            self.assertEqual(set(store._summary_cache), {scoped_json, outside_json})
            self.assertNotIn("content_b64", repr(store._summary_cache))

            with patch.object(Path, "read_text", autospec=True, side_effect=Path.read_text) as read:
                self.assertEqual(store.list_checkpoints(limit=1), expected[:1])
                self.assertEqual([item["id"] for item in store.list_checkpoints(project="demo")], [scoped_id])
                scoped = store.list_checkpoints(project="other", allowed_root=project)
                self.assertEqual([item["id"] for item in scoped], [scoped_id])
                scoped[0]["files"][0]["path"] = str(outside)
                self.assertEqual(store.list_checkpoints(), expected)
                with patch.object(CheckpointStore, "_is_reparse_or_symlink", side_effect=lambda path: path == target):
                    self.assertEqual(store.list_checkpoints(allowed_root=project), [])
                read.assert_not_called()

            target.write_text("x = 2\n", encoding="utf-8")
            CheckpointStore(store.root).record_after_edit(scoped_id)
            with patch.object(Path, "read_text", autospec=True, side_effect=Path.read_text) as read:
                self.assertEqual(store.list_checkpoints(), expected)
                read.assert_called_once_with(scoped_json, encoding="utf-8")
                read.reset_mock()
                outside_json.unlink()
                self.assertEqual([item["id"] for item in store.list_checkpoints()], [scoped_id])
                self.assertNotIn(outside_json, store._summary_cache)
                read.assert_not_called()

            self.assertEqual(store.delete_checkpoints([scoped_id]), 1)
            self.assertFalse(store._summary_cache)

    def test_hud_batch_matches_legacy_ops_and_isolates_section_failures(self):
        from unittest.mock import patch

        from gemini_bridge.control_store import Store
        from gemini_bridge.gembridge_ext import hub_bridge

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            instance = "instance"
            store = Store(state / "control.sqlite3")
            with store.tx() as db:
                db.execute("INSERT INTO catalogs VALUES (?, ?)", (instance, '{"projects": {}}'))
                call_id = store.start_tool_call(
                    db, instance, "demo", "apply_patch", chat_path="/app/chat_demo", turn_id="turn_demo",
                )
            target = state / "sample.py"
            target.write_text("x = 1\n", encoding="utf-8")
            cp_id = CheckpointStore(state / "checkpoints").capture(
                [target], project="demo", chat_id="chat_demo", turn_id="turn_demo",
            )
            options = {"limit": 10, "lang": "en"}

            with (
                patch.object(native_host, "health", return_value=(instance, {"origin": instance})) as health,
                patch.object(hub_bridge, "get_multi_engine_manager") as manager,
            ):
                manager.return_value.list_jobs.return_value = []
                expected = {}
                for key, op, payload in (
                    ("dashboard", "dashboard.get", {}),
                    ("approvals", "approvals.list", {}),
                    ("ops", "ops.groups", options),
                    ("timeline", "timeline.get", options),
                ):
                    reply = native_host.dispatch({"v": 1, "op": op, **payload}, directory=state)
                    self.assertTrue(reply["ok"], reply)
                    expected[key] = reply["data"]
                health.reset_mock()

                with (
                    patch("gemini_bridge.control_store.Store", wraps=Store) as create_store,
                    patch.object(Store, "dashboard", autospec=True, side_effect=Store.dashboard) as dashboard,
                    patch.object(hub_bridge, "load_hud_org", wraps=hub_bridge.load_hud_org) as org,
                    patch.object(CheckpointStore, "list_checkpoints", autospec=True,
                                 side_effect=CheckpointStore.list_checkpoints) as list_checkpoints,
                ):
                    batch = handle_native_op("hud.batch", options, state)
                    self.assertEqual(batch, expected)
                    health.assert_called_once_with(state)
                    create_store.assert_called_once()
                    dashboard.assert_called_once()
                    org.assert_called_once_with(state)
                    list_checkpoints.assert_called_once()
                self.assertEqual(batch["dashboard"]["activeCalls"][0]["id"], call_id)
                self.assertEqual(batch["ops"]["activeCount"], 1)
                self.assertEqual(batch["timeline"]["items"][0]["checkpointIds"], [cp_id])

                with patch.object(hub_bridge, "build_unified_timeline", side_effect=OSError("timeline unavailable")):
                    reply = native_host.dispatch({"v": 1, "op": "hud.batch", **options}, directory=state)
                    self.assertTrue(reply["ok"], reply)
                    self.assertEqual(reply["data"], {**expected, "timeline": None})

    def test_native_host_hub_and_checkpoints_ops(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            st = native_host.dispatch({"v": 1, "op": "hub.status"}, directory=state)
            self.assertTrue(st["ok"], st)
            self.assertIn("servers", st["data"])
            self.assertIn("presets", st["data"])
            self.assertGreaterEqual(len(st["data"]["presets"]), 1)

            add = native_host.dispatch(
                {"v": 1, "op": "hub.upsert", "server": {"preset": "memory", "mode": "catalog", "enabled": True}},
                directory=state,
            )
            self.assertTrue(add["ok"], add)
            self.assertEqual(add["data"]["status"]["enabled_servers"], 1)

            tog = native_host.dispatch(
                {"v": 1, "op": "hub.toggle", "name": "memory", "enabled": False},
                directory=state,
            )
            self.assertTrue(tog["ok"], tog)
            self.assertEqual(tog["data"]["status"]["enabled_servers"], 0)

            rem = native_host.dispatch({"v": 1, "op": "hub.remove", "name": "memory"}, directory=state)
            self.assertTrue(rem["ok"], rem)
            self.assertEqual(len(rem["data"]["status"]["servers"]), 0)

            cps = native_host.dispatch({"v": 1, "op": "checkpoints.list"}, directory=state)
            self.assertTrue(cps["ok"], cps)
            self.assertEqual(cps["data"]["items"], [])

    def test_hub_summary_and_paginated_tools_preserve_full_status(self):
        from gemini_bridge.gembridge_ext.mcp_hub import HUB_CONFIG_FILENAME
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            tools = [{"name": f"tool_{i}", "description": "long description", "inputSchema": {"type": "object"}}
                     for i in range(30)]
            (state / HUB_CONFIG_FILENAME).write_text(json.dumps({"servers": {
                "example": {"command": "example", "mode": "direct", "cached_tools": tools},
            }}), encoding="utf-8")
            with patch("gemini_bridge.gembridge_ext.mcp_hub.McpHub.list_presets", side_effect=AssertionError):
                summary = handle_native_op("hub.status", {"summaryOnly": True}, state)
                self.assertNotIn("presets", summary)
                self.assertEqual(summary["servers"][0]["tool_count"], 30)
                self.assertNotIn("tools", summary["servers"][0])
                first = handle_native_op("hub.server_tools", {"name": "example", "limit": 500}, state)
                last = handle_native_op("hub.server_tools", {"name": "example", "offset": first["nextOffset"]}, state)
            self.assertEqual(len(first["tools"]), 25)
            self.assertIsNone(last["nextOffset"])
            full = handle_native_op("hub.status", {}, state)
            self.assertEqual(full["servers"][0]["tools"], first["tools"] + last["tools"])
            self.assertTrue(handle_native_op("hub.presets", {}, state)["presets"])

    def test_desktop_hub_status_returns_snapshot_during_background_refresh(self):
        from unittest.mock import patch

        api = desktop_ui.DesktopBridgeApi(directory=Path("state"), skill_dir=Path("skills"))
        entered = threading.Event()
        release = threading.Event()
        workers = []

        def collect(request, directory):
            workers.append(threading.current_thread())
            entered.set()
            if not release.wait(5):
                raise TimeoutError("Test did not release Hub status collection")
            return {"v": 1, "ok": True, "data": {"enabled_servers": len(workers)}}

        request = {"v": 1, "op": "hub.status"}
        with patch.object(native_host, "dispatch", side_effect=collect) as dispatch:
            for version in (0, 1):
                cold = {"pending": True, "snapshot": None, "version": version}
                expected = {**cold, "snapshot": {"enabled_servers": version}} if version else cold
                entered.clear()
                release.clear()
                try:
                    self.assertEqual(api.dispatch({**request, "background": "refresh", "force": True})["data"], expected)
                    self.assertTrue(entered.wait(5))
                    self.assertEqual(api.dispatch({**request, "background": "refresh"})["data"], expected)
                    self.assertEqual(api.dispatch({**request, "background": "poll"})["data"], cold)
                finally:
                    release.set()
                    if workers:
                        workers[-1].join(5)
                self.assertEqual(api.dispatch({**request, "background": "poll"})["data"], {
                    "pending": False, "snapshot": {"enabled_servers": len(workers)},
                    "version": version + 1,
                })
            self.assertEqual(dispatch.call_count, 2)
            dispatch.assert_called_with({**request, "summaryOnly": True}, directory=Path("state"))

    def test_models_refresh_joins_across_threads_and_event_loops(self):
        import asyncio
        from concurrent.futures import ThreadPoolExecutor
        from unittest.mock import patch
        from gemini_bridge.gembridge_ext.multi_engine.manager import MultiEngineManager

        with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(max_workers=2) as pool:
            manager = MultiEngineManager(Path(tmp))
            entered, release, both_joined = threading.Event(), threading.Event(), threading.Event()
            original_start = manager.start_models_refresh
            seen = []
            expected = {"codexModels": [{"id": "test-model"}]}

            async def fetch(_cached):
                entered.set()
                self.assertTrue(await asyncio.to_thread(release.wait, 4))
                return expected

            def start(*, force=False):
                future = original_start(force=force)
                seen.append(future)
                if len(seen) == 2:
                    both_joined.set()
                return future

            def refresh(force):
                async def run():
                    return await asyncio.wait_for(manager.list_available_models(force=force), 5)
                return asyncio.run(run(), debug=True)

            with patch.object(manager, "start_models_refresh", side_effect=start), patch.object(manager, "_fetch_models", side_effect=fetch) as probe:
                first = pool.submit(refresh, False)
                try:
                    self.assertTrue(entered.wait(2))
                    second = pool.submit(refresh, True)
                    self.assertTrue(both_joined.wait(2))
                finally:
                    release.set()
                self.assertEqual(first.result(timeout=5), expected)
                self.assertEqual(second.result(timeout=5), expected)
                self.assertIs(seen[0], seen[1])
                probe.assert_awaited_once()

    def test_models_refresh_timeout_returns_expired_snapshot(self):
        import asyncio
        from unittest.mock import patch
        from gemini_bridge.gembridge_ext.multi_engine import manager as models

        async def stalled(_cached):
            await asyncio.Future()

        with tempfile.TemporaryDirectory() as tmp:
            manager = models.MultiEngineManager(Path(tmp))
            cached = {"fetchedTs": 1, "agyModels": [{"id": "cached"}]}
            manager._models_cache_path().write_text(json.dumps(cached), encoding="utf-8")
            with patch.object(manager, "_fetch_models", side_effect=stalled), patch.object(models, "_MODEL_PROBE_TIMEOUT", 0.01):
                snapshot = asyncio.run(manager.list_available_models())
            self.assertTrue(snapshot["stale"])
            self.assertEqual(snapshot["agyModels"], cached["agyModels"])
            self.assertEqual(json.loads(manager._models_cache_path().read_text(encoding="utf-8")), cached)

    def test_desktop_ui_v2_resolution_and_legacy_fallback(self):
        prev_ui = os.environ.pop("GEMINI_BRIDGE_UI_DIR", None)
        prev_legacy = os.environ.pop("GEMINI_BRIDGE_UI_LEGACY", None)
        try:
            ui_dir = desktop_ui.resolve_ui_dir()
            self.assertEqual(ui_dir.name, "desktop_ui_v2")
            os.environ["GEMINI_BRIDGE_UI_LEGACY"] = "1"
            legacy_dir = desktop_ui.resolve_ui_dir()
            self.assertNotEqual(legacy_dir.name, "desktop_ui_v2")
        finally:
            if prev_ui is not None:
                os.environ["GEMINI_BRIDGE_UI_DIR"] = prev_ui
            if prev_legacy is not None:
                os.environ["GEMINI_BRIDGE_UI_LEGACY"] = prev_legacy
            else:
                os.environ.pop("GEMINI_BRIDGE_UI_LEGACY", None)

    def test_net_probe_secret_url_and_error_classification(self):
        class _Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length") or "0")
                if length:
                    self.rfile.read(length)
                if self.path == "/mcp/secret-ok":
                    body = json.dumps({
                        "jsonrpc": "2.0",
                        "id": 1,
                        "result": {"protocolVersion": "2024-11-05", "serverInfo": {"name": "gemini-bridge"}},
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path == "/mcp/bad-gw":
                    self.send_response(502)
                    self.end_headers()
                else:
                    self.send_response(404)
                    self.end_headers()

            def log_message(self, *_args):
                return

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                state = Path(tmp)
                ok = native_host.dispatch(
                    {"v": 1, "op": "net.probe", "endpoint": f"http://127.0.0.1:{port}/mcp/secret-ok", "authMode": "secret-url", "port": port},
                    directory=state,
                )
                self.assertTrue(ok["ok"], ok)
                self.assertTrue(ok["data"]["ok"], ok)
                self.assertEqual(ok["data"]["status"], 200)

                bad = native_host.dispatch(
                    {"v": 1, "op": "net.probe", "endpoint": f"http://127.0.0.1:{port}/mcp/bad-gw", "authMode": "secret-url", "port": port},
                    directory=state,
                )
                self.assertTrue(bad["ok"], bad)
                self.assertFalse(bad["data"]["ok"], bad)
                self.assertEqual(bad["data"]["status"], 502)
                self.assertIn("502", bad["data"]["message"])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_workspace_memory_and_secret_rejection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "my_project"
            ws.mkdir()
            store = WorkspaceMemoryStore(root / "mem")
            empty = store.read(ws)
            self.assertFalse(empty["exists"])

            res = store.update(ws, "goals", "Build Gemini Bridge Plus")
            self.assertTrue(res["ok"])
            store.update(ws, "下一步", "- Run tests", mode="append")
            loaded = store.read(ws)
            self.assertTrue(loaded["exists"])
            self.assertIn("Build Gemini Bridge Plus", loaded["sections"]["目标"])
            self.assertIn("Run tests", loaded["sections"]["下一步"])

            with self.assertRaises(ValueError):
                store.update(ws, "goals", "token is ghp_1234567890abcdefghij123456")

    def test_spill_long_output_and_checkpoint_undo_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertIsNone(spill_long_output("short", "", log_dir=root / "logs", threshold=4000))
            spilled = spill_long_output("line\n" * 1200, "err", log_dir=root / "logs", threshold=4000)
            self.assertIsNotNone(spilled)
            self.assertTrue(Path(spilled["log_path"]).is_file())
            self.assertGreater(spilled["total_lines"], 1000)

            target = root / "demo.py"
            target.write_text("v1\n", encoding="utf-8")
            store = CheckpointStore(root / "cp")
            cp_id = store.capture([target], action="apply_patch")
            target.write_text("v2\n", encoding="utf-8")
            store.record_after_edit(cp_id)

            # External modification triggers conflict when force=False
            target.write_text("v3_external\n", encoding="utf-8")
            blocked = store.restore_checkpoint(cp_id, force=False)
            self.assertFalse(blocked["ok"])
            self.assertTrue(blocked["conflict"])

            # Force restore succeeds and creates a pre-restore undo checkpoint
            forced = store.restore_checkpoint(cp_id, force=True)
            self.assertTrue(forced["ok"])
            self.assertIsNotNone(forced["undo_checkpoint_id"])
            self.assertEqual(target.read_text(encoding="utf-8"), "v1\n")

    def test_delegate_discovers_child_repos_and_restores_git_preimages(self):
        import asyncio
        import base64
        import hashlib
        import subprocess
        from unittest.mock import MagicMock, patch
        from gemini_bridge.gembridge_ext import hub_bridge, gemini_chat_probe

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "workspace"
            state = root.parent / "state"
            state.mkdir()
            repo, second = root / "one", root / "two"
            for folder in (repo, second):
                folder.mkdir(parents=True)
                subprocess.run(["git", "init", "-q"], cwd=folder, check=True)
            changed = repo / "中文 文件.txt"
            deleted = repo / "gone.txt"
            added = second / "from verify.txt"
            unchanged = second / "keep"
            unchanged.write_bytes(b"keep")
            changed.write_bytes(b"staged\n")
            subprocess.run(["git", "add", "--", changed.name], cwd=repo, check=True)
            index = repo / ".git" / "index"
            index_before = index.read_bytes()
            original = b"dirty\r\nbefore\n"
            changed.write_bytes(original)
            deleted.write_bytes(b"remove me\n")
            store = CheckpointStore(state / "checkpoints")
            ctx = MagicMock(capabilities={})
            ctx.projects.select.return_value = ("demo", {}, root)
            tools = {}
            ctx.mcp.tool.side_effect = lambda **kwargs: lambda f: tools.setdefault(f.__name__, f)
            hub_bridge.register_extensions(ctx, state)
            mgr = hub_bridge.get_multi_engine_manager(state)
            chat = dict(chatId="chat", chatTitle="title", turnId="turn", turnPrompt="prompt")

            async def edit(**kwargs):
                changed.write_bytes(b"edited\n")
                deleted.unlink()
                return {"status": "completed", "assistantText": "done"}

            async def verify(*args, **kwargs):
                added.write_bytes(b"verified\n")
                return 0, "ok"

            for targets in (None, ["one/中文 文件.txt", "two/keep"]):
                with (
                    self.subTest(targets=targets),
                    patch.object(mgr.codex, "run_turn", edit),
                    patch.object(mgr, "_run_verify_cmds", verify),
                    patch.object(gemini_chat_probe, "get_active_gemini_chat", return_value=chat) as probe,
                ):
                    previous = set(store.root.glob("cp_*.json"))
                    result = asyncio.run(tools["agent_delegate"](
                        prompt="edit", target_files=targets, verify_cmds=["verify"], wait_sec=45,
                    ))
                    self.assertEqual(result["status"], "completed", result)
                    self.assertCountEqual(result["changedFiles"],
                                          ["one/中文 文件.txt", "one/gone.txt", "two/from verify.txt"])
                    self.assertIn("b/two/from verify.txt", result["digest"])
                    cid = result["checkpointId"]
                    self.assertEqual(set(store.root.glob("cp_*.json")) - previous, {store.root / f"{cid}.json"})
                    record = store.get_checkpoint_meta(cid)
                    self.assertEqual((record["action"], record["project"]), ("codex_delegate", "demo"))
                    self.assertEqual({k: record[k] for k in chat}, chat)
                    probe.assert_called_once()
                    entries = {Path(f["path"]): f for f in record["files"]}
                    self.assertEqual(set(entries), {changed, deleted, added})
                    self.assertEqual(base64.b64decode(entries[changed]["content_b64"]), original)
                    self.assertEqual(entries[changed]["sha256"], hashlib.sha256(original).hexdigest())
                    self.assertIsNone(entries[deleted]["after_sha256"])
                    self.assertFalse(entries[added]["existed"])
                    diffs = store.diff_checkpoints_batch([cid])["diffs"]
                    self.assertEqual({Path(d["path"]): d["status"] for d in diffs},
                                     {changed: "modified", deleted: "deleted", added: "added"})
                    self.assertIn("+edited", next(d["diff"] for d in diffs if d["status"] == "modified"))
                    added.write_bytes(b"external")
                    self.assertTrue(store.restore_checkpoint(cid, allowed_root=root)["conflict"])
                    added.write_bytes(b"verified\n")
                    self.assertTrue(store.restore_checkpoint(cid, allowed_root=root)["ok"])
                    self.assertEqual(changed.read_bytes(), original)
                    self.assertEqual(deleted.read_bytes(), b"remove me\n")
                    self.assertFalse(added.exists())
                    self.assertEqual(index.read_bytes(), index_before)

    def test_git_baseline_scopes_subdirectory_and_excludes_unsafe_additions(self):
        import subprocess
        from gemini_bridge.gembridge_ext.multi_engine.git_baseline import capture_baselines, collect_changes

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            root = repo / "nested"
            root.mkdir()
            store = CheckpointStore(root / "checkpoints")
            (root / ".gitattributes").write_bytes(b"*.txt text eol=lf\n")
            (root / ".gitignore").write_bytes(b"private.txt\n")
            private = root / "private.txt"
            private.write_bytes(b"pre-existing\n")
            edited = root / "a.txt"
            edited.write_bytes(b"before\r\n")
            notes = []
            baselines = capture_baselines(root, [], notes, store.root)
            self.assertEqual(list(baselines), [root], notes)
            (repo / "outside.txt").write_bytes(b"outside")
            (root / ".gitignore").unlink()
            edited.write_bytes(b"after\n")
            store.root.mkdir()
            (store.root / "cp_test.json").write_bytes(b"do not include")
            info, changes = collect_changes(root, baselines, store, notes)
            self.assertEqual(notes, [])
            self.assertEqual(dict(changes), {edited: b"before\r\n", root / ".gitignore": b"private.txt\n"})
            self.assertCountEqual(info["changedFiles"], ["a.txt", ".gitignore"])
            self.assertIn("+after", info["diffSummary"])
            self.assertNotIn("pre-existing", info["diffSummary"])
            self.assertNotIn("outside.txt", info["diffSummary"])
            self.assertNotIn("do not include", info["diffSummary"])
            self.assertEqual(info["fileStats"], {
                "a.txt": {"status": "M", "added": 1, "deleted": 1},
                ".gitignore": {"status": "D", "added": 0, "deleted": 1},
            })
            self.assertEqual(info["diffForFlash"], info["diffSummary"])
            self.assertEqual(private.read_bytes(), b"pre-existing\n")

    def test_git_baseline_collects_binary_and_rename_stats_with_bounded_patch(self):
        import subprocess
        from gemini_bridge.gembridge_ext.multi_engine.git_baseline import capture_baselines, collect_changes

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            (root / "before.txt").write_bytes(b"content preserved across rename\n")
            notes = []
            baselines = capture_baselines(root, [], notes)
            (root / "before.txt").rename(root / "after file.txt")
            (root / "image.bin").write_bytes(b"\x00binary")
            (root / "z-large.txt").write_bytes(b"long content\n" * 4000)
            info, _ = collect_changes(root, baselines, None, notes)
            self.assertEqual(notes, [])
            self.assertEqual(info["fileStats"], {
                "after file.txt": {"status": "R", "added": 0, "deleted": 0},
                "before.txt": {"status": "D", "added": 0, "deleted": 1},
                "image.bin": {"status": "A", "added": None, "deleted": None},
                "z-large.txt": {"status": "A", "added": 4000, "deleted": 0},
            })
            self.assertCountEqual(info["changedFiles"], info["fileStats"])
            self.assertTrue(info["diffTruncated"])
            self.assertEqual(len(info["diffForFlash"]), 40_000)
            self.assertTrue(info["diffForFlash"].startswith(info["diffSummary"].split("\n... [diff truncated]")[0]))

    def test_repo_discovery_prioritizes_deep_targets_and_bounds_siblings(self):
        import subprocess
        from gemini_bridge.gembridge_ext.multi_engine.git_baseline import _repo_roots

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            deep = root / "package" / "deep"
            deep.mkdir(parents=True)
            subprocess.run(["git", "init", "-q"], check=True, cwd=deep)
            for name in [".hidden", *(f"r{i:02d}" for i in range(14))]:
                (root / name / ".git").mkdir(parents=True)
            targets = [deep / "new" / "file", deep / "other"]
            self.assertEqual(_repo_roots(root, targets), [deep, *(root / f"r{i:02d}" for i in range(11))])
            self.assertEqual(_repo_roots(deep, targets), [deep])

    def test_delegate_checkpoint_tracks_only_changed_and_created_files(self):
        from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            store = CheckpointStore(root / "cp")
            edited = root / "edited.py"
            unchanged = root / "unchanged.py"
            missing = root / "missing.py"
            added = root / "added.py"
            empty = root / "empty.py"
            edited.write_text("before\n", encoding="utf-8")
            unchanged.write_text("keep\n", encoding="utf-8")
            cp_id = store.capture(
                [edited, unchanged, missing], action="codex_delegate", project="demo", chat_id="chat"
            )
            self.assertIsNotNone(cp_id)
            self.assertEqual(store.list_checkpoints()[0]["fileCount"], 3)

            edited.write_text("after\n", encoding="utf-8")
            added.write_text("new file\n", encoding="utf-8")
            empty.touch()
            store.record_after_edit(cp_id, extra_new_paths=[added, str(added), empty, edited, missing], prune_unchanged=True)

            checkpoint, = store.list_checkpoints()
            groups = build_ops_groups([], [{
                "id": "delegate", "action": "agent_delegate", "status": "completed",
                "projectId": "demo", "createdAt": checkpoint["createdAt"],
            }], checkpoints=[checkpoint])
            card, = groups["items"]
            self.assertEqual(card["checkpointIds"], [cp_id])
            diffs = store.diff_checkpoints_batch(card["checkpointIds"])["diffs"]
            self.assertEqual({Path(d["path"]).name: d["status"] for d in diffs}, {
                "edited.py": "modified", "added.py": "added", "empty.py": "added",
            })
            self.assertEqual(checkpoint["fileCount"], len(diffs))
            self.assertEqual(card["fileCount"], len(diffs))

            added.write_text("external edit\n", encoding="utf-8")
            conflict = store.restore_checkpoints_batch([cp_id], allowed_root=root)
            self.assertTrue(conflict["conflict"], conflict)
            self.assertEqual(edited.read_text(encoding="utf-8"), "after\n")
            added.write_text("new file\n", encoding="utf-8")
            restored = store.restore_checkpoints_batch([cp_id], allowed_root=root)
            self.assertTrue(restored["ok"], restored)
            self.assertEqual(edited.read_text(encoding="utf-8"), "before\n")
            self.assertEqual(unchanged.read_text(encoding="utf-8"), "keep\n")
            self.assertFalse(added.exists())
            self.assertFalse(empty.exists())

            no_op_id = store.capture([unchanged, missing], project="demo", chat_id="chat")
            store.record_after_edit(no_op_id, prune_unchanged=True)
            self.assertEqual(store.get_checkpoint_meta(no_op_id)["files"], [])
            self.assertEqual(store.diff_checkpoints_batch([no_op_id])["diffs"], [])

    def test_persistence_write_guard_and_doctor(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hooks = root / ".git" / "hooks"
            hooks.mkdir(parents=True)
            with self.assertRaises(PermissionError):
                files.prepare_write_target(hooks / "pre-commit", overwrite=True)
            with self.assertRaises(PermissionError):
                files.prepare_write_target(root / ".git" / "config", overwrite=True)

            doc = native_host.dispatch({"v": 1, "op": "net.doctor"}, directory=root / "state")
            self.assertTrue(doc["ok"], doc)
            ids = {c["id"] for c in doc["data"]["checks"]}
            self.assertTrue({"python", "cloudflared", "node", "git", "mcp_hub", "endpoint"}.issubset(ids))

    def test_hud_tree_and_context_assembler(self):
        import json

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = root / "proj"
            (proj / "src").mkdir(parents=True)
            (proj / ".git").mkdir(parents=True)
            (proj / "src" / "app.py").write_text("def hello():\n    return 42\n", encoding="utf-8")
            (proj / "README.md").write_text("# Demo\n", encoding="utf-8")
            (proj / ".git" / "config").write_text("[core]\n", encoding="utf-8")
            (proj / "logo.png").write_bytes(b"\x89PNG\r\n")

            state = root / "state"
            state.mkdir(parents=True)
            (state / "projects.json").write_text(
                json.dumps({"default": "demo", "projects": {"demo": {"path": str(proj)}}}),
                encoding="utf-8",
            )

            tree_res = native_host.dispatch({"v": 1, "op": "hud.tree", "projectId": "demo"}, directory=state)
            self.assertTrue(tree_res["ok"], tree_res)
            self.assertEqual(tree_res["data"]["totalFiles"], 2)

            asm_res = native_host.dispatch(
                {
                    "v": 1,
                    "op": "hud.assemble",
                    "projectId": "demo",
                    "paths": ["src/app.py", "../outside.txt"],
                    "includeLineNumbers": True,
                },
                directory=state,
            )
            self.assertTrue(asm_res["ok"], asm_res)
            self.assertEqual(asm_res["data"]["fileCount"], 1)
            self.assertIn("1: def hello():", asm_res["data"]["markdown"])
            self.assertTrue(any(s["reason"] == "outside_project" for s in asm_res["data"]["skipped"]))

    def test_five_state_permission_precedence(self):
        from gemini_bridge.permission_scope import Scope

        pol = {
            "read": "allow",
            "write": "ai_auto",
            "delete": "ai_assist",
            "command": "ai_auto",
            "push": "ask",
            "power": "deny",
            "commandAllowPrefixes": ["git status"],
        }
        self.assertEqual(Scope("p", ("read",), [], "").mode(pol), "allow")
        self.assertEqual(Scope("p", ("read", "write"), [], "").mode(pol), "ai_auto")
        self.assertEqual(Scope("p", ("write", "delete"), [], "").mode(pol), "ai_assist")
        self.assertEqual(Scope("p", ("delete", "push"), [], "").mode(pol), "ask")
        self.assertEqual(Scope("p", ("push", "power"), [], "").mode(pol), "deny")
        # commandAllowPrefixes still upgrades ai_auto command to allow
        self.assertEqual(Scope("p", ("command",), [], "", command_prefix="git status").mode(pol), "allow")
        self.assertEqual(Scope("p", ("command",), [], "", command_prefix="rm -rf").mode(pol), "ai_auto")

    def test_ai_reviewer_config_and_local_rules(self):
        from gemini_bridge.gembridge_ext.ai_reviewer import review_action

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            # Zero-key built-in local rule engine works out of the box
            low = review_action(state, action="apply_patch", project="demo", targets=["src/app.py"], impact="write")
            self.assertTrue(low["ok"], low)
            self.assertEqual(low["source"], "rules")
            self.assertEqual(low["risk"], "low")
            self.assertTrue(low["consistent"])

            # Sensitive path and destructive shell command are flagged critical
            env_res = review_action(state, action="write_file", project="demo", targets=[".env.production"], impact="write")
            self.assertTrue(env_res["ok"], env_res)
            self.assertEqual(env_res["risk"], "critical")

            rm_res = review_action(state, action="run_command", project="demo", targets=[], impact="command", args={"command": "rm -rf /tmp/foo"})
            self.assertTrue(rm_res["ok"], rm_res)
            self.assertEqual(rm_res["risk"], "critical")

            cfg0 = native_host.dispatch({"v": 1, "op": "review.config.get"}, directory=state)
            self.assertTrue(cfg0["ok"], cfg0)
            self.assertEqual(cfg0["data"]["engineMode"], "local-rules")

            # Save optional BYOK LLM config via native_host and verify secret masking + key preservation
            saved = native_host.dispatch(
                {
                    "v": 1,
                    "op": "review.config.save",
                    "config": {
                        "provider": "openai",
                        "baseUrl": "https://api.example.com/v1",
                        "model": "gpt-4o-mini",
                        "apiKey": "sk-test-1234567890abcd",
                    },
                },
                directory=state,
            )
            self.assertTrue(saved["ok"], saved)
            self.assertTrue(saved["data"]["configured"])
            self.assertEqual(saved["data"]["engineMode"], "local-rules")
            self.assertEqual(saved["data"]["verifiedReason"], "not_tested")
            self.assertTrue(saved["data"]["hasApiKey"])
            self.assertEqual(saved["data"]["apiKeyMasked"], "sk-t...abcd")

            # Re-saving without apiKey preserves existing key
            saved2 = native_host.dispatch(
                {
                    "v": 1,
                    "op": "review.config.save",
                    "config": {"model": "gpt-4.1-mini", "apiKey": ""},
                },
                directory=state,
            )
            self.assertTrue(saved2["ok"], saved2)
            self.assertEqual(saved2["data"]["model"], "gpt-4.1-mini")
            self.assertTrue(saved2["data"]["hasApiKey"])

    def test_review_connection_verifies_effective_config_and_rejects_stale_results(self):
        from unittest.mock import patch
        from gemini_bridge.gembridge_ext import ai_reviewer as reviewer

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            override = {
                "provider": " OPENAI ", "baseUrl": " https://example.invalid/v1/// ",
                "model": " small ", "apiKey": " secret ",
            }
            normalized = {**override, "provider": "openai", "baseUrl": "https://example.invalid/v1",
                          "model": "small", "apiKey": "secret"}
            fingerprint = reviewer.compute_config_fingerprint(override)
            self.assertRegex(fingerprint, r"^[0-9a-f]{24}$")
            self.assertEqual(fingerprint, reviewer.compute_config_fingerprint(normalized))
            self.assertEqual(reviewer.load_review_config(state)["configVersion"], 1)

            for invalid in ("garbled", '{"ok": 1}', '{"ok": false}', '{"unrelated": true}', 'prefix {"ok": true}'):
                with self.subTest(invalid=invalid), patch.object(reviewer, "_call_llm", return_value=invalid):
                    self.assertFalse(reviewer.test_review_connection(state, override)["verified"])
                    self.assertEqual(reviewer.load_review_config(state)["configVersion"], 1)

            with patch.object(reviewer, "_call_llm", return_value='{"ok": true}'):
                result = reviewer.test_review_connection(state, override)
            self.assertTrue(result["verified"])
            self.assertTrue(result["verifiedAt"])
            public = result["config"]
            self.assertEqual(public["engineMode"], "llm+rules")
            self.assertEqual(public["configVersion"], 2)
            self.assertEqual(public["verifiedLatencyMs"], result["latencyMs"])
            self.assertNotIn("apiKey", public)
            self.assertNotIn("verifiedFingerprint", public)
            cfg = reviewer.load_review_config(state)
            self.assertEqual(cfg["verifiedFingerprint"], fingerprint)
            self.assertEqual(reviewer.is_config_verified({**cfg, "model": "changed"}), (False, "config_changed"))
            saved = reviewer.save_review_config(state, {**override, "apiKey": "", "timeoutSeconds": 16})
            self.assertEqual(saved["verifiedAt"], result["verifiedAt"])
            self.assertEqual(saved["configVersion"], 2)
            self.assertEqual(reviewer.load_review_config(state)["apiKey"], "secret")

            for change in ({"baseUrl": "https://other.invalid/v1"}, {"model": "other"}, {"apiKey": "new-secret"}):
                with self.subTest(change=change):
                    with patch.object(reviewer, "_call_llm", return_value='{"pong": "ready"}'):
                        before = reviewer.test_review_connection(state, override)["config"]
                    saved = reviewer.save_review_config(state, change)
                    self.assertEqual(saved["configVersion"], before["configVersion"] + 1)
                    self.assertEqual(saved["verifiedReason"], "not_tested")
                    self.assertEqual(saved["verifiedAt"], "")
                    self.assertEqual(saved["verifiedLatencyMs"], 0)
                    with patch.object(reviewer, "_call_llm") as llm:
                        self.assertEqual(reviewer.review_action(state, action="list_directory", project="demo")["source"], "rules")
                        llm.assert_not_called()

            with patch.object(reviewer, "_call_llm", return_value='"pong"'):
                self.assertTrue(reviewer.test_review_connection(state, override)["verified"])
            with patch.object(reviewer, "_call_llm", return_value="garbled"):
                self.assertTrue(reviewer.test_review_connection(state, {"model": "draft"})["config"]["verified"])
                self.assertFalse(reviewer.test_review_connection(state)["config"]["verified"])
            self.assertEqual(reviewer.load_review_config(state)["verifiedFingerprint"], "")

            def save_while_testing(*_args, **_kwargs):
                reviewer.save_review_config(state, {"model": "newer"})
                reviewer.save_review_config(state, {"model": "small"})
                return '{"ok": true}'

            before_version = reviewer.load_review_config(state)["configVersion"]
            with patch.object(reviewer, "_call_llm", side_effect=save_while_testing):
                stale = reviewer.test_review_connection(state, {"model": "obsolete"})
            self.assertFalse(stale["ok"])
            self.assertFalse(stale["config"]["verified"])
            self.assertEqual(stale["config"]["model"], "small")
            self.assertEqual(stale["config"]["configVersion"], before_version + 2)
            cleared = reviewer.save_review_config(state, {"apiKey": "ignored", "clearApiKey": True})
            self.assertFalse(cleared["hasApiKey"])
            self.assertEqual(cleared["verifiedReason"], "Missing API Key")

    def test_task_progress_store_and_unified_timeline(self):
        from gemini_bridge.gembridge_ext.task_progress import TaskProgressStore

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            state.mkdir(parents=True)
            f1 = root / "a.py"
            f2 = root / "b.py"
            f1.write_text("a = 1\n", encoding="utf-8")
            f2.write_text("b = 1\n", encoding="utf-8")

            store = TaskProgressStore(state)
            st = store.update_todos(
                [
                    {"id": "1", "content": "Implement backend", "status": "completed"},
                    {"id": "2", "content": "Wire HUD tab", "status": "in_progress"},
                    {"id": "3", "content": "Run tests", "status": "pending"},
                ],
                title="重构 HUD 与本地审批引擎",
                project="demo",
            )
            self.assertEqual(st["title"], "重构 HUD 与本地审批引擎")
            self.assertEqual(st["activeTask"]["status"], "in_progress")
            self.assertEqual(st["stats"]["total"], 3)
            self.assertEqual(st["stats"]["completed"], 1)
            self.assertEqual(st["stats"]["percent"], 33)

            # Capture two separate file edits during the active task
            cp_store = CheckpointStore(state / "checkpoints")
            cp1 = cp_store.capture([f1], action="apply_patch", project="demo")
            f1.write_text("a = 2\n", encoding="utf-8")
            cp_store.record_after_edit(cp1)
            cp2 = cp_store.capture([f2], action="apply_patch", project="demo")
            f2.write_text("b = 2\n", encoding="utf-8")
            cp_store.record_after_edit(cp2)

            store.report_progress("Backend patched", phase="Build", progress=50, project="demo")
            fetched = native_host.dispatch({"v": 1, "op": "tasks.get"}, directory=state)
            self.assertTrue(fetched["ok"], fetched)
            self.assertEqual(fetched["data"]["latestReport"]["message"], "Backend patched")
            self.assertEqual(fetched["data"]["title"], "重构 HUD 与本地审批引擎")

            # Unified timeline groups both checkpoints into the single active task card
            tl = native_host.dispatch({"v": 1, "op": "timeline.get"}, directory=state)
            self.assertTrue(tl["ok"], tl)
            items = tl["data"]["items"]
            self.assertEqual(len(items), 1)
            card = items[0]
            self.assertEqual(card["title"], "重构 HUD 与本地审批引擎")
            self.assertEqual(card["status"], "in_progress")
            self.assertEqual(len(card["checkpointIds"]), 2)
            self.assertEqual(len(card["files"]), 2)

            # timeline.diff returns combined multi-file diff
            diff_res = native_host.dispatch(
                {"v": 1, "op": "timeline.diff", "checkpointIds": card["checkpointIds"]},
                directory=state,
            )
            self.assertTrue(diff_res["ok"], diff_res)
            self.assertEqual(len(diff_res["data"]["diffs"]), 2)

            # timeline.restore atomically rolls back both files and creates an undo snapshot
            rest_res = native_host.dispatch(
                {"v": 1, "op": "timeline.restore", "checkpointIds": card["checkpointIds"]},
                directory=state,
            )
            self.assertTrue(rest_res["ok"], rest_res)
            self.assertTrue(rest_res["data"]["ok"], rest_res)
            self.assertIsNotNone(rest_res["data"]["undo_checkpoint_id"])
            self.assertEqual(f1.read_text(encoding="utf-8"), "a = 1\n")
            self.assertEqual(f2.read_text(encoding="utf-8"), "b = 1\n")

            # Completing all todos transitions task status to completed
            done = store.update_todos(
                [
                    {"id": "1", "content": "Implement backend", "status": "completed"},
                    {"id": "2", "content": "Wire HUD tab", "status": "completed"},
                    {"id": "3", "content": "Run tests", "status": "completed"},
                ],
            )
            self.assertEqual(done["activeTask"]["status"], "completed")
            self.assertEqual(done["stats"]["percent"], 100)

            cleared = native_host.dispatch({"v": 1, "op": "tasks.clear", "completedOnly": True}, directory=state)
            self.assertTrue(cleared["ok"], cleared)

    def test_tasks_clear_all_persists_empty_progress(self):
        from gemini_bridge.gembridge_ext.task_progress import TaskProgressStore

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            store = TaskProgressStore(state)
            store.update_todos([{"content": "unfinished", "status": "in_progress"}])
            store.report_progress(message="progress note", progress=80)
            self.assertIsNotNone(store.get_progress()["latestReport"])
            reply = native_host.dispatch({"v": 1, "op": "tasks.clear", "completedOnly": False}, directory=state)
            self.assertTrue(reply["ok"], reply)
            saved = TaskProgressStore(state).get_state()
            self.assertEqual(saved["tasks"], [])
            self.assertEqual(saved["todos"], [])
            self.assertIsNone(saved["latestReport"])

    def test_power_pack_inspect_pipeline_doc_and_web_audit(self) -> None:
        import zipfile
        from gemini_bridge.gembridge_ext.checkpoints import CheckpointStore
        from gemini_bridge.gembridge_ext.power_pack import (
            parse_doc_impl,
            project_inspect_impl,
            project_pipeline_impl,
            web_audit_impl,
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            (root / "src").mkdir(parents=True)
            f1 = root / "src" / "app.py"
            f2 = root / "src" / "util.py"
            f1.write_text("def greet():\n    return 'hello'\n", encoding="utf-8")
            f2.write_text("VALUE = 42\n", encoding="utf-8")

            # 1. project_inspect 1-step compound probe
            insp = project_inspect_impl(
                root,
                list_dirs=[".", "src"],
                search_query="app",
                grep_queries=["greet", "VALUE"],
                read_items=[{"path": "src/app.py", "start_line": 1, "max_lines": 10}],
            )
            self.assertTrue(insp["ok"])
            self.assertIn("src/", insp["dirs"]["."])
            self.assertIn("src/app.py", insp["search_hits"])
            self.assertTrue(insp["grep"]["greet"])
            self.assertIn("1: def greet():", insp["reads"][0]["content"])

            # 2. project_pipeline atomic preflight failure writes ZERO files
            cp_store = CheckpointStore(Path(tmp) / "cps")
            bad = project_pipeline_impl(
                root,
                edits=[
                    {"path": "src/app.py", "old_text": "hello", "new_text": "world"},
                    {"path": "src/util.py", "old_text": "NONEXISTENT", "new_text": "99"},
                ],
                cp_store=cp_store,
                project_id="proj",
            )
            self.assertFalse(bad["ok"])
            self.assertEqual(bad["stage"], "preflight")
            self.assertIn("'hello'", f1.read_text(encoding="utf-8"))

            # 3. project_pipeline atomic success + checkpoint capture + command
            good = project_pipeline_impl(
                root,
                edits=[
                    {"path": "src/app.py", "old_text": "hello", "new_text": "world"},
                    {"path": "src/util.py", "old_text": "42", "new_text": "100"},
                ],
                commands=[{"name": "echo", "command": "Write-Output 'ok'" if os.name == "nt" else "echo ok"}],
                cp_store=cp_store,
                project_id="proj",
            )
            self.assertTrue(good["ok"], good)
            self.assertIsNotNone(good["checkpoint_id"])
            self.assertIn("'world'", f1.read_text(encoding="utf-8"))
            self.assertEqual(good["commands"][0]["exit_code"], 0)
            # Restoring the captured checkpoint rolls both files back
            cp_store.restore_checkpoint(good["checkpoint_id"])
            self.assertIn("'hello'", f1.read_text(encoding="utf-8"))
            self.assertIn("42", f2.read_text(encoding="utf-8"))

            # 4. parse_doc on synthetic .docx & .pptx (pure stdlib)
            docx_path = root / "sample.docx"
            with zipfile.ZipFile(docx_path, "w") as zf:
                zf.writestr(
                    "word/document.xml",
                    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                    "<w:body><w:p><w:r><w:t>Hello Docx</w:t></w:r></w:p></w:body></w:document>",
                )
            doc_res = parse_doc_impl("sample.docx", project_root=root)
            self.assertTrue(doc_res["ok"])
            self.assertEqual(doc_res["doc_type"], "docx")
            self.assertIn("Hello Docx", doc_res["content"])

            pptx_path = root / "deck.pptx"
            with zipfile.ZipFile(pptx_path, "w") as zf:
                zf.writestr(
                    "ppt/slides/slide1.xml",
                    '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                    "<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Slide Title</a:t></a:r></a:p>"
                    "</p:txBody></p:sp></p:spTree></p:cSld></p:sld>",
                )
            ppt_res = parse_doc_impl(str(pptx_path), project_root=root)
            self.assertTrue(ppt_res["ok"])
            self.assertIn("Slide Title", ppt_res["content"])

            # 5. web_audit rejects non-loopback URLs
            with self.assertRaises(PermissionError):
                web_audit_impl("https://example.com/")

    def test_builtin_plugin_toggles_persistence(self) -> None:
        from gemini_bridge.gembridge_ext.hub_bridge import (
            get_disabled_builtin_plugins,
            get_disabled_tool_map,
            handle_native_op,
            set_builtin_plugin_enabled,
        )

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            # Initially nothing is disabled
            self.assertEqual(get_disabled_builtin_plugins(state_dir), set())
            self.assertEqual(get_disabled_tool_map(state_dir), {})

            # Disable builtin_parse_doc and mcp_hub via native op
            res = handle_native_op(
                "plugins.toggle",
                {"pluginId": "builtin_parse_doc", "enabled": False},
                directory=state_dir,
            )
            self.assertIn("builtin_parse_doc", res["disabled_builtin_plugins"])
            set_builtin_plugin_enabled(state_dir, "mcp_hub", False)

            tmap = get_disabled_tool_map(state_dir)
            self.assertIn("parse_doc", tmap)
            self.assertIn("mcp_hub_search", tmap)
            self.assertIn("mcp_hub_call", tmap)

            # hub.status includes disabled_builtin_plugins
            status = handle_native_op("hub.status", {}, directory=state_dir)
            self.assertIn("builtin_parse_doc", status["disabled_builtin_plugins"])
            self.assertIn("mcp_hub", status["disabled_builtin_plugins"])

            # Re-enable builtin_parse_doc
            res2 = handle_native_op(
                "plugins.toggle",
                {"pluginId": "builtin_parse_doc", "enabled": True},
                directory=state_dir,
            )
            self.assertNotIn("builtin_parse_doc", res2["disabled_builtin_plugins"])
            self.assertIn("mcp_hub", res2["disabled_builtin_plugins"])
            self.assertNotIn("parse_doc", get_disabled_tool_map(state_dir))

    def test_hud_context_stats_and_handoff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            proj_dir = Path(tmp) / "proj"
            state_dir.mkdir()
            proj_dir.mkdir()
            (state_dir / "projects.json").write_text(
                json.dumps({"default": "demo", "projects": {"demo": {"root": str(proj_dir)}}}),
                encoding="utf-8",
            )
            # Create a fake spill log and workspace memory
            spill_dir = state_dir / "cmd_logs"
            spill_dir.mkdir()
            (spill_dir / "cmd_1.log").write_text("x" * 700, encoding="utf-8")
            WorkspaceMemoryStore(state_dir / "workspace_memory").update(proj_dir, "目标", "完成插件页优化")

            stats = handle_native_op("hud.context_stats", {"projectId": "demo"}, directory=state_dir)
            self.assertEqual(stats["spillCount"], 1)
            self.assertGreater(stats["spillSavedTokens"], 0)
            self.assertGreater(stats["memoryTokens"], 0)

            handoff = handle_native_op("hud.handoff", {"projectId": "demo"}, directory=state_dir)
            self.assertTrue(handoff["ok"])
            self.assertIn("新对话上下文交接摘要", handoff["markdown"])
            self.assertIn("完成插件页优化", handoff["markdown"])
            self.assertGreater(handoff["estimatedTokens"], 0)

    def test_hud_ai_summary_gates_and_aggregates_scope_without_raw_logs(self):
        from unittest.mock import patch
        from gemini_bridge.control_store import Store
        from gemini_bridge.gembridge_ext import ai_reviewer

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            request = {"v": 1, "op": "hud.ai_summary", "scope": "chat", "key": "chat-a", "chatId": "chat-a"}
            with patch.object(ai_reviewer, "_call_llm") as llm:
                gated = native_host.dispatch(request, directory=state)
                self.assertEqual(gated["data"]["error"]["code"], "ai_model_not_ready")
                self.assertFalse(gated["data"]["ok"])
                llm.assert_not_called()
            with patch.object(ai_reviewer, "_call_llm", return_value="pong"):
                self.assertTrue(ai_reviewer.test_review_connection(
                    state, {"baseUrl": "http://localhost:11434/v1", "model": "small"},
                )["verified"])

            (state / "desktop_prefs.json").write_text('{"hudMaxItems": 1}', encoding="utf-8")
            store = Store(state / "control.sqlite3")
            turns = [
                ("chat-a", "turn-1", "核对首轮要求", "first", "首轮完成"),
                ("chat-a", "turn-2", "核对第二轮要求", "second", "第二轮完成"),
                ("chat-b", "turn-3", "其他对话内容", "other", "无关结果"),
            ]
            card_ids = []
            with store.tx() as db:
                db.execute("INSERT INTO connections(id,label) VALUES ('owner','Gemini')")
                for chat, turn, prompt, job_id, _ in turns:
                    call_id = store.start_tool_call(
                        db, "host", "demo", "agent_delegate", chat_path=f"/app/{chat}", chat_title=chat,
                        turn_id=turn, turn_prompt=prompt, connection_id="owner", job_id=job_id,
                    )
                    call = store.tool_call(db, "host", call_id)
                    store.event(db, None, "owner", "demo", "agent_delegate", "succeeded", "派发工作",
                                log="RAW-TERMINAL-LOG", call=call, call_id=call_id)
                    card_ids.append("ops_" + str(db.execute("SELECT last_insert_rowid()").fetchone()[0]))
            for _, _, _, job_id, reply in turns:
                store.record_engine_usage({
                    "jobId": job_id, "engine": "codex", "readonly": False, "projectId": "demo",
                    "status": "completed", "changedFiles": [job_id + ".py"],
                    "promptPreview": "[[GEMINI_TAKE]]仅显示的主持意见[[/GEMINI_TAKE]]\n派发正文 " + job_id,
                    "assistantPreview": (
                        reply + '\n```json\n{"schema": "ok"}\n```\n```diff\nRAW-FENCED-DIFF\n```'
                        if job_id == "first" else ""
                    ),
                    "summaryPreview": reply + "\n\nDiff:\nRAW-DIFF\n\nVerify (exit=0):\nRAW-VERIFY",
                })
            markdown = "## 当前阶段与最终状态\n已完成\n## 已落地能力与关键契约\n已核对\n## 已定决策与已否决方案\n无\n## 当前真实遗留与下一步\n无"
            with patch.object(ai_reviewer, "_call_llm", return_value=json.dumps({"markdown": markdown})) as llm:
                chat = native_host.dispatch(request, directory=state)["data"]
                self.assertEqual(chat, {
                    "ok": True, "scope": "chat", "markdown": markdown, "model": "small",
                    "turnCount": 2, "estimatedTokens": chat["estimatedTokens"],
                })
                self.assertGreater(chat["estimatedTokens"], 0)
                system, evidence = llm.call_args.args[1:3]
                self.assertIn("当前阶段与最终状态、已落地能力与关键契约、已定决策与已否决方案、当前真实遗留与下一步", system)
                for text in (
                    "[T01/2", "[T02/2", "核对首轮要求", "核对第二轮要求", "派发正文 first",
                    "主模型独立建议(Gemini)：仅显示的主持意见",
                    "首轮完成", "第二轮完成", "first.py", "second.py", "delegate(改盘)/completed",
                    '{"schema": "ok"}', "[代码块已省略]",
                ):
                    self.assertIn(text, evidence)
                for text in ("其他对话内容", "other.py", "[[GEMINI_TAKE]]", "RAW-"):
                    self.assertNotIn(text, evidence)
                self.assertEqual(evidence.count("主模型独立建议(Gemini)：仅显示的主持意见"), 2)
                self.assertLessEqual(len(evidence), 56_000)
                card = native_host.dispatch(
                    {**request, "scope": "card", "key": "turn-2", "cardId": card_ids[1]}, directory=state,
                )["data"]
                self.assertTrue(card["ok"])
                self.assertEqual(card["turnCount"], 1)
                card_system, card_evidence = llm.call_args.args[1:3]
                self.assertIn("核心目标、实际改动与实现细节、验证与已知缺口、遗留与下一步", card_system)
                self.assertIn("主模型独立建议(Gemini)：仅显示的主持意见", card_evidence)
                self.assertIn("第二轮完成", card_evidence)
                self.assertNotIn("首轮完成", card_evidence)
                self.assertEqual(llm.call_count, 2)
            legacy = handle_native_op("hud.handoff", {}, state)
            self.assertIn("新对话上下文交接摘要", legacy["markdown"])

    def test_hud_ai_summary_recency_divider_and_failed_readonly_isolation(self):
        from unittest.mock import patch
        from gemini_bridge.control_store import Store
        from gemini_bridge.gembridge_ext import ai_reviewer

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with patch.object(ai_reviewer, "_call_llm", return_value="pong"):
                self.assertTrue(ai_reviewer.test_review_connection(
                    state, {"baseUrl": "http://localhost:11434/v1", "model": "small"},
                )["verified"])

            store = Store(state / "control.sqlite3")
            with store.tx() as db:
                db.execute("INSERT INTO connections(id,label) VALUES ('owner','Gemini')")
                for idx in range(1, 11):
                    job_id = f"job-{idx:02d}"
                    call_id = store.start_tool_call(
                        db, "host", "demo", "agent_delegate", chat_path="/app/chat-long", chat_title="long",
                        turn_id=f"turn-{idx:02d}", turn_prompt=f"第{idx}轮提问", connection_id="owner", job_id=job_id,
                    )
                    call = store.tool_call(db, "host", call_id)
                    store.event(db, None, "owner", "demo", "agent_delegate", "succeeded", "派发",
                                call=call, call_id=call_id)
                    ev_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
                    ts = 1797148800.0 + idx * 60.0
                    db.execute("UPDATE activity SET created=?, started=? WHERE rowid=?", (ts, ts, ev_id))
            for idx in range(1, 11):
                job_id = f"job-{idx:02d}"
                is_readonly = idx == 2
                status = "failed" if idx == 3 else "completed"
                store.record_engine_usage({
                    "jobId": job_id, "engine": "codex", "readonly": is_readonly, "projectId": "demo",
                    "status": status, "changedFiles": [f"file_{idx:02d}.py"],
                    "promptPreview": f"冗长原始派活-{idx:02d}",
                    "assistantPreview": f"详细产出-{idx:02d}",
                })
                store.update_engine_usage_prompt_summary(job_id, f"精简目标-{idx:02d}", "small", "ready")
                store.update_engine_usage_summary(job_id, f"短摘要-{idx:02d}", "small", "ready")
            with patch.object(ai_reviewer, "_call_llm", return_value=json.dumps({"markdown": "## 当前阶段与最终状态\nOK"})) as llm:
                res = native_host.dispatch(
                    {"v": 1, "op": "hud.ai_summary", "scope": "chat", "key": "chat-long", "chatId": "chat-long"},
                    directory=state,
                )["data"]
                self.assertTrue(res["ok"])
                self.assertEqual(res["turnCount"], 10)
                evidence = llm.call_args.args[2]
                self.assertIn("=== 以下为近期最新进展（与早期冲突时以最新轮次为准） ===", evidence)
                self.assertIn("精简目标-01", evidence)
                self.assertNotIn("冗长原始派活-01", evidence)
                # Older turns (T01..T04) prefer uiSummary; recent turns (T05..T10) prefer assistantPreview.
                self.assertIn("短摘要-01", evidence)
                self.assertIn("详细产出-10", evidence)
                # Readonly consult and failed jobs must not leak changedFiles into landed changes.
                self.assertIn("consult(只读)/completed", evidence)
                self.assertIn("delegate(改盘)/failed", evidence)
                self.assertNotIn("file_02.py", evidence)
                self.assertNotIn("file_03.py", evidence)
                self.assertIn("file_10.py", evidence)

    def test_hud_ai_summary_append_memory_preserves_handwritten_sections(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            root = state / "project"
            root.mkdir()
            (state / "projects.json").write_text(
                json.dumps({"projects": {"demo": {"root": str(root)}}}), encoding="utf-8",
            )
            memory = WorkspaceMemoryStore(state / "workspace_memory")
            saved = memory.update(root, "已定决策", "原有手写决策")
            path = Path(saved["path"])
            original = path.read_text(encoding="utf-8") + "\n## 手写补充\n保留这段备注。\n"
            path.write_text(original, encoding="utf-8")
            for title in ("首轮复盘", "二轮复盘"):
                reply = native_host.dispatch({
                    "v": 1, "op": "hud.ai_summary.append_memory", "projectId": "demo",
                    "markdown": "## 核心目标\n继续核对\n## 当前真实遗留与下一步\n临时待办\n## 下一步\n执行复测", "title": title,
                }, directory=state)
                self.assertEqual(reply["data"], {"ok": True, "section": "已定决策"})
            read = memory.read(root)
            self.assertIn("原有手写决策", read["sections"]["已定决策"])
            self.assertIn("## 手写补充\n保留这段备注。", read["markdown"])
            self.assertIn("### 首轮复盘 · ", read["sections"]["已定决策"])
            self.assertIn("### 二轮复盘 · ", read["sections"]["已定决策"])
            self.assertIn("#### 核心目标\n继续核对", read["sections"]["已定决策"])
            self.assertNotIn("临时待办", read["sections"]["已定决策"])
            self.assertNotIn("执行复测", read["sections"]["已定决策"])
            self.assertNotIn("执行复测", read["sections"]["下一步"])

    def test_gemini_chat_probe_parsing(self) -> None:
        from gemini_bridge.gembridge_ext.gemini_chat_probe import (
            clean_gemini_chat_title,
            parse_gemini_chat_url,
        )

        self.assertEqual(
            parse_gemini_chat_url("https://gemini.google.com/app/1804569edbad1297"),
            "1804569edbad1297",
        )
        self.assertEqual(
            parse_gemini_chat_url("https://gemini.google.com/u/1/app/abcDEF_123-9"),
            "abcDEF_123-9",
        )
        self.assertEqual(parse_gemini_chat_url("/app/xyz98765"), "xyz98765")
        self.assertEqual(parse_gemini_chat_url("https://gemini.google.com/app"), "")
        self.assertEqual(clean_gemini_chat_title("Google Gemini"), "")
        self.assertEqual(
            clean_gemini_chat_title("@Gemini Bridge 修复 `hud.js` 弹窗 - Google Gemini"),
            "修复 hud.js 弹窗",
        )
        from gemini_bridge.gembridge_ext.gemini_chat_probe import (
            clear_cached_gemini_chat,
            get_active_gemini_chat,
            set_cached_gemini_chat,
        )
        set_cached_gemini_chat("chat_long", "Gemini Bridge 项目侧边栏与任务详情优化全流程 - Google Gemini")
        try:
            self.assertEqual(
                get_active_gemini_chat()["chatTitle"],
                "Gemini Bridge 项目侧边栏与任务详情优化全流程",
            )
        finally:
            clear_cached_gemini_chat()

    def test_ops_groups_scheme_a_and_native_detail(self) -> None:
        from gemini_bridge import native_host
        from gemini_bridge.control_store import Store
        from gemini_bridge.gembridge_ext.checkpoints import CheckpointStore
        from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups

        # 1. Hard split across different chatIds even 3 seconds apart
        acts = [
            {
                "id": "1",
                "action": "read_lines",
                "projectId": "demo",
                "connectionId": "c1",
                "status": "succeeded",
                "createdAt": "2026-12-10T10:00:00Z",
                "summary": "read a.py",
                "chatId": "chat_aaa",
                "chatTitle": "对话 A",
            },
            {
                "id": "2",
                "action": "apply_patch",
                "projectId": "demo",
                "connectionId": "c1",
                "status": "succeeded",
                "createdAt": "2026-12-10T10:00:03Z",
                "summary": "patch b.py",
                "chatId": "chat_bbb",
                "chatTitle": "对话 B",
            },
            # 2. Same chatId chains within 10m, then soft-seals on git commit
            {
                "id": "3",
                "action": "git_exec",
                "projectId": "demo",
                "connectionId": "c1",
                "status": "succeeded",
                "createdAt": "2026-12-10T10:06:00Z",
                "summary": "git commit -m fix",
                "chatId": "chat_bbb",
                "chatTitle": "对话 B",
            },
            # 3. 120s (>90s post-seal) later in same chatId -> splits into new task card
            {
                "id": "4",
                "action": "read_file",
                "projectId": "demo",
                "connectionId": "c1",
                "status": "succeeded",
                "createdAt": "2026-12-10T10:08:00Z",
                "summary": "read c.py",
                "chatId": "chat_bbb",
                "chatTitle": "对话 B",
            },
        ]
        grouped = build_ops_groups([], acts, limit=20)
        self.assertEqual(grouped["count"], 3)
        items = grouped["items"]
        # Newest first: ops_4 (new task after seal), ops_2 (chat_bbb first task), ops_1 (chat_aaa)
        self.assertEqual([g["id"] for g in items], ["ops_4", "ops_2", "ops_1"])
        self.assertEqual(len(items[1]["steps"]), 2)
        self.assertEqual(items[1]["chatId"], "chat_bbb")
        self.assertEqual(items[2]["chatId"], "chat_aaa")

        # 4. End-to-end native_host dispatch for ops.groups and ops.detail with checkpoints
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            proj = Path(tmp) / "proj"
            state.mkdir()
            proj.mkdir()
            target = proj / "demo.py"
            target.write_text("x = 1\n", encoding="utf-8")

            store = Store(state / "control.sqlite3")
            with store.tx() as db:
                db.execute("INSERT OR REPLACE INTO connections(id,label) VALUES (?,?)", ("c1", "Gemini"))
                store.event(
                    db, None, "c1", "demo", "apply_patch", "succeeded",
                    "Updated demo.py", "ok", chat_id="chat_xyz", chat_title="修复详情弹窗",
                )

            cp_store = CheckpointStore(state / "checkpoints")
            cp_store.capture([target], action="apply_patch", project="demo")
            target.write_text("x = 2\n", encoding="utf-8")

            res = native_host.dispatch({"v": 1, "op": "ops.groups", "limit": 20}, directory=state)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["data"]["count"], 1)
            gid = res["data"]["items"][0]["id"]
            self.assertEqual(res["data"]["items"][0]["chatId"], "chat_xyz")
            self.assertEqual(res["data"]["items"][0]["chatTitle"], "修复详情弹窗")

            det = native_host.dispatch({"v": 1, "op": "ops.detail", "groupId": gid}, directory=state)
            self.assertTrue(det["ok"], det)
            self.assertEqual(det["data"]["card"]["id"], gid)
            self.assertEqual(len(det["data"]["diffs"]), 1)
            self.assertIn("+x = 2", det["data"]["diffs"][0]["diff"])

    def test_ops_groups_filters_policy_save_and_memory_select_unpack(self) -> None:
        from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups
        from gemini_bridge.gembridge_ext.workspace_memory import WorkspaceMemoryStore
        from gemini_bridge.project_registry import Projects

        # 1. policy.save records are hidden from Execution Activity groups
        acts = [
            {"id": "p1", "action": "policy.save", "projectId": "job", "status": "succeeded", "createdAt": "2026-12-10T10:00:00Z"},
            {"id": "r1", "action": "read_file", "projectId": "job", "status": "succeeded", "createdAt": "2026-12-10T10:00:05Z"},
        ]
        grouped = build_ops_groups([], acts, limit=20)
        self.assertEqual(grouped["count"], 1)
        self.assertEqual(grouped["items"][0]["steps"][0]["action"], "read_file")

        # 2. Projects.select() returns (name, spec_dict, target_path) -> unpack 3rd item for memory store
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root = base / "proj"
            root.mkdir()
            bridge_dir = base / "bridge"
            bridge_dir.mkdir()
            cfg = base / "projects.json"
            cfg.write_text(
                json.dumps(
                    {
                        "default": "demo",
                        "projects": {"demo": {"root": str(root), "instructions": [], "tasks": {}}},
                    }
                ),
                encoding="utf-8",
            )
            reg = Projects(cfg, base, bridge_dir)
            reg.guard = lambda p: Path(p).resolve()
            _, spec, selected_root = reg.select("demo", None)
            self.assertIsInstance(spec, dict)
            self.assertIsInstance(selected_root, Path)
            mem = WorkspaceMemoryStore(base / "mem")
            up = mem.update(selected_root, "目标", "验证解包修复")
            self.assertTrue(up["ok"], up)
            rd = mem.read(selected_root)
            self.assertTrue(rd["exists"])
            self.assertIn("验证解包修复", rd["markdown"])

    def test_gemini_browser_title_filter(self) -> None:
        from gemini_bridge.gembridge_ext.hud_support import _is_gemini_browser_title

        self.assertTrue(_is_gemini_browser_title("gemini"))
        self.assertTrue(_is_gemini_browser_title("google gemini"))
        self.assertTrue(_is_gemini_browser_title("gemini - chat"))
        self.assertTrue(_is_gemini_browser_title("my task - google gemini"))
        self.assertFalse(_is_gemini_browser_title("dicseek/gemlatch: turn gemini web into a desktop app"))
        self.assertFalse(_is_gemini_browser_title(""))

    def test_turn_prompt_summary_and_per_reply_splitting(self) -> None:
        from gemini_bridge.gembridge_ext.gemini_chat_probe import (
            clean_gemini_chat_title,
            compute_turn_id,
            summarize_turn_prompt,
        )
        from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups

        # Level-1 title length cap (<= 16 chars)
        short_chat = clean_gemini_chat_title("这是一个非常非常长的伴随侧窗功能测试对话主题名称 - Google Gemini", max_len=16)
        self.assertLessEqual(len(short_chat), 16)
        self.assertTrue(short_chat.endswith("…"))

        # Level-2 title compression (<= 12 chars, trims filler prefixes)
        s1 = summarize_turn_prompt("你说 好的，帮我把磁吸窗口关闭后再次打开吸附的问题修复一下", max_len=12)
        self.assertLessEqual(len(s1), 12)
        self.assertNotIn("好的", s1)
        self.assertNotIn("你说", s1)

        t1 = compute_turn_id("chat_a", "你说 修复磁吸窗口吸附问题")
        t2 = compute_turn_id("chat_a", "你说 调整卡片胶囊高度")
        self.assertTrue(t1 and t2 and t1 != t2)
        self.assertEqual(t1, compute_turn_id("chat_a", "你说 修复磁吸窗口吸附问题"))

        # Same chatId, only 2 seconds apart, but distinct turnId -> split into 2 reply cards
        acts = [
            {
                "id": "a1",
                "action": "read_file",
                "projectId": "demo",
                "status": "succeeded",
                "createdAt": "2026-12-10T10:00:00Z",
                "chatId": "chat_a",
                "chatTitle": "伴随侧窗功能测试",
                "turnId": t1,
                "turnPrompt": "修复磁吸窗口吸附问题",
            },
            {
                "id": "a2",
                "action": "apply_patch",
                "projectId": "demo",
                "status": "succeeded",
                "createdAt": "2026-12-10T10:00:01Z",
                "chatId": "chat_a",
                "chatTitle": "伴随侧窗功能测试",
                "turnId": t1,
                "turnPrompt": "修复磁吸窗口吸附问题",
            },
            {
                "id": "a3",
                "action": "apply_patch",
                "projectId": "demo",
                "status": "succeeded",
                "createdAt": "2026-12-10T10:00:03Z",
                "chatId": "chat_a",
                "chatTitle": "伴随侧窗功能测试",
                "turnId": t2,
                "turnPrompt": "调整卡片胶囊高度",
            },
        ]
        grouped = build_ops_groups([], acts, limit=20)
        self.assertEqual(grouped["count"], 2)
        # Newest first: t2 then t1
        self.assertEqual(grouped["items"][0]["turnId"], t2)
        self.assertEqual(grouped["items"][0]["title"], "调整卡片胶囊高度")
        self.assertEqual(grouped["items"][0]["stepCount"], 1)
        self.assertEqual(grouped["items"][1]["turnId"], t1)
        self.assertEqual(grouped["items"][1]["title"], "修复磁吸窗口吸附问题")
        self.assertEqual(grouped["items"][1]["stepCount"], 2)

    def test_hud_org_migrates_deleted_chats_once(self) -> None:
        from unittest.mock import patch

        from gemini_bridge.gembridge_ext import hud_org

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            path = directory / "hud_org.json"
            path.write_text('{"deletedChats": ["old-chat"], "deletedCards": ["card-x"]}', encoding="utf-8")
            with patch.object(hud_org.time, "time", return_value=1000.5):
                org = hud_org.load_hud_org(directory)
            self.assertEqual(org["deletedChats"], {"old-chat": 1000.5})
            self.assertEqual(org["deletedCards"], ["card-x"])
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["deletedChats"], {"old-chat": 1000.5})
            with patch.object(hud_org.time, "time", return_value=2000.0):
                self.assertEqual(hud_org.load_hud_org(directory)["deletedChats"], {"old-chat": 1000.5})

    def test_hud_org_deleted_chat_only_reveals_new_turns(self) -> None:
        from unittest.mock import patch

        from gemini_bridge.gembridge_ext import hud_org

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            with patch.object(hud_org.time, "time", return_value=1000.0):
                hud_org.mark_hud_deleted(directory, scope="chat", key="same-chat")
            org = hud_org.load_hud_org(directory)
            for kind in ("ops", "timeline"):
                with self.subTest(kind=kind):
                    cards = [
                        {"id": "old", "updatedAt": "1970-01-01T00:16:39Z"},
                        {"id": "equal", "updatedAt": "1970-01-01T00:16:40Z"},
                        {"id": "new", "createdAt": "1970-01-01T00:16:39Z",
                         "updatedAt": "1970-01-01T00:16:40.001+00:00"},
                        {"id": "numeric", "ts": 1000.01},
                        {"id": "missing-time"},
                    ]
                    visible, count = hud_org.apply_hud_org(
                        [{**card, "chatId": "same-chat", "kind": kind} for card in cards], org,
                    )
                    self.assertEqual([card["id"] for card in visible], ["new", "numeric"])
                    self.assertEqual(count, 0)
            with patch.object(hud_org.time, "time", return_value=1001.0):
                hud_org.mark_hud_deleted(directory, scope="chat", key="same-chat")
            self.assertEqual(hud_org.load_hud_org(directory)["deletedChats"], {"same-chat": 1001.0})

    def test_timeline_two_level_and_hud_org_rename_archive_delete(self) -> None:
        from gemini_bridge.control_store import Store
        from gemini_bridge.gembridge_ext.checkpoints import CheckpointStore
        from gemini_bridge.gembridge_ext.task_progress import build_unified_timeline

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            state = root / "state"
            state.mkdir(parents=True)
            src_a = root / "alpha.py"
            src_b = root / "beta.py"
            src_a.write_text("a = 1\n", encoding="utf-8")
            src_b.write_text("b = 1\n", encoding="utf-8")

            cp_store = CheckpointStore(state / "checkpoints")
            cp1 = cp_store.capture(
                [src_a],
                action="apply_patch",
                project="demo",
                chat_id="chat_tl",
                chat_title="文件改动两级树测试对话标题",
                turn_id="turn_1",
                turn_prompt="好的，帮我修改 alpha 文件逻辑",
            )
            src_a.write_text("a = 2\n", encoding="utf-8")
            cp2 = cp_store.capture(
                [src_b],
                action="apply_patch",
                project="demo",
                chat_id="chat_tl",
                chat_title="文件改动两级树测试对话标题",
                turn_id="turn_2",
                turn_prompt="再顺便调整 beta 参数",
            )
            src_b.write_text("b = 2\n", encoding="utf-8")

            store = Store(state / "control.sqlite3", note_instance="")
            with store.tx() as db:
                db.execute("INSERT OR REPLACE INTO connections(id,label) VALUES (?,?)", ("c1", "Gemini"))
                store.event(
                    db, None, "c1", "demo", "apply_patch", "succeeded",
                    "Edited alpha.py", "ok",
                    chat_id="chat_tl", chat_title="文件改动两级树测试对话标题",
                    turn_id="turn_1", turn_prompt="好的，帮我修改 alpha 文件逻辑",
                )
                store.event(
                    db, None, "c1", "demo", "apply_patch", "succeeded",
                    "Edited beta.py", "ok",
                    chat_id="chat_tl", chat_title="文件改动两级树测试对话标题",
                    turn_id="turn_2", turn_prompt="再顺便调整 beta 参数",
                )

            # 1. Timeline splits same-chat checkpoints by distinct turnId
            tl = build_unified_timeline(state, cp_store, limit=20)
            self.assertEqual(tl["count"], 2)
            self.assertEqual(tl["items"][0]["chatId"], "chat_tl")
            self.assertNotEqual(tl["items"][0]["turnId"], tl["items"][1]["turnId"])

            # 2. Rename chat & card via native_host -> reflected in both ops.groups and timeline.get
            r1 = native_host.dispatch({"v": 1, "op": "hud.org.rename", "scope": "chat", "key": "chat_tl", "title": "自定义对话名"}, directory=state)
            self.assertTrue(r1["ok"], r1)
            r2 = native_host.dispatch({"v": 1, "op": "hud.org.rename", "scope": "card", "key": "turn_1", "title": "自定义轮次名"}, directory=state)
            self.assertTrue(r2["ok"], r2)

            ops_res = native_host.dispatch({"v": 1, "op": "ops.groups", "limit": 20}, directory=state)
            tl_res = native_host.dispatch({"v": 1, "op": "timeline.get", "limit": 20}, directory=state)
            self.assertEqual(ops_res["data"]["items"][0]["chatTitle"], "自定义对话名")
            self.assertEqual(tl_res["data"]["items"][0]["chatTitle"], "自定义对话名")
            ops_t1 = next(x for x in ops_res["data"]["items"] if x["turnId"] == "turn_1")
            tl_t1 = next(x for x in tl_res["data"]["items"] if x["turnId"] == "turn_1")
            self.assertEqual(ops_t1["title"], "自定义轮次名")
            self.assertEqual(tl_t1["title"], "自定义轮次名")

            # 3. Archive turn_1 -> hidden from both tabs, visible in hud.archive.list
            ar = native_host.dispatch({"v": 1, "op": "hud.org.archive", "scope": "card", "key": "turn_1", "archived": True}, directory=state)
            self.assertTrue(ar["ok"], ar)
            ops_after = native_host.dispatch({"v": 1, "op": "ops.groups", "limit": 20}, directory=state)
            tl_after = native_host.dispatch({"v": 1, "op": "timeline.get", "limit": 20}, directory=state)
            self.assertEqual(ops_after["data"]["count"], 1)
            self.assertEqual(ops_after["data"]["archivedCount"], 1)
            self.assertEqual(tl_after["data"]["count"], 1)
            self.assertEqual(tl_after["data"]["archivedCount"], 1)

            arch_list = native_host.dispatch({"v": 1, "op": "hud.archive.list"}, directory=state)
            self.assertTrue(arch_list["ok"], arch_list)
            self.assertEqual(len(arch_list["data"]["ops"]), 1)
            self.assertEqual(len(arch_list["data"]["timeline"]), 1)

            # 4. Delete turn_2 -> removes checkpoint JSON & activity row, source file untouched
            dl = native_host.dispatch(
                {
                    "v": 1,
                    "op": "hud.org.delete",
                    "scope": "card",
                    "key": "turn_2",
                    "turnId": "turn_2",
                    "checkpointIds": [cp2],
                },
                directory=state,
            )
            self.assertTrue(dl["ok"], dl)
            self.assertGreaterEqual(dl["data"]["deletedActivity"], 1)
            self.assertEqual(dl["data"]["deletedCheckpoints"], 1)
            self.assertTrue(src_b.is_file())
            self.assertEqual(src_b.read_text(encoding="utf-8"), "b = 2\n")
            self.assertIsNotNone(cp1)

    def test_ops_groups_same_turn_merges_denied_empty_project(self) -> None:
        from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups

        acts = [
            {
                "id": "a1",
                "action": "list_directory",
                "projectId": "job",
                "connectionId": "conn_1",
                "status": "succeeded",
                "createdAt": "2026-12-10T14:16:01Z",
                "chatId": "chat_x",
                "turnId": "turn_same",
                "turnPrompt": "审查一下项目",
            },
            {
                "id": "a2",
                "action": "list_directory",
                "projectId": "",
                "connectionId": "conn_1",
                "status": "denied",
                "createdAt": "2026-12-10T14:16:28Z",
                "chatId": "chat_x",
                "turnId": "turn_same",
                "turnPrompt": "审查一下项目",
            },
        ]
        grouped = build_ops_groups([], acts, limit=20)
        self.assertEqual(grouped["count"], 1)
        self.assertEqual(grouped["items"][0]["stepCount"], 2)
        self.assertTrue(grouped["items"][0]["hasError"])
        self.assertEqual(grouped["items"][0]["projectId"], "job")

    def test_project_inspect_summary_names_targets_and_bounds_preview(self) -> None:
        from gemini_bridge.gembridge_ext.hub_bridge import _project_inspect_summary

        summary = _project_inspect_summary({
            "read_items": [{"path": "src/hud.js"}, {"path": "tests/hud.js"}, {"path": "ops_groups.py"}],
            "list_dirs": ["desktop_ui_v2"],
            "search_query": "loadProjects",
            "grep_queries": ["boot", "pywebviewready"],
        })
        self.assertIn("读 src/hud.js、tests/hud.js +1", summary)
        self.assertIn("列 desktop_ui_v2", summary)
        self.assertIn('搜 "loadProjects"、"boot" +1', summary)
        self.assertLessEqual(len(summary), 240)

    def test_ops_permission_choice_keeps_turn_and_counts_display_entries(self) -> None:
        from gemini_bridge.gembridge_ext.gemini_chat_probe import permission_choice
        from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups

        self.assertEqual(permission_choice("You said  Always   allow"), "Always allow")
        self.assertEqual(permission_choice("Explain when to allow"), "")
        rows = [
            ("read_file", "ok", "Inspect the project", "original"),
            ("read_file", "succeeded", "Inspect the project", "original"),
            ("read_file", "denied", "允许一次", "permission"),
            ("read_file", "ok", "允许一次", "permission"),
            ("read_file", "ok", "Inspect the project", "original"),
            ("agent_consult", "ok", "Inspect the project", "original"),
            ("agent_job_status", "ok", "Inspect the project", "original"),
            ("read_file", "ok", "Inspect the project", "original"),
        ]
        activities = [
            {
                "id": f"a{i}", "action": action, "status": status,
                "turnPrompt": prompt, "turnId": turn_id, "chatId": "chat", "connectionId": "conn",
                "projectId": "job", "createdAt": f"2026-12-10T14:16:{i:02}Z",
                **({"jobId": "me_123_abcd"} if action.startswith("agent_") else {}),
            }
            for i, (action, status, prompt, turn_id) in enumerate(rows)
        ]
        result = build_ops_groups([], activities, limit=20)
        self.assertEqual(result["count"], 1)
        group = result["items"][0]
        self.assertEqual(group["turnId"], "original")
        choices = [step for step in group["steps"] if step["action"] == "permission_confirm"]
        self.assertEqual([step["summary"] for step in choices], ["允许一次"])
        self.assertEqual(group["stepCount"], 9)
        self.assertEqual(group["displayStepCount"], 6)

    def test_ops_groups_keeps_same_turn_when_mid_step_misses_chat_context(self) -> None:
        from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups

        acts = [
            {
                "id": "s1", "action": "read_project_files", "status": "succeeded",
                "projectId": "job", "connectionId": "conn",
                "chatId": "chat_1", "turnId": "turn_1", "turnPrompt": "排查问题",
                "createdAt": "2026-12-12T13:52:00Z",
            },
            {
                "id": "s2", "action": "project_inspect", "status": "succeeded",
                "projectId": "job", "connectionId": "conn",
                "chatId": "", "turnId": "", "turnPrompt": "",
                "createdAt": "2026-12-12T13:52:25Z",
            },
            {
                "id": "s3", "action": "git_exec", "status": "succeeded",
                "projectId": "job", "connectionId": "conn",
                "chatId": "chat_1", "turnId": "turn_1", "turnPrompt": "排查问题",
                "createdAt": "2026-12-12T13:52:40Z",
            },
        ]
        res_close = build_ops_groups([], acts, limit=10)
        self.assertEqual(res_close["count"], 1)
        self.assertEqual(res_close["items"][0]["stepCount"], 3)

        # Even if the mid-turn unattributed step was >60s after the previous step, same-turn steps still rejoin
        acts_far = [dict(acts[0]), {**acts[1], "createdAt": "2026-12-12T13:54:00Z"}, acts[2]]
        res_far = build_ops_groups([], acts_far, limit=10)
        self.assertEqual([g["turnId"] for g in res_far["items"]].count("turn_1"), 1)
        turn_card = next(g for g in res_far["items"] if g["turnId"] == "turn_1")
        self.assertEqual(turn_card["stepCount"], 2)

    def test_ops_display_count_merges_commands_and_new_action_types(self) -> None:
        from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups

        actions = [
            ("run_command", "ok"), ("run_command", "succeeded"),
            ("run_command", "timed_out"), ("run_command", "ok"),
            ("run_task", "ok"), ("run_task", "ok"),
            ("project_pipeline", "ok"), ("project_pipeline", "ok"),
            ("web_audit", "ok"), ("web_audit", "ok"),
            ("git_exec", "ok"), ("git_exec", "ok"), ("git_exec", "ok"),
        ]
        activities = [
            {
                "id": f"step_{index}", "action": action, "status": status,
                "projectId": "job", "connectionId": "conn",
                "createdAt": f"2026-12-12T03:24:{index:02}Z",
            }
            for index, (action, status) in enumerate(actions)
        ]
        result = build_ops_groups([], activities, limit=20)
        self.assertEqual(result["count"], 1)
        group = result["items"][0]
        self.assertEqual(group["stepCount"], len(actions))
        self.assertEqual(group["displayStepCount"], 7)

    def test_project_pipeline_rejects_high_risk_command(self) -> None:
        from gemini_bridge.gembridge_ext.power_pack import project_pipeline_impl

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(PermissionError):
                project_pipeline_impl(
                    root,
                    edits=[],
                    commands=[{"command": "powershell -Command Get-Process"}],
                )

    def test_non_git_root_checkouts_returns_empty(self) -> None:
        from gemini_bridge.project_registry import Projects

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            proj_dir = base / "workspace"
            proj_dir.mkdir()
            state_dir = base / "state"
            state_dir.mkdir()
            cfg = state_dir / "projects.json"
            cfg.write_text(
                json.dumps(
                    {
                        "default": "ws",
                        "projects": {
                            "ws": {
                                "root": str(proj_dir),
                                "instructions": [],
                                "tasks": {},
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            projects = Projects(cfg, base, state_dir)
            self.assertEqual(projects.checkouts(proj_dir), {})

    def test_hub_bridge_select_unpack_smoke(self) -> None:
        import asyncio
        from unittest.mock import AsyncMock, patch
        from gemini_bridge.gembridge_ext import hub_bridge

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            proj_dir = base / "proj"
            proj_dir.mkdir()
            (proj_dir / "hello.txt").write_text("hello world\n", encoding="utf-8")
            state_dir = base / "state"
            state_dir.mkdir()

            registered: dict[str, Any] = {}

            class _FakeMCP:
                def tool(self, **_kwargs):
                    def _deco(fn):
                        registered[fn.__name__] = fn
                        return fn
                    return _deco

            class _FakeProjects:
                def select(self, project=None, worktree=None):
                    return ("demo", {"root": str(proj_dir)}, proj_dir)

            class _FakeCtx:
                mcp = _FakeMCP()
                projects = _FakeProjects()
                metadata: list[dict[str, Any]] = []
                capabilities: dict[str, Any] = {}
                shutdown: list[Any] = []
                def register_tools(self, *_args, **_kwargs):
                    pass

            hub_bridge.register_extensions(_FakeCtx(), state_dir)

            res_inspect = registered["project_inspect"](list_dirs=["."])
            self.assertTrue(res_inspect.get("ok"), res_inspect)

            res_pipe = registered["project_pipeline"](
                edits=[{"path": "hello.txt", "old_text": "world", "new_text": "bridge"}],
                commands=[],
            )
            self.assertTrue(res_pipe.get("ok"), res_pipe)
            self.assertEqual((proj_dir / "hello.txt").read_text(encoding="utf-8"), "hello bridge\n")

            try:
                res_doc = registered["parse_doc"](path="hello.txt")
                self.assertIsInstance(res_doc, dict)
            except ValueError as exc:
                self.assertNotIn("dict", str(exc).lower())

            from gemini_bridge.gembridge_ext.multi_engine import MultiEngineManager

            with patch.object(
                MultiEngineManager,
                "start_job",
                new_callable=AsyncMock,
                return_value={"ok": True, "jobId": "smoke"},
            ) as mock_start:
                r_consult = asyncio.run(registered["agent_consult"](prompt="ping"))
                r_delegate = asyncio.run(registered["agent_delegate"](prompt="ping"))
                self.assertTrue(r_consult.get("ok"))
                self.assertTrue(r_delegate.get("ok"))
                for call in mock_start.call_args_list:
                    self.assertEqual(call.kwargs["project_root"], proj_dir)
                    self.assertIsInstance(call.kwargs["project_root"], Path)
                for tool in ("agent_consult", "agent_delegate"):
                    for args in ({}, {"engine": " CODEX "}, {"engine": "unknown"}, {"engine": "agy"}):
                        asyncio.run(registered[tool](prompt="ping", timeout_sec=12, wait_sec=7, **args))
                        params = mock_start.call_args.kwargs
                        self.assertIsNone(params["timeout_sec"])
                        self.assertEqual(params["wait_sec"], 7)
                    from gemini_bridge.gembridge_ext.multi_engine import manager
                    cfg = manager.get_multi_engine_config(state_dir)
                    for requested, enabled in (("agy", "codex"), ("codex", "agy")):
                        with patch.object(manager, "get_multi_engine_config", return_value={
                            **cfg, "codexEnabled": enabled == "codex", "agyEnabled": enabled == "agy",
                        }):
                            asyncio.run(registered[tool](prompt="ping", engine=requested, timeout_sec=12))
                            self.assertIsNone(mock_start.call_args.kwargs["timeout_sec"])

    def test_codex_rpc_crash_wakes_listener_and_replies_server_request(self) -> None:
        import asyncio
        from gemini_bridge.gembridge_ext.multi_engine import CodexRpcClient, MultiEngineManager

        async def _run() -> None:
            client = CodexRpcClient()
            sent: list[dict[str, Any]] = []

            async def _fake_send(payload: dict[str, Any]) -> None:
                sent.append(payload)

            client._send_json = _fake_send  # type: ignore[method-assign]

            lines = [
                json.dumps({"jsonrpc": "2.0", "id": 99, "method": "item/commandExecution/requestApproval", "params": {}}).encode() + b"\n",
                b"",
            ]

            class _FakeStream:
                async def readline(self) -> bytes:
                    return lines.pop(0) if lines else b""

            class _FakeProc:
                stdout = _FakeStream()
                stderr = None
                returncode = 1

            proc = _FakeProc()
            client._proc = proc  # type: ignore[assignment]
            client._stderr_tail = ["fatal: pipe closed"]

            events: list[tuple[str, dict[str, Any]]] = []
            client._listeners.add(lambda m, p: events.append((m, p)))

            await client._read_loop(proc)  # type: ignore[arg-type]
            await asyncio.sleep(0)

            self.assertTrue(any(m == "turn/completed" and p.get("turn", {}).get("status") == "failed" for m, p in events))
            self.assertTrue(any(p.get("id") == 99 and "result" in p for p in sent))

        asyncio.run(_run())

        with tempfile.TemporaryDirectory() as tmp:
            st = Path(tmp)
            log_file = st / "cmd_sample.log"
            log_file.write_text("line1\nline2\nFINAL_TAIL\n", encoding="utf-8")
            mgr = MultiEngineManager(st)
            mgr._jobs["job_1"] = {"jobId": "job_1", "status": "completed", "fullLogPath": str(log_file)}
            res = mgr.get_job("job_1", include_log_tail=True, tail_chars=200)
            self.assertIsNotNone(res)
            self.assertIn("FINAL_TAIL", res["logTail"])

    def test_readonly_distill_and_usage_persistence_and_ops_aggregation(self) -> None:
        import time
        from gemini_bridge.control_store import Store
        from gemini_bridge.gembridge_ext.multi_engine import (
            _distill_readonly_text,
            _normalize_token_usage,
            _summarize_codex_command,
        )
        from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups

        # 1. Token normalization for Codex & AGY
        codex_tu = _normalize_token_usage({
            "inputTokens": 10000,
            "cachedInputTokens": 7500,
            "outputTokens": 1200,
            "reasoningOutputTokens": 400,
            "totalTokens": 11600,
        })
        self.assertIsNotNone(codex_tu)
        self.assertEqual(codex_tu["cacheHitPct"], 75.0)
        self.assertEqual(codex_tu["reasoningTokens"], 400)

        agy_tu = _normalize_token_usage({
            "input_tokens": 8000,
            "cache_read_tokens": 4000,
            "output_tokens": 1000,
            "thinking_tokens": 500,
            "total_tokens": 9500,
        })
        self.assertIsNotNone(agy_tu)
        self.assertEqual(agy_tu["cacheHitPct"], 33.3)
        self.assertEqual(agy_tu["reasoningTokens"], 500)

        # 2. Read-only distillation preserves P0/P1 findings and collapses long code blocks
        long_code = "```python\n" + "\n".join(f"x = {i}" for i in range(40)) + "\n```"
        filler = "\n".join(f"background prose line {i} " + ("a" * 80) for i in range(60))
        report = f"# Review\n\n{long_code}\n\n{filler}\n\n## P0 Critical\n- app.py:42 — root cause — concrete fix\n"
        distilled, was_distilled = _distill_readonly_text(report, max_chars=900)
        self.assertTrue(was_distilled)
        self.assertLessEqual(len(distilled), 900)
        self.assertIn("app.py:42", distilled)

        # 3. Command progress summary extracts target file
        self.assertEqual(
            _summarize_codex_command("powershell.exe -NoProfile -Command \"Get-Content -Encoding UTF8 'backend/foo.py' | Select-Object -First 20\""),
            "读取 foo.py",
        )

        # 4. Persistence in control.sqlite3 + ops_groups Level-2/Level-3 aggregation
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "control.sqlite3")
            now_ts = time.time()
            store.record_engine_usage({
                "jobId": "me_1700000000000_abc123",
                "startedTs": now_ts - 20.0,
                "finishedTs": now_ts - 5.0,
                "projectId": "demo",
                "engine": "codex",
                "model": "gpt-6.2-sol",
                "effort": "medium",
                "readonly": True,
                "status": "completed",
                "tokenUsage": codex_tu,
                "quotaAfter": {"codex5h": 91, "codex7d": 88},
            })
            saved = store.list_engine_usage(limit=10)
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0]["jobId"], "me_1700000000000_abc123")
            self.assertEqual(saved[0]["quotaAfter"]["codex5h"], 91)

            iso_t = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts - 18.0))
            iso_t2 = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts - 4.0))
            grouped = build_ops_groups(
                [],
                [
                    {
                        "id": "1",
                        "action": "agent_consult",
                        "projectId": "demo",
                        "connectionId": "c1",
                        "status": "ok",
                        "createdAt": iso_t,
                        "summary": "[Codex · medium] 只读协同",
                        "turnId": "t1",
                        "turnPrompt": "审查代码",
                    },
                    {
                        "id": "2",
                        "action": "agent_job_status",
                        "projectId": "demo",
                        "connectionId": "c1",
                        "status": "ok",
                        "createdAt": iso_t2,
                        "summary": "查询协同任务 me_1700000000000_abc123",
                        "turnId": "t1",
                        "turnPrompt": "审查代码",
                    },
                ],
                engine_usage=saved,
            )
            self.assertEqual(grouped["count"], 1)
            card = grouped["items"][0]
            self.assertEqual(card["usageSummary"]["totalTokens"], 11600)
            self.assertEqual(card["usageSummary"]["runs"], 1)
            self.assertEqual(card["usageSummary"]["quotaAfter"]["codex5h"], 91)
            self.assertEqual(card["steps"][0]["tokenUsage"]["totalTokens"], 11600)
            self.assertEqual(card["steps"][1]["jobRef"]["jobId"], "me_1700000000000_abc123")

    def test_quota_hygiene_inline_anchors_delta_usage_and_title_width(self) -> None:
        import time

        from gemini_bridge.gembridge_ext.gemini_chat_probe import clean_turn_prompt, summarize_turn_prompt
        from gemini_bridge.gembridge_ext.multi_engine import (
            MultiEngineManager,
            _compact_raw_log,
            _compute_agy_usage_delta,
            _inline_anchor_slices,
            _resolve_supported_effort,
            build_hygiene_prefix,
        )

        # 1. Level-2 title width (~10 CJK chars / 20 display width) and spoken filler / @mention stripping
        self.assertEqual(summarize_turn_prompt("好的，帮我修改"), "修改")
        self.assertEqual(summarize_turn_prompt("修好了，p2暂时不管，继续审查"), "修好了，p2暂时不管")
        self.assertEqual(
            summarize_turn_prompt("@LocalPilot 好的，聊天框下拉三角太小了，大一点"),
            "聊天框下拉三角太小了",
        )
        self.assertEqual(
            summarize_turn_prompt("@LocalPilot 好的，你交给gpt来做"),
            "你交给gpt来做",
        )
        self.assertEqual(
            summarize_turn_prompt("不需要了，直接开始吧@LocalPilot"),
            "不需要了，直接开始吧",
        )
        self.assertEqual(clean_turn_prompt("@app.route 报错了"), "@app.route 报错了")
        t_long = summarize_turn_prompt("我就是说放到二级标题的圆角悬停提示框，百分比就不显示了")
        self.assertNotIn("我就是说", t_long)
        self.assertLessEqual(len(t_long), 10)

        # 2. AGY cumulative -> single-turn delta usage
        prev_u = {"inputTokens": 293605, "cachedInputTokens": 3184219, "outputTokens": 17617, "reasoningOutputTokens": 11024, "totalTokens": 311222}
        curr_u = {"inputTokens": 296932, "cachedInputTokens": 3479039, "outputTokens": 18982, "reasoningOutputTokens": 11055, "totalTokens": 315914}
        delta = _compute_agy_usage_delta(curr_u, prev_u)
        self.assertIsNotNone(delta)
        self.assertEqual(delta["inputTokens"], 3327)
        self.assertEqual(delta["cachedInputTokens"], 294820)
        self.assertEqual(delta["outputTokens"], 1365)
        self.assertGreater(delta["cacheHitPct"], 98.0)

        # 3. Effort snapping
        models = [{"id": "gpt-test", "efforts": ["low", "medium", "high"], "isDefault": True}]
        self.assertEqual(_resolve_supported_effort("ultra", "gpt-test", models), "high")
        self.assertEqual(_resolve_supported_effort("low", "gpt-test", models), "low")

        # 4. Compact raw log folding
        noisy = "[item:commandExecution]\n" + "\n\n\n".join(f"line {i}" for i in range(260))
        compacted = _compact_raw_log(noisy)
        self.assertIn("lines folded", compacted)
        self.assertNotIn("\n\n\n", compacted)

        # 5. Inline anchor slices & two-tier hygiene prefix & cooldown persistence
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            sample = root / "demo.py"
            sample.write_text("\n".join(f"x = {i}" for i in range(1, 31)), encoding="utf-8")
            inlined = _inline_anchor_slices(
                "Review demo",
                [{"path": "demo.py", "lines": "5-8"}],
                root,
            )
            self.assertIn("demo.py#L5-8", inlined)
            self.assertIn("5: x = 5", inlined)
            self.assertIn("8: x = 8", inlined)

            scoped_prefix = build_hygiene_prefix(readonly=True, has_verify_cmd=False, anchors=[{"path": "demo.py", "lines": "1-10"}])
            full_prefix = build_hygiene_prefix(readonly=True, has_verify_cmd=False)
            self.assertIn("Scoped read budget", scoped_prefix)
            self.assertIn("Full-repo hygiene", full_prefix)

            state = root / "state"
            state.mkdir()
            mgr = MultiEngineManager(state)
            mgr._record_cooldown("codex", time.time() + 300, "gpt7d_exhausted")
            # Re-instantiate to verify disk persistence across restart
            mgr2 = MultiEngineManager(state)
            cd_err = mgr2._check_cooldown("codex")
            self.assertIsNotNone(cd_err)
            self.assertIn("冷却期", cd_err)

    def test_batch1_security_isolation_quota_probe_and_approvals(self):
        import asyncio
        from unittest.mock import AsyncMock, patch
        from gemini_bridge.gembridge_ext.checkpoints import CheckpointStore
        from gemini_bridge.gembridge_ext.multi_engine import (
            CodexRpcClient,
            MultiEngineManager,
            _summarize_codex_command,
            run_agy_headless,
        )

        # 1. _summarize_codex_command skips PowerShell flags like -Encoding
        self.assertEqual(
            _summarize_codex_command("Get-Content -Encoding UTF8 E:\\work\\demo.py | Select-Object -First 20"),
            "读取 demo.py",
        )
        self.assertEqual(
            _summarize_codex_command("Get-Content -Raw -Path 'src/app.ts'"),
            "读取 app.ts",
        )

        # 2. run_agy_headless readonly mode must NOT allow mcp(*)
        captured_argv: list[str] = []

        class _FakeProc:
            returncode = 0
            stdout = None
            stderr = None
            def kill(self): pass
            async def wait(self): return 0

        async def _fake_exec(*argv, **kwargs):
            captured_argv.extend(str(a) for a in argv)
            raise RuntimeError("stop_after_capture")

        async def _check_agy_readonly():
            with patch("gemini_bridge.gembridge_ext.multi_engine._resolve_cli_binary", return_value="agy"), \
                 patch("gemini_bridge.gembridge_ext.multi_engine.resolve_launch_argv", side_effect=lambda b, a: [b, *a]), \
                 patch("asyncio.create_subprocess_exec", side_effect=_fake_exec):
                try:
                    await run_agy_headless(cwd=Path.cwd(), prompt="audit", readonly=True)
                except RuntimeError:
                    pass

        asyncio.run(_check_agy_readonly())
        settings_idx = captured_argv.index("--settings")
        settings_obj = json.loads(captured_argv[settings_idx + 1])
        self.assertEqual(settings_obj.get("permissions", {}).get("allow"), [])
        pt_idx = captured_argv.index("--print-timeout")
        self.assertEqual(captured_argv[pt_idx + 1], "0s")

        # 2b. run_agy_headless streams live text, token usage, events, and tool target progress
        stream_lines = [
            json.dumps({
                "event": "step_update",
                "step_update": {
                    "conversation_id": "conv-stream-1",
                    "step_type": "tool",
                    "tool_name": "read_file",
                    "tool_info": {"parameters": {"Path": "E:\\job\\Gemini-Bridge-Plus\\backend\\demo.py"}},
                },
            }).encode() + b"\n",
            json.dumps({
                "event": "step_update",
                "step_update": {
                    "conversation_id": "conv-stream-1",
                    "step_type": "agent_response",
                    "text_delta": "Hello ",
                },
            }).encode() + b"\n",
            json.dumps({
                "event": "step_update",
                "step_update": {
                    "conversation_id": "conv-stream-1",
                    "step_type": "agent_response",
                    "text_delta": "AGY!",
                    "usage": {"input_tokens": 120, "output_tokens": 15, "total_tokens": 135},
                },
            }).encode() + b"\n",
            json.dumps({
                "event": "result",
                "result": {
                    "conversation_id": "conv-stream-1",
                    "response": "Hello AGY!",
                    "usage": {"input_tokens": 120, "output_tokens": 15, "total_tokens": 135},
                },
            }).encode() + b"\n",
            b"",
        ]

        class _StreamPipe:
            def __init__(self, rows: list[bytes]) -> None:
                self._rows = list(rows)
            async def readline(self) -> bytes:
                return self._rows.pop(0) if self._rows else b""
            async def read(self, _n: int = -1) -> bytes:
                return b""

        class _StreamingProc:
            returncode = 0
            pid = 12345
            def __init__(self) -> None:
                self.stdout = _StreamPipe(stream_lines)
                self.stderr = _StreamPipe([])
            def terminate(self) -> None:
                pass
            async def wait(self) -> int:
                return 0

        progress_msgs: list[str] = []
        text_previews: list[str] = []
        usage_updates: list[dict[str, Any]] = []
        event_ticks: list[float] = []

        async def _check_agy_streaming():
            with patch("gemini_bridge.gembridge_ext.multi_engine._resolve_cli_binary", return_value="agy"), \
                 patch("gemini_bridge.gembridge_ext.multi_engine.resolve_launch_argv", side_effect=lambda b, a: [b, *a]), \
                 patch("asyncio.create_subprocess_exec", return_value=_StreamingProc()):
                return await run_agy_headless(
                    cwd=Path.cwd(),
                    prompt="audit",
                    readonly=True,
                    on_progress=progress_msgs.append,
                    on_token_usage=usage_updates.append,
                    on_event=event_ticks.append,
                    on_text=text_previews.append,
                )

        stream_res = asyncio.run(_check_agy_streaming())
        self.assertEqual(stream_res["status"], "completed")
        self.assertEqual(stream_res["assistantText"], "Hello AGY!")
        self.assertEqual(stream_res["threadId"], "conv-stream-1")
        self.assertTrue(any("read_file demo.py" in m for m in progress_msgs), progress_msgs)
        self.assertEqual(text_previews[:2], ["Hello ", "Hello AGY!"])
        self.assertTrue(len(usage_updates) >= 2)
        self.assertTrue(len(event_ticks) >= 4)

        # 3. Checkpoints project/root isolation for list & restore
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            proj_a = base / "proj_a"
            proj_b = base / "proj_b"
            proj_a.mkdir()
            proj_b.mkdir()
            fa = proj_a / "a.txt"
            fb = proj_b / "b.txt"
            fa.write_text("orig_a", encoding="utf-8")
            fb.write_text("orig_b", encoding="utf-8")
            store = CheckpointStore(base / "state")
            cp_a = store.capture([fa], action="edit", project="a")
            cp_b = store.capture([fb], action="edit", project="b")
            self.assertIsNotNone(cp_a)
            self.assertIsNotNone(cp_b)
            list_a = store.list_checkpoints(project="a", allowed_root=proj_a)
            self.assertEqual([c["id"] for c in list_a], [cp_a])
            with self.assertRaises(PermissionError):
                store.restore_checkpoint(cp_b, force=True, allowed_root=proj_a)

            # 4. MultiEngineManager job project scoping + isolated Codex probe
            mgr = MultiEngineManager(base / "me_state")
            mgr._jobs["job_a"] = {"jobId": "job_a", "engine": "codex", "status": "completed", "projectId": "a", "createdTs": 1.0}
            mgr._jobs["job_b"] = {"jobId": "job_b", "engine": "codex", "status": "running", "projectId": "b", "createdTs": 2.0}
            self.assertEqual([j["jobId"] for j in mgr.list_jobs(project_id="a")], ["job_a"])
            self.assertIsNone(mgr.get_job("job_b", project_id="a"))
            self.assertFalse(mgr.cancel_job("job_b", project_id="a")["ok"])
            self.assertEqual(mgr.get_job_project_id("job_b"), "b")

            # Verify _run_codex_probe uses ephemeral client when shared client is not alive on this loop
            shared_close_called = False
            async def _shared_close():
                nonlocal shared_close_called
                shared_close_called = True
            mgr.codex._is_alive = lambda: False
            mgr.codex.close = _shared_close
            ephemeral_closed = False
            async def _eph_close(self_c):
                nonlocal ephemeral_closed
                ephemeral_closed = True
            async def _check_probe():
                with patch.object(CodexRpcClient, "read_rate_limits", new=AsyncMock(return_value={"ok": True})), \
                     patch.object(CodexRpcClient, "close", new=_eph_close):
                    res = await mgr._run_codex_probe(lambda c: c.read_rate_limits())
                    self.assertEqual(res, {"ok": True})
            asyncio.run(_check_probe())
            self.assertFalse(shared_close_called)
            self.assertTrue(ephemeral_closed)

    def test_batch2_elicitation_cancel_verify_and_hub_deadline(self):
        import asyncio
        from gemini_bridge.gembridge_ext.multi_engine import CodexRpcClient, MultiEngineManager

        # 1. CodexRpcClient auto-declines mcpServer/elicitation/request
        client = CodexRpcClient()
        sent: list[dict] = []
        async def _fake_send(payload):
            sent.append(payload)
        client._send_json = _fake_send
        asyncio.run(client._reply_server_request(42, "mcpServer/elicitation/request"))
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["id"], 42)
        self.assertEqual(sent[0]["result"]["action"], "decline")

        # 2. _run_verify_cmd respects cancel_event before start & during execution
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            mgr = MultiEngineManager(root / "state")
            ev_pre = asyncio.Event()
            ev_pre.set()
            rc_pre, out_pre = asyncio.run(mgr._run_verify_cmd(root, "echo hi", cancel_event=ev_pre))
            self.assertEqual(rc_pre, 130)
            self.assertIn("cancelled", out_pre.lower())

    def test_batch3_atomic_checkpoints_and_reviewer_hardening(self):
        from gemini_bridge.gembridge_ext.ai_reviewer import review_action
        from gemini_bridge.gembridge_ext.checkpoints import CheckpointStore

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            # 1. Batch restore rejects missing checkpoint IDs
            store = CheckpointStore(base / "cp_state")
            f1 = base / "a.txt"
            f1.write_text("v1", encoding="utf-8")
            cp1 = store.capture([f1], action="edit", project="demo")
            res_missing = store.restore_checkpoints_batch([cp1, "cp_nonexistent"], force=True)
            self.assertFalse(res_missing["ok"])
            self.assertIn("cp_nonexistent", res_missing.get("missing", []))

            # 2. ai_reviewer never marks agent_delegate, command-bearing project_pipeline, or pytest/scripts as low
            st = base / "rev_state"
            st.mkdir()
            r_del = review_action(st, action="agent_delegate", project="demo", targets=["src/a.py"], impact="delegate")
            self.assertEqual(r_del["risk"], "high")
            r_pipe = review_action(
                st,
                action="project_pipeline",
                project="demo",
                targets=["src/a.py"],
                impact="pipeline",
                args={"edits": [{"path": "src/a.py"}], "commands": ["pytest"]},
            )
            self.assertIn(r_pipe["risk"], ("medium", "high"))
            r_pytest = review_action(
                st,
                action="run_command",
                project="demo",
                targets=[],
                impact="cmd",
                args={"command": "pytest -q"},
            )
            self.assertNotEqual(r_pytest["risk"], "low")
            r_script = review_action(
                st,
                action="run_command",
                project="demo",
                targets=[],
                impact="cmd",
                args={"command": "git status; ./evil.ps1"},
            )
            self.assertEqual(r_script["risk"], "high")

    def test_batch4_agy_review_fixes_and_usage_normalization(self):
        from gemini_bridge.gembridge_ext.ai_reviewer import review_action
        from gemini_bridge.gembridge_ext.checkpoints import CheckpointStore
        from gemini_bridge.gembridge_ext.multi_engine import (
            _normalize_token_usage,
            build_hygiene_prefix,
        )

        # 1. AGY disjoint cache_read_tokens vs Codex inclusive cachedInputTokens
        agy_u = _normalize_token_usage(
            {"input_tokens": 299042, "cache_read_tokens": 783167, "output_tokens": 10966}
        )
        self.assertEqual(agy_u["cacheHitPct"], 72.4)
        codex_u = _normalize_token_usage(
            {"inputTokens": 838960, "cachedInputTokens": 769920, "outputTokens": 3170}
        )
        self.assertEqual(codex_u["cacheHitPct"], 91.8)

        # 2. AGY headless readonly hygiene prefix forbids external MCP & shell
        prefix = build_hygiene_prefix(readonly=True, has_verify_cmd=False, engine="agy")
        self.assertIn("read_file", prefix)
        self.assertIn("grep", prefix)
        self.assertIn("MCP", prefix)

        # 3. ai_reviewer extracts dict command in project_pipeline
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            st = base / "rev_state"
            st.mkdir()
            r_dict_cmd = review_action(
                st,
                action="project_pipeline",
                project="demo",
                targets=["src/a.py"],
                impact="pipeline",
                args={
                    "edits": [{"path": "src/a.py"}],
                    "commands": [{"command": "rm -rf /tmp/x"}],
                },
            )
            self.assertEqual(r_dict_cmd["risk"], "critical")

            # 4. CheckpointStore.record_after_edit writes after_sha256
            store = CheckpointStore(base / "cp_state")
            f1 = base / "a.txt"
            f1.write_text("v1", encoding="utf-8")
            cp_id = store.capture([f1], action="agent_delegate", project="demo")
            f1.write_text("v2", encoding="utf-8")
            store.record_after_edit(cp_id)
            meta = store._load(cp_id)
            self.assertIsNotNone(meta)
            self.assertTrue(meta["files"][0].get("after_sha256"))

    def test_batch5_session_binding_path_guard_and_describe(self):
        from mcp import types
        from gemini_bridge.gembridge_ext.multi_engine import build_hygiene_prefix
        from gemini_bridge.gembridge_ext.power_pack import _safe_resolve_in_root
        from gemini_bridge.permission_engine import Permissions

        # 1. Codex readonly batching rule present
        codex_prefix = build_hygiene_prefix(readonly=True, has_verify_cmd=False, engine="codex")
        self.assertIn("Codex Read-Only Batching Rule", codex_prefix)

        # 2. power_pack blocks .git and protected roots
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            (base / ".git").mkdir()
            (base / ".git" / "config").write_text("[core]\n", encoding="utf-8")
            protected = base / "secret_state"
            protected.mkdir()
            (protected / "tok.json").write_text("{}", encoding="utf-8")
            with self.assertRaises(PermissionError):
                _safe_resolve_in_root(base, ".git/config")
            with self.assertRaises(PermissionError):
                _safe_resolve_in_root(base, "secret_state/tok.json", blocked_roots=(protected,))

        # 3. Permissions.describe recognizes extension ok=False / status=failed / status=running
        r_fail_ok = types.CallToolResult(
            content=[types.TextContent(type="text", text="{}")],
            structuredContent={"ok": False, "error": "restore conflict"},
        )
        st, log = Permissions.describe(r_fail_ok)
        self.assertEqual(st, "failed")
        self.assertIn("restore conflict", log or "")

        r_fail_st = types.CallToolResult(
            content=[types.TextContent(type="text", text="{}")],
            structuredContent={"status": "failed", "digest": "delegate failed"},
        )
        st2, log2 = Permissions.describe(r_fail_st)
        self.assertEqual(st2, "failed")
        self.assertIn("delegate failed", log2 or "")

        r_run = types.CallToolResult(
            content=[types.TextContent(type="text", text="{}")],
            structuredContent={"status": "running"},
        )
        st3, _ = Permissions.describe(r_run)
        self.assertEqual(st3, "running")

    def test_batch6_pipeline_prevalidate_checkpoint_tx_and_hub_lock_timeout(self):
        import asyncio
        from unittest.mock import AsyncMock, patch
        from gemini_bridge.gembridge_ext.checkpoints import CheckpointStore
        from gemini_bridge.gembridge_ext.mcp_hub import McpHub, _ServerRuntime
        from gemini_bridge.gembridge_ext.power_pack import project_pipeline_impl

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            f1 = base / "demo.txt"
            f1.write_text("original\n", encoding="utf-8")

            # 1. project_pipeline validates commands & cwd BEFORE writing any file
            with self.assertRaises(ValueError):
                project_pipeline_impl(
                    base,
                    edits=[{"path": "demo.txt", "old_text": "original", "new_text": "mutated"}],
                    commands=[{"command": "echo hi", "cwd": "does_not_exist_dir"}],
                )
            self.assertEqual(f1.read_text(encoding="utf-8"), "original\n")

            # 2. restore_checkpoint aborts without touching disk if undo capture fails
            store = CheckpointStore(base / "cp_state")
            cp_id = store.capture([f1], action="edit", project="demo")
            f1.write_text("changed\n", encoding="utf-8")
            with patch.object(store, "capture", side_effect=OSError("disk full")):
                res = store.restore_checkpoint(cp_id, force=True)
            self.assertFalse(res["ok"])
            self.assertEqual(f1.read_text(encoding="utf-8"), "changed\n")

            # 3. McpHub._send_rpc does NOT kill shared server on write_lock wait timeout
            hub = McpHub(base / "hub_state")

            class _FakeStdin:
                def write(self, _data: bytes) -> None:
                    pass
                async def drain(self) -> None:
                    pass

            class _FakeProc:
                returncode = None
                stdin = _FakeStdin()

            async def _run_lock_timeout():
                rt = _ServerRuntime(name="srv")
                rt.process = _FakeProc()  # type: ignore[assignment]
                await rt.write_lock.acquire()
                try:
                    with patch.object(hub, "stop_server", new_callable=AsyncMock) as mock_stop:
                        with self.assertRaises(TimeoutError):
                            await hub._send_rpc(rt, "tools/list", {}, timeout_sec=0.1)
                        mock_stop.assert_not_called()
                finally:
                    rt.write_lock.release()

            asyncio.run(_run_lock_timeout())

    def test_batch7_parse_doc_boundary_and_agy_tool_names(self):
        from gemini_bridge.gembridge_ext.power_pack import parse_doc_impl

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            proj = base / "proj"
            proj.mkdir()
            outside = base / "outside.pdf"
            outside.write_bytes(b"%PDF-1.4\n")
            (proj / ".git").mkdir()
            (proj / ".git" / "leak.pdf").write_bytes(b"%PDF-1.4\n")

            # Must reject escaping via relative .., absolute outside path, .git, and never expand ~ or env vars
            with self.assertRaises(PermissionError):
                parse_doc_impl("../outside.pdf", project_root=proj)
            with self.assertRaises(PermissionError):
                parse_doc_impl(str(outside), project_root=proj)
            with self.assertRaises(PermissionError):
                parse_doc_impl(".git/leak.pdf", project_root=proj)
            with self.assertRaises(FileNotFoundError):
                parse_doc_impl("~/nonexistent_home_doc.pdf", project_root=proj)

    def test_batch8_restore_guards_usage_and_active_turn_split(self):
        from gemini_bridge.control_store import Store
        from gemini_bridge.gembridge_ext.checkpoints import CheckpointStore, MAX_FILE_BYTES
        from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups

        # 1. Batch restore trusted-root boundary, pre-write Base64 validation, and undo coverage check
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            state = base / "state"
            proj = base / "proj"
            outside = base / "outside"
            state.mkdir()
            proj.mkdir()
            outside.mkdir()
            (state / "projects.json").write_text(
                json.dumps({"default": "demo", "projects": {"demo": {"root": str(proj)}}}),
                encoding="utf-8",
            )
            f_in = proj / "a.py"
            f_in2 = proj / "b.py"
            f_out = outside / "escape.py"
            f_in.write_text("v1\n", encoding="utf-8")
            f_in2.write_text("b1\n", encoding="utf-8")
            f_out.write_text("secret\n", encoding="utf-8")

            cp_store = CheckpointStore(state / "checkpoints")
            cp_escape = cp_store.capture([f_out], action="apply_patch", project="demo")
            f_out.write_text("modified\n", encoding="utf-8")
            # timeline.restore must reject out-of-root path even with force=True
            res_escape = native_host.dispatch(
                {"v": 1, "op": "timeline.restore", "checkpointIds": [cp_escape], "force": True},
                directory=state,
            )
            self.assertFalse(res_escape["ok"])
            self.assertEqual(f_out.read_text(encoding="utf-8"), "modified\n")

            # Corrupted base64 in second entry must abort before writing first entry
            cp_pair = cp_store.capture([f_in, f_in2], action="apply_patch", project="demo")
            f_in.write_text("v2\n", encoding="utf-8")
            f_in2.write_text("b2\n", encoding="utf-8")
            cp_path = state / "checkpoints" / f"{cp_pair}.json"
            rec = json.loads(cp_path.read_text(encoding="utf-8"))
            rec["files"][1]["content_b64"] = "!!!not-valid-base64!!!"
            cp_path.write_text(json.dumps(rec), encoding="utf-8")
            res_bad = cp_store.restore_checkpoint(cp_pair, force=True, allowed_root=proj)
            self.assertFalse(res_bad["ok"])
            self.assertEqual(f_in.read_text(encoding="utf-8"), "v2\n")
            self.assertEqual(f_in2.read_text(encoding="utf-8"), "b2\n")

            # Undo snapshot coverage check: if current file exceeds MAX_FILE_BYTES, abort before mutating
            cp_big = cp_store.capture([f_in], action="apply_patch", project="demo")
            f_in.write_bytes(b"x" * (MAX_FILE_BYTES + 16))
            res_uncovered = cp_store.restore_checkpoint(cp_big, force=True, allowed_root=proj)
            self.assertFalse(res_uncovered["ok"])
            self.assertIn("防悔快照", res_uncovered.get("error", ""))
            self.assertEqual(f_in.stat().st_size, MAX_FILE_BYTES + 16)

        # 2. ops_groups aggregated cacheHitPct for AGY & mixed AGY+Codex never exceeds 100%
        acts = [
            {
                "id": "1",
                "action": "agent_consult",
                "projectId": "demo",
                "connectionId": "c1",
                "status": "succeeded",
                "createdAt": "2026-12-11T10:00:00Z",
                "summary": "agy me_1000_aaaa",
                "chatId": "chat_1",
                "turnId": "turn_1",
            },
            {
                "id": "2",
                "action": "agent_consult",
                "projectId": "demo",
                "connectionId": "c1",
                "status": "succeeded",
                "createdAt": "2026-12-11T10:00:10Z",
                "summary": "codex me_1000_bbbb",
                "chatId": "chat_1",
                "turnId": "turn_1",
            },
        ]
        usage = [
            {
                "jobId": "me_1000_aaaa",
                "engine": "agy",
                "readonly": True,
                "projectId": "demo",
                "tokenUsage": {
                    "inputTokens": 100_000,
                    "cachedInputTokens": 500_000,
                    "outputTokens": 2_000,
                    "totalTokens": 102_000,
                },
            },
            {
                "jobId": "me_1000_bbbb",
                "engine": "codex",
                "readonly": True,
                "projectId": "demo",
                "tokenUsage": {
                    "inputTokens": 200_000,
                    "cachedInputTokens": 150_000,
                    "outputTokens": 3_000,
                    "totalTokens": 203_000,
                },
            },
        ]
        grouped = build_ops_groups([], acts, engine_usage=usage, limit=10)
        summary = grouped["items"][0]["usageSummary"]
        self.assertEqual(summary["byEngine"]["agy"]["cacheHitPct"], 83.3)
        self.assertEqual(summary["byEngine"]["codex"]["cacheHitPct"], 75.0)
        # Combined: cached=650k / denom=(600k + 200k)=800k => 81.2%
        self.assertEqual(summary["cacheHitPct"], 81.2)

        # 3. Sidecar activeCalls carry turnId/turnPrompt and new turn splits immediately instead of merging into previous card
        with tempfile.TemporaryDirectory() as tmp:
            st = Store(Path(tmp) / "control.sqlite3")
            with st.tx() as db:
                cid = st.start_tool_call(
                    db, "inst1", "demo", "agent_consult", "codex review",
                    chat_path="/app/chat_1",
                    chat_title="会话标题",
                    turn_id="turn_2",
                    turn_prompt="第二轮新问题",
                )
            dash = st.dashboard("inst1")
            self.assertEqual(len(dash["activeCalls"]), 1)
            ac = dash["activeCalls"][0]
            self.assertEqual(ac["id"], cid)
            self.assertEqual(ac["turnId"], "turn_2")
            self.assertEqual(ac["turnPrompt"], "第二轮新问题")

            # New running call with different turnId -> separate active card immediately
            prev_act = [{
                "id": "a1",
                "action": "agent_consult",
                "projectId": "demo",
                "status": "succeeded",
                "createdAt": "2026-12-11T10:00:00Z",
                "chatId": "chat_1",
                "turnId": "turn_1",
                "turnPrompt": "第一轮问题",
            }]
            res_split = build_ops_groups([ac], prev_act, limit=10)
            self.assertEqual(res_split["count"], 2)
            self.assertTrue(res_split["items"][0]["isActive"])
            self.assertEqual(res_split["items"][0]["turnId"], "turn_2")
            self.assertFalse(res_split["items"][1]["isActive"])
            self.assertEqual(res_split["items"][1]["turnId"], "turn_1")

            # Even without turnId on activeCall, a running call after >10m gap must NOT hijack the old completed card
            ac_no_tid = {
                "id": "call_late",
                "action": "agent_consult",
                "projectId": "demo",
                "startedAt": "2026-12-11T11:20:00Z",
                "sessionPath": "/app/chat_1",
            }
            res_gap = build_ops_groups([ac_no_tid], prev_act, limit=10)
            self.assertEqual(res_gap["count"], 2)
            self.assertTrue(res_gap["items"][0]["isActive"])
            self.assertFalse(res_gap["items"][1]["isActive"])

    def test_windows_jobs_uses_explicit_script_path_under_isolated_mode(self):
        if os.name != "nt":
            self.skipTest("Windows only")
        from gemini_bridge import windows_jobs

        job, wrapped = windows_jobs.contained(["cmd.exe", "/c", "echo hi"])
        try:
            self.assertEqual(wrapped[1], "-I")
            self.assertEqual(Path(wrapped[2]).resolve(), Path(windows_jobs.__file__).resolve())
            self.assertNotIn("-m", wrapped[:4])
        finally:
            job.Close()

    def test_batch9_upstream_v022_schema_slim_and_auto_compact(self):
        from gemini_bridge import cli, git_tools, project_edit, project_trash
        from gemini_bridge.control_store import Store
        from gemini_bridge.gembridge_ext.compact import should_auto_compact
        from gemini_bridge.permission_engine import _strip_schema_titles

        # 1. TUNNEL_URL ignores api.trycloudflare.com error URLs
        self.assertIsNone(cli.TUNNEL_URL.search(b"POST https://api.trycloudflare.com/tunnel failed"))
        m = cli.TUNNEL_URL.search(b"Your quick tunnel: https://happy-cat-123.trycloudflare.com ")
        self.assertIsNotNone(m)
        self.assertEqual(m.group().decode(), "https://happy-cat-123.trycloudflare.com")

        # 2. git_read diff/show enforce --no-ext-diff --no-textconv
        self.assertIn("--no-ext-diff", git_tools._READ_SUBCOMMANDS["diff"])
        self.assertIn("--no-textconv", git_tools._READ_SUBCOMMANDS["diff"])
        self.assertIn("--no-ext-diff", git_tools._READ_SUBCOMMANDS["show"])
        self.assertIn("--no-textconv", git_tools._READ_SUBCOMMANDS["show"])

        # 3. project_edit uniform-indent fallback & literal \n hint
        orig = "def f():\n    if True:\n        x = 1\n        return x\n"
        edit = project_edit.Edit(old_text="if True:\n    x = 1\n    return x\n", new_text="if True:\n    x = 2\n    return x\n")
        patched = project_edit.make_edit(orig, [edit])
        self.assertIn("        x = 2\n", patched)
        with self.assertRaises(ValueError) as ctx:
            project_edit.make_edit(orig, [project_edit.Edit(old_text="x = 1\\nreturn x", new_text="x = 3")])
        self.assertIn('literal "\\n"', str(ctx.exception))

        # 4. Lossless JSON Schema title stripping
        raw_schema = {
            "type": "object",
            "title": "Args",
            "properties": {
                "title": {"type": "string", "title": "Display Title", "minLength": 1},
                "properties": {
                    "type": "object",
                    "title": "Nested Properties",
                    "properties": {"title": {"type": "string", "title": "Nested Title"}},
                },
            },
        }
        slim = _strip_schema_titles(raw_schema)
        self.assertNotIn("title", slim)
        self.assertEqual(slim["properties"]["title"], {"type": "string", "minLength": 1})
        self.assertEqual(slim["properties"]["properties"], {
            "type": "object",
            "properties": {"title": {"type": "string"}},
        })

        # 5. AUTO_COMPACT threshold & git diff/show exemption
        self.assertFalse(should_auto_compact("pytest", 5000))
        self.assertTrue(should_auto_compact("pytest", 9000))
        self.assertFalse(should_auto_compact("git diff HEAD~1", 12000))
        self.assertFalse(should_auto_compact("git show HEAD", 12000))

        # 6. Windows project_trash signature omits ctime_ns
        if os.name == "nt":
            with tempfile.TemporaryDirectory() as td:
                fp = Path(td) / "a.txt"
                fp.write_text("hi", encoding="utf-8")
                self.assertEqual(len(project_trash.signature(fp.lstat())), 4)

        # 7. Session ticket rebind across tunnel restarts (#24)
        with tempfile.TemporaryDirectory() as td:
            st = Store(Path(td) / "control.sqlite3")
            st.sync_links("inst1", {"cid_old": "Gemini Web"})
            t1 = st.chat_ticket("inst1", "cid_old", "/app/chat_abc")
            st.sync_links("inst1", {"cid_new": "Gemini Web"})
            t2 = st.chat_ticket("inst1", "cid_new", "/app/chat_abc")
            self.assertEqual(t2["sessionToken"], t1["sessionToken"])

    def test_workspace_snapshot_porcelain_v2(self):
        from unittest.mock import patch

        from gemini_bridge.gembridge_ext.multi_engine import prompt_hygiene

        oid = "a" * 40
        dirty_status = (
            f"# branch.oid {oid}\n"
            "# branch.head topic\n"
            f"1 .M N... 100644 100644 100644 {oid} {oid} modified file.py\n"
            f"2 R. N... 100644 100644 100644 {oid} {oid} R100 new file.py\told file.py\n"
            f"u UU N... 100644 100644 100644 100644 {oid} {oid} {oid} conflict.py\n"
            "? untracked file.py\n"
        )
        cases = (
            (
                dirty_status,
                "branch=topic; dirty=[ M modified file.py, R  old file.py -> new file.py, "
                "UU conflict.py, ?? untracked file.py]",
            ),
            (f"# branch.oid {oid}\n# branch.head (detached)\n", "branch=HEAD; dirty=clean"),
            ("# branch.oid (initial)\n# branch.head main\n", "branch=main; dirty=clean"),
        )
        with tempfile.TemporaryDirectory() as td, patch.object(prompt_hygiene.shutil, "which", return_value="git"):
            for output, expected in cases:
                with self.subTest(expected=expected), patch.object(prompt_hygiene.subprocess, "run") as run:
                    run.return_value.returncode = 0
                    run.return_value.stdout = output.encode("utf-8")
                    self.assertEqual(
                        prompt_hygiene._build_workspace_snapshot(Path(td)), f"- Workspace snapshot: {expected}"
                    )
                    run.assert_called_once()
                    self.assertEqual(
                        run.call_args.args[0], ["git", "--no-optional-locks", "status", "--porcelain=v2", "--branch"]
                    )
                    self.assertEqual(run.call_args.kwargs["timeout"], 3.0)

    def test_multi_engine_package_split_and_prompt_hygiene(self):
        from gemini_bridge import service
        from gemini_bridge.gembridge_ext import multi_engine
        from gemini_bridge.gembridge_ext.multi_engine import (
            CodexRpcClient,
            MultiEngineManager,
            _build_workspace_snapshot,
            build_hygiene_prefix,
            get_multi_engine_config,
            get_multi_engine_manager,
            run_agy_headless,
        )

        # 1. Package facade exposes all expected symbols & submodules
        self.assertTrue(hasattr(multi_engine, "__path__"))
        self.assertIsNotNone(CodexRpcClient)
        self.assertIsNotNone(MultiEngineManager)
        self.assertTrue(callable(get_multi_engine_config))
        self.assertTrue(callable(get_multi_engine_manager))
        self.assertTrue(callable(run_agy_headless))

        # 2. Follow-up session deduplicates static constraints
        self.assertEqual(
            build_hygiene_prefix(readonly=True, has_verify_cmd=False, engine="codex", is_followup=True),
            "",
        )
        followup_scoped = build_hygiene_prefix(
            readonly=True,
            has_verify_cmd=False,
            engine="codex",
            is_followup=True,
            target_files=["src/a.py"],
            anchors=[{"path": "src/a.py", "lines": "10-20", "note": "check"}],
        )
        self.assertIn("[Bridge Follow-Up Scope]", followup_scoped)
        self.assertNotIn("[Bridge Execution Constraints]", followup_scoped)
        self.assertIn("src/a.py#L10-20", followup_scoped)

        # 3. Fresh session includes AGY 400-800 read rule, PS 5.1 rule on Windows, and cold-start snapshot when no anchors
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "app.py").write_text("print(1)\n", encoding="utf-8")
            (root / "sub").mkdir()
            snap = _build_workspace_snapshot(root)
            self.assertIn("top=[sub/, app.py]", snap)

            fresh_agy = build_hygiene_prefix(
                readonly=True,
                has_verify_cmd=False,
                engine="agy",
                project_root=root,
            )
            self.assertIn("400-800 lines", fresh_agy)
            self.assertIn("Workspace snapshot:", fresh_agy)
            if os.name == "nt":
                self.assertIn("PowerShell 5.1", fresh_agy)
                self.assertIn("`&&` and `||`", fresh_agy)

            # Snapshot is skipped when anchors are already provided
            anchored = build_hygiene_prefix(
                readonly=True,
                has_verify_cmd=False,
                engine="agy",
                anchors=[{"path": "app.py", "lines": "1-1"}],
                project_root=root,
            )
            self.assertNotIn("Workspace snapshot:", anchored)

        # 4. Write mode includes scope & unverified-gaps discipline
        write_prefix = build_hygiene_prefix(readonly=False, has_verify_cmd=True, engine="codex")
        self.assertIn("unverified gaps", write_prefix)

        # 5. service.server_instructions includes PS 5.1 rule (win32 only) and ctl_report batching rule
        win_instr = service.server_instructions("win32")
        self.assertIn("PowerShell 5.1", win_instr)
        self.assertIn("ctl_report", win_instr)
        lin_instr = service.server_instructions("linux")
        self.assertNotIn("PowerShell 5.1", lin_instr)
        self.assertIn("ctl_report", lin_instr)

        # 6. AST guard: every submodule in multi_engine has zero undefined global names
        import ast
        import builtins
        import importlib

        pkg_dir = Path(multi_engine.__file__).parent
        for py_file in sorted(pkg_dir.glob("*.py")):
            if py_file.name == "__init__.py":
                continue
            mod = importlib.import_module(f"gemini_bridge.gembridge_ext.multi_engine.{py_file.stem}")
            mod_ns = set(dir(mod)) | set(dir(builtins))
            tree = ast.parse(py_file.read_text(encoding="utf-8"))

            class _ScopeChecker(ast.NodeVisitor):
                def __init__(self):
                    self.scopes = [mod_ns]
                    self.missing = []

                def _bind(self, node, scope):
                    if isinstance(node, ast.Name):
                        scope.add(node.id)
                    elif isinstance(node, (ast.Tuple, ast.List)):
                        for el in node.elts:
                            self._bind(el, scope)
                    elif isinstance(node, ast.Starred):
                        self._bind(node.value, scope)

                def _locals(self, body):
                    loc = set()
                    for n in ast.walk(ast.Module(body=body, type_ignores=[])):
                        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                            loc.add(n.name)
                        elif isinstance(n, ast.Assign):
                            for t in n.targets:
                                self._bind(t, loc)
                        elif isinstance(n, (ast.AnnAssign, ast.For, ast.AsyncFor, ast.comprehension, ast.NamedExpr)):
                            self._bind(n.target, loc)
                        elif isinstance(n, (ast.With, ast.AsyncWith)):
                            for it in n.items:
                                if it.optional_vars:
                                    self._bind(it.optional_vars, loc)
                        elif isinstance(n, ast.ExceptHandler) and n.name:
                            loc.add(n.name)
                        elif isinstance(n, ast.Import):
                            for a in n.names:
                                loc.add(a.asname or a.name.split(".")[0])
                        elif isinstance(n, ast.ImportFrom):
                            for a in n.names:
                                loc.add(a.asname or a.name)
                    return loc

                def _visit_fn(self, node):
                    loc = self._locals(node.body)
                    for a in node.args.posonlyargs + node.args.args + node.args.kwonlyargs:
                        loc.add(a.arg)
                    if node.args.vararg:
                        loc.add(node.args.vararg.arg)
                    if node.args.kwarg:
                        loc.add(node.args.kwarg.arg)
                    self.scopes.append(loc)
                    for st in node.body:
                        self.visit(st)
                    self.scopes.pop()

                def visit_FunctionDef(self, node):
                    self._visit_fn(node)

                def visit_AsyncFunctionDef(self, node):
                    self._visit_fn(node)

                def visit_Lambda(self, node):
                    loc = {a.arg for a in node.args.posonlyargs + node.args.args + node.args.kwonlyargs}
                    self.scopes.append(loc)
                    self.visit(node.body)
                    self.scopes.pop()

                def visit_Name(self, node):
                    if isinstance(node.ctx, ast.Load) and not any(node.id in s for s in self.scopes):
                        self.missing.append((node.lineno, node.id))

            checker = _ScopeChecker()
            checker.visit(tree)
            self.assertEqual(checker.missing, [], f"Undefined names in {py_file.name}: {checker.missing}")

    def test_ops_usage_keeps_unique_models_and_efforts_in_start_order(self) -> None:
        from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups

        activity = []
        records = []
        configs = [("model-b", "low"), ("model-a", "medium"), ("model-b", "medium"), ("", " ")]
        for index, (model, effort) in enumerate(configs):
            job_id = f"me_1700000000{index:03d}_{index:06x}"
            activity.append({
                "id": str(index),
                "action": "agent_consult",
                "summary": job_id,
                "turnId": "config-turn",
                "createdAt": f"2023-11-14T22:13:2{index}Z",
            })
            records.append({
                "jobId": job_id,
                "engine": "codex",
                "model": model,
                "effort": effort,
                "startedTs": 1700000000 + index,
                "finishedTs": 1700000020 - index,
            })

        groups = build_ops_groups([], activity, engine_usage=records[::-1])
        card, = groups["items"]
        usage = card["usageSummary"]["byEngine"]["codex"]
        self.assertEqual(usage["models"], ["model-b", "model-a"])
        self.assertEqual(usage["efforts"], ["low", "medium"])

    def test_turn_title_preserves_attached_discourse_words(self) -> None:
        from gemini_bridge.gembridge_ext.gemini_chat_probe import summarize_turn_prompt

        cases = {
            "还有个问题一起调查一下，就是在详情聊天框中...": "还有个问题一起调查一下",
            "这个问题帮我看一下": "这个问题帮我看一下",
            "就是说清楚这件事": "就是说清楚这件事",
            "再改一下设置": "再改一下设置",
            "另外， 帮我检查设置": "检查设置",
            "顺便 检查设置": "检查设置",
        }
        for prompt, title in cases.items():
            with self.subTest(prompt=prompt):
                self.assertEqual(summarize_turn_prompt(prompt, max_width=40), title)
        self.assertTrue(summarize_turn_prompt(next(iter(cases))).startswith("还有个问题"))

    def test_codex_unlimited_turn_streams_and_honors_idle_and_cancel(self) -> None:
        import asyncio
        from unittest.mock import AsyncMock, patch

        from gemini_bridge.gembridge_ext.multi_engine.codex_rpc import CodexRpcClient

        async def run_case(case: str):
            client = CodexRpcClient()
            cancel = asyncio.Event()
            previews = []
            client._active_threads.add("thread")
            ready = asyncio.Event()

            async def request(method, params, *, timeout):
                self.assertEqual(method, "turn/start")
                ready.set()
                return {"turn": {"id": "turn"}}

            def emit(method, **params):
                for listener in tuple(client._listeners):
                    listener(method, {"threadId": "thread", "turnId": "turn", **params})

            async def interrupt(*args):
                return False

            with (
                patch.object(client, "ensure_initialized", new_callable=AsyncMock),
                patch.object(client, "_request", side_effect=request),
                patch.object(client, "interrupt_turn", side_effect=interrupt) as interrupted,
                patch.object(client, "_close_locked", new_callable=AsyncMock) as closed,
            ):
                task = asyncio.create_task(client.run_turn(
                    cwd=Path.cwd(), prompt="review", readonly=True, thread_id="thread",
                    timeout_sec=0, idle_timeout_sec=0.15, cancel_event=cancel, on_text=previews.append,
                ))
                await asyncio.wait_for(ready.wait(), timeout=1)
                self.assertFalse(task.done())
                if case == "cancel":
                    cancel.set()
                elif case == "stream":
                    emit("item/agentMessage/delta", itemId="a", delta="First")
                    self.assertEqual(previews, ["First"])
                    for _ in range(6):
                        await asyncio.sleep(0.03)
                        emit("thread/tokenUsage/updated", tokenUsage={"last": {"totalTokens": 4}})
                    emit("item/completed", item={"id": "a", "type": "agentMessage", "text": "First answer"})
                    emit("item/agentMessage/delta", itemId="b", delta="More")
                    self.assertEqual(previews[-2:], ["First answer", "First answer\n\nMore"])
                    self.assertFalse(task.done())
                    emit("item/completed", item={"id": "b", "type": "agentMessage", "text": "More"})
                    emit("turn/completed", turn={"id": "turn", "status": "completed"})
                result = await asyncio.wait_for(task, timeout=2)
                if case == "stream":
                    self.assertEqual(result["status"], "completed")
                    self.assertEqual(result["assistantText"], "First answer\n\nMore")
                    interrupted.assert_not_awaited()
                    closed.assert_not_awaited()
                else:
                    interrupted.assert_awaited_once()
                    closed.assert_awaited_once()
                    self.assertEqual(result["idleTimedOut"], case == "idle")
                    self.assertEqual(result["status"], "failed" if case == "idle" else "interrupted")

        for case in ("stream", "idle", "cancel"):
            with self.subTest(case=case):
                asyncio.run(run_case(case))

    def test_agy_watchdog_keeps_monitoring_after_stdout_eof(self):
        import asyncio
        from unittest.mock import patch
        from gemini_bridge.gembridge_ext import multi_engine as me
        from gemini_bridge.gembridge_ext.multi_engine import runtime

        async def run_case(case):
            exited = asyncio.Event()
            waiting = asyncio.Event()
            cancel = asyncio.Event()
            tails = []

            class Process:
                returncode = None
                stdout = asyncio.StreamReader()
                stderr = asyncio.StreamReader()

                async def wait(self):
                    waiting.set()
                    await exited.wait()
                    return self.returncode

            proc = Process()
            proc.stdout.feed_data(b'{"event":"delta","text":"partial","conversation_id":"session"}\n')
            proc.stdout.feed_eof()
            proc.stderr.feed_data(b"early\n" * 2000 + "末尾诊断\n".encode())
            proc.stderr.feed_eof()

            async def terminate(process):
                self.assertIs(process, proc)
                proc.returncode = 1
                exited.set()

            with (
                patch.object(me, "_resolve_cli_binary", return_value="agy"),
                patch.object(me, "resolve_launch_argv", side_effect=lambda b, a: [b, *a]),
                patch("asyncio.create_subprocess_exec", return_value=proc),
                patch.object(runtime, "_terminate_subprocess_tree", side_effect=terminate) as stop,
            ):
                task = asyncio.create_task(me.run_agy_headless(
                    cwd=Path.cwd(), prompt="review", readonly=True, idle_timeout_sec=0.15,
                    cancel_event=cancel, on_stderr=tails.append,
                ))
                await asyncio.wait_for(waiting.wait(), 1)
                self.assertEqual(tails[-1][-1], "末尾诊断")
                if case == "cancel":
                    cancel.set()
                elif case == "task":
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                    stop.assert_awaited_once()
                    return
                result = await asyncio.wait_for(task, 2)
                stop.assert_awaited_once()
                self.assertEqual(result["status"], "failed" if case == "idle" else "interrupted")
                self.assertEqual(result["idleTimedOut"], case == "idle")
                self.assertEqual(result["errorKind"], "idle_timeout" if case == "idle" else "cancelled")
                self.assertEqual(result["assistantText"], "partial")
                self.assertEqual(result["threadId"], "session")
                self.assertEqual(result["stderrTail"], tails[-1])
                self.assertEqual(len(result["stderrTail"]), 10)

        for case in ("idle", "cancel", "task"):
            with self.subTest(case=case):
                asyncio.run(run_case(case))

    def test_dual_engine_stream_contract_and_terminal_errors(self):
        import asyncio
        from unittest.mock import AsyncMock, patch
        from gemini_bridge.gembridge_ext import multi_engine as me
        from gemini_bridge.gembridge_ext.multi_engine.config import _sanitize_config

        self.assertEqual(_sanitize_config({})["defaultTimeoutSec"], 0)
        self.assertEqual(me.DEFAULT_AGY_TIMEOUT_SEC, me.DEFAULT_CODEX_TIMEOUT_SEC)

        async def run(engine):
            texts, progress, samples, ticks = [], [], [], []
            command = "Get-Content -Encoding UTF8 src/demo.py"
            total = {"totalTokens": 71}

            def report(message):
                progress.append(message)
                raise ValueError("broken HUD")

            options = dict(cwd=Path.cwd(), prompt="review", readonly=True, model="model",
                           on_text=texts.append, on_progress=report, on_token_usage=samples.append,
                           on_event=ticks.append)
            if engine == "codex":
                client = me.CodexRpcClient()
                client._active_threads.add("session")

                async def request(method, params, *, timeout):
                    listener, = client._listeners
                    def send(method, **data):
                        listener(method, dict(threadId="session", **data))
                    send("item/started", item=dict(type="commandExecution", command=command))
                    send("item/completed", item=dict(type="commandExecution"))
                    send("item/agentMessage/delta", delta="A")
                    send("thread/tokenUsage/updated", tokenUsage=dict(total=total))
                    send("item/completed", item=dict(type="agentMessage", text="Answer"))
                    send("turn/completed", turn=dict(status="failed", error={"message": "upstream"}))
                    return {"turn": {"id": "turn"}}

                with (patch.object(client, "ensure_initialized", new_callable=AsyncMock),
                      patch.object(client, "_request", side_effect=request)):
                    result = await client.run_turn(thread_id="session", **options)
                self.assertFalse(client._listeners)
                self.assertFalse(client._stderr_listeners)
                self.assertEqual(client._active_turns, 0)
            else:
                proc = AsyncMock(returncode=0, stderr=None)
                proc.stdout = asyncio.StreamReader()
                for event in (
                    dict(event="step_update", step_update=dict(step_type="run_command",
                         tool_info={"parameters": {"CommandLine": command}})),
                    dict(event="step_update", step_update=dict(step_type="run_command", state="DONE")),
                    dict(event="delta", text="A", usage=total),
                    dict(event="result", result=dict(response="Answer", error={"message": "upstream"})),
                ):
                    proc.stdout.feed_data(json.dumps(event).encode() + b"\n")
                proc.stdout.feed_eof()
                with (patch.object(me, "_resolve_cli_binary", return_value="agy"),
                      patch.object(me, "resolve_launch_argv", side_effect=lambda b, a: [b, *a]),
                      patch("asyncio.create_subprocess_exec", return_value=proc)):
                    result = await me.run_agy_headless(conversation_id="session", **options)
            self.assertGreaterEqual(len(ticks), 4)
            self.assertEqual(texts, ["A", "Answer"])
            self.assertEqual(samples, [total])
            self.assertIn("读取 demo.py", progress[0])
            self.assertEqual(result["assistantText"], "Answer")
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["errorKind"], "upstream")
            self.assertEqual(result["error"], "upstream")
            self.assertEqual(result["cumulativeTokenUsage"], total)
            self.assertEqual(result["threadId"], "session")
            self.assertEqual(result["model"], "model")
            return progress

        self.assertEqual(asyncio.run(run("codex")), asyncio.run(run("agy")))

    def test_dual_engine_idle_retry_and_live_usage(self):
        import asyncio
        from unittest.mock import AsyncMock, patch
        from gemini_bridge.gembridge_ext.multi_engine import manager

        async def run(engine, readonly, root):
            mgr = manager.MultiEngineManager(root)
            session_key = "thread_id" if engine == "codex" else "conversation_id"
            baseline = {"inputTokens": 100, "outputTokens": 20, "cachedInputTokens": 10}
            mgr._save_session_entry("session", {
                "engine": engine, "projectRoot": str(root), "connectionId": "owner",
                "lastCumulativeUsage" if engine == "codex" else "lastUsage": baseline,
            })
            calls = []
            live = []

            async def execute(**options):
                calls.append(options)
                if len(calls) == 1:
                    return dict(status="failed", idleTimedOut=True, threadId="session", error="idle")
                total = dict(inputTokens=120, outputTokens=25, cachedInputTokens=20, reasoningTokens=3)
                last = {"totalTokens": 4} if engine == "codex" else total
                options["on_cumulative_usage"](total)
                options["on_token_usage"](last)
                options["on_stderr"](["diagnostic"])
                live.append(mgr.get_job(next(iter(mgr._jobs))))
                return dict(status="completed", threadId="session", tokenUsage=last,
                            cumulativeTokenUsage=total, assistantText="ok")

            target, attr = (mgr.codex, "run_turn") if engine == "codex" else (manager, "run_agy_headless")
            with (
                patch.object(target, attr, execute),
                patch.object(manager, "capture_baselines", return_value={}),
                patch.object(manager, "build_hygiene_prefix", return_value=""),
                patch.object(mgr, "_capture_post_run_quota", new_callable=AsyncMock),
                patch.object(mgr, "_persist_usage_record"),
            ):
                result = await mgr.start_job(project_id="demo", project_root=root, prompt="review",
                                             engine=engine, readonly=readonly, conversation_id="session",
                                             connection_id="owner")
            self.assertEqual(len(calls), 2 if readonly else 1)
            for call in calls:
                self.assertEqual(call[session_key], "session")
                self.assertEqual(call["timeout_sec"], 0)
            if readonly:
                self.assertEqual(result["status"], "completed")
                self.assertEqual(live[0]["stderrTail"], ["diagnostic"])
                self.assertEqual(live[0]["tokenUsage"], result["tokenUsage"])
                self.assertEqual(result["tokenUsage"]["totalTokens"], 25)
                self.assertEqual(result["tokenUsage"]["reasoningTokens"], 3)
                self.assertEqual(result["tokenUsage"]["cacheHitPct"], 50.0 if engine == "codex" else 33.3)
            else:
                self.assertEqual(result["status"], "failed")
                self.assertIn("写盘任务未自动重跑", result["error"])

        for engine in ("codex", "agy"):
            for readonly in (True, False):
                with self.subTest(engine=engine, readonly=readonly), tempfile.TemporaryDirectory() as tmp:
                    asyncio.run(run(engine, readonly, Path(tmp).resolve()))

    def test_ops_activity_surfaces_live_codex_reply_and_progress(self) -> None:
        from unittest.mock import patch

        from gemini_bridge.gembridge_ext import hub_bridge
        from gemini_bridge.gembridge_ext.multi_engine.manager import MultiEngineManager
        from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            manager = MultiEngineManager(directory)
            job_id = "me_1700000000000_abcdef"
            job = {
                "jobId": job_id, "engine": "codex", "model": "gpt", "effort": "medium",
                "projectId": "p", "readonly": True, "status": "running",
                "createdTs": 1700000000, "progress": "Running tests", "promptPreview": "Review",
                "tokenUsage": {"totalTokens": 42},
            }
            manager._jobs[job_id] = job
            for index in range(60):
                manager._jobs[str(index)] = {
                    "jobId": str(index), "engine": "codex", "status": "completed", "createdTs": 1700000001 + index,
                }
            active = [{
                "id": "call", "action": "agent_consult", "projectId": "p", "summary": job_id,
                "startedAt": "2023-11-14T22:13:20Z",
            }]
            with patch.object(hub_bridge, "get_multi_engine_manager", return_value=manager):
                for preview in ("", "Partial reply"):
                    job["liveText"] = preview
                    audit, records = hub_bridge._ops_activity(directory, None)
                    result = build_ops_groups(active, audit, engine_usage=records)["items"][0]
                    step = result["steps"][0]
                    self.assertEqual(step["jobStatus"], "running")
                    self.assertEqual(step["promptPreview"], "Review")
                    self.assertEqual(step["progress"], "Running tests")
                    self.assertEqual(step["responsePreview"], preview or "Running tests")
                    self.assertEqual(result["usageSummary"]["totalTokens"], 42)

    def test_ops_live_reads_requested_jobs_without_history_or_diffs(self) -> None:
        from unittest.mock import patch

        from gemini_bridge.gembridge_ext import hub_bridge, hub_hud_ops
        from gemini_bridge.gembridge_ext.multi_engine.manager import MultiEngineManager

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            manager = MultiEngineManager(directory)
            job_id = "me_1700000000000_abcdef"
            job = {
                "jobId": job_id, "engine": "codex", "model": "gpt", "effort": "medium",
                "status": "running", "createdTs": 1700000000, "progress": "Running tests",
                "liveText": "Partial reply", "tokenUsage": {"totalTokens": 42},
                "promptPreview": "Private prompt outside the live projection",
            }
            other_id = "me_1700000001000_feedface"
            manager._jobs[job_id] = job
            manager._jobs[other_id] = {"jobId": other_id, "engine": "agy", "status": "running"}
            request = {"v": 1, "op": "ops.live", "groupId": "ops_live_call", "jobIds": [job_id]}

            with (
                patch.object(hub_bridge, "get_multi_engine_manager", return_value=manager),
                patch.object(hub_bridge, "_ops_activity") as activity,
                patch.object(hub_bridge, "build_ops_groups") as groups,
                patch.object(hub_hud_ops, "_hud_checkpoint_store") as checkpoints,
                patch.object(CheckpointStore, "diff_checkpoints_batch") as diffs,
                patch.object(manager, "list_jobs", wraps=manager.list_jobs) as list_jobs,
            ):
                result = native_host.dispatch(request, directory=directory)
                self.assertTrue(result["ok"], result)
                data = result["data"]
                live, = data["jobs"]
                self.assertEqual(data["groupId"], request["groupId"])
                self.assertFalse(data["needsFullRefresh"])
                self.assertEqual(live["jobId"], job_id)
                self.assertEqual(live["status"], "running")
                self.assertEqual(live["liveText"], "Partial reply")
                self.assertEqual(live["progress"], "Running tests")
                self.assertEqual(live["tokenUsage"], {"totalTokens": 42})
                self.assertNotIn("promptPreview", live)

                job.update(status="completed", digest="Final reply", finishedTs=1700000002)
                done = native_host.dispatch(request, directory=directory)["data"]
                self.assertTrue(done["needsFullRefresh"])
                self.assertEqual(done["jobs"][0]["summaryPreview"], "Final reply")
                self.assertEqual(done["jobs"][0]["durationMs"], 2000)
                job["status"] = "running"
                self.assertTrue(handle_native_op("ops.live", request, directory)["needsFullRefresh"])
                job["status"] = "completed"
                del manager._jobs[job_id]
                missing = native_host.dispatch({**request, "jobIds": [job_id, other_id]}, directory=directory)["data"]
                self.assertTrue(missing["needsFullRefresh"])
                self.assertEqual([item["jobId"] for item in missing["jobs"]], [other_id])

                list_jobs.assert_not_called()
                current = handle_native_op("ops.live", {}, directory)
                self.assertFalse(current["needsFullRefresh"])
                self.assertEqual([item["jobId"] for item in current["jobs"]], [other_id])
                for heavy_path in (activity, groups, checkpoints, diffs):
                    heavy_path.assert_not_called()

    def test_ops_detail_redirects_after_atomic_completion_with_original_context(self) -> None:
        import asyncio
        from contextlib import closing
        import sqlite3
        from unittest.mock import Mock, patch

        from mcp import types

        from gemini_bridge.control_store import Store
        from gemini_bridge.gembridge_ext import gemini_chat_probe, hub_bridge
        from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups
        from gemini_bridge.permission_engine import Permissions

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            path = directory / "control.sqlite3"
            with closing(sqlite3.connect(path)) as db:
                db.execute("""CREATE TABLE activity(
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, aid TEXT, cid TEXT, project TEXT,
                    action TEXT, status TEXT, created REAL, summary TEXT, log TEXT,
                    chat_id TEXT, chat_title TEXT, turn_id TEXT, turn_prompt TEXT
                )""")
            store = Store(path)
            permissions = Permissions.__new__(Permissions)
            permissions.store, permissions.instance = store, "fixture"
            permissions.local_jobs, permissions.background_jobs = {}, set()
            permissions.mcp = Mock()
            permissions.owner_interruption = Mock(return_value=None)
            scope = Mock(project="demo", targets=[])
            scope.mode.return_value = "allow"
            scope.summary.return_value = "Consult Codex"
            permissions.resolver = Mock()
            permissions.resolver.resolve.return_value = scope
            with store.tx() as db:
                db.execute("INSERT INTO connections(id,label) VALUES ('c1','Gemini')")
                revision = store.policy(db, "c1", "demo")[0]
                db.execute("""
                    CREATE TRIGGER expect_activity_before_delete BEFORE DELETE ON active_tool_calls
                    WHEN NOT EXISTS (SELECT 1 FROM activity WHERE call_id = OLD.id)
                    BEGIN SELECT RAISE(ABORT, 'missing completed activity'); END
                """)

            original = {"chatId": "chat_original", "chatTitle": "Original chat",
                        "turnId": "original", "turnPrompt": "Review the workspace"}
            changed = {"chatId": "chat_other", "chatTitle": "Another chat", "turnId": "other"}
            job_id = "me_1700000000000_abcdef"
            usage = {"jobId": job_id, "engine": "codex", "status": "completed",
                     "summaryPreview": "Review complete", "tokenUsage": {"totalTokens": 42}}

            with patch.object(native_host, "health", return_value=("fixture", {})), patch.object(
                gemini_chat_probe, "get_active_gemini_chat", return_value=original,
            ) as probe, patch.object(hub_bridge, "get_multi_engine_manager") as manager:
                manager.return_value.list_jobs.return_value = [usage]

                async def invoke(*_args, **_kwargs):
                    nonlocal live_call
                    live_call, = store.dashboard("fixture")["activeCalls"]
                    live_id = f"ops_live_{live_call['id']}"
                    live = handle_native_op("ops.detail", {"groupId": live_id}, directory)["card"]
                    self.assertEqual(live["id"], live_id)
                    self.assertEqual(live["turnId"], original["turnId"])
                    probe.return_value = changed
                    return types.CallToolResult(content=[], structuredContent={"result": job_id})

                live_call = None
                permissions._invoke_tool = invoke
                asyncio.run(permissions.execute("c1", "agent_consult", {}, scope, revision))
                probe.assert_called_once()
                self.assertEqual(store.dashboard("fixture")["activeCalls"], [])
                row, = store.activity(None)["items"]
                self.assertEqual(row["callId"], live_call["id"])
                self.assertEqual(row["startedAt"], live_call["startedAt"])
                for key, value in original.items():
                    self.assertEqual(row[key], value)

                overlap, = build_ops_groups([live_call], [row], engine_usage=[usage])["items"]
                step, = overlap["steps"]
                self.assertFalse(step["running"])
                self.assertEqual(step["responsePreview"], "Review complete")
                expected_id = f"ops_{row['id']}"
                requests = [
                    {"groupId": f"ops_live_{live_call['id']}"},
                    {"groupId": f"ops_{live_call['id']}"},
                    {"groupId": "ops_old", "chatId": original["chatId"], "turnId": original["turnId"]},
                    {"groupId": "ops_old", "jobIds": [job_id]},
                ]
                for request in requests:
                    detail = handle_native_op("ops.detail", request, directory)["card"]
                    self.assertEqual(detail["id"], expected_id)
                    self.assertEqual(detail["usageSummary"]["totalTokens"], 42)

    def test_ops_steps_order_by_call_start_and_attach_late_engine_followups(self) -> None:
        from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups

        job_id = "me_1700000000000_abcdef"
        scope = {"projectId": "demo", "chatId": "chat_original", "turnId": "original"}
        rows = [
            {**scope, "id": "cancel", "action": "agent_job_cancel", "jobId": job_id,
             "turnId": "later", "createdAt": "2023-11-14T22:30:00Z"},
            {**scope, "id": "consult", "action": "agent_consult", "jobId": job_id,
             "startedAt": "2023-11-14T22:13:20Z", "createdAt": "2023-11-14T22:14:05Z"},
            {**scope, "id": "delegate", "action": "agent_delegate",
             "startedAt": "2023-11-14T22:13:40Z", "createdAt": "2023-11-14T22:13:50Z"},
            {**scope, "id": "command", "action": "run_command", "createdAt": "2023-11-14T22:13:30Z"},
            {**scope, "id": "poll", "action": "agent_job_status", "jobId": job_id,
             "turnId": "later", "createdAt": "2023-11-14T22:18:00Z"},
        ]
        card, = build_ops_groups([], rows)["items"]
        steps = card["steps"]
        self.assertEqual([step["id"] for step in steps], ["consult", "command", "delegate", "poll", "cancel"])
        self.assertEqual(steps[0]["createdAt"], rows[1]["startedAt"])
        timestamps = [step["ts"] for step in steps]
        self.assertEqual(timestamps, sorted(set(timestamps)))

    def test_multi_engine_list_jobs_includes_previews(self) -> None:
        from gemini_bridge.gembridge_ext.multi_engine.manager import MultiEngineManager

        with tempfile.TemporaryDirectory() as tmp:
            manager = MultiEngineManager(Path(tmp))
            job = {
                "jobId": "me_1700000000000_abcdef",
                "engine": "codex",
                "status": "running",
                "promptPreview": "Review the workspace",
                "fullLogPath": "logs/consult.log",
            }
            manager._jobs[job["jobId"]] = job
            snapshot, = manager.list_jobs()
            self.assertEqual(snapshot["promptPreview"], "Review the workspace")
            self.assertEqual(snapshot["summaryPreview"], "")
            self.assertEqual(snapshot["fullLogPath"], "logs/consult.log")

            job.update(status="completed", digest="x" * 25000)
            snapshot, = manager.list_jobs()
            self.assertEqual(snapshot["summaryPreview"], "x" * 24000)

    def test_ops_group_merges_job_usage_and_displays_terminal_status(self) -> None:
        from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups

        job_id = "me_1700000000000_abcdef"
        activity = {
            "id": "consult",
            "action": "agent_consult",
            "status": "running",
            "createdAt": "2023-11-14T22:13:30Z",
            "summary": f"Consult {job_id}",
        }
        tokens = {"totalTokens": 150}
        live = {"jobId": job_id, "status": "running", "tokenUsage": tokens}
        saved = {
            "jobId": job_id,
            "finishedTs": 1700000120.0,
            "tokenUsage": tokens,
            "promptPreview": "Review the workspace",
            "summaryPreview": "Review complete",
            "fullLogPath": "logs/consult.log",
            "quotaAfter": {"codex5h": 75},
            "durationMs": 120000,
        }
        for job_status in ("completed", "failed", "timed_out", "cancelled"):
            with self.subTest(job_status=job_status):
                grouped = build_ops_groups(
                    [], [activity], engine_usage=[live, {**saved, "status": job_status}],
                )
                card, = grouped["items"]
                step, = card["steps"]
                self.assertEqual(step["status"], "running")
                self.assertEqual(step["jobStatus"], job_status)
                self.assertEqual(step["promptPreview"], saved["promptPreview"])
                self.assertEqual(step["responsePreview"], saved["summaryPreview"])
                self.assertEqual(step["fullLogPath"], saved["fullLogPath"])
                self.assertEqual(step["tokenUsage"], tokens)
                self.assertEqual(step["quotaAfter"], saved["quotaAfter"])
                self.assertEqual(step["durationMs"], saved["durationMs"])
                self.assertEqual(card["hasError"], job_status != "completed")
                self.assertEqual(card["status"], "completed" if job_status == "completed" else "failed")

    def test_polls_stay_with_their_job_across_idle_gaps_and_turns(self) -> None:
        from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups

        job_id = "me_1700000000000_abcdef"
        scope = {"projectId": "demo", "connectionId": "c1", "chatId": "chat"}
        root = {
            **scope, "action": "agent_consult", "id": "root", "turnId": "original",
            "status": "ok", "createdAt": "2023-11-14T22:13:20Z", "summary": "[Codex] Review",
        }
        separate = {
            **scope, "action": "read_file", "id": "separate", "turnId": "later",
            "status": "ok", "createdAt": "2023-11-14T22:30:00Z",
        }
        poll = {
            **scope, "action": "agent_job_status", "id": "poll", "turnId": "later", "jobId": job_id,
            "status": "succeeded", "createdAt": "2023-11-14T22:48:00Z",
        }
        failed = {**poll, "id": "error", "status": "timed_out", "createdAt": "2023-11-14T22:49:00Z"}
        active = {**poll, "id": "active", "startedAt": "2023-11-14T22:50:00Z"}
        other_chat = {**poll, "id": "other-chat", "chatId": "different"}
        record = {
            "jobId": job_id, "engine": "codex", "status": "completed", "projectId": "demo",
            "startedTs": 1700000000, "summaryPreview": "Review complete",
            "tokenUsage": {"totalTokens": 42},
        }

        for root_step, usage in (({**root, "jobId": job_id}, []), (root, [record])):
            with self.subTest(engine_usage=bool(usage)):
                result = build_ops_groups([active], [root_step, separate, poll, failed, other_chat], engine_usage=usage)
                groups = {group["id"]: group for group in result["items"]}
                self.assertEqual(set(groups), {"ops_root", "ops_separate", "ops_other-chat"})
                card = groups["ops_root"]
                self.assertEqual([step["id"] for step in card["steps"]], ["root", "poll", "error", "live_active"])
                self.assertEqual([step.get("hiddenInSteps", False) for step in card["steps"]], [False, True, False, True])
                self.assertEqual(card["stepCount"], 4)
                self.assertTrue(card["hasError"])
                self.assertFalse(card["isActive"])
                if usage:
                    self.assertEqual(card["steps"][1]["jobRef"]["summaryPreview"], "Review complete")
                    self.assertEqual(card["usageSummary"]["totalTokens"], 42)

    def test_sync_grace_defaults_to_40_seconds(self) -> None:
        from gemini_bridge.gembridge_ext.multi_engine.config import _sanitize_config

        self.assertEqual(_sanitize_config({})["syncGraceSec"], 40)
        self.assertEqual(_sanitize_config({"syncGraceSec": "invalid"})["syncGraceSec"], 40)
        self.assertEqual(_sanitize_config({"syncGraceSec": 120})["syncGraceSec"], 40)
        self.assertEqual(_sanitize_config({}, {"syncGraceSec": 35})["syncGraceSec"], 35)

    def test_agy_tool_done_progress_and_watchdog_ignore(self) -> None:
        from gemini_bridge.gembridge_ext.multi_engine.agy_runner import _agy_event
        from gemini_bridge.gembridge_ext.multi_engine.progress_watchdog import ProgressLeaseWatchdog
        from gemini_bridge.gembridge_ext.multi_engine.runtime import TurnRuntime

        seen: list[str] = []
        turn = TurnRuntime(
            "AGY",
            "",
            "gemini-4-neon-medium",
            on_progress=seen.append,
            on_text=None,
            on_event=None,
            on_token_usage=None,
        )
        _agy_event(
            turn,
            {
                "event": "step_update",
                "step_update": {
                    "step_type": "tool",
                    "state": "ACTIVE",
                    "tool_name": "mcp_agy-fast_fast_batch_search",
                },
            },
        )
        _agy_event(
            turn,
            {
                "event": "step_update",
                "step_update": {
                    "step_type": "tool",
                    "state": "DONE",
                    "tool_name": "mcp_agy-fast_fast_batch_search",
                },
            },
        )
        self.assertEqual(len(seen), 2)
        self.assertIn("mcp_agy-fast_fast_batch_search", seen[0])
        self.assertIn("工具已完成", seen[1])
        wd = ProgressLeaseWatchdog(declared_targets=[])
        wd.observe_progress_message(seen[0])
        wd.observe_progress_message(seen[1])
        self.assertEqual(wd.steps, 1)

    def test_reap_stale_gemini_web_usage_closes_old_running_rows(self) -> None:
        import tempfile
        import time
        from pathlib import Path
        from gemini_bridge.control_store import Store

        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "control.sqlite3")
            old_ts = time.time() - 3600.0
            store.record_engine_usage({
                "jobId": "gwb_stale_done",
                "startedTs": old_ts - 60.0,
                "finishedTs": old_ts,
                "engine": "gemini_web",
                "status": "running",
                "summaryPreview": "Final answer text",
            })
            store.record_engine_usage({
                "jobId": "gwb_stale_empty",
                "startedTs": old_ts - 60.0,
                "finishedTs": old_ts,
                "engine": "gemini_web",
                "status": "running",
                "summaryPreview": "",
            })
            items = {item["jobId"]: item["status"] for item in store.list_engine_usage(limit=10)}
            self.assertEqual(items["gwb_stale_done"], "completed")
            self.assertEqual(items["gwb_stale_empty"], "interrupted")

    def test_ps_syntax_hint_appended_on_parser_error(self) -> None:
        from gemini_bridge.command_runtime import _maybe_append_ps_hint

        if os.name == "nt":
            out = _maybe_append_ps_hint("The token '&&' is not a valid statement separator in this version.", 1)
            self.assertIn("[Hint] Host shell is Windows PowerShell", out)
            self.assertEqual(_maybe_append_ps_hint("normal test failure", 1), "normal test failure")

    def test_job_status_poll_fold_backfills_partial_job_ref(self) -> None:
        from gemini_bridge.gembridge_ext.ops_groups import _fold_job_status_polls

        job_id = "me_1700000000000_abcdef"
        previous_ref = {
            "jobId": job_id,
            "promptPreview": "Review the workspace",
            "summaryPreview": "Initial response",
            "fullLogPath": "logs/consult.log",
            "tokenUsage": {"totalTokens": 150},
            "quotaAfter": {"codex5h": 75},
        }
        poll = {"action": "agent_job_status", "status": "ok"}
        group = {"steps": [
            {**poll, "jobRef": previous_ref, "ts": 100},
            {**poll, "jobRef": {"jobId": job_id, "summaryPreview": "Final response"}, "ts": 110},
        ]}

        _fold_job_status_polls([group])

        step, = group["steps"]
        self.assertEqual(step["jobRef"], {**previous_ref, "summaryPreview": "Final response"})
        self.assertEqual(step["pollCount"], 2)

    def test_engine_prompt_reply_preview_and_poll_folding(self) -> None:
        import time

        from gemini_bridge.control_store import Store
        from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups

        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "control.sqlite3")
            now_ts = time.time()
            long_reply = "A" * 500 + "\nChanged files: foo.py"
            store.record_engine_usage({
                "jobId": "me_1700000000999_f01d01",
                "startedTs": now_ts - 180.0,
                "finishedTs": now_ts - 5.0,
                "projectId": "demo",
                "engine": "codex",
                "model": "gpt-6.2-sol",
                "effort": "medium",
                "readonly": False,
                "status": "completed",
                "promptPreview": "请优化 hud.js 并运行测试",
                "summaryPreview": long_reply,
                "fullLogPath": "C:/logs/me_fold01.log",
            })
            saved = store.list_engine_usage(limit=10)
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0]["promptPreview"], "请优化 hud.js 并运行测试")
            self.assertEqual(saved[0]["summaryPreview"], long_reply)
            self.assertEqual(saved[0]["fullLogPath"], "C:/logs/me_fold01.log")

            def _iso(delta: float) -> str:
                return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts + delta))

            grouped = build_ops_groups(
                [],
                [
                    {
                        "id": "10",
                        "action": "agent_delegate",
                        "projectId": "demo",
                        "connectionId": "c1",
                        "status": "ok",
                        "createdAt": _iso(-175.0),
                        "summary": "[Codex · medium] 代码执行与验证",
                        "turnId": "t_fold",
                        "turnPrompt": "优化 HUD",
                    },
                    {
                        "id": "11",
                        "action": "agent_job_status",
                        "projectId": "demo",
                        "connectionId": "c1",
                        "status": "ok",
                        "createdAt": _iso(-130.0),
                        "summary": "查询协同任务 me_1700000000999_f01d01",
                        "turnId": "t_fold",
                        "turnPrompt": "优化 HUD",
                    },
                    {
                        "id": "12",
                        "action": "agent_job_status",
                        "projectId": "demo",
                        "connectionId": "c1",
                        "status": "ok",
                        "createdAt": _iso(-70.0),
                        "summary": "查询协同任务 me_1700000000999_f01d01",
                        "turnId": "t_fold",
                        "turnPrompt": "优化 HUD",
                    },
                    {
                        "id": "13",
                        "action": "agent_job_status",
                        "projectId": "demo",
                        "connectionId": "c1",
                        "status": "ok",
                        "createdAt": _iso(-10.0),
                        "summary": "查询协同任务 me_1700000000999_f01d01",
                        "turnId": "t_fold",
                        "turnPrompt": "优化 HUD",
                    },
                ],
                engine_usage=saved,
            )
            self.assertEqual(grouped["count"], 1)
            card = grouped["items"][0]
            # 1 agent_delegate + 3 consecutive agent_job_status folded into 1 => 2 steps
            self.assertEqual(card["stepCount"], 2)
            self.assertEqual(len(card["steps"]), 2)
            root_step, poll_step = card["steps"]
            self.assertEqual(root_step["promptPreview"], "请优化 hud.js 并运行测试")
            self.assertEqual(root_step["responsePreview"], long_reply)
            self.assertEqual(root_step["fullLogPath"], "C:/logs/me_fold01.log")
            self.assertEqual(poll_step["pollCount"], 3)
            self.assertTrue(poll_step["hiddenInSteps"])
            self.assertGreaterEqual(poll_step["pollSpanSec"], 119)
            self.assertEqual(poll_step["jobRef"]["promptPreview"], "请优化 hud.js 并运行测试")
            self.assertEqual(poll_step["jobRef"]["summaryPreview"], long_reply)

            # Verify MultiEngineManager._persist_usage_record actually writes to control.sqlite3
            from gemini_bridge.gembridge_ext.multi_engine.manager import MultiEngineManager

            mgr = MultiEngineManager(Path(tmp))
            mgr._persist_usage_record({
                "jobId": "me_1700000001111_abc999",
                "createdTs": now_ts - 30.0,
                "finishedTs": now_ts - 1.0,
                "projectId": "demo",
                "engine": "codex",
                "model": "gpt-6.2-sol",
                "effort": "medium",
                "readonly": True,
                "status": "completed",
                "promptPreview": "检查相对导入",
                "digest": "[Codex · medium] status=completed\nOK",
                "fullLogPath": "C:/logs/abc999.log",
            })
            persisted = store.list_engine_usage(limit=10)
            by_jid = {r["jobId"]: r for r in persisted}
            self.assertIn("me_1700000001111_abc999", by_jid)
            self.assertEqual(by_jid["me_1700000001111_abc999"]["promptPreview"], "检查相对导入")
            self.assertIn("status=completed", by_jid["me_1700000001111_abc999"]["summaryPreview"])

    def test_hud_max_items_pagination_and_split_ratio_helper(self):
        from gemini_bridge.gembridge_ext import hub_bridge
        from gemini_bridge.gembridge_ext.hud_support import Win32DockFollower, parse_hud_split_ratio
        from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups

        self.assertEqual(parse_hud_split_ratio("3:1"), ("3:1", 3.0))
        self.assertEqual(parse_hud_split_ratio("3.5:1"), ("3.5:1", 3.5))
        self.assertEqual(parse_hud_split_ratio("4:1"), ("4:1", 4.0))
        self.assertEqual(parse_hud_split_ratio("invalid"), ("3:1", 3.0))

        follower = Win32DockFollower(lambda: 0, lambda: set())
        st = follower.set_max_split_ratio("4:1")
        self.assertTrue(st["ok"])
        self.assertEqual(st["maxSplitRatio"], "4:1")

        # Fake store with 350 activity rows returning max 200 per page
        all_rows = [{"id": str(i), "action": "read_file", "status": "ok", "createdAt": f"2026-12-11T00:00:{i % 60:02d}Z", "summary": f"s{i}"} for i in range(350, 0, -1)]

        class _FakeStore:
            def activity(self, cursor, limit=30):
                start = 0 if cursor is None else next((idx + 1 for idx, r in enumerate(all_rows) if r["id"] == str(cursor)), len(all_rows))
                page_sz = min(200, int(limit))
                chunk = all_rows[start : start + page_sz]
                nxt = chunk[-1]["id"] if (start + page_sz) < len(all_rows) and chunk else None
                return {"items": chunk, "nextCursor": nxt}

            def list_engine_usage(self, limit=240):
                return []

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            # Default = 300 (requires 2 cursor pages: 200 + 100)
            act_default, _ = hub_bridge._ops_activity(state, _FakeStore())
            self.assertEqual(len(act_default), 300)

            # 0 = unlimited (fetches all 350 rows)
            (state / "desktop_prefs.json").write_text(json.dumps({"hudMaxItems": 0}), encoding="utf-8")
            act_unlim, _ = hub_bridge._ops_activity(state, _FakeStore())
            self.assertEqual(len(act_unlim), 350)
            self.assertEqual(hub_bridge._resolve_hud_limit(state, {}), (0, 0))

            # build_ops_groups with limit=0 does not truncate
            many = [{"id": str(i), "action": "read_file", "status": "ok", "createdAt": f"2026-12-11T00:{i:02d}:00Z", "turnId": f"t{i}"} for i in range(50)]
            grouped = build_ops_groups([], many, limit=0)
            self.assertEqual(grouped["count"], 50)

    def test_hud_bidirectional_border_resize_geometry(self):
        from gemini_bridge.gembridge_ext.hud_support import compute_target_rect_for_hud_sizing

        work = (0, 0, 1920, 1040)
        t_insets = (7, 0, 7, 7)
        h_insets = (7, 0, 7, 7)
        t_vis = (0, 0, 1440, 1040)

        # Dragging HUD left edge (WMSZ_LEFT=1) inward from 1440 -> 1300 shrinks Gemini width to 1300
        t_outer, clamped = compute_target_rect_for_hud_sizing(
            1, (1300 - 7, 0, 1920 + 7, 1040 + 7), h_insets, t_vis, t_insets, work
        )
        self.assertEqual(t_outer, (-7, 0, 1300 + 14, 1040 + 7))
        self.assertIsNone(clamped)

        # Dragging HUD left edge too far left (< 420px) clamps both target and HUD left edge
        t_outer2, clamped2 = compute_target_rect_for_hud_sizing(
            1, (200 - 7, 0, 1920 + 7, 1040 + 7), h_insets, t_vis, t_insets, work
        )
        self.assertEqual(t_outer2, (-7, 0, 420 + 14, 1040 + 7))
        self.assertEqual(clamped2, (420 - 7, 0, 1920 + 7, 1040 + 7))

        # Dragging HUD bottom edge (WMSZ_BOTTOM=6) syncs target bottom edge
        t_outer3, clamped3 = compute_target_rect_for_hud_sizing(
            6, (1440 - 7, 0, 1920 + 7, 800 + 7), h_insets, t_vis, t_insets, work
        )
        self.assertEqual(t_outer3, (-7, 0, 1440 + 14, 800 + 7))
        self.assertIsNone(clamped3)

        # Dragging HUD right edge only (WMSZ_RIGHT=2) does not touch target
        t_outer4, clamped4 = compute_target_rect_for_hud_sizing(
            2, (1440 - 7, 0, 1800 + 7, 1040 + 7), h_insets, t_vis, t_insets, work
        )
        self.assertIsNone(t_outer4)
        self.assertIsNone(clamped4)

    def test_codex_per_turn_usage_delta_from_cumulative_total(self):
        from gemini_bridge.gembridge_ext.multi_engine.manager import _compute_codex_usage_delta

        turn1_total = {
            "inputTokens": 120000,
            "cachedInputTokens": 90000,
            "outputTokens": 2000,
            "reasoningTokens": 500,
            "totalTokens": 122000,
            "cacheHitPct": 75.0,
        }
        # New thread uses cumulative total directly as full single-turn usage
        u1 = _compute_codex_usage_delta(turn1_total, None, is_new_thread=True)
        self.assertEqual(u1["totalTokens"], 122000)

        # Resumed thread without prior baseline returns None so caller falls back to `last`
        self.assertIsNone(_compute_codex_usage_delta(turn1_total, None, is_new_thread=False))

        # Resumed thread with baseline computes exact multi-step delta across the turn
        turn2_total = {
            "inputTokens": 320000,
            "cachedInputTokens": 280000,
            "outputTokens": 5000,
            "reasoningTokens": 1100,
            "totalTokens": 325000,
        }
        u2 = _compute_codex_usage_delta(turn2_total, turn1_total, is_new_thread=False)
        self.assertEqual(u2["inputTokens"], 200000)
        self.assertEqual(u2["cachedInputTokens"], 190000)
        self.assertEqual(u2["outputTokens"], 3000)
        self.assertEqual(u2["reasoningTokens"], 600)
        self.assertEqual(u2["totalTokens"], 203000)
        self.assertEqual(u2["cacheHitPct"], 95.0)

    def test_per_engine_quota_refresh_and_cross_process_disk_cache(self):
        import asyncio
        from unittest.mock import AsyncMock, patch

        from gemini_bridge.gembridge_ext.multi_engine.manager import MultiEngineManager

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            mgr_mcp = MultiEngineManager(state)
            codex_calls = 0
            agy_calls = 0

            async def fake_codex_probe(_fn):
                nonlocal codex_calls
                codex_calls += 1
                return {
                    "rateLimits": {
                        "primary": {"usedPercent": 20, "windowDurationMins": 300, "resetsAt": 1900000000},
                        "secondary": {"usedPercent": 30, "windowDurationMins": 10080, "resetsAt": 1900500000},
                    }
                }

            async def fake_agy_quota():
                nonlocal agy_calls
                agy_calls += 1
                return {
                    "ok": True,
                    "agy5h": {"remaining": 80, "resetsAt": None},
                    "agy7d": {"remaining": 90, "resetsAt": None},
                    "error": "",
                }

            with (
                patch.object(mgr_mcp, "_run_codex_probe", side_effect=fake_codex_probe),
                patch("gemini_bridge.gembridge_ext.multi_engine.manager._fetch_agy_quota_official", side_effect=fake_agy_quota),
            ):
                # 1. Startup full refresh queries both engines once
                snap1 = asyncio.run(mgr_mcp.get_dual_quota(force=True))
                self.assertEqual((codex_calls, agy_calls), (1, 1))
                self.assertEqual(snap1["gpt7d"]["remaining"], 70)
                self.assertEqual(snap1["agy5h"]["remaining"], 80)

                # 2. Single-engine refresh for AGY only touches AGY and preserves Codex
                snap2 = asyncio.run(mgr_mcp.get_dual_quota(force=True, engine="agy"))
                self.assertEqual((codex_calls, agy_calls), (1, 2))
                self.assertEqual(snap2["gpt7d"]["remaining"], 70)
                self.assertEqual(snap2["agy7d"]["remaining"], 90)

                # 3. Post-run AGY capture updates disk cache; separate UI process reads it with 0 extra CLI calls
                qa = asyncio.run(mgr_mcp._capture_post_run_quota("agy"))
                self.assertEqual(qa, {"agy5h": 80, "agy7d": 90})
                self.assertEqual((codex_calls, agy_calls), (1, 3))

                mgr_ui = MultiEngineManager(state)
                with (
                    patch.object(mgr_ui, "_run_codex_probe", new_callable=AsyncMock) as ui_codex,
                    patch("gemini_bridge.gembridge_ext.multi_engine.manager._fetch_agy_quota_official", new_callable=AsyncMock) as ui_agy,
                ):
                    snap_ui = asyncio.run(mgr_ui.get_dual_quota(force=False, engine="agy"))
                    self.assertEqual(snap_ui["agy5h"]["remaining"], 80)
                    self.assertEqual(snap_ui["gpt7d"]["remaining"], 70)
                    ui_codex.assert_not_awaited()
                    ui_agy.assert_not_awaited()

                # 4. Failed single-engine refresh clears only that engine to None (UI renders "-")
                with patch.object(mgr_mcp, "_run_codex_probe", side_effect=RuntimeError("codex down")):
                    snap_fail = asyncio.run(mgr_mcp.get_dual_quota(force=True, engine="codex"))
                    self.assertFalse(snap_fail["codexOk"])
                    self.assertIsNone(snap_fail["gpt7d"])
                    self.assertTrue(snap_fail["agyOk"])
                    self.assertEqual(snap_fail["agy7d"]["remaining"], 90)

    def test_token_policy_switches_and_precision_defaults(self) -> None:
        from gemini_bridge.gembridge_ext.config import (
            get_token_policy,
            is_token_saving_enabled,
            save_token_policy,
        )
        from gemini_bridge.gembridge_ext.hub_bridge import handle_native_op
        from gemini_bridge.gembridge_ext.multi_engine.config import (
            get_multi_engine_config,
            save_multi_engine_config,
        )
        from gemini_bridge.gembridge_ext.multi_engine.prompt_hygiene import build_hygiene_prefix
        from gemini_bridge.gembridge_ext.power_pack import project_inspect_impl

        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            # 1. Precision-first default: master enabled=False disables all 3 Gemini-side token-saving keys
            pol0 = get_token_policy(state)
            self.assertFalse(pol0["enabled"])
            for k in ("engineL0Distill", "commandAutoCompact", "inspectCompactLimits"):
                self.assertFalse(is_token_saving_enabled(k, state))
            # Multi-engine promptHygiene (default False) & injectRepoMap (default True) live independently in multi_engine config
            me0 = get_multi_engine_config(state)
            self.assertFalse(me0["promptHygiene"])
            self.assertTrue(me0["injectRepoMap"])
            me1 = save_multi_engine_config(state, {"promptHygiene": True, "injectRepoMap": False})
            self.assertTrue(me1["promptHygiene"])
            self.assertFalse(me1["injectRepoMap"])

            # 2. Native ops get/save persist master & individual flags
            saved = handle_native_op(
                "token_policy.save",
                {"config": {"enabled": True, "commandAutoCompact": False, "engineL0Distill": True}},
                state,
            )
            self.assertTrue(saved["enabled"])
            self.assertFalse(saved["commandAutoCompact"])
            self.assertTrue(saved["engineL0Distill"])
            self.assertTrue(is_token_saving_enabled("engineL0Distill", state))
            self.assertFalse(is_token_saving_enabled("commandAutoCompact", state))
            self.assertTrue(handle_native_op("token_policy.get", {}, state)["enabled"])

            # 3. build_hygiene_prefix lifts brevity/slice/call-count caps when compact_prompt=False
            compact_p = build_hygiene_prefix(readonly=True, has_verify_cmd=False, engine="codex", compact_prompt=True)
            full_p = build_hygiene_prefix(readonly=True, has_verify_cmd=False, engine="codex", compact_prompt=False)
            self.assertIn("<= 120 lines", compact_p)
            self.assertNotIn("<= 120 lines", full_p)
            self.assertNotIn("~2500-3200 chars", full_p)

            # 4. project_inspect_impl expands limits when compact_limits=False and reports truncated flags
            proj = state / "proj"
            proj.mkdir()
            (proj / "big.txt").write_text("\n".join(f"row {i}" for i in range(1, 201)) + "\n", encoding="utf-8")
            for idx in range(20):
                (proj / f"f{idx:02d}.txt").write_text(
                    "\n".join(f"hit line {idx}-{j}" for j in range(1, 9)) + "\n",
                    encoding="utf-8",
                )
            res_compact = project_inspect_impl(
                proj,
                grep_queries=["hit line"],
                read_items=[{"path": "big.txt", "start_line": 1}],
                compact_limits=True,
            )
            res_full = project_inspect_impl(
                proj,
                grep_queries=["hit line"],
                read_items=[{"path": "big.txt", "start_line": 1}],
                compact_limits=False,
            )
            self.assertEqual(len(res_compact["grep"]["hit line"]), 30)
            self.assertIn("hit line", res_compact["grep_truncated"])
            self.assertTrue(res_compact["reads"][0].get("truncated"))
            self.assertEqual(res_compact["reads"][0]["end_line"], 120)
            self.assertEqual(len(res_full["grep"]["hit line"]), 120)
            self.assertIn("hit line", res_full["grep_truncated"])
            self.assertFalse(res_full["reads"][0].get("truncated"))
            self.assertEqual(res_full["reads"][0]["end_line"], 200)

            # 5. inject_repo_map builds on-the-fly Python/JS symbol map on fresh turns, skips vendor dirs, omits on followups
            repo = state / "repo_map_proj"
            (repo / "src").mkdir(parents=True)
            (repo / "ui").mkdir(parents=True)
            (repo / "node_modules" / "pkg").mkdir(parents=True)
            (repo / ".git").mkdir(parents=True)
            (repo / "src" / "models.py").write_text(
                "class OrderRecord:\n    pass\n\ndef compute_total(items):\n    return len(items)\n",
                encoding="utf-8",
            )
            (repo / "ui" / "view.js").write_text(
                "export function renderDashboard() { return null; }\n",
                encoding="utf-8",
            )
            (repo / "node_modules" / "pkg" / "index.js").write_text(
                "export function ignoredVendorFn() {}\n",
                encoding="utf-8",
            )
            mapped = build_hygiene_prefix(
                readonly=True,
                has_verify_cmd=False,
                engine="codex",
                project_root=repo,
                compact_prompt=False,
                inject_repo_map=True,
            )
            self.assertIn("Project structure & symbol outline", mapped)
            self.assertIn("src/models.py: class OrderRecord:L1, def compute_total:L4", mapped)
            self.assertIn("ui/view.js: fn renderDashboard:L1", mapped)
            self.assertNotIn("ignoredVendorFn", mapped)
            self.assertNotIn("Workspace snapshot:", mapped)
            followup = build_hygiene_prefix(
                readonly=True,
                has_verify_cmd=False,
                engine="codex",
                is_followup=True,
                project_root=repo,
                inject_repo_map=True,
            )
            self.assertNotIn("Project structure & symbol outline", followup)

    def test_project_inspect_sha256_glob_context_files_only_and_concurrent(self) -> None:
        import hashlib
        from unittest import mock
        from gemini_bridge.gembridge_ext.power_pack import project_inspect_impl

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            (root / "src").mkdir(parents=True)
            (root / "docs").mkdir(parents=True)
            (root / "node_modules" / "dep").mkdir(parents=True)
            py_file = root / "src" / "worker.py"
            js_file = root / "src" / "view.js"
            doc_file = root / "docs" / "notes.md"
            dep_file = root / "node_modules" / "dep" / "worker.js"
            py_text = "line1\nTARGET_TOKEN = 1\nline3\nOTHER_TOKEN = 2\nline5\n"
            py_file.write_text(py_text, encoding="utf-8")
            js_file.write_text("const TARGET_TOKEN = 2;\n", encoding="utf-8")
            doc_file.write_text("TARGET_TOKEN in docs\n", encoding="utf-8")
            dep_file.write_text("TARGET_TOKEN in vendor\n", encoding="utf-8")

            # 1. read_items returns exact whole-file sha256; concurrent grep_queries + grep_glob filter; search_query skips node_modules
            res = project_inspect_impl(
                root,
                search_query="worker",
                grep_queries=["TARGET_TOKEN", "OTHER_TOKEN"],
                grep_glob="*.py",
                read_items=[{"path": "src/worker.py", "start_line": 1, "max_lines": 5}],
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["search_hits"], ["src/worker.py"])
            self.assertEqual(list(res["grep"].keys()), ["TARGET_TOKEN", "OTHER_TOKEN"])
            self.assertEqual([m["path"] for m in res["grep"]["TARGET_TOKEN"]], ["src/worker.py"])
            self.assertEqual(res["reads"][0]["sha256"], hashlib.sha256(py_file.read_bytes()).hexdigest())

            # 2. grep_files_only returns deduplicated file paths
            res_files = project_inspect_impl(
                root,
                grep_queries=["TARGET_TOKEN"],
                grep_glob="src/**",
                grep_files_only=True,
            )
            self.assertEqual(sorted(res_files["grep"]["TARGET_TOKEN"]), ["src/view.js", "src/worker.py"])

            # 3. grep_context includes surrounding lines marked with context=True (both rg and Python fallback)
            for disable_rg in (False, True):
                ctx_mgr = mock.patch("shutil.which", return_value=None) if disable_rg else mock.MagicMock()
                with ctx_mgr:
                    res_ctx = project_inspect_impl(
                        root,
                        grep_queries=["TARGET_TOKEN"],
                        grep_glob="*.py",
                        grep_context=1,
                    )
                rows = res_ctx["grep"]["TARGET_TOKEN"]
                lines_by_no = {r["line"]: r for r in rows}
                self.assertIn(1, lines_by_no)
                self.assertTrue(lines_by_no[1].get("context"))
                self.assertIn(2, lines_by_no)
                self.assertNotIn("context", lines_by_no[2])
                self.assertIn(3, lines_by_no)
                self.assertTrue(lines_by_no[3].get("context"))

            # 4. outline_files extracts Python AST classes/methods/functions with line spans, JS symbols, and Markdown headings
            (root / "src" / "service.py").write_text(
                "class JobRunner:\n    def run(self):\n        return 1\n\nasync def fetch_data():\n    return 2\n",
                encoding="utf-8",
            )
            (root / "src" / "app.js").write_text(
                "export class Panel {}\nexport function initPanel() {}\n",
                encoding="utf-8",
            )
            (root / "docs" / "guide.md").write_text(
                "# Overview\nintro\n## Usage\nbody\n",
                encoding="utf-8",
            )
            res_out = project_inspect_impl(
                root,
                outline_files=["src/service.py", "src/app.js", "docs/guide.md"],
            )
            outlines = {o["path"]: o for o in res_out["outlines"]}
            self.assertIn("class JobRunner:L1-L3", outlines["src/service.py"]["symbols"])
            self.assertIn("  JobRunner.run:L2-L3", outlines["src/service.py"]["symbols"])
            self.assertIn("async def fetch_data:L5-L6", outlines["src/service.py"]["symbols"])
            self.assertTrue(outlines["src/service.py"]["sha256"])
            self.assertIn("class Panel:L1", outlines["src/app.js"]["symbols"])
            self.assertIn("fn initPanel:L2", outlines["src/app.js"]["symbols"])
            self.assertEqual(outlines["docs/guide.md"]["symbols"], ["# Overview:L1", "## Usage:L3"])


    def test_inspect_fallback_permissions_globs_and_regex_errors(self):
        from unittest.mock import patch

        from gemini_bridge.gembridge_ext.power_pack import project_inspect_impl

        with tempfile.TemporaryDirectory() as tmp, patch("shutil.which", return_value=None):
            root = Path(tmp)
            protected = root / "state"
            protected.mkdir()
            (protected / "secret.ts").write_text("needle", encoding="utf-8")
            for name in ("main.ts", "view.tsx", "skip.js", "skip.ts"):
                (root / name).write_text("prefix " * 70 + "needle", encoding="utf-8")

            def guard(base, rel):
                path = base / rel
                if path.name.startswith("skip"):
                    raise PermissionError(rel)
                return path

            result = project_inspect_impl(
                root, blocked_roots=(protected,), path_guard=guard, list_dirs=["."],
                search_query="*.ts", grep_queries=["[", "needle"], grep_regex=True,
                grep_glob="*.{ts,tsx}", compact_limits=True,
            )
            self.assertNotIn("state/", result["dirs"]["."])
            self.assertEqual(result["search_hits"], ["main.ts"])
            self.assertIn("[", result["grep_errors"])
            self.assertEqual([row["path"] for row in result["grep"]["needle"]], ["main.ts", "view.tsx"])
            self.assertTrue(all("needle" in row["text"] for row in result["grep"]["needle"]))

    def test_inspect_external_timeout_and_invalid_regex(self):
        import io
        from threading import Event
        from unittest.mock import patch

        from gemini_bridge.gembridge_ext import power_pack

        class Process:
            def __init__(self, cmd, **kwargs):
                self.done = Event()
                self.returncode = None
                self.stderr = io.StringIO("error: invalid regex" if "[" in cmd else "")
                self.stdout = self
                if "[" in cmd:
                    self.stdout = io.StringIO()
                    self.returncode = 2

            def __iter__(self):
                self.done.wait()
                return iter(())

            def read(self, size):
                self.done.wait()
                if not hasattr(self, "delivered"):
                    self.delivered = True
                    return "main.ts\0state/secret.ts\0"
                return ""

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def poll(self):
                return self.returncode

            def kill(self):
                self.returncode = -1
                self.done.set()

            def wait(self, timeout=None):
                return self.returncode

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "main.ts").write_text("code", encoding="utf-8")
            state = root / "state"
            state.mkdir()
            (state / "secret.ts").write_text("secret", encoding="utf-8")
            with (
                patch.object(power_pack.shutil, "which", return_value="rg"),
                patch.object(power_pack.subprocess, "Popen", side_effect=Process) as popen,
                patch.object(power_pack, "_INSPECT_PROCESS_TIMEOUT", 0.01),
                patch.object(power_pack, "_iter_project_files", side_effect=AssertionError("unexpected fallback")),
            ):
                result = power_pack.project_inspect_impl(
                    root, search_query="*.ts", grep_queries=["[", "needle"], grep_regex=True,
                    blocked_roots=(state,), read_items=[{"path": "main.ts"}], compact_limits=True,
                )
            self.assertEqual(result["search_hits"], ["main.ts"])
            self.assertTrue(result["search_truncated"])
            self.assertEqual(result["search_truncated_reason"], "timeout")
            self.assertEqual(result["grep_errors"]["["], "error: invalid regex")
            self.assertEqual(result["grep_truncated_reasons"]["needle"], "timeout")
            self.assertIn("code", result["reads"][0]["content"])
            self.assertIn("!/state/**", popen.call_args_list[0].args[0])

    def test_inspect_read_limits_and_outline_order(self):
        import hashlib

        from gemini_bridge.gembridge_ext.power_pack import project_inspect_impl

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            content = ("first\n" + "x" * 19_000 + "\nlast\n").encode("utf-8")
            (root / "long.txt").write_bytes(content)
            (root / "bin.txt").write_bytes(b"text\0more")
            with (root / "large.txt").open("wb") as stream:
                stream.truncate(4 * 1024 * 1024 + 1)
            (root / "app.ts").write_text(
                "const first = <T>(value: T): T => value;\n"
                "class App {\n  exec<T>(value: T): T { return value; }\n}\n", encoding="utf-8",
            )
            (root / "guide.md").write_text("# Intro\n~~~js\n# hidden\n~~~\n## End\n", encoding="utf-8")
            (root / "invalid.py").write_text("def :", encoding="utf-8")
            result = project_inspect_impl(
                root, compact_limits=True,
                read_items=[
                    {"path": "long.txt"}, {"path": "bin.txt"}, {"path": "large.txt"},
                    {"path": "long.txt", "start_line": 100}, {"path": "long.txt", "max_lines": "oops"}, 42,
                ],
                outline_files=["app.ts", "guide.md", "invalid.py", "long.txt"],
            )
            clipped, binary, large, beyond, invalid_count, invalid_item = result["reads"]
            self.assertEqual(clipped["end_line"], 1)
            self.assertTrue(clipped["truncated"])
            self.assertEqual(clipped["sha256"], hashlib.sha256(content).hexdigest())
            self.assertEqual(binary["error"], "binary_file")
            self.assertEqual(large["error"], "file_too_large")
            self.assertIsNone(beyond["end_line"])
            self.assertIn("error", invalid_count)
            self.assertIn("error", invalid_item)
            app, guide, invalid, unsupported = result["outlines"]
            self.assertEqual(app["symbols"], ["fn first:L1", "class App:L2", "fn exec:L3"])
            self.assertEqual(guide["symbols"], ["# Intro:L1", "## End:L5"])
            self.assertTrue(invalid["syntax_error"])
            self.assertTrue(unsupported["unsupported_ext"])

    def test_inspect_rg_context_projection_and_windows_summary(self):
        import json
        from unittest.mock import patch

        from gemini_bridge.gembridge_ext import power_pack
        from gemini_bridge.gembridge_ext.hub_bridge import _project_inspect_summary
        from gemini_bridge.gembridge_ext.model_result import project_result

        def event(kind, line, text, offset=0):
            return json.dumps({
                "type": kind,
                "data": {
                    "path": {"text": "./src/main.ts"}, "line_number": line,
                    "lines": {"text": text}, "submatches": [{"start": offset}],
                },
            })

        stream = [event("context", 1, "before"), event("match", 2, "?" * 400 + "needle", 800)]
        stream += [event("context", 3, "after"), event("context", 10, "orphan"), event("match", 11, "needle")]
        rows, reason = power_pack._rg_matches(stream, 1, 240, 1, lambda rel: True)
        self.assertEqual(reason, "hit_limit")
        self.assertEqual([row["line"] for row in rows], [1, 2, 3])
        self.assertIn("needle", rows[1]["text"])
        summary = _project_inspect_summary({"read_items": [{"path": r"C:\work\src\main.ts"}]})
        self.assertIn("main.ts", summary)
        self.assertNotIn("work", summary)
        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch.object(power_pack.shutil, "which", return_value="rg"),
                patch.object(power_pack, "_grep_with_rg", return_value=(rows, reason, None)),
            ):
                result = power_pack.project_inspect_impl(
                    Path(tmp), grep_queries=["needle"], grep_context=1, compact_limits=True,
                )
        table = project_result("project_inspect", result)["grep"]["needle"]
        col = table["columns"].index("context")
        self.assertEqual([row[col] for row in table["rows"]], [True, False, True])

    def test_fresh_system_path_refresh_and_pwsh_hygiene_hint(self):
        from unittest.mock import patch

        from gemini_bridge.gembridge_ext import hub_diagnostics
        from gemini_bridge.gembridge_ext.multi_engine import common, prompt_hygiene

        # 1. refresh_process_path updates os.environ["PATH"] in place
        with (
            patch.dict(os.environ, {"PATH": r"C:\old"}, clear=False),
            patch.object(hub_diagnostics, "merged_system_path", return_value=r"C:\old;C:\winget\rg"),
        ):
            merged = hub_diagnostics.refresh_process_path()
            self.assertEqual(merged, r"C:\old;C:\winget\rg")
            self.assertEqual(os.environ["PATH"], r"C:\old;C:\winget\rg")

        # 2. _utf8_env merges fresh PATH on win32
        with (
            patch.object(common.sys, "platform", "win32"),
            patch.object(common, "_fresh_system_path", return_value=r"C:\old;C:\winget\rg"),
        ):
            env = common._utf8_env()
            self.assertEqual(env["PATH"], r"C:\old;C:\winget\rg")

        # 3. build_hygiene_prefix reflects pwshAvailable=True vs False on Windows
        with patch.object(
            prompt_hygiene,
            "probe_local_env",
            return_value={"platform": "nt", "rgAvailable": True, "pwshAvailable": True},
        ):
            with_pwsh = prompt_hygiene.build_hygiene_prefix(readonly=True, has_verify_cmd=False, engine="codex")
            self.assertIn("PowerShell 7 (`pwsh`)", with_pwsh)
            self.assertIn("PowerShell 5.1", with_pwsh)

        with patch.object(
            prompt_hygiene,
            "probe_local_env",
            return_value={"platform": "nt", "rgAvailable": True, "pwshAvailable": False},
        ):
            no_pwsh = prompt_hygiene.build_hygiene_prefix(readonly=True, has_verify_cmd=False, engine="codex")
            self.assertNotIn("PowerShell 7 (`pwsh`)", no_pwsh)
            self.assertIn("PowerShell 5.1", no_pwsh)

    def test_diff_semantic_digest_preserves_local_file_rows_and_falls_back(self):
        from unittest.mock import patch
        from gemini_bridge.gembridge_ext import ai_reviewer, config
        from gemini_bridge.gembridge_ext.multi_engine import manager

        changed = ["src/first.py", "assets/image.bin", "src/last.py"]
        diff = {
            "changedFiles": changed,
            "diffSummary": "original diff " * 120,
            "diffForFlash": "raw patch " + "x" * 40_000,
            "fileStats": {
                changed[0]: {"status": "M", "added": 3, "deleted": 2},
                changed[1]: {"status": "A", "added": None, "deleted": None},
                changed[2]: {"status": "R", "added": 0, "deleted": 0},
            },
        }
        response = json.dumps({"files": [
            {"path": changed[2], "intent": "保留文件内容并更名"},
            {"path": "invented.py", "intent": "幻觉条目"},
            {"path": changed[0], "intent": "更新行为" * 900},
            {"path": changed[0], "intent": "重复条目"},
        ]}, ensure_ascii=False)

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            self.assertTrue(config.get_token_policy(state)["diffSemanticDigest"])
            ai_reviewer.save_review_config(state, {"baseUrl": "http://localhost:11434/v1", "model": "small"})
            config.save_token_policy(state, {"enabled": True})
            with patch.object(ai_reviewer, "_call_llm") as llm:
                self.assertIsNone(manager._distill_diff_with_flash(changed, diff, state))
                llm.assert_not_called()
            with patch.object(ai_reviewer, "_call_llm", return_value="pong"):
                self.assertTrue(ai_reviewer.test_review_connection(state)["verified"])
            for key in ("enabled", "engineL0Distill", "diffSemanticDigest"):
                with self.subTest(disabled=key), patch.object(ai_reviewer, "_call_llm") as llm:
                    config.save_token_policy(state, {key: False})
                    self.assertIsNone(manager._distill_diff_with_flash(changed, diff, state))
                    llm.assert_not_called()
                    config.save_token_policy(state, {key: True})
            with (
                patch.object(config, "is_flash_feature_enabled", return_value=True),
                patch.object(ai_reviewer, "is_flash_model_ready", return_value=(False, None, "config_changed")),
                patch.object(ai_reviewer, "_call_llm") as llm,
            ):
                self.assertIsNone(manager._distill_diff_with_flash(changed, diff, state))
                llm.assert_not_called()

            with patch.object(ai_reviewer, "_call_llm", return_value=response) as llm:
                semantic = manager._distill_diff_with_flash(changed, diff, state)
                self.assertIsNotNone(semantic)
                self.assertGreaterEqual(llm.call_args.args[0]["timeoutSeconds"], 30.0)
                self.assertIsNone(llm.call_args.kwargs["max_tokens"])
                self.assertEqual(llm.call_args.args[2].split("\nGit 补丁：\n", 1)[1], diff["diffForFlash"][:40_000])
            header, first, second, last = semantic.splitlines()
            self.assertEqual(header, "[Flash语义索引 (small); 修改或审查细节前请以实际文件为准]")
            self.assertTrue(first.startswith("- src/first.py [M +3/-2]: 更新行为"))
            self.assertEqual(second, "- assets/image.bin [A +?/-?]: —")
            self.assertEqual(last, "- src/last.py [R +0/-0]: 保留文件内容并更名")
            self.assertNotIn("invented.py", semantic)
            self.assertNotIn("重复条目", semantic)
            self.assertLessEqual(len(semantic), 2400)
            with patch.object(ai_reviewer, "_call_llm") as llm:
                oversized = [f"folder/{i:03d}/long_path.py" for i in range(100)]
                self.assertIsNone(manager._distill_diff_with_flash(oversized, diff, state))
                llm.assert_not_called()

            mgr = manager.MultiEngineManager(state)
            job = {"badge": "Codex", "status": "completed", "readonly": False, "notes": ["N" * 5000]}
            digest = mgr._build_l0_digest(
                job=job, assistant_text="A" * 2000, diff_info={**diff, "diffSemanticDigest": semantic},
                verify_summary="OK",
            )
            self.assertIn("Diff:\n" + semantic, digest)
            self.assertNotIn(diff["diffSummary"][:900], digest)
            for failure in (TimeoutError("timeout"), "invalid JSON", '{"files": [{"path": "invented.py", "intent": "x"}]}'):
                with self.subTest(failure=failure), patch.object(ai_reviewer, "_call_llm") as llm:
                    if isinstance(failure, Exception):
                        llm.side_effect = failure
                    else:
                        llm.return_value = failure
                    fallback = manager._distill_diff_with_flash(changed, diff, state)
                    self.assertIsNone(fallback)
                    digest = mgr._build_l0_digest(
                        job={**job, "notes": []}, assistant_text="", diff_info={**diff, "diffSemanticDigest": fallback},
                        verify_summary="OK",
                    )
                    self.assertIn("Diff:\n" + diff["diffSummary"][:900] + "\n\nVerify", digest)
                    self.assertNotIn("Flash语义索引", digest)

    def test_token_policy_and_compact_enforce_verified_model_gate(self):
        from unittest.mock import patch
        from gemini_bridge.gembridge_ext import ai_reviewer, compact, config

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            ai_reviewer.save_review_config(state, {"baseUrl": "http://localhost:11434/v1", "model": "small"})
            result = handle_native_op("token_policy.save", {"config": {"hudChatSummary": True}}, state)
            self.assertEqual(result["blockedByModelGate"], ["hudChatSummary"])
            config.save_token_policy(state, {
                "flashLogDistill": False, "hudChatSummary": False, "hudCardTitle": False, "diffSemanticDigest": False,
            })
            result = handle_native_op("token_policy.save", {"config": {
                "flashLogDistill": True, "hudChatSummary": True, "hudCardTitle": True,
                "diffSemanticDigest": True, "enabled": True,
            }}, state)
            self.assertEqual(set(result["blockedByModelGate"]), config.FLASH_DEPENDENT_FEATURES)
            self.assertTrue(result["enabled"])
            self.assertFalse(config.get_token_policy(state)["flashLogDistill"])
            self.assertFalse(config.get_token_policy(state)["hudChatSummary"])
            self.assertFalse(config.get_token_policy(state)["hudCardTitle"])
            self.assertFalse(config.get_token_policy(state)["diffSemanticDigest"])

            with patch.object(ai_reviewer, "_call_llm") as llm:
                long_unverified_log = "RuntimeError: widget failed\n" + ("stack trace line\n" * 80)
                out = compact.compact_command_output(
                    long_unverified_log, "", exit_code=2,
                    enable_flash_distill=True, state_directory=state,
                )
                self.assertFalse(out["flash_distilled"])
                self.assertEqual(out["flash_status"], "unverified:not_tested")
                self.assertIn("widget failed", out["summary"])
                llm.assert_not_called()

            with patch.object(ai_reviewer, "_call_llm", return_value="pong"):
                tested = ai_reviewer.test_review_connection(state)
            self.assertTrue(tested["verified"])
            result = config.save_token_policy(state, {"flashLogDistill": True, "hudChatSummary": True})
            self.assertNotIn("blockedByModelGate", result)
            self.assertTrue(config.is_token_saving_enabled("flashLogDistill", state))
            self.assertNotIn("blockedByModelGate", config.save_token_policy(state, {
                "enabled": False, "hudCardTitle": True,
            }))
            self.assertFalse(config.is_token_saving_enabled("flashLogDistill", state))
            self.assertTrue(config.is_flash_feature_enabled("hudChatSummary", state))
            self.assertTrue(config.is_flash_feature_enabled("hudCardTitle", state))
            self.assertTrue(handle_native_op("token_policy.get", {}, state)["hudCardTitle"])
            config.save_token_policy(state, {"hudCardTitle": False})
            self.assertFalse(config.is_flash_feature_enabled("hudCardTitle", state))
            config.save_token_policy(state, {"hudCardTitle": True})

            status = handle_native_op("hub.status", {}, state)
            self.assertTrue(status["ai_model_verified"])
            self.assertEqual(status["ai_model_name"], "small")
            self.assertEqual(status["ai_model_reason"], "")
            self.assertEqual(status["ai_model_verified_at"], tested["verifiedAt"])
            ai_reviewer.save_review_config(state, {"model": "changed"})
            self.assertFalse(config.is_flash_feature_enabled("hudChatSummary", state))
            self.assertFalse(config.is_flash_feature_enabled("hudCardTitle", state))

    def test_engine_usage_summary_migration_preview_limits_and_notifications(self):
        from gemini_bridge.control_store import Store

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            path = state / "control.sqlite3"
            store = Store(path)
            record = {"jobId": "old-job", "promptPreview": "研" * 17000, "summaryPreview": "结" * 25000}
            store.record_engine_usage(record)
            with store.tx() as db:
                for column in (
                    "ui_summary", "ui_summary_model", "ui_summary_status",
                    "prompt_ui_summary", "prompt_ui_summary_model", "prompt_ui_summary_status",
                    "take_ui_summary", "take_ui_summary_model", "take_ui_summary_status",
                    "ui_title", "ui_title_model", "ui_title_status",
                ):
                    db.execute(f"ALTER TABLE engine_usage_records DROP COLUMN {column}")
            store = Store(path)
            saved, = Store(path).list_engine_usage()
            self.assertEqual(saved["promptPreview"], "研" * 16000)
            self.assertEqual(saved["summaryPreview"], "结" * 24000)
            self.assertEqual((saved["uiSummary"], saved["uiSummaryModel"], saved["uiSummaryStatus"]), ("", "", ""))
            self.assertEqual((saved["promptUiSummary"], saved["promptUiSummaryModel"], saved["promptUiSummaryStatus"]),
                             ("", "", ""))
            self.assertEqual((saved["takeUiSummary"], saved["takeUiSummaryModel"], saved["takeUiSummaryStatus"]),
                             ("", "", ""))
            self.assertFalse(store.update_engine_usage_summary("missing", "", "", "pending"))
            self.assertFalse(store.update_engine_usage_prompt_summary("missing", "", "", "pending"))
            self.assertFalse(store.update_engine_usage_take_summary("missing", "", "", "pending"))
            self.assertEqual((saved["uiTitle"], saved["uiTitleModel"], saved["uiTitleStatus"]), ("", "", ""))
            self.assertFalse(store.update_engine_usage_title("missing", "", "", "pending"))

            events = []
            watcher = desktop_ui.ApprovalWatcher(state, lambda _: None, lambda: None, on_state_change=events.append)
            watcher.poll_once()
            self.assertTrue(store.update_engine_usage_summary("old-job", "", "", "pending"))
            watcher.poll_once()
            self.assertTrue(store.update_engine_usage_summary("old-job", "检查结果已确认。", "small", "ready"))
            watcher.poll_once()
            self.assertEqual(events, [{"reason": "state"}, {"reason": "state"}])
            self.assertTrue(store.update_engine_usage_prompt_summary("old-job", "", "", "pending"))
            watcher.poll_once()
            self.assertTrue(store.update_engine_usage_prompt_summary("old-job", "核对需求。", "small", "ready"))
            watcher.poll_once()
            self.assertTrue(store.update_engine_usage_prompt_summary("old-job", "补充需求。", "small", "ready"))
            watcher.poll_once()
            self.assertEqual(events, [{"reason": "state"}] * 5)
            self.assertTrue(store.update_engine_usage_take_summary("old-job", "", "", "pending"))
            watcher.poll_once()
            self.assertTrue(store.update_engine_usage_take_summary("old-job", "独立观点提炼。", "small", "ready"))
            watcher.poll_once()
            self.assertEqual(events, [{"reason": "state"}] * 7)
            self.assertTrue(store.update_engine_usage_title("old-job", "", "", "pending"))
            watcher.poll_once()
            self.assertTrue(store.update_engine_usage_title("old-job", "检查卡片标题", "small", "ready"))
            watcher.poll_once()
            self.assertTrue(store.update_engine_usage_title("old-job", "更新卡片标题", "small", "ready"))
            watcher.poll_once()
            self.assertEqual(events, [{"reason": "state"}] * 10)
            store.record_engine_usage(record)
            saved, = store.list_engine_usage()
            self.assertEqual((saved["uiSummary"], saved["uiSummaryModel"], saved["uiSummaryStatus"]),
                             ("检查结果已确认。", "small", "ready"))
            self.assertEqual((saved["promptUiSummary"], saved["promptUiSummaryModel"], saved["promptUiSummaryStatus"]),
                             ("补充需求。", "small", "ready"))
            self.assertEqual((saved["takeUiSummary"], saved["takeUiSummaryModel"], saved["takeUiSummaryStatus"]),
                             ("独立观点提炼。", "small", "ready"))
            self.assertEqual((saved["uiTitle"], saved["uiTitleModel"], saved["uiTitleStatus"]),
                             ("更新卡片标题", "small", "ready"))

    def test_terminal_jobs_persist_hud_summary_and_project_it_to_ops(self):
        import asyncio
        from datetime import datetime, timezone
        from unittest.mock import AsyncMock, patch
        from gemini_bridge.control_store import Store
        from gemini_bridge.gembridge_ext import ai_reviewer, config
        from gemini_bridge.gembridge_ext.multi_engine import manager
        from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups

        async def run(state):
            mgr = manager.MultiEngineManager(state)
            store = Store(state / "control.sqlite3")
            config.save_token_policy(state, {"hudCardTitle": False})
            with patch.object(ai_reviewer, "_call_llm", return_value="pong"):
                self.assertTrue(ai_reviewer.test_review_connection(
                    state, {"baseUrl": "http://localhost:11434/v1", "model": "small"},
                )["verified"])

            started = asyncio.Event()
            release = threading.Event()
            loop = asyncio.get_running_loop()
            long_reply = "独立建议及理由。" * 4000
            summary = "建议保留现有方案，并补充回归验证以确认终态更新。"
            reply = AsyncMock()

            def summarize(_cfg, _system, text, *, max_tokens):
                if text == "评" * 5000:
                    return json.dumps({"summary": "独立意见摘要"}, ensure_ascii=False)
                if text != long_reply:
                    raise TimeoutError("upstream timeout")
                loop.call_soon_threadsafe(started.set)
                if not release.wait(5):
                    raise TimeoutError("test did not release the model call")
                return json.dumps({"summary": summary}, ensure_ascii=False)

            async def finish(status, text, **options):
                reply.return_value = {"status": status, "assistantText": text}
                return await mgr.start_job(project_id="demo", project_root=state, prompt="提" * 17000, **options)

            with (
                patch.object(mgr.codex, "run_turn", reply),
                patch.object(mgr, "_capture_post_run_quota", new_callable=AsyncMock),
                patch.object(manager, "build_hygiene_prefix", return_value=""),
                patch.object(mgr, "_get_hud_prompt_summary", new_callable=AsyncMock, return_value=("请检查。", "small")),
                patch.object(ai_reviewer, "_call_llm", side_effect=summarize) as llm,
            ):
                try:
                    completed = await finish("completed", "\x1b[32m" + long_reply + "\x1b[0m", moderator_take="评" * 5000)
                    self.assertEqual(completed["status"], "completed")
                    await asyncio.wait_for(started.wait(), timeout=5)
                    job_id = completed["jobId"]
                    job = mgr._jobs[job_id]
                    pending, = store.list_engine_usage()
                    self.assertEqual(pending["uiSummaryStatus"], "pending")
                    self.assertEqual(pending["promptPreview"], (
                        "[[GEMINI_TAKE]]\n" + "评" * 4000 + "\n[[/GEMINI_TAKE]]\n" + "提" * 17000
                    )[:16000])
                    self.assertEqual(len(pending["summaryPreview"]), 24000)
                    await mgr._summarize_hud_text(job, long_reply)
                    self.assertEqual(sum(call.args[2] == long_reply for call in llm.call_args_list), 1)
                    self.assertGreaterEqual(llm.call_args.args[0]["timeoutSeconds"], 30.0)
                    self.assertIsNone(llm.call_args.kwargs["max_tokens"])
                finally:
                    release.set()
                await asyncio.gather(*mgr._hud_summary_workers)
                self.assertEqual(mgr.get_job(job_id)["uiSummaryStatus"], "ready")
                self.assertEqual(mgr.get_job(job_id)["uiSummary"], summary)
                self.assertEqual(mgr.get_job(job_id)["takeUiSummaryStatus"], "ready")
                self.assertEqual(mgr.get_job(job_id)["takeUiSummary"], "独立意见摘要")

                calls_after_completed = llm.call_count
                short = await finish("interrupted", "简短回复")
                await asyncio.gather(*mgr._hud_summary_workers)
                self.assertEqual(mgr.get_job(short["jobId"])["uiSummaryStatus"], "skipped_short")
                self.assertEqual(llm.call_count, calls_after_completed)

                failed = await finish("failed", "\n".join(["一行详细回复"] * 10))
                await asyncio.gather(*mgr._hud_summary_workers)
                self.assertEqual(failed["status"], "failed")
                self.assertEqual(llm.call_count, calls_after_completed + 1)
                records = {row["jobId"]: row for row in store.list_engine_usage()}
                self.assertEqual(records[short["jobId"]]["uiSummaryStatus"], "skipped_short")
                self.assertEqual(records[failed["jobId"]]["uiSummaryStatus"], "failed")
                self.assertEqual(records[failed["jobId"]]["uiSummary"], "")

            saved = records[job_id]
            ts = saved["startedTs"]
            activity = [
                {"id": "consult", "action": "agent_consult", "jobId": job_id, "status": "ok",
                 "createdAt": datetime.fromtimestamp(ts, timezone.utc).isoformat()},
                {"id": "poll", "action": "agent_job_status", "jobId": job_id, "status": "ok",
                 "createdAt": datetime.fromtimestamp(ts + 1, timezone.utc).isoformat()},
            ]
            stale_live = {**saved, "uiSummary": "", "uiSummaryModel": "", "uiSummaryStatus": "pending"}
            grouped = build_ops_groups([], activity, engine_usage=[stale_live, saved])
            steps = {step["id"]: step for card in grouped["items"] for step in card["steps"]}
            for target in (steps["consult"], steps["poll"], steps["poll"]["jobRef"]):
                self.assertEqual(target["uiSummary"], summary)
                self.assertEqual(target["uiSummaryModel"], "small")
                self.assertEqual(target["uiSummaryStatus"], "ready")
            await mgr.close()

        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(run(Path(tmp)))

    def test_running_prompt_summaries_publish_before_terminal_and_run_without_two_slots(self):
        import asyncio
        from datetime import datetime, timezone
        from unittest.mock import AsyncMock, patch
        from gemini_bridge.control_store import Store
        from gemini_bridge.gembridge_ext import ai_reviewer, config, hub_bridge
        from gemini_bridge.gembridge_ext.multi_engine import manager
        from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups

        async def run(state):
            mgr = manager.MultiEngineManager(state)
            store = Store(state / "control.sqlite3")
            config.save_token_policy(state, {"hudCardTitle": False})
            with patch.object(ai_reviewer, "_call_llm", return_value="pong"):
                self.assertTrue(ai_reviewer.test_review_connection(
                    state, {"baseUrl": "http://localhost:11434/v1", "model": "small"},
                )["verified"])
            prompts = ["检查不同的派发要求。" * 80 + str(i) for i in range(3)]
            started = [asyncio.Event() for _ in prompts]
            release_models = [threading.Event() for _ in prompts]
            release_jobs = asyncio.Event()
            loop = asyncio.get_running_loop()
            events = []
            watcher = desktop_ui.ApprovalWatcher(state, lambda _: None, lambda: None, on_state_change=events.append)

            async def run_turn(**_options):
                await release_jobs.wait()
                return {"status": "completed", "assistantText": "已完成。"}

            def summarize(_cfg, _system, text, *, max_tokens):
                i = prompts.index(text)
                loop.call_soon_threadsafe(started[i].set)
                if not release_models[i].wait(8):
                    raise TimeoutError("test did not release the model")
                return json.dumps({"summary": f"提问摘要 {i}"})

            async def read_ready():
                while True:
                    for job in store.list_live_engine_prompts():
                        if job["promptUiSummary"] == "提问摘要 0":
                            return job
                    await asyncio.sleep(0.01)

            with (
                patch.object(mgr.codex, "run_turn", side_effect=run_turn),
                patch.object(mgr, "_capture_post_run_quota", new_callable=AsyncMock),
                patch.object(manager, "build_hygiene_prefix", return_value=""),
                patch.object(ai_reviewer, "_call_llm", side_effect=summarize) as llm,
            ):
                jobs = [
                    asyncio.create_task(mgr.start_job(project_id="demo", project_root=state, prompt=prompt))
                    for prompt in prompts
                ]
                try:
                    await asyncio.wait_for(asyncio.gather(*(event.wait() for event in started)), timeout=5)
                    self.assertEqual(llm.call_count, 3)
                    self.assertEqual(store.list_engine_usage(), [])
                    watcher.poll_once()
                    release_models[0].set()
                    ready = await asyncio.wait_for(read_ready(), timeout=5)
                    watcher.poll_once()
                    self.assertEqual(events, [{"reason": "state"}])
                    job_id = ready["jobId"]
                    self.assertEqual(mgr.get_job(job_id)["status"], "running")
                    self.assertEqual(mgr.get_job(job_id)["promptUiSummary"], "提问摘要 0")
                    with patch.object(hub_bridge, "get_multi_engine_manager", return_value=manager.MultiEngineManager(state)):
                        _, usage = hub_bridge._ops_activity(state, store)
                    active = [{
                        "id": "active-call", "action": "agent_consult", "jobId": job_id,
                        "startedAt": datetime.now(timezone.utc).isoformat(),
                    }]
                    card, = build_ops_groups(active, [], engine_usage=usage)["items"]
                    self.assertEqual(card["steps"][0]["promptUiSummary"], "提问摘要 0")
                    release_jobs.set()
                    await asyncio.gather(*jobs)
                    records = {row["jobId"]: row for row in store.list_engine_usage()}
                    self.assertEqual(records[job_id]["promptUiSummaryStatus"], "ready")
                    self.assertEqual(records[job_id]["promptUiSummary"], "提问摘要 0")
                    self.assertEqual(sum(row["promptUiSummaryStatus"] == "pending" for row in records.values()), 2)
                    self.assertEqual(store.list_live_engine_prompts(), [])
                finally:
                    release_jobs.set()
                    for event in release_models:
                        event.set()
                    await asyncio.gather(*jobs, return_exceptions=True)
                    await asyncio.gather(*mgr._hud_summary_workers, return_exceptions=True)
                self.assertEqual({row["promptUiSummary"] for row in store.list_engine_usage()},
                                 {"提问摘要 0", "提问摘要 1", "提问摘要 2"})
                self.assertEqual(store.list_live_engine_prompts(), [])
            await mgr.close()

        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(run(Path(tmp)))

    def test_terminal_prompt_summaries_share_inflight_and_cached_results(self):
        import asyncio
        from datetime import datetime, timezone
        from unittest.mock import AsyncMock, patch
        from gemini_bridge.control_store import Store
        from gemini_bridge.gembridge_ext import ai_reviewer, config
        from gemini_bridge.gembridge_ext.multi_engine import manager
        from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups

        async def run(state):
            mgr = manager.MultiEngineManager(state)
            store = Store(state / "control.sqlite3")
            config.save_token_policy(state, {"hudCardTitle": False})
            with patch.object(ai_reviewer, "_call_llm", return_value="pong"):
                self.assertTrue(ai_reviewer.test_review_connection(
                    state, {"baseUrl": "http://localhost:11434/v1", "model": "small", "delegatePrecheck": False},
                )["verified"])

            prompt = "核对方案并补充边界条件。" * 1600
            summary = "请核对方案，并列出需要补充的边界条件。"
            reply = AsyncMock(return_value={"status": "completed", "assistantText": "已收到。"})
            caller_started = asyncio.Event()
            follower_started = asyncio.Event()
            release = threading.Event()
            loop = asyncio.get_running_loop()
            get_prompt_summary = mgr._get_hud_prompt_summary

            def summarize(_cfg, _instruction, text, *, max_tokens):
                if text != prompt:
                    raise TimeoutError("upstream timeout")
                loop.call_soon_threadsafe(caller_started.set)
                if not release.wait(5):
                    raise TimeoutError("test did not release the model call")
                return json.dumps({"summary": summary}, ensure_ascii=False)

            async def observe_follower(text, digest):
                if mgr._hud_prompt_inflight:
                    follower_started.set()
                return await get_prompt_summary(text, digest)

            async def finish(engine, text, **options):
                return await mgr.start_job(project_id="demo", project_root=state, engine=engine, prompt=text, **options)

            with (
                patch.object(mgr.codex, "run_turn", reply),
                patch.object(manager, "run_agy_headless", reply),
                patch.object(mgr, "_capture_post_run_quota", new_callable=AsyncMock),
                patch.object(manager, "build_hygiene_prefix", return_value=""),
                patch.object(mgr, "_get_hud_prompt_summary", side_effect=observe_follower),
                patch.object(ai_reviewer, "_call_llm", side_effect=summarize) as llm,
            ):
                try:
                    codex_job = await finish("codex", prompt, moderator_take="仅展示的评语")
                    self.assertEqual(codex_job["status"], "completed")
                    await asyncio.wait_for(caller_started.wait(), timeout=5)
                    agy_job = await finish("agy", "[[GEMINI_TAKE]]\n另一条评语\n[[/GEMINI_TAKE]]\n" + prompt)
                    self.assertEqual(agy_job["status"], "completed")
                    await asyncio.wait_for(follower_started.wait(), timeout=5)
                    self.assertEqual(
                        [row["promptUiSummaryStatus"] for row in store.list_engine_usage()],
                        ["pending", "pending"],
                    )
                    llm.assert_called_once()
                    self.assertEqual(llm.call_args.args[2], prompt)
                finally:
                    release.set()
                await asyncio.gather(*mgr._hud_summary_workers)
                cached_job = await finish("codex", prompt)
                short_job = await finish("codex", "[[GEMINI_TAKE]]" + "评" * 800 + "[[/GEMINI_TAKE]]\n请检查。")
                await asyncio.gather(*mgr._hud_summary_workers)
                llm.assert_called_once()
                failed_job = await finish("agy", "\n".join(["请检查这项要求。"] * 10))
                await asyncio.gather(*mgr._hud_summary_workers)
                self.assertEqual(failed_job["status"], "completed")
                self.assertEqual(llm.call_count, 2)

            records = {row["jobId"]: row for row in store.list_engine_usage()}
            for job in (codex_job, agy_job, cached_job):
                for data in (records[job["jobId"]], mgr.get_job(job["jobId"])):
                    self.assertEqual(data["promptUiSummary"], summary)
                    self.assertEqual(data["promptUiSummaryModel"], "small")
                    self.assertEqual(data["promptUiSummaryStatus"], "ready")
                    self.assertEqual(data["uiSummaryStatus"], "skipped_short")
            self.assertEqual(records[short_job["jobId"]]["promptUiSummaryStatus"], "skipped_short")
            self.assertEqual(records[failed_job["jobId"]]["promptUiSummaryStatus"], "failed")

            saved = records[codex_job["jobId"]]
            ts = saved["startedTs"]
            activity = [
                {"id": "delegate", "action": "agent_delegate", "jobId": saved["jobId"], "status": "ok",
                 "createdAt": datetime.fromtimestamp(ts, timezone.utc).isoformat()},
                {"id": "poll", "action": "agent_job_status", "jobId": saved["jobId"], "status": "ok",
                 "createdAt": datetime.fromtimestamp(ts + 1, timezone.utc).isoformat()},
            ]
            stale = {**saved, "promptUiSummaryStatus": "pending", "promptUiSummary": "", "promptUiSummaryModel": ""}
            grouped = build_ops_groups([], activity, engine_usage=[stale, saved])
            steps = {step["id"]: step for card in grouped["items"] for step in card["steps"]}
            for data in (steps["delegate"], steps["poll"], steps["poll"]["jobRef"]):
                self.assertEqual(data["promptUiSummary"], summary)
                self.assertEqual(data["promptUiSummaryModel"], "small")
                self.assertEqual(data["promptUiSummaryStatus"], "ready")
            await mgr.close()

        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(run(Path(tmp)))

    def test_terminal_hud_titles_share_one_model_call_per_turn(self):
        import asyncio
        from unittest.mock import AsyncMock, patch
        from gemini_bridge.control_store import Store
        from gemini_bridge.gembridge_ext import ai_reviewer, config
        from gemini_bridge.gembridge_ext.multi_engine import manager
        from gemini_bridge.permission_engine import executing_job

        async def run(state):
            mgr = manager.MultiEngineManager(state)
            store = Store(state / "control.sqlite3")
            self.assertTrue(config.get_token_policy(state)["hudCardTitle"])
            config.save_token_policy(state, {"hudChatSummary": False})
            with patch.object(ai_reviewer, "_call_llm", return_value="pong"):
                self.assertTrue(ai_reviewer.test_review_connection(
                    state, {"baseUrl": "http://localhost:11434/v1", "model": "small", "delegatePrecheck": False},
                )["verified"])

            caller_started = asyncio.Event()
            follower_started = asyncio.Event()
            release = threading.Event()
            loop = asyncio.get_running_loop()
            long_title = "修复任务卡片标题并验证文件变更后的自动刷新及数据库迁移流程"
            cached_text = mgr._get_cached_hud_text

            def summarize(_cfg, _system, text, *, max_tokens):
                evidence = json.loads(text)
                if evidence["提问"] != "修复任务卡片标题":
                    raise TimeoutError("upstream timeout")
                loop.call_soon_threadsafe(caller_started.set)
                if not release.wait(5):
                    raise TimeoutError("test did not release the model call")
                return json.dumps({"title": "“《" + long_title + "》。”"}, ensure_ascii=False)

            async def observe_follower(text, digest, instruction, *, feature):
                if mgr._hud_title_inflight:
                    follower_started.set()
                return await cached_text(text, digest, instruction, feature=feature)

            async def finish(engine, turn_id, prompt, *, readonly=True):
                with store.tx() as db:
                    call_id = store.start_tool_call(
                        db, "host", "demo", "agent_consult" if readonly else "agent_delegate",
                        chat_path="/app/demo", chat_title="测试", turn_id=turn_id,
                        turn_prompt="改进任务卡片标题", connection_id="owner",
                    )
                token = executing_job.set((call_id, None, "owner"))
                try:
                    return await mgr.start_job(
                        project_id="demo", project_root=state, engine=engine, connection_id="owner",
                        prompt=prompt, readonly=readonly,
                    )
                finally:
                    executing_job.reset(token)

            with (
                patch.object(mgr.codex, "run_turn", new_callable=AsyncMock,
                             return_value={"status": "completed", "assistantText": "\x1b[32m已完成标题迁移。\x1b[0m"}),
                patch.object(manager, "run_agy_headless", new_callable=AsyncMock,
                             return_value={"status": "completed", "assistantText": "已独立核对标题。"}),
                patch.object(mgr, "_capture_post_run_quota", new_callable=AsyncMock),
                patch.object(manager, "build_hygiene_prefix", return_value=""),
                patch.object(manager, "capture_baselines", return_value={state: ("before", set())}),
                patch.object(manager, "collect_changes", return_value=({"changedFiles": ["title.py"]}, [])),
                patch.object(mgr, "_get_cached_hud_text", side_effect=observe_follower),
                patch.object(ai_reviewer, "_call_llm", side_effect=summarize) as llm,
            ):
                try:
                    codex_job = await finish("codex", "turn-one", "[[GEMINI_TAKE]]侧窗评语[[/GEMINI_TAKE]]\n修复任务卡片标题",
                                             readonly=False)
                    self.assertEqual(codex_job["status"], "completed")
                    await asyncio.wait_for(caller_started.wait(), timeout=5)
                    agy_job = await finish("agy", "turn-one", "独立核对呈现结果")
                    self.assertEqual(agy_job["status"], "completed")
                    await asyncio.wait_for(follower_started.wait(), timeout=5)
                    self.assertEqual([r["uiTitleStatus"] for r in store.list_engine_usage()], ["pending", "pending"])
                    llm.assert_called_once()
                    evidence = json.loads(llm.call_args.args[2])
                    self.assertEqual(evidence["提问"], "修复任务卡片标题")
                    self.assertEqual(evidence["助手回复"], "已完成标题迁移。")
                    self.assertEqual(evidence["变更文件"], "title.py")
                    self.assertIsNone(llm.call_args.kwargs["max_tokens"])
                finally:
                    release.set()
                await asyncio.gather(*mgr._hud_summary_workers)
                cached_job = await finish("codex", "turn-one", "复查边界情况")
                await asyncio.gather(*mgr._hud_summary_workers)
                llm.assert_called_once()
                failed_job = await finish("agy", "turn-two", "独立核对呈现结果")
                await asyncio.gather(*mgr._hud_summary_workers)
                self.assertEqual(failed_job["status"], "completed")
                self.assertEqual(llm.call_count, 2)

            records = {row["jobId"]: row for row in store.list_engine_usage()}
            for job in (codex_job, agy_job, cached_job):
                for data in (records[job["jobId"]], mgr.get_job(job["jobId"])):
                    self.assertEqual(data["uiTitle"], long_title[:24])
                    self.assertEqual(data["uiTitleModel"], "small")
                    self.assertEqual(data["uiTitleStatus"], "ready")
                    self.assertEqual(data.get("uiSummaryStatus") or "", "")
            self.assertEqual(records[failed_job["jobId"]]["uiTitleStatus"], "failed")
            self.assertEqual(records[failed_job["jobId"]]["uiTitle"], "")
            await mgr.close()

        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(run(Path(tmp)))

    def test_hud_card_title_prefers_manual_alias_then_model_then_wide_prompt(self):
        from gemini_bridge.gembridge_ext.gemini_chat_probe import summarize_turn_prompt
        from gemini_bridge.gembridge_ext.hud_org import apply_hud_org
        from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups
        from gemini_bridge.gembridge_ext.task_progress import build_unified_timeline

        prompt = "完善侧窗任务卡片语义标题并保留鼠标悬停完整提问"
        self.assertLessEqual(len(summarize_turn_prompt(prompt)), 10)
        job_id = "me_1700000000000_abcdef"
        card_context = {"turnId": "test-turn", "turnPrompt": prompt, "chatId": "test-chat"}
        steps = [
            {**card_context, "id": "delegate", "action": "agent_delegate", "jobId": job_id,
             "createdAt": "2026-12-10T10:00:00Z"},
            {**card_context, "id": "poll", "action": "agent_job_status", "jobId": job_id,
             "createdAt": "2026-12-10T10:00:01Z"},
        ]
        pending = {"jobId": job_id, "status": "completed", "uiTitle": "", "uiTitleStatus": "pending"}
        pending_card, = build_ops_groups([], steps, engine_usage=[pending])["items"]
        self.assertEqual(pending_card["title"], prompt)
        self.assertNotIn("autoTitle", pending_card)
        ready = {**pending, "uiTitle": "完善侧窗任务卡片语义标题", "uiTitleModel": "small", "uiTitleStatus": "ready"}
        model_card, = build_ops_groups([], steps, engine_usage=[pending, ready])["items"]
        self.assertEqual(model_card["title"], ready["uiTitle"])
        self.assertEqual(model_card["autoTitle"], ready["uiTitle"])
        self.assertEqual(model_card["turnPrompt"], prompt)
        delegate, poll = model_card["steps"]
        for node in (delegate, poll, poll["jobRef"]):
            for key in ("uiTitle", "uiTitleModel", "uiTitleStatus"):
                self.assertEqual(node[key], ready[key])
        aliased, _ = apply_hud_org([model_card], {"cardAliases": {"test-turn": "我的标题"}})
        self.assertEqual(aliased[0]["title"], "我的标题")
        self.assertEqual(aliased[0]["autoTitle"], ready["uiTitle"])
        self.assertEqual(aliased[0]["turnPrompt"], prompt)

        with tempfile.TemporaryDirectory() as tmp:
            timeline = build_unified_timeline(Path(tmp), None, checkpoints=[{
                **card_context, "id": "checkpoint", "createdAt": steps[0]["createdAt"], "action": "apply_patch",
            }])
            timeline_card, = timeline["items"]
            self.assertEqual(timeline_card["title"], prompt)
            self.assertEqual(timeline_card["turnPrompt"], prompt)

    def test_prompt_hygiene_verification_division_and_flash_log_distill(self):
        import json
        from unittest.mock import patch

        from gemini_bridge.gembridge_ext import ai_reviewer, compact
        from gemini_bridge.gembridge_ext.multi_engine import prompt_hygiene

        # 1. Edit mode with verify_cmds includes host plan, 1-command no-disk-write cap, blocker circuit-breaker, engine discipline
        p_codex = prompt_hygiene.build_hygiene_prefix(
            readonly=False,
            has_verify_cmd=True,
            verify_cmds=["python -m unittest backend.tests.test_gembridge_ext -k inspect"],
            engine="codex",
        )
        self.assertIn("Host verification plan:", p_codex)
        self.assertIn("ast.parse", p_codex)
        self.assertIn("Unverified Gaps", p_codex)
        self.assertIn("Codex edit discipline:", p_codex)

        # 2. Edit mode without verify_cmds uses branch B + AGY discipline
        p_agy = prompt_hygiene.build_hygiene_prefix(
            readonly=False,
            has_verify_cmd=False,
            engine="agy",
        )
        self.assertIn("host verification not configured", p_agy)
        self.assertIn("AGY edit discipline:", p_agy)

        # 3. Follow-up edit turn includes 1-line anti-amnesia reminder; read-only follow-up stays empty without anchors
        p_follow_edit = prompt_hygiene.build_hygiene_prefix(
            readonly=False, has_verify_cmd=True, engine="codex", is_followup=True
        )
        self.assertIn("Verification reminder:", p_follow_edit)
        self.assertIn("verify_cmds", p_follow_edit)
        self.assertEqual(
            prompt_hygiene.build_hygiene_prefix(readonly=True, has_verify_cmd=False, engine="codex", is_followup=True),
            "",
        )

        # 4. compact.py Flash secondary distillation: skipped on exit_code=0 or short generic log, verified on >1200-char generic failure, fallback on hallucinated excerpt
        short_log = "line one boot\nRuntimeError: widget_cache exploded at key=42\ndone\n"
        sample_log = short_log + ("diagnostic context line for threshold\n" * 35)
        ok_res = compact.compact_command_output(sample_log, "", exit_code=0, enable_flash_distill=True)
        self.assertFalse(ok_res["flash_distilled"])
        self.assertEqual(ok_res["flash_status"], "skipped_success")

        fake_cfg = {"provider": "openai", "baseUrl": "https://example.invalid/v1", "apiKey": "k", "model": "qwen3.8-flash", "timeoutSeconds": 12.0}
        with (
            patch.object(ai_reviewer, "is_flash_model_ready", return_value=(True, fake_cfg, "")),
            patch.object(ai_reviewer, "_call_llm") as short_llm,
        ):
            short_res = compact.compact_command_output(short_log, "", exit_code=2, enable_flash_distill=True)
            self.assertFalse(short_res["flash_distilled"])
            self.assertEqual(short_res["flash_status"], "skipped_below_threshold")
            short_llm.assert_not_called()
        good_json = json.dumps({
            "root_cause": "widget_cache crashed on key 42",
            "failures": [{"line": 2, "excerpt": "RuntimeError: widget_cache exploded at key=42", "category": "runtime"}],
            "next_check": "Inspect widget_cache lookup for key=42",
        })
        with (
            patch.object(ai_reviewer, "is_flash_model_ready", return_value=(True, fake_cfg, "")),
            patch.object(ai_reviewer, "_call_llm", return_value=good_json) as mock_llm,
        ):
            dist = compact.compact_command_output(sample_log, "", exit_code=2, enable_flash_distill=True)
            self.assertTrue(dist["flash_distilled"])
            self.assertEqual(dist["flash_status"], "ok")
            self.assertIn("host exit_code=2", dist["summary"])
            self.assertIn("L2 [runtime]: RuntimeError: widget_cache exploded at key=42", dist["summary"])
            # Timeout must allow >= 30.0s (no 5s hard cap) and no max_tokens truncation cap
            self.assertGreaterEqual(mock_llm.call_args.args[0]["timeoutSeconds"], 30.0)
            self.assertIsNone(mock_llm.call_args.kwargs.get("max_tokens"))

        hallucinated_json = json.dumps({
            "root_cause": "invented failure",
            "failures": [{"line": 2, "excerpt": "THIS STRING DOES NOT EXIST IN LOG", "category": "runtime"}],
            "next_check": "none",
        })
        with (
            patch.object(ai_reviewer, "is_flash_model_ready", return_value=(True, fake_cfg, "")),
            patch.object(ai_reviewer, "_call_llm", return_value=hallucinated_json),
        ):
            fb = compact.compact_command_output(sample_log, "", exit_code=2, enable_flash_distill=True)
            self.assertFalse(fb["flash_distilled"])
            self.assertEqual(fb["flash_status"], "verification_failed")
            self.assertIn("RuntimeError: widget_cache exploded", fb["summary"])

    def test_audit_batch1_redaction_hub_compact_projection_and_pipeline(self):
        import asyncio
        import io
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from mcp import types

        from gemini_bridge.command_runtime import Job
        from gemini_bridge.gembridge_ext import ai_reviewer, compact, config, hub_bridge, model_result
        from gemini_bridge.gembridge_ext.multi_engine.manager import MultiEngineManager, expand_digest
        from gemini_bridge.gembridge_ext.raw_log import RawLog
        from gemini_bridge.permission_engine import Permissions
        from gemini_bridge.permission_scope import Scope, preview

        # 1. Expanded redact_secrets patterns + unified _call_llm outbound redaction
        raw_secrets = (
            "Authorization: Bearer super_secret_bearer_token_12345\n"
            "url=https://demo.trycloudflare.com/mcp/AbCdEf1234567890_secret\n"
            "gh=gho_1234567890abcdefghij12345 pat=github_pat_11ABCDEF0123456789_abcdefghijklmnop\n"
            "aws=AKIAIOSFODNN7EXAMPLE slack=xoxb-1234567890-abcdefghij\n"
            "groq=gsk_1234567890abcdefghijklmn anth=sk-ant-api03-1234567890abcdefgh\n"
            "jwt=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c\n"
            "api_key=\"my_custom_api_secret_999\" password=my_password_value_12345 token: tok_secret_value_12345"
        )
        redacted = config.redact_secrets(raw_secrets)
        self.assertIn("Bearer [REDACTED]", redacted)
        self.assertIn("/mcp/[REDACTED]", redacted)
        self.assertIn('api_key="[REDACTED]"', redacted)
        self.assertIn("password=[REDACTED]", redacted)
        self.assertIn("token: [REDACTED]", redacted)
        for leaked in (
            "super_secret_bearer_token_12345",
            "AbCdEf1234567890_secret",
            "gho_1234567890abcdefghij12345",
            "github_pat_11ABCDEF0123456789_abcdefghijklmnop",
            "AKIAIOSFODNN7EXAMPLE",
            "xoxb-1234567890-abcdefghij",
            "gsk_1234567890abcdefghijklmn",
            "sk-ant-api03-1234567890abcdefgh",
            "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c",
            "my_custom_api_secret_999",
            "my_password_value_12345",
            "tok_secret_value_12345",
        ):
            self.assertNotIn(leaked, redacted)

        captured_bodies: list[str] = []

        class _FakeHttpResp:
            def __init__(self, body: dict):
                self._raw = json.dumps(body).encode("utf-8")

            def read(self, _n: int = -1) -> bytes:
                return self._raw

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(req, timeout=0):
            body_text = req.data.decode("utf-8")
            captured_bodies.append(body_text)
            return _FakeHttpResp({
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "ok": True,
                            "pong": "ready",
                            "risk": "medium",
                            "consistent": True,
                            "summary": "ok",
                            "reason": "checked",
                            "root_cause": "auth failed",
                            "failures": [{"line": 1, "excerpt": "RuntimeError: failed", "category": "runtime"}],
                            "next_check": "check config",
                        })
                    }
                }]
            })

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            proj = Path(tmp) / "proj"
            state.mkdir()
            proj.mkdir()
            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                self.assertTrue(ai_reviewer.test_review_connection(state, {
                    "provider": "openai",
                    "baseUrl": "https://example.invalid/v1",
                    "model": "qwen3.8-flash",
                    "apiKey": "sk-reviewerkey1234567890",
                })["verified"])
                captured_bodies.clear()

                # Outbound path A: review_action
                ai_reviewer.review_action(
                    state,
                    action="apply_patch",
                    project="demo",
                    targets=["src/app.py"],
                    args={"new_text": "TOKEN = 'gho_1234567890abcdefghij12345'"},
                    diff="+API_KEY=sk-ant-api03-1234567890abcdefgh\n",
                )
                # Outbound path B: compact._distill_failure_with_flash
                fail_log = (
                    "RuntimeError: failed with AKIAIOSFODNN7EXAMPLE and /mcp/SecretRouteToken12345\n"
                    + ("trace padding line\n" * 80)
                )
                compact.compact_command_output(
                    fail_log, "", exit_code=1, enable_flash_distill=True, state_directory=state,
                )
                # Outbound path C: MultiEngineManager HUD summary/title
                mgr = MultiEngineManager(state)
                asyncio.run(mgr._generate_hud_text(
                    "请检查 github_pat_11ABCDEF0123456789_abcdefghijklmnop " + ("背景描述" * 120),
                    "Summarize.",
                    feature="hudChatSummary",
                ))
                self.assertEqual(len(captured_bodies), 3)
                joined_outbound = "\n".join(captured_bodies)
                for secret_piece in (
                    "gho_1234567890abcdefghij12345",
                    "sk-ant-api03-1234567890abcdefgh",
                    "AKIAIOSFODNN7EXAMPLE",
                    "SecretRouteToken12345",
                    "github_pat_11ABCDEF0123456789_abcdefghijklmnop",
                ):
                    self.assertNotIn(secret_piece, joined_outbound)

            # 2. hub.import signature fix + mcp_hub_call disables unwired >40s auto-async promotion
            src_cfg = proj / ".mcp.json"
            src_cfg.write_text(json.dumps({
                "mcpServers": {
                    "demo-srv": {"command": "node", "args": ["server.js"]},
                }
            }), encoding="utf-8")
            with patch(
                "gemini_bridge.gembridge_ext.mcp_hub._candidate_discovery_sources",
                return_value=[("workspace", src_cfg)],
            ):
                imp = handle_native_op(
                    "hub.import",
                    {"sourcePath": str(src_cfg), "serverNames": ["demo-srv"], "mode": "catalog"},
                    state,
                )
                self.assertTrue(imp["result"]["ok"])
                self.assertEqual(imp["result"]["imported_names"], ["demo-srv"])
                self.assertEqual(imp["status"]["servers"][0]["mode"], "catalog")

            tools: dict[str, Any] = {}
            ctx = SimpleNamespace(
                mcp=SimpleNamespace(tool=lambda **_kw: lambda fn: tools.setdefault(fn.__name__, fn)),
                projects=SimpleNamespace(
                    select=lambda project=None, worktree=None: ("demo", {"root": str(proj)}, proj),
                    config={"projects": {"demo": {"root": str(proj)}}},
                    path=lambda root, rel: (Path(root) / rel).resolve(),
                ),
                metadata=[],
                capabilities={},
                shutdown=[],
                register_tools=lambda *_a, **_kw: None,
            )
            hub_bridge._HUB_CACHE.pop(str(state.resolve()), None)
            hub_bridge.register_extensions(ctx, state)
            hub_inst = hub_bridge.get_hub(state)
            self.assertGreaterEqual(hub_inst.sync_grace_sec, 600.0)
            hub_inst.call_timeout_sec = 0.5
            hub_inst.sync_grace_sec = 0.05  # Simulate stale low grace; mcp_hub_call must raise it >= timeout

            async def fake_ensure_started(name, *, acquire_call=False, **_kw):
                rt = SimpleNamespace(process=None, tools=[], active_calls=1 if acquire_call else 0)
                return rt, {}, False

            async def slow_send_rpc(_rt, _method, _params, *, timeout_sec):
                await asyncio.sleep(0.12)
                return {"result": {"content": [{"type": "text", "text": "sync_completed_ok"}], "isError": False}}

            with (
                patch.object(hub_inst, "_ensure_started", side_effect=fake_ensure_started),
                patch.object(hub_inst, "_send_rpc", side_effect=slow_send_rpc),
            ):
                hub_res = asyncio.run(tools["mcp_hub_call"]("demo-srv", "ping", {}))
            self.assertFalse(hub_res.get("isError"))
            self.assertNotIn("promoted_to_async", json.dumps(hub_res))
            self.assertIn("sync_completed_ok", hub_res["content"][0]["text"])

            # 3. Job.result compaction strips duplicate raw tails and wires spill_info into flashLogDistill
            config.save_token_policy(state, {"enabled": True, "flashLogDistill": True, "commandAutoCompact": True})
            pytest_fail_out = (
                "=== test session starts ===\n"
                + ("tests/test_suite.py ........\n" * 320)
                + "FAILED tests/test_suite.py::test_target - AssertionError: expected 42\n"
                + "E   assert 0 == 42\n"
                + "========== 1 failed, 320 passed in 1.20s ==========\n"
            ).encode("utf-8")
            done_ev = asyncio.Event()
            done_ev.set()
            cmd_job = Job(
                id="job_cmd_1",
                cid="cid1",
                project="demo",
                cwd=proj,
                proc=SimpleNamespace(returncode=1),
                stdout=bytearray(pytest_fail_out),
                stderr=bytearray(b"stderr warning line\n"),
                done=done_ev,
                finished=10.0,
                started=9.0,
                command="pytest",
                log=RawLog(state / "cmd_logs"),
            )
            flash_json = json.dumps({
                "root_cause": "test_target assertion failed",
                "failures": [{"line": 323, "excerpt": "E   assert 0 == 42", "category": "assertion"}],
                "next_check": "Fix return value to 42",
            })
            with patch.object(ai_reviewer, "_call_llm", return_value=flash_json):
                cmd_res = cmd_job.result(compact=False)
            self.assertIsNotNone(cmd_res.full_log_path)
            self.assertTrue(Path(cmd_res.full_log_path).is_file())
            self.assertEqual(cmd_res.stdout_tail, "")
            self.assertEqual(cmd_res.stderr_tail, "")
            self.assertIsNotNone(cmd_res.compacted)
            self.assertTrue(cmd_res.compacted.get("auto_compacted"))
            self.assertTrue(cmd_res.compacted["flash_distilled"])
            self.assertIn(cmd_res.full_log_path, cmd_res.compacted["summary"])

            # 4. agent_job_status model projection + COMPACT_TOOLS + attach_notes multi-block compact_response
            me_mgr = hub_bridge.get_multi_engine_manager(state)
            jid = "me_1700000099999_slim01"
            me_mgr._jobs[jid] = {
                "jobId": jid,
                "engine": "codex",
                "model": "gpt-5.4",
                "effort": "high",
                "readonly": False,
                "projectId": "demo",
                "status": "running",
                "badge": "Codex · gpt-5.4 · high",
                "threadId": "thread-slim",
                "progress": "[Codex] Running",
                "liveText": "streaming partial thought",
                "promptPreview": "P" * 16000,
                "promptUiSummary": "提问短摘要",
                "promptUiSummaryModel": "small",
                "promptUiSummaryStatus": "ready",
                "uiSummary": "回复短摘要",
                "uiSummaryModel": "small",
                "uiSummaryStatus": "ready",
                "uiTitle": "卡片标题",
                "uiTitleModel": "small",
                "uiTitleStatus": "ready",
                "cumulativeTokenUsage": {"totalTokens": 999999},
                "stderrTail": ["internal stderr"],
                "changedFiles": ["a.py"],
                "checkpointId": "cp_123",
                "fullLogPath": str(state / "me.log"),
                "digest": "",
            }
            running_poll = asyncio.run(tools["agent_job_status"](job_id=jid))["job"]
            self.assertEqual(running_poll["liveText"], "streaming partial thought")
            for forbidden in (
                "promptPreview", "promptUiSummary", "promptUiSummaryModel", "promptUiSummaryStatus",
                "uiSummary", "uiSummaryModel", "uiSummaryStatus", "uiTitle", "uiTitleModel",
                "uiTitleStatus", "cumulativeTokenUsage", "stderrTail",
            ):
                self.assertNotIn(forbidden, running_poll)
            # Desktop UI internal access still sees full fields
            self.assertEqual(len(me_mgr.get_job(jid)["promptPreview"]), 16000)

            me_mgr._jobs[jid]["status"] = "completed"
            me_mgr._jobs[jid]["digest"] = me_mgr._build_l0_digest(
                job=me_mgr._jobs[jid],
                assistant_text="Completed all fixes.",
                diff_info={"changedFiles": ["a.py"], "diffSummary": "+x = 1"},
                verify_summary="OK",
            )
            done_poll = asyncio.run(tools["agent_job_status"](job_id=jid))
            self.assertNotIn("liveText", done_poll["job"])
            self.assertNotIn("promptPreview", done_poll["job"])
            list_poll = asyncio.run(tools["agent_job_status"]())["jobs"]
            self.assertNotIn("promptPreview", list_poll[0])
            self.assertNotIn("summaryPreview", list_poll[0])
            self.assertNotIn("uiTitle", list_poll[0])

            self.assertIn("agent_job_status", model_result.COMPACT_TOOLS)
            status_call_res = types.CallToolResult(
                content=[types.TextContent(type="text", text=json.dumps(done_poll, ensure_ascii=False, indent=2))],
                structuredContent=done_poll,
            )
            compacted_status = model_result.compact_response("agent_job_status", status_call_res)
            self.assertIn("digestLayout", compacted_status.structuredContent["job"])
            self.assertEqual(expand_digest(compacted_status.structuredContent["job"]), done_poll["job"]["digest"])

            # Non-dict CallToolResult with attached _owner_messages (2 content blocks) still compacts block 0
            search_raw = {"matches": [{"path": "src/same.py", "line": idx, "text": "hit"} for idx in range(12)]}
            typed_res = types.CallToolResult(
                content=[types.TextContent(type="text", text=json.dumps(search_raw, ensure_ascii=False, indent=2))],
                structuredContent=dict(search_raw),
            )
            notes = [{"id": "n1", "from": "owner", "text": "注意边界"}]
            with_notes = Permissions.attach_notes(typed_res, notes)
            self.assertEqual(len(with_notes.content), 2)
            compacted_with_notes = model_result.compact_response("search_files", with_notes)
            self.assertEqual(len(compacted_with_notes.content), 2)
            self.assertIn("rows", json.loads(compacted_with_notes.content[0].text)["matches"])
            self.assertEqual(json.loads(compacted_with_notes.content[1].text), {"_owner_messages": notes})
            self.assertEqual(compacted_with_notes.structuredContent["_owner_messages"], notes)
            self.assertIn("rows", compacted_with_notes.structuredContent["matches"])

            # 5. project_pipeline preview diff & rule_review_action real edit line sizing
            target_a = proj / "mod.py"
            target_a.write_text("alpha = 1\nbeta = 2\n", encoding="utf-8")
            pipe_args = {
                "edits": [{"path": "mod.py", "old_text": "alpha = 1", "new_text": "alpha = 99"}],
                "commands": [],
            }
            pipe_scope = Scope("demo", ("write",), [str(target_a)], "project_pipeline")
            _sig, pipe_diff = preview("project_pipeline", pipe_args, pipe_scope, lang="zh-CN")
            self.assertIsNotNone(pipe_diff)
            self.assertIn("-alpha = 1", pipe_diff)
            self.assertIn("+alpha = 99", pipe_diff)

            small_rev = ai_reviewer.rule_review_action(
                action="project_pipeline", project="demo", targets=[str(target_a)], diff="", args=pipe_args,
            )
            self.assertEqual(small_rev["risk"], "low")
            self.assertNotIn("0 行", small_rev["reason"])

            med_edits = {"edits": [{"path": "mod.py", "old_text": "a\n" * 90, "new_text": "b\n" * 90}], "commands": []}
            med_rev = ai_reviewer.rule_review_action(
                action="project_pipeline", project="demo", targets=[str(target_a)], diff="", args=med_edits,
            )
            self.assertEqual(med_rev["risk"], "medium")

            high_edits = {"edits": [{"path": "mod.py", "old_text": "a\n" * 220, "new_text": "b\n" * 220}], "commands": []}
            high_rev = ai_reviewer.rule_review_action(
                action="project_pipeline", project="demo", targets=[str(target_a)], diff="", args=high_edits,
            )
            self.assertEqual(high_rev["risk"], "high")

            high_with_cmd = ai_reviewer.rule_review_action(
                action="project_pipeline",
                project="demo",
                targets=[str(target_a)],
                diff="",
                args={**high_edits, "commands": ["pytest"]},
            )
            self.assertEqual(high_with_cmd["risk"], "high")

    def test_audit_batch2_and_batch3_sqlite_watcher_hud_retry_and_process_cleanup(self):
        import asyncio
        from contextlib import closing
        import sqlite3
        import sys
        import time
        from types import SimpleNamespace
        from unittest.mock import patch
        from gemini_bridge.control_store import Store
        from gemini_bridge.desktop_ui import ApprovalWatcher, StateBroadcastCoalescer
        from gemini_bridge.gembridge_ext import hub_bridge
        from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups
        from gemini_bridge.gembridge_ext.power_pack import project_pipeline_impl
        from gemini_bridge.owner_auth import OwnerAuth

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            proj = root / "proj"
            state.mkdir()
            proj.mkdir()
            (state / "runtime.json").write_text(json.dumps({"nonce": "batch23-nonce"}), encoding="utf-8")

            # 1. SQLite WAL + deduplicated schema init + pure reads without BEGIN IMMEDIATE write locks
            ctrl_path = state / "control.sqlite3"
            store = Store(ctrl_path, note_instance="host")
            store.sync_links("host", {"owner": "Gemini · local"})
            store.register_catalog("host", {"projects": {"demo": {"root": str(proj)}}, "plugins": []}, {"owner": "Gemini · local"})

            with closing(sqlite3.connect(ctrl_path)) as check_conn:
                mode = str(check_conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
            self.assertEqual(mode, "wal")

            with patch.object(Store, "migrate_notes", wraps=store.migrate_notes) as mig_spy:
                _store2 = Store(ctrl_path, note_instance="host")
                self.assertEqual(mig_spy.call_count, 0)

            auth_path = state / "auth.sqlite3"
            auth = OwnerAuth(auth_path, "http://127.0.0.1:47645", "local")
            with closing(sqlite3.connect(auth_path)) as check_auth_conn:
                auth_mode = str(check_auth_conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
            self.assertEqual(auth_mode, "wal")
            _auth2 = OwnerAuth(auth_path, "http://127.0.0.1:47645", "local")

            # Hold active BEGIN IMMEDIATE write locks and prove read methods do not contend for write locks
            writer = sqlite3.connect(ctrl_path, timeout=0.2)
            auth_writer = sqlite3.connect(auth_path, timeout=0.2)
            try:
                writer.execute("BEGIN IMMEDIATE")
                writer.execute(
                    "INSERT INTO activity(aid,cid,project,action,status,created,summary) VALUES (?,?,?,?,?,?,?)",
                    (None, "owner", "demo", "read_file", "succeeded", time.time(), "uncommitted write"),
                )
                auth_writer.execute("BEGIN IMMEDIATE")
                t_read = time.monotonic()
                dash = store.dashboard("host")
                apprs = store.approvals()
                cat = store.catalog("host")
                sessions = store.list_chat_sessions("host")
                self.assertIsNone(store.check_chat_ticket("owner", None))
                conns = auth.connections()
                self.assertIsNone(asyncio.run(auth.get_client("missing-client")))
                self.assertLess(time.monotonic() - t_read, 1.0)
                self.assertIn("activeCalls", dash)
                self.assertEqual(apprs["items"], [])
                self.assertIn("demo", cat["projects"])
                self.assertEqual(sessions, [])
                self.assertEqual(conns, {})
            finally:
                writer.rollback()
                writer.close()
                auth_writer.rollback()
                auth_writer.close()

            # Deleting and recreating DB at same path must re-initialize schema cleanly
            recreate_path = state / "recreate.sqlite3"
            s_first = Store(recreate_path)
            s_first.sync_links("host", {"c1": "Gemini"})
            for suffix in ("", "-wal", "-shm"):
                p = Path(str(recreate_path) + suffix)
                if p.exists():
                    p.unlink()
            s_second = Store(recreate_path)
            self.assertEqual(s_second.dashboard("host")["connections"], [])

            # 2. ApprovalWatcher lightweight scalar watermark + StateBroadcastCoalescer visibility & non-blocking
            events: list[dict] = []
            watcher = ApprovalWatcher(
                state,
                on_new_pending=lambda _ids: None,
                on_all_cleared=lambda: None,
                on_state_change=events.append,
            )
            watcher.poll_once()
            self.assertEqual(events, [])
            store.record_engine_usage({
                "jobId": "me_1700000088888_abcd12",
                "engine": "codex",
                "model": "gpt-5.4",
                "effort": "high",
                "readonly": False,
                "projectId": "demo",
                "status": "completed",
                "promptPreview": "Q" * 16000,
                "summaryPreview": "A" * 24000,
                "startedTs": 1700000088.0,
                "finishedTs": 1700000090.0,
            })
            watcher.poll_once()
            self.assertEqual(events[-1], {"reason": "quota", "engine": "codex"})
            # Ensure no heavy text strings are stored inside watcher._last_state_sig
            self.assertTrue(all(not isinstance(part, str) for part in (watcher._last_state_sig or ())))

            self.assertTrue(store.update_engine_usage_title("me_1700000088888_abcd12", "旧五字标题", "small", "ready"))
            watcher.poll_once()
            self.assertEqual(events[-1], {"reason": "state"})
            # Same-length title edit with unchanged status must still trigger state change via state_meta watermark
            self.assertTrue(store.update_engine_usage_title("me_1700000088888_abcd12", "新五字标题", "small", "ready"))
            watcher.poll_once()
            self.assertEqual(events[-1], {"reason": "state"})

            runtime_key = store.engine_live_runtime_key()
            store.publish_engine_prompt_summary(
                {
                    "jobId": "me_1700000099999_live01",
                    "promptUiSummary": "实时提问摘要",
                    "promptUiSummaryModel": "small",
                    "promptUiSummaryStatus": "ready",
                },
                runtime_key,
            )
            watcher.poll_once()
            self.assertEqual(len(events), 4)

            eval_calls: list[tuple[str, str]] = []
            done_push = threading.Event()

            def make_win(name: str, delay: float = 0.0):
                def _eval(js: str):
                    if delay:
                        time.sleep(delay)
                    eval_calls.append((name, js))
                    if name == "archive":
                        done_push.set()
                return SimpleNamespace(evaluate_js=_eval)

            main_w = make_win("main", delay=0.12)
            detail_hidden_w = make_win("detail_hidden")
            archive_w = make_win("archive")
            detail_holder = {"window": detail_hidden_w, "visible": False}
            archive_holder = {"window": archive_w, "visible": True}

            def _targets():
                out = [main_w]
                if detail_holder["visible"]:
                    out.append(detail_holder["window"])
                if archive_holder["visible"]:
                    out.append(archive_holder["window"])
                return out

            coalescer = StateBroadcastCoalescer(_targets)
            try:
                t_sub = time.monotonic()
                coalescer.submit({"reason": "quota", "engine": "codex"})
                coalescer.submit({"reason": "state"})
                submit_elapsed = time.monotonic() - t_sub
                self.assertLess(submit_elapsed, 0.05)
                self.assertTrue(done_push.wait(timeout=2.0))
            finally:
                coalescer.stop()
            pushed_names = [name for name, _ in eval_calls]
            self.assertIn("main", pushed_names)
            self.assertIn("archive", pushed_names)
            self.assertNotIn("detail_hidden", pushed_names)
            self.assertTrue(any('"reason": "quota"' in js and "__gbRefreshArchive" in js for _, js in eval_calls))

            # 3. HUD batch & ops.groups omit 16KB/24KB heavy previews while ops.detail retains them
            with store.tx() as db:
                store.event(
                    db, None, "owner", "demo", "agent_delegate", "succeeded",
                    "Codex 改码 me_1700000088888_abcd12",
                    chat_id="chat-b23", chat_title="性能优化", turn_id="turn-b23-1", turn_prompt="优化 HUD 载荷",
                )
            with patch("gemini_bridge.native_host.health", return_value=("host", False)):
                batch_data = hub_bridge.handle_native_op("hud.batch", {"lang": "zh-CN"}, state)
                list_card = batch_data["ops"]["items"][0]
                list_step = list_card["steps"][0]
                self.assertNotIn("promptPreview", list_step)
                self.assertNotIn("responsePreview", list_step)

                detail_data = hub_bridge.handle_native_op("ops.detail", {"groupId": list_card["id"], "lang": "zh-CN"}, state)
            detail_step = detail_data["card"]["steps"][0]
            self.assertEqual(len(detail_step["promptPreview"]), 16000)
            self.assertEqual(len(detail_step["responsePreview"]), 24000)

            # 4. Card status retry recovery + failed card checkpoint files retained in _hud_ai_turns
            retry_grouped = build_ops_groups(
                [],
                [
                    {
                        "id": "101", "action": "apply_patch", "status": "failed", "projectId": "demo",
                        "connectionId": "owner", "chatId": "c1", "turnId": "t_retry", "turnPrompt": "修复行号偏移",
                        "summary": "修改文件 · E:\\proj\\foo.py", "createdAt": "2026-12-13T10:00:01Z",
                    },
                    {
                        "id": "102", "action": "apply_patch", "status": "succeeded", "projectId": "demo",
                        "connectionId": "owner", "chatId": "c1", "turnId": "t_retry", "turnPrompt": "修复行号偏移",
                        "summary": "修改文件 · E:\\proj\\foo.py", "createdAt": "2026-12-13T10:00:03Z",
                    },
                ],
            )
            retry_card = retry_grouped["items"][0]
            self.assertFalse(retry_card["hasError"])
            self.assertTrue(retry_card.get("recoveredError"))
            self.assertEqual(retry_card["status"], "completed")

            cp_file = proj / "landed_before_fail.py"
            cp_file.write_text("v = 1\n", encoding="utf-8")
            cp_store = CheckpointStore(state / "checkpoints")
            cp_id = cp_store.capture(
                [cp_file], action="apply_patch", project="demo", chat_id="chat-partial", turn_id="t_partial_fail",
            )
            self.assertIsNotNone(cp_id)
            cp_file.write_text("v = 2\n", encoding="utf-8")

            with store.tx() as db:
                store.event(
                    db, None, "owner", "demo", "apply_patch", "succeeded",
                    f"修改文件 · {cp_file}",
                    chat_id="chat-partial", chat_title="部分失败测试", turn_id="t_partial_fail", turn_prompt="修改并跑单测",
                )
                store.event(
                    db, None, "owner", "demo", "run_command", "failed",
                    f"pytest · {proj}",
                    chat_id="chat-partial", chat_title="部分失败测试", turn_id="t_partial_fail", turn_prompt="修改并跑单测",
                )
            with patch("gemini_bridge.native_host.health", return_value=("host", False)):
                all_cards, by_job, links = hub_bridge._hud_ai_cards(state, "zh-CN")
            ai_cards = [c for c in all_cards if c.get("turnId") == "t_partial_fail"]
            self.assertEqual(ai_cards[0]["status"], "failed")
            evidence_blocks, _ = hub_bridge._hud_ai_turns(ai_cards, by_job, links, scope="card")
            self.assertIn("landed_before_fail.py", "\n".join(evidence_blocks))

            # 5. project_pipeline_impl timeout terminates child process tree cleanly via powershell_job
            pid_marker = proj / "orphan_pid.txt"
            spawner = proj / "spawn_child.py"
            spawner.write_text(
                "import pathlib, subprocess, sys, time\n"
                "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(45)'])\n"
                "pathlib.Path('orphan_pid.txt').write_text(str(p.pid), encoding='utf-8')\n"
                "time.sleep(30)\n",
                encoding="utf-8",
            )
            t_pipe = time.monotonic()
            pipe_res = project_pipeline_impl(
                root=proj,
                project_id="demo",
                cp_store=cp_store,
                task_store=None,
                edits=[],
                commands=[{"command": "python spawn_child.py", "timeout_seconds": 3}],
            )
            pipe_elapsed = time.monotonic() - t_pipe
            self.assertLess(pipe_elapsed, 12.0)
            self.assertFalse(pipe_res["ok"])
            self.assertTrue(pipe_res["commands"][0]["timed_out"])
            self.assertTrue(pid_marker.is_file(), "spawn_child.py did not start grandchild process")
            child_pid = int(pid_marker.read_text(encoding="utf-8").strip())
            time.sleep(0.25)
            if sys.platform == "win32":
                import ctypes
                PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
                STILL_ACTIVE = 259
                h_proc = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, child_pid)
                alive = False
                if h_proc:
                    try:
                        code = ctypes.c_ulong(0)
                        if ctypes.windll.kernel32.GetExitCodeProcess(h_proc, ctypes.byref(code)):
                            alive = int(code.value) == STILL_ACTIVE
                    finally:
                        ctypes.windll.kernel32.CloseHandle(h_proc)
                self.assertFalse(alive, f"Grandchild process {child_pid} leaked after pipeline timeout")

    def test_gemini_web_ops_binding_changed_files_and_async_hud_summary(self):
        import asyncio
        from datetime import datetime, timezone
        from unittest.mock import patch
        from gemini_bridge.control_store import Store
        from gemini_bridge.gembridge_ext import ai_reviewer, config, hub_bridge
        from gemini_bridge.gembridge_ext.multi_engine import manager
        from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups

        # 1. ops_groups binds gemini_web root + poll to gwb_* usage record, folds subSteps,
        #    and extracts changedFiles from all 6 file-mutating tool actions.
        t0 = 1765632000.0
        iso = lambda dt: datetime.fromtimestamp(t0 + dt, timezone.utc).isoformat()
        usage = [
            {
                "jobId": "gwb_20261213_01",
                "startedTs": t0,
                "finishedTs": t0 + 48.0,
                "durationMs": 48000,
                "projectId": "demo",
                "engine": "gemini_web",
                "model": "4 Neon",
                "effort": "high",
                "readonly": True,
                "status": "completed",
                "threadId": "subchat_99",
                "promptPreview": "请排查 ops_groups 绑定问题并修复",
                "summaryPreview": "已定位并修复 _match_engine_usage 过滤条件，补充 changedFiles 采集。",
                "uiSummary": "已修复绑定并补充改动文件展示。",
                "uiSummaryModel": "qwen3.8-flash",
                "uiSummaryStatus": "ready",
                "promptUiSummary": "排查并修复 gemini_web 气泡绑定。",
                "promptUiSummaryModel": "qwen3.8-flash",
                "promptUiSummaryStatus": "ready",
            }
        ]
        acts = [
            {
                "id": "1",
                "action": "mcp_hub_call",
                "projectId": "demo",
                "connectionId": "c1",
                "status": "succeeded",
                "startedAt": iso(1),
                "createdAt": iso(2),
                "summary": "分身派发 [4 Neon] @Gemini Bridge：请排查 ops_groups 绑定问题",
                "chatId": "main_chat",
                "turnId": "main_turn_1",
                "turnPrompt": "修复 gemini_web 气泡",
            },
            # Sub-agent steps executed in threadId="subchat_99"
            {
                "id": "2",
                "action": "read_lines",
                "projectId": "demo",
                "connectionId": "c1",
                "status": "succeeded",
                "createdAt": iso(8),
                "summary": "按行读取代码 · E:\\proj\\backend\\ops_groups.py",
                "chatId": "subchat_99",
                "turnId": "sub_turn_1",
            },
            {
                "id": "3",
                "action": "apply_patch",
                "projectId": "demo",
                "connectionId": "c1",
                "status": "succeeded",
                "createdAt": iso(14),
                "summary": "精准修改项目文件。 · E:\\proj\\backend\\ops_groups.py · 成功",
                "chatId": "subchat_99",
                "turnId": "sub_turn_1",
            },
            {
                "id": "4",
                "action": "patch_project_files",
                "projectId": "demo",
                "connectionId": "c1",
                "status": "succeeded",
                "createdAt": iso(18),
                "summary": "批量修改 2 个文件。 · E:\\proj\\backend\\ops_groups.py, E:\\proj\\desktop_ui_v2\\ops_chat.js",
                "chatId": "subchat_99",
                "turnId": "sub_turn_1",
            },
            {
                "id": "5",
                "action": "write_file",
                "projectId": "demo",
                "connectionId": "c1",
                "status": "succeeded",
                "createdAt": iso(22),
                "summary": "写入 120 个utf8字符，允许覆盖=是。 · E:\\proj\\docs\\note.md",
                "chatId": "subchat_99",
                "turnId": "sub_turn_1",
            },
            {
                "id": "6",
                "action": "write_project_files",
                "projectId": "demo",
                "connectionId": "c1",
                "status": "succeeded",
                "createdAt": iso(25),
                "summary": "批量写入 2 个文件。 · E:\\proj\\a.txt, E:\\proj\\b.txt",
                "chatId": "subchat_99",
                "turnId": "sub_turn_1",
            },
            {
                "id": "7",
                "action": "delete_file",
                "projectId": "demo",
                "connectionId": "c1",
                "status": "succeeded",
                "createdAt": iso(28),
                "summary": "预览将文件移入回收站。 · E:\\proj\\preview_only.txt",
                "chatId": "subchat_99",
                "turnId": "sub_turn_1",
            },
            {
                "id": "8",
                "action": "delete_file",
                "projectId": "demo",
                "connectionId": "c1",
                "status": "succeeded",
                "createdAt": iso(30),
                "summary": "将文件移入回收站。 · E:\\proj\\obsolete.txt",
                "chatId": "subchat_99",
                "turnId": "sub_turn_1",
            },
            {
                "id": "9",
                "action": "move_file",
                "projectId": "demo",
                "connectionId": "c1",
                "status": "succeeded",
                "createdAt": iso(33),
                "summary": "移动文件或目录。 · E:\\proj\\old_name.py, E:\\proj\\new_name.py",
                "chatId": "subchat_99",
                "turnId": "sub_turn_1",
            },
            {
                "id": "10",
                "action": "apply_patch",
                "projectId": "demo",
                "connectionId": "c1",
                "status": "failed",
                "createdAt": iso(35),
                "summary": "精准修改项目文件。 · E:\\proj\\failed_edit.py",
                "chatId": "subchat_99",
                "turnId": "sub_turn_1",
            },
            {
                "id": "11",
                "action": "mcp_hub_call",
                "projectId": "demo",
                "connectionId": "c1",
                "status": "succeeded",
                "createdAt": iso(40),
                "summary": "分身轮询进度 (gwb_20261213_01)",
                "chatId": "main_chat",
                "turnId": "main_turn_1",
            },
            {
                "id": "12",
                "action": "mcp_hub_call",
                "projectId": "demo",
                "connectionId": "c1",
                "status": "succeeded",
                "createdAt": iso(49),
                "summary": "分身轮询进度 (gwb_20261213_01)",
                "chatId": "main_chat",
                "turnId": "main_turn_1",
            },
        ]
        grouped = build_ops_groups([], acts, engine_usage=usage, limit=10)
        self.assertEqual(grouped["count"], 1)
        card = grouped["items"][0]
        self.assertEqual(card["chatId"], "main_chat")
        self.assertEqual(card["displayStepCount"], 1)
        root_step = card["steps"][0]
        self.assertEqual(root_step["jobId"], "gwb_20261213_01")
        self.assertEqual(root_step["engine"], "gemini_web")
        self.assertEqual(root_step["model"], "4 Neon")
        self.assertEqual(root_step["effort"], "high")
        self.assertEqual(root_step["durationMs"], 48000)
        self.assertEqual(root_step["promptPreview"], usage[0]["promptPreview"])
        self.assertEqual(root_step["responsePreview"], usage[0]["summaryPreview"])
        self.assertEqual(root_step["uiSummary"], usage[0]["uiSummary"])
        self.assertEqual(root_step["promptUiSummary"], usage[0]["promptUiSummary"])
        self.assertEqual(len(root_step["subSteps"]), 9)
        expected_changed = [
            "E:\\proj\\backend\\ops_groups.py",
            "E:\\proj\\desktop_ui_v2\\ops_chat.js",
            "E:\\proj\\docs\\note.md",
            "E:\\proj\\a.txt",
            "E:\\proj\\b.txt",
            "E:\\proj\\obsolete.txt",
            "E:\\proj\\old_name.py",
            "E:\\proj\\new_name.py",
        ]
        self.assertEqual(root_step["changedFiles"], expected_changed)
        # Consecutive polls for same gwb_* id fold into one poll step carrying jobRef
        poll_steps = [s for s in card["steps"] if s.get("jobRef")]
        self.assertEqual(len(poll_steps), 1)
        self.assertEqual(poll_steps[0]["pollCount"], 2)
        self.assertEqual(poll_steps[0]["jobRef"]["changedFiles"], expected_changed)
        self.assertEqual(len(poll_steps[0]["jobRef"]["subSteps"]), 9)
        # Caller's engine_usage input dict must not be mutated
        self.assertNotIn("changedFiles", usage[0])

        # 2. _record_gemini_web_usage_entry schedules async small-model summarization for prompt & terminal reply
        async def run_summary_flow(state: Path) -> None:
            mgr = manager.MultiEngineManager(state)
            store = Store(state / "control.sqlite3")
            config.save_token_policy(state, {"hudChatSummary": True, "hudCardTitle": False})
            with patch.object(ai_reviewer, "_call_llm", return_value="pong"):
                self.assertTrue(ai_reviewer.test_review_connection(
                    state, {"baseUrl": "http://localhost:11434/v1", "model": "small-flash"},
                )["verified"])

            long_prompt = "请仔细检查整个项目中的 gemini_web 气泡绑定、摘要与改动文件展示。" * 30
            long_reply = "已完成全部三项修复，并通过了前端与后端回归测试验证。" * 30
            calls = []

            def fake_llm(_cfg, system, text, *, max_tokens):
                calls.append((system, text))
                if "提问正文" in system:
                    return json.dumps({"summary": "提问摘要：修复 gemini_web 气泡三项能力。"}, ensure_ascii=False)
                return json.dumps({"summary": "回复摘要：三项修复均已落地并通过测试。"}, ensure_ascii=False)

            with patch.object(ai_reviewer, "_call_llm", side_effect=fake_llm):
                hub_bridge._record_gemini_web_usage_entry(
                    state=state,
                    project_id="demo",
                    me_mgr=mgr,
                    tool="submit_gemini_web_task",
                    raw_args={"prompt": long_prompt, "model": "4 Neon 高"},
                    res={"content": [{"type": "text", "text": json.dumps({
                        "taskId": "gwb_async_42",
                        "status": "running",
                        "url": "https://gemini.google.com/app/thread_xyz",
                    })}]},
                    started_ts=1765633000.0,
                )
                if mgr._hud_summary_workers:
                    await asyncio.gather(*list(mgr._hud_summary_workers))
                row_running, = store.list_engine_usage(job_ids={"gwb_async_42"})
                self.assertEqual(row_running["status"], "running")
                self.assertEqual(row_running["model"], "4 Neon")
                self.assertEqual(row_running["effort"], "high")
                self.assertEqual(row_running["threadId"], "thread_xyz")
                self.assertEqual(row_running["promptUiSummaryStatus"], "ready")
                self.assertEqual(row_running["promptUiSummary"], "提问摘要：修复 gemini_web 气泡三项能力。")
                self.assertEqual(row_running["uiSummaryStatus"], "")

                hub_bridge._record_gemini_web_usage_entry(
                    state=state,
                    project_id="demo",
                    me_mgr=mgr,
                    tool="poll_gemini_web_task",
                    raw_args={"task_id": "gwb_async_42"},
                    res={"content": [{"type": "text", "text": (
                        "[Gemini Web | taskId=gwb_async_42 | status=done | model=4 Neon 高 | "
                        f"url=https://gemini.google.com/app/thread_xyz]\n{long_reply}"
                    )}]},
                    started_ts=1765633040.0,
                )
                if mgr._hud_summary_workers:
                    await asyncio.gather(*list(mgr._hud_summary_workers))
                row_done, = store.list_engine_usage(job_ids={"gwb_async_42"})
                self.assertEqual(row_done["status"], "completed")
                self.assertEqual(row_done["promptUiSummaryStatus"], "ready")
                self.assertEqual(row_done["uiSummaryStatus"], "ready")
                self.assertEqual(row_done["uiSummary"], "回复摘要：三项修复均已落地并通过测试。")
                self.assertEqual(row_done["uiSummaryModel"], "small-flash")
                self.assertEqual(len(calls), 2)

                # Subsequent file download must not downgrade status or re-trigger summarization
                hub_bridge._record_gemini_web_usage_entry(
                    state=state,
                    project_id="demo",
                    me_mgr=mgr,
                    tool="download_gemini_web_files",
                    raw_args={"task_id": "gwb_async_42"},
                    res={"content": [{"type": "text", "text": json.dumps({"ok": True, "files": []})}]},
                    started_ts=1765633050.0,
                )
                if mgr._hud_summary_workers:
                    await asyncio.gather(*list(mgr._hud_summary_workers))
                row_after, = store.list_engine_usage(job_ids={"gwb_async_42"})
                self.assertEqual(row_after["status"], "completed")
                self.assertEqual(len(calls), 2)
            await mgr.close()

        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(run_summary_flow(Path(tmp)))

    def test_gemini_web_usage_timeout_needs_human_and_nul_preview_cleanup(self) -> None:
        from gemini_bridge.control_store import Store
        from gemini_bridge.gembridge_ext import hub_bridge

        self.assertEqual(hub_bridge._clean_gemini_web_preview("\x000"), "")
        self.assertEqual(hub_bridge._clean_gemini_web_preview("正文内容\x002"), "正文内容")
        self.assertEqual(hub_bridge._clean_gemini_web_preview("a\x00b\x001 "), "ab")

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            store = Store(state / "control.sqlite3")

            # 1. ok=False + status=timeout + "\x000" partialPreview -> interrupted & falls back to message
            hub_bridge._record_gemini_web_usage_entry(
                state=state,
                project_id="demo",
                me_mgr=None,
                tool="poll_gemini_web_task",
                raw_args={"task_id": "gwb_timeout_1"},
                res={"content": [{"type": "text", "text": json.dumps({
                    "ok": False,
                    "taskId": "gwb_timeout_1",
                    "status": "timeout",
                    "partialPreview": "\x000",
                    "message": "Timed out after 180s",
                })}]},
                started_ts=1765634000.0,
            )
            row_to, = store.list_engine_usage(job_ids={"gwb_timeout_1"})
            self.assertEqual(row_to["status"], "interrupted")
            self.assertEqual(row_to["summaryPreview"], "Timed out after 180s")

            # 2. partialPreview with trailing "\x002" keeps clean text only
            hub_bridge._record_gemini_web_usage_entry(
                state=state,
                project_id="demo",
                me_mgr=None,
                tool="poll_gemini_web_task",
                raw_args={"task_id": "gwb_timeout_2"},
                res={"content": [{"type": "text", "text": json.dumps({
                    "ok": False,
                    "taskId": "gwb_timeout_2",
                    "status": "timeout",
                    "partialPreview": "已完成前两步分析\x002",
                    "message": "Timed out",
                })}]},
                started_ts=1765634010.0,
            )
            row_to2, = store.list_engine_usage(job_ids={"gwb_timeout_2"})
            self.assertEqual(row_to2["status"], "interrupted")
            self.assertEqual(row_to2["summaryPreview"], "已完成前两步分析")

            # 3. needs_human & needs_login map to interrupted
            for jid, raw_st, msg in (
                ("gwb_human_1", "needs_human", "等待网页端确认弹窗"),
                ("gwb_login_1", "needs_login", "请先登录 Gemini"),
            ):
                hub_bridge._record_gemini_web_usage_entry(
                    state=state,
                    project_id="demo",
                    me_mgr=None,
                    tool="poll_gemini_web_task",
                    raw_args={"task_id": jid},
                    res={"isError": True, "content": [{"type": "text", "text": json.dumps({
                        "ok": False,
                        "taskId": jid,
                        "status": raw_st,
                        "message": msg,
                    })}]},
                    started_ts=1765634020.0,
                )
                row_h, = store.list_engine_usage(job_ids={jid})
                self.assertEqual(row_h["status"], "interrupted")
                self.assertEqual(row_h["summaryPreview"], msg)

            # 4. Polluted historical summaryPreview ("\x000") is cleaned on subsequent poll
            store.record_engine_usage({
                "jobId": "gwb_legacy_nul",
                "startedTs": 1765634030.0,
                "finishedTs": 1765634035.0,
                "projectId": "demo",
                "engine": "gemini_web",
                "model": "4 Neon",
                "status": "running",
                "summaryPreview": "\x000",
            })
            hub_bridge._record_gemini_web_usage_entry(
                state=state,
                project_id="demo",
                me_mgr=None,
                tool="poll_gemini_web_task",
                raw_args={"task_id": "gwb_legacy_nul"},
                res={"content": [{"type": "text", "text": json.dumps({
                    "ok": False,
                    "taskId": "gwb_legacy_nul",
                    "status": "timeout",
                    "partialPreview": "\x000",
                    "message": "超时已中止",
                })}]},
                started_ts=1765634040.0,
            )
            row_leg, = store.list_engine_usage(job_ids={"gwb_legacy_nul"})
            self.assertEqual(row_leg["status"], "interrupted")
            self.assertEqual(row_leg["summaryPreview"], "超时已中止")

            # 5. Genuine error still maps to failed
            hub_bridge._record_gemini_web_usage_entry(
                state=state,
                project_id="demo",
                me_mgr=None,
                tool="poll_gemini_web_task",
                raw_args={"task_id": "gwb_fail_1"},
                res={"isError": True, "content": [{"type": "text", "text": json.dumps({
                    "ok": False,
                    "taskId": "gwb_fail_1",
                    "status": "failed",
                    "error": "browser crashed",
                })}]},
                started_ts=1765634050.0,
            )
            row_fail, = store.list_engine_usage(job_ids={"gwb_fail_1"})
            self.assertEqual(row_fail["status"], "failed")
            self.assertEqual(row_fail["summaryPreview"], "browser crashed")

    def test_allow_all_composite_command_permissions(self) -> None:
        from gemini_bridge.control_store import KEYS, Problem, Store

        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "control.sqlite3")
            instance = "inst-1"
            cid = "conn-1"
            project = "demo"
            store.sync_links(instance, {cid: "Gemini"})

            def _seed_and_enqueue(policy_data: dict | None, action: str, permissions: tuple[str, ...]) -> str:
                with store.tx() as db:
                    db.execute("DELETE FROM policies WHERE cid=? AND project=?", (cid, project))
                    db.execute("DELETE FROM approvals")
                    rev = 0
                    if policy_data is not None:
                        rev = 1
                        db.execute(
                            "INSERT INTO policies VALUES (?,?,?,?)",
                            (cid, project, rev, json.dumps(policy_data)),
                        )
                    return store.enqueue(
                        db, instance, cid, project, action, [], "impact", None, {},
                        {"permissions": list(permissions)}, rev,
                    )

            # 1. Composite ("write", "command") with both in "ask"
            base_policy = {**dict.fromkeys(KEYS, "deny"), "write": "ask", "command": "ask",
                           "connectionId": cid, "tasks": {}, "plugins": {}, "commandAllowPrefixes": []}
            aid = _seed_and_enqueue(base_policy, "project_pipeline", ("write", "command"))
            res = store.decide(aid, "allow_all", instance=instance)
            self.assertEqual(res["status"], "running")
            with store.read_snapshot() as db:
                _, saved = store.policy(db, cid, project)
            self.assertEqual(saved["write"], "allow")
            self.assertEqual(saved["command"], "allow")

            # 2. Missing "command" key in existing policy (defaults to "ask")
            no_cmd_policy = {**dict.fromkeys(KEYS, "deny"), "write": "ask",
                             "connectionId": cid, "tasks": {}, "plugins": {}}
            aid2 = _seed_and_enqueue(no_cmd_policy, "agent_delegate", ("write", "command"))
            store.decide(aid2, "allow_all", instance=instance)
            with store.read_snapshot() as db:
                _, saved2 = store.policy(db, cid, project)
            self.assertEqual(saved2["write"], "allow")
            self.assertEqual(saved2["command"], "allow")
            self.assertEqual(saved2["commandAllowPrefixes"], [])

            # 3. Empty policy (revision=0) with ("command",) e.g. agent_job_cancel
            aid3 = _seed_and_enqueue(None, "agent_job_cancel", ("command",))
            store.decide(aid3, "allow_all", instance=instance)
            with store.read_snapshot() as db:
                _, saved3 = store.policy(db, cid, project)
            self.assertEqual(saved3["command"], "allow")
            self.assertEqual(saved3["connectionId"], cid)
            self.assertTrue(KEYS <= set(saved3))

            # 4. Partial already allowed: write="allow", command="ask"
            partial_policy = {**base_policy, "write": "allow", "command": "ask"}
            aid4 = _seed_and_enqueue(partial_policy, "project_pipeline", ("write", "command"))
            store.decide(aid4, "allow_all", instance=instance)
            with store.read_snapshot() as db:
                _, saved4 = store.policy(db, cid, project)
            self.assertEqual(saved4["command"], "allow")

            # 5. Deny protection: command="deny" must raise revision_conflict
            deny_policy = {**base_policy, "write": "allow", "command": "deny"}
            aid5 = _seed_and_enqueue(deny_policy, "project_pipeline", ("write", "command"))
            with self.assertRaises(Problem) as ctx_deny:
                store.decide(aid5, "allow_all", instance=instance)
            self.assertEqual(ctx_deny.exception.code, "revision_conflict")

            # 6. allow_similar on non-run_command still rejected
            aid6 = _seed_and_enqueue(base_policy, "project_pipeline", ("write", "command"))
            with self.assertRaises(Problem) as ctx_sim:
                store.decide(aid6, "allow_similar", instance=instance)
            self.assertEqual(ctx_sim.exception.code, "invalid_decision")

    def test_project_registry_describe_auto_discovers_gemini_md(self) -> None:
        from gemini_bridge.project_registry import Projects

        with tempfile.TemporaryDirectory(dir=str(Path(__file__).resolve().parent)) as tmp:
            base = Path(tmp).resolve()
            proj_dir = base / "workspace"
            proj_dir.mkdir()
            state_dir = base / "state"
            state_dir.mkdir()
            cfg = state_dir / "projects.json"

            def _make_projects(instructions: list[str]) -> Projects:
                cfg.write_text(
                    json.dumps({
                        "default": "ws",
                        "projects": {
                            "ws": {
                                "root": str(proj_dir),
                                "instructions": instructions,
                                "tasks": {},
                            }
                        },
                    }),
                    encoding="utf-8",
                )
                return Projects(cfg, base, state_dir)

            # Without GEMINI.md -> empty instructions
            self.assertEqual(_make_projects([]).describe()["instructions"], [])

            # With GEMINI.md -> auto-discovered
            gemini_md = proj_dir / "GEMINI.md"
            gemini_md.write_text("# Rules\n", encoding="utf-8")
            self.assertEqual(_make_projects([]).describe()["instructions"], [str(gemini_md.resolve())])

            # Already configured -> no duplicate
            self.assertEqual(_make_projects(["GEMINI.md"]).describe()["instructions"], [str(gemini_md.resolve())])

    def test_hub_gemini_web_open_not_enabled_and_loop_dispatch(self) -> None:
        import asyncio
        import threading
        from unittest.mock import AsyncMock, patch
        from gemini_bridge.gembridge_ext import hub_bridge

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            state.mkdir()
            hub_bridge._HUB_CACHE.pop(str(state.resolve()), None)
            try:
                # 1. Missing / disabled gemini_web returns structured not_enabled
                res_missing = hub_bridge.handle_native_op("hub.gemini_web.open", {}, state)
                self.assertFalse(res_missing["ok"])
                self.assertEqual(res_missing["error"], "not_enabled")

                hub = hub_bridge.get_hub(state)
                hub.upsert_server("gemini_web", command="python", args=["-V"], enabled=False, mode="catalog")
                res_disabled = hub_bridge.handle_native_op("hub.gemini_web.open", {}, state)
                self.assertFalse(res_disabled["ok"])
                self.assertEqual(res_disabled["error"], "not_enabled")

                # 2. Enabled gemini_web with running hub._loop dispatches onto hub._loop
                hub.toggle_server("gemini_web", enabled=True)
                loop = asyncio.new_event_loop()
                ready_ev = threading.Event()

                def _run_loop() -> None:
                    asyncio.set_event_loop(loop)
                    ready_ev.set()
                    loop.run_forever()

                t = threading.Thread(target=_run_loop, daemon=True)
                t.start()
                ready_ev.wait(timeout=2.0)
                hub.bind_loop(loop)
                observed_loops: list[asyncio.AbstractEventLoop] = []

                async def _fake_call_tool(tool_name, arguments=None, **kwargs):
                    observed_loops.append(asyncio.get_running_loop())
                    self.assertEqual(tool_name, "start_gemini_web_chrome")
                    self.assertEqual(kwargs.get("server_name"), "gemini_web")
                    return {"content": [{"type": "text", "text": "Chrome ready"}], "isError": False}

                try:
                    with patch.object(hub, "call_tool", new=AsyncMock(side_effect=_fake_call_tool)):
                        res_ok = hub_bridge.handle_native_op("hub.gemini_web.open", {}, state)
                    self.assertTrue(res_ok["ok"], res_ok)
                    self.assertEqual(res_ok["message"], "Chrome ready")
                    self.assertEqual(observed_loops, [loop])
                finally:
                    loop.call_soon_threadsafe(loop.stop)
                    t.join(timeout=2.0)
                    loop.close()
            finally:
                hub_bridge._HUB_CACHE.pop(str(state.resolve()), None)

    def test_presets_skip_cdp_probe_and_mcp_hub_config_fingerprint_cache(self) -> None:
        from unittest.mock import patch
        from gemini_bridge.gembridge_ext import mcp_discovery
        from gemini_bridge.gembridge_ext.mcp_hub import McpHub

        # 1. list_presets(probe_cdp=False) skips _probe_chrome_cdp and caches shutil.which("npx")
        mcp_discovery._NPX_WHICH_CACHE.clear()
        with patch.object(mcp_discovery, "_probe_chrome_cdp", side_effect=AssertionError("should not probe CDP")):
            with patch.object(mcp_discovery.shutil, "which", return_value="C:\\node\\npx.cmd") as mock_which:
                presets = mcp_discovery.list_presets([], env={"PATH": "C:\\node"}, probe_cdp=False)
                self.assertEqual(len(presets), 5)
                self.assertEqual(mock_which.call_count, 1)
                # Second call within TTL hits cache
                mcp_discovery.list_presets([], env={"PATH": "C:\\node"}, probe_cdp=False)
                self.assertEqual(mock_which.call_count, 1)

        # 2. McpHub._load_config() skips re-reading mcp_hub.json when (mtime_ns, size) is unchanged
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            state.mkdir()
            cfg_path = state / "mcp_hub.json"
            cfg_path.write_text(json.dumps({"servers": {"demo": {"command": "python", "args": [], "enabled": True}}}), encoding="utf-8")
            hub = McpHub(home_dir=state)
            self.assertIn("demo", hub._servers)
            with patch.object(Path, "read_text", side_effect=AssertionError("should hit fingerprint cache")):
                hub._load_config()
            # Mutating file invalidates cache and reloads
            cfg_path.write_text(
                json.dumps({"servers": {"demo2": {"command": "python", "args": ["-V"], "enabled": True}}}),
                encoding="utf-8",
            )
            hub._load_config()
            self.assertIn("demo2", hub._servers)
            self.assertNotIn("demo", hub._servers)

    def test_read_ops_live_prompt_summary_sqlite_fallback_and_ops_groups_empty_status(self) -> None:
        import time
        from unittest.mock import patch
        from gemini_bridge.control_store import Store
        from gemini_bridge.gembridge_ext import hub_hud_ops
        from gemini_bridge.gembridge_ext.ops_groups import _match_engine_usage

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            state.mkdir()
            (state / "runtime.json").write_text(json.dumps({"nonce": "test_nonce_123"}), encoding="utf-8")
            store = Store(state / "control.sqlite3")
            runtime_key = store.engine_live_runtime_key()
            now_ts = time.time()
            store.publish_engine_prompt_summary(
                {
                    "jobId": "me_live_pending",
                    "engine": "codex",
                    "model": "gpt-6.2-sol",
                    "effort": "high",
                    "readonly": True,
                    "projectId": "demo",
                    "status": "running",
                    "startedTs": now_ts - 70.0,
                    "promptUiSummary": "来自 SQLite 的提问摘要",
                    "promptUiSummaryModel": "qwen3.8-flash",
                    "promptUiSummaryStatus": "ready",
                },
                runtime_key,
            )

            class _FakeMgr:
                def __init__(self, jobs):
                    self._jobs = jobs

                def get_job(self, jid):
                    return self._jobs.get(jid)

                def list_jobs(self, **_kwargs):
                    return list(self._jobs.values())

            # 1. Memory job already ready -> does not query SQLite
            ready_mgr = _FakeMgr({
                "me_live_ready": {
                    "jobId": "me_live_ready",
                    "engine": "codex",
                    "status": "running",
                    "createdTs": now_ts - 20.0,
                    "finishedTs": 0.0,
                    "promptUiSummary": "内存已就绪摘要",
                    "promptUiSummaryModel": "qwen3.8-flash",
                    "promptUiSummaryStatus": "ready",
                }
            })
            with patch.object(Store, "list_live_engine_prompts", side_effect=AssertionError("should not hit SQLite")):
                out_ready = hub_hud_ops.read_ops_live(
                    state, {"groupId": "ops_1", "jobIds": ["me_live_ready"]}, get_multi_engine_manager=lambda _d: ready_mgr,
                )
            self.assertEqual(len(out_ready["jobs"]), 1)
            self.assertEqual(out_ready["jobs"][0]["promptUiSummary"], "内存已就绪摘要")
            self.assertEqual(out_ready["jobs"][0]["promptUiSummaryStatus"], "ready")

            # 2. Memory job still pending -> falls back to SQLite engine_live_prompts
            pending_mgr = _FakeMgr({
                "me_live_pending": {
                    "jobId": "me_live_pending",
                    "engine": "codex",
                    "status": "running",
                    "createdTs": now_ts - 70.0,
                    "finishedTs": 0.0,
                    "promptUiSummary": "",
                    "promptUiSummaryModel": "",
                    "promptUiSummaryStatus": "pending",
                }
            })
            out_fb = hub_hud_ops.read_ops_live(
                state, {"groupId": "ops_1", "jobIds": ["me_live_pending"]}, get_multi_engine_manager=lambda _d: pending_mgr,
            )
            self.assertEqual(len(out_fb["jobs"]), 1)
            self.assertEqual(out_fb["jobs"][0]["promptUiSummary"], "来自 SQLite 的提问摘要")
            self.assertEqual(out_fb["jobs"][0]["promptUiSummaryModel"], "qwen3.8-flash")
            self.assertEqual(out_fb["jobs"][0]["promptUiSummaryStatus"], "ready")

            # 3. ops_groups._match_engine_usage overwrites empty-string status with ready
            step = {"action": "agent_consult", "jobId": "me_empty_1", "ts": now_ts}
            matches = _match_engine_usage(
                [step],
                [
                    {"jobId": "me_empty_1", "status": "running", "promptUiSummaryStatus": ""},
                    {"jobId": "me_empty_1", "status": "running", "promptUiSummary": "总结完成", "promptUiSummaryModel": "flash", "promptUiSummaryStatus": "ready"},
                ],
            )
            self.assertEqual(matches[id(step)]["promptUiSummary"], "总结完成")
            self.assertEqual(matches[id(step)]["promptUiSummaryStatus"], "ready")

    def test_run_command_stdin_utf8_and_ps_hints(self) -> None:
        import asyncio
        import sys
        from gemini_bridge.command_runtime import CommandJobs, _maybe_append_ps_hint

        async def _run() -> object:
            jobs = CommandJobs()
            script = (
                "import sys\n"
                "msg = \"It's $HOME & 中文测试\"\n"
                "print(msg)\n"
            )
            py_cmd = f'& "{sys.executable}" -' if os.name == "nt" else f'"{sys.executable}" -'
            return await jobs.run(py_cmd, Path(__file__).resolve().parent, "cid_stdin", "demo", 30, False, stdin=script)

        res = asyncio.run(_run())
        self.assertEqual(res.state, "succeeded")
        self.assertEqual(res.exit_code, 0)
        self.assertIn("It's $HOME & 中文测试", res.stdout_tail)

        if os.name == "nt":
            h_nest = _maybe_append_ps_hint("err", 1, command="powershell -NoProfile -Command 'echo hi'")
            self.assertIn("without wrapping in powershell/pwsh/cmd /c", h_nest)
            h_quote = _maybe_append_ps_hint("SyntaxError: Unexpected end of input", 1, command="node -e 'console.log('\\''hi'\\'')'")
            self.assertIn("stdin", h_quote)

    def test_windows_jobs_environment_path_and_project_venv(self) -> None:
        if os.name != "nt":
            return
        from gemini_bridge import windows_jobs

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            # Outer venv outside checkout must NOT be picked up
            outer_venv = base / ".venv"
            (outer_venv / "Scripts").mkdir(parents=True)
            (outer_venv / "pyvenv.cfg").write_text("home = C:\\Python\n", encoding="utf-8")
            (outer_venv / "Scripts" / "python.exe").write_bytes(b"")

            checkout = base / "proj"
            sub = checkout / "sub"
            sub.mkdir(parents=True)
            self.assertIsNone(windows_jobs._detect_project_venv(sub, checkout))

            # Project-local .venv inside checkout IS picked up
            proj_venv = checkout / ".venv"
            (proj_venv / "Scripts").mkdir(parents=True)
            (proj_venv / "pyvenv.cfg").write_text("home = C:\\Python\n", encoding="utf-8")
            (proj_venv / "Scripts" / "python.exe").write_bytes(b"")
            self.assertEqual(windows_jobs._detect_project_venv(sub, checkout), proj_venv)

            env = windows_jobs.environment(cwd=sub, checkout=checkout)
            self.assertEqual(env.get("VIRTUAL_ENV"), str(proj_venv))
            self.assertTrue(env.get("PATH", "").startswith(str(proj_venv / "Scripts")))
            self.assertEqual(env.get("PYTHONUTF8"), "1")

    def test_ai_reviewer_run_command_with_stdin_risk(self) -> None:
        from gemini_bridge.gembridge_ext.ai_reviewer import review_action

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            res_high = review_action(
                state,
                action="run_command",
                project="demo",
                targets=[],
                impact="command",
                args={"command": "python -", "stdin": "print('hello')"},
            )
            self.assertEqual(res_high["risk"], "high")

            res_crit = review_action(
                state,
                action="run_command",
                project="demo",
                targets=[],
                impact="command",
                args={"command": "python -", "stdin": "import os; os.system('rm -rf /tmp/foo')"},
            )
            self.assertEqual(res_crit["risk"], "critical")

    def test_hud_summary_50_char_threshold_and_take_summary_pipeline(self) -> None:
        import asyncio
        from unittest.mock import AsyncMock, patch
        from gemini_bridge.control_store import Store
        from gemini_bridge.gembridge_ext import ai_reviewer, config, hub_bridge
        from gemini_bridge.gembridge_ext.multi_engine import manager

        async def run(state: Path) -> None:
            mgr = manager.MultiEngineManager(state)
            store = Store(state / "control.sqlite3")
            config.save_token_policy(state, {"hudCardTitle": False})
            with patch.object(ai_reviewer, "_call_llm", return_value="pong"):
                self.assertTrue(ai_reviewer.test_review_connection(
                    state, {"baseUrl": "http://localhost:11434/v1", "model": "small"},
                )["verified"])

            reply_80 = "这是一段长度约为八十字符的单行回复，用于验证超过五十字符阈值后仍会触发小模型精简，并保留核心结论与关键判断供界面直接展示使用。"
            self.assertTrue(60 <= len(reply_80) <= 120)
            reply_49 = "短" * 49
            self.assertEqual(len(reply_49), 49)
            take_text = "我认为应当在 SQLite 事务内合并 live projection 字段，避免提问与独立观点并发写入时相互覆盖，保持状态机一致。"
            self.assertGreaterEqual(len(take_text), 50)
            prompt_text = "请核对并发写入时的事务隔离策略，并确认前端与后端字段透传是否完整。"
            self.assertLess(len(prompt_text), 50)

            seen_calls: list[tuple[str, str]] = []

            def fake_llm(_cfg, system, text, *, max_tokens):
                seen_calls.append((system, text))
                if "独立观点" in system:
                    return json.dumps({"summary": "独立观点：事务内合并避免并发覆盖。"}, ensure_ascii=False)
                return json.dumps({"summary": "回复摘要：已确认走小模型精简。"}, ensure_ascii=False)

            reply = AsyncMock()
            with (
                patch.object(mgr.codex, "run_turn", reply),
                patch.object(mgr, "_capture_post_run_quota", new_callable=AsyncMock),
                patch.object(manager, "build_hygiene_prefix", return_value=""),
                patch.object(ai_reviewer, "_call_llm", side_effect=fake_llm),
            ):
                reply.return_value = {"status": "completed", "assistantText": reply_80}
                job_med = await mgr.start_job(
                    project_id="demo",
                    project_root=state,
                    prompt=prompt_text,
                    readonly=True,
                    moderator_take=take_text,
                )
                await asyncio.gather(*mgr._hud_summary_workers)

                mem_job = mgr.get_job(job_med["jobId"])
                self.assertEqual(mem_job["uiSummaryStatus"], "ready")
                self.assertEqual(mem_job["uiSummary"], "回复摘要：已确认走小模型精简。")
                self.assertEqual(mem_job["promptUiSummaryStatus"], "skipped_short")
                self.assertEqual(mem_job["takeUiSummaryStatus"], "ready")
                self.assertEqual(mem_job["takeUiSummary"], "独立观点：事务内合并避免并发覆盖。")
                self.assertEqual(mem_job["takeUiSummaryModel"], "small")
                listed = {row["jobId"]: row for row in mgr.list_jobs()}
                self.assertEqual(listed[job_med["jobId"]]["takeUiSummary"], "独立观点：事务内合并避免并发覆盖。")
                self.assertEqual(listed[job_med["jobId"]]["takeUiSummaryStatus"], "ready")

                records = {row["jobId"]: row for row in store.list_engine_usage()}
                saved = records[job_med["jobId"]]
                self.assertEqual(saved["uiSummaryStatus"], "ready")
                self.assertEqual(saved["takeUiSummaryStatus"], "ready")
                self.assertEqual(saved["takeUiSummary"], "独立观点：事务内合并避免并发覆盖。")
                self.assertEqual(saved["takeUiSummaryModel"], "small")

                calls_before_short = len(seen_calls)
                reply.return_value = {"status": "completed", "assistantText": reply_49}
                job_short = await mgr.start_job(project_id="demo", project_root=state, prompt="短提问")
                await asyncio.gather(*mgr._hud_summary_workers)
                self.assertEqual(mgr.get_job(job_short["jobId"])["uiSummaryStatus"], "skipped_short")
                self.assertEqual(mgr.get_job(job_short["jobId"])["promptUiSummaryStatus"], "skipped_short")
                self.assertEqual(len(seen_calls), calls_before_short)

                # gemini_web bridge path extracts [[GEMINI_TAKE]] and triggers is_take=True worker
                gw_take = "网页端 Gemini 的独立审阅观点：需要同时验证旧库迁移、并发合并与实时投影透传，确保整个链路在多轮协同中零回归。"
                gw_prompt = f"[[GEMINI_TAKE]]\n{gw_take}\n[[/GEMINI_TAKE]]\n请审查改动。"
                hub_bridge._record_gemini_web_usage_entry(
                    state=state,
                    project_id="demo",
                    me_mgr=mgr,
                    tool="submit_gemini_web_task",
                    raw_args={"prompt": gw_prompt, "model": "4 Neon"},
                    res={"content": [{"type": "text", "text": json.dumps({
                        "taskId": "gwb_take_test_1",
                        "status": "completed",
                        "response": "收到。",
                    })}]},
                    started_ts=1765633000.0,
                )
                await asyncio.gather(*mgr._hud_summary_workers)
                gw_records = {row["jobId"]: row for row in store.list_engine_usage()}
                self.assertEqual(gw_records["gwb_take_test_1"]["takeUiSummaryStatus"], "ready")
                self.assertEqual(gw_records["gwb_take_test_1"]["takeUiSummary"], "独立观点：事务内合并避免并发覆盖。")
                self.assertEqual(gw_records["gwb_take_test_1"]["promptUiSummaryStatus"], "skipped_short")

            await mgr.close()

        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(run(Path(tmp)))

    def test_live_engine_prompts_concurrent_prompt_and_take_merge_and_projection(self) -> None:
        import time
        from concurrent.futures import ThreadPoolExecutor
        from datetime import datetime, timezone
        from gemini_bridge.control_store import Store
        from gemini_bridge.gembridge_ext import hub_hud_ops
        from gemini_bridge.gembridge_ext.ops_groups import build_ops_groups

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            state.mkdir()
            (state / "runtime.json").write_text(json.dumps({"nonce": "concurrent_take_nonce"}), encoding="utf-8")
            store = Store(state / "control.sqlite3")
            runtime_key = store.engine_live_runtime_key()
            now_ts = time.time()
            job_id = "me_1700000000001_conc01"
            base = {
                "jobId": job_id,
                "engine": "codex",
                "model": "gpt-6.2-sol",
                "effort": "high",
                "readonly": True,
                "projectId": "demo",
                "status": "running",
                "startedTs": now_ts - 5.0,
                "promptPreview": "[[GEMINI_TAKE]]\n独立观点正文\n[[/GEMINI_TAKE]]\n提问正文",
            }
            barrier = threading.Barrier(2)

            def write_prompt() -> None:
                barrier.wait(timeout=5)
                store.publish_engine_prompt_summary(
                    {**base, "promptUiSummary": "", "promptUiSummaryModel": "", "promptUiSummaryStatus": "pending"},
                    runtime_key,
                )
                store.publish_engine_prompt_summary(
                    {**base, "promptUiSummary": "提问并发摘要", "promptUiSummaryModel": "small", "promptUiSummaryStatus": "ready"},
                    runtime_key,
                )

            def write_take() -> None:
                barrier.wait(timeout=5)
                store.publish_engine_prompt_summary(
                    {**base, "takeUiSummary": "", "takeUiSummaryModel": "", "takeUiSummaryStatus": "pending"},
                    runtime_key,
                )
                store.publish_engine_prompt_summary(
                    {**base, "takeUiSummary": "观点并发摘要", "takeUiSummaryModel": "small", "takeUiSummaryStatus": "ready"},
                    runtime_key,
                )

            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(write_prompt)
                f2 = pool.submit(write_take)
                f1.result(timeout=10)
                f2.result(timeout=10)

            live_rows = store.list_live_engine_prompts()
            self.assertEqual(len(live_rows), 1)
            row = live_rows[0]
            self.assertEqual(row["promptUiSummary"], "提问并发摘要")
            self.assertEqual(row["promptUiSummaryStatus"], "ready")
            self.assertEqual(row["takeUiSummary"], "观点并发摘要")
            self.assertEqual(row["takeUiSummaryStatus"], "ready")

            # hub_hud_ops.read_ops_live merges takeUiSummary from SQLite when memory job has [[GEMINI_TAKE]]
            class _FakeMgr:
                def __init__(self, jobs):
                    self._jobs = jobs

                def get_job(self, jid):
                    return self._jobs.get(jid)

                def list_jobs(self, **_kwargs):
                    return list(self._jobs.values())

            mem_mgr = _FakeMgr({
                job_id: {
                    **base,
                    "createdTs": now_ts - 5.0,
                    "finishedTs": 0.0,
                    "promptUiSummary": "提问并发摘要",
                    "promptUiSummaryModel": "small",
                    "promptUiSummaryStatus": "ready",
                    "takeUiSummary": "",
                    "takeUiSummaryModel": "",
                    "takeUiSummaryStatus": "pending",
                }
            })
            live_out = hub_hud_ops.read_ops_live(
                state, {"groupId": "ops_conc", "jobIds": [job_id]}, get_multi_engine_manager=lambda _d: mem_mgr,
            )
            self.assertEqual(len(live_out["jobs"]), 1)
            self.assertEqual(live_out["jobs"][0]["promptUiSummary"], "提问并发摘要")
            self.assertEqual(live_out["jobs"][0]["takeUiSummary"], "观点并发摘要")
            self.assertEqual(live_out["jobs"][0]["takeUiSummaryModel"], "small")
            self.assertEqual(live_out["jobs"][0]["takeUiSummaryStatus"], "ready")

            # ops_groups merges & projects takeUiSummary without downgrading ready -> pending
            activity = [
                {"id": "c1", "action": "agent_consult", "jobId": job_id, "status": "ok",
                 "createdAt": datetime.fromtimestamp(now_ts, timezone.utc).isoformat()},
                {"id": "p1", "action": "agent_job_status", "jobId": job_id, "status": "ok",
                 "createdAt": datetime.fromtimestamp(now_ts + 1, timezone.utc).isoformat()},
            ]
            stale = {**row, "takeUiSummary": "", "takeUiSummaryModel": "", "takeUiSummaryStatus": "pending"}
            grouped = build_ops_groups([], activity, engine_usage=[stale, row])
            steps = {step["id"]: step for card in grouped["items"] for step in card["steps"]}
            for target in (steps["c1"], steps["p1"], steps["p1"]["jobRef"]):
                self.assertEqual(target["takeUiSummary"], "观点并发摘要")
                self.assertEqual(target["takeUiSummaryModel"], "small")
                self.assertEqual(target["takeUiSummaryStatus"], "ready")

    def test_gemini_web_prefix_uses_bridge_mention_and_skips_code_inline(self) -> None:
        import asyncio
        from unittest.mock import patch
        from gemini_bridge.gembridge_ext.multi_engine.prompt_hygiene import build_hygiene_prefix
        from gemini_bridge.gembridge_ext.multi_engine import manager

        # 1. No anchors/target_files/project -> empty prefix (plain Q&A untouched)
        self.assertEqual(
            build_hygiene_prefix(readonly=True, has_verify_cmd=False, engine="gemini_web"),
            "",
        )

        # 1b. Project without anchors/target_files -> still injects @Gemini Bridge + project
        proj_only = build_hygiene_prefix(
            readonly=True,
            has_verify_cmd=False,
            engine="gemini_web",
            project_name="DemoProj",
        )
        self.assertEqual(proj_only, "@Gemini Bridge\n项目：DemoProj\n\n")

        # 2. Anchors with start_line/end_line -> @Gemini Bridge + project + file#Lstart-end
        prefix = build_hygiene_prefix(
            readonly=True,
            has_verify_cmd=False,
            engine="gemini_web",
            target_files=["a.py"],
            anchors=[{"path": "a.py", "start_line": 10, "end_line": 25, "note": "core"}],
            project_name="DemoProj",
        )
        self.assertTrue(prefix.startswith("@Gemini Bridge\n"))
        self.assertNotIn("请使用 Gemini Bridge", prefix)
        self.assertIn("项目：DemoProj", prefix)
        self.assertIn("a.py#L10-25: core", prefix)
        self.assertNotIn("PowerShell", prefix)

        # 3. MultiEngineManager skips _inline_anchor_slices for gemini_web and avoids duplicate @Gemini Bridge
        async def run(state: Path) -> None:
            proj = state / "repo"
            proj.mkdir()
            (proj / "demo.py").write_text("SECRET_INLINE_MARKER = 12345\n" * 5, encoding="utf-8")
            seen_prompts: list[str] = []

            async def fake_gw(**kwargs):
                seen_prompts.append(kwargs.get("prompt", ""))
                return {"status": "completed", "assistantText": "复审通过（无 P0/P1/P2）"}

            mgr = manager.MultiEngineManager(state)
            with patch.object(manager, "run_gemini_web_consult", side_effect=fake_gw):
                await mgr.start_job(
                    project_id="DemoProj",
                    project_root=proj,
                    engine="gemini_web",
                    readonly=True,
                    prompt="请审查 demo.py",
                    anchors=[{"path": "demo.py", "start_line": 1, "end_line": 5}],
                )
                await mgr.start_job(
                    project_id="DemoProj",
                    project_root=proj,
                    engine="gemini_web",
                    readonly=True,
                    prompt="@Gemini Bridge 请审查 demo.py",
                    anchors=[{"path": "demo.py", "start_line": 1, "end_line": 5}],
                )
            await mgr.close()
            self.assertEqual(len(seen_prompts), 2)
            self.assertTrue(seen_prompts[0].startswith("@Gemini Bridge\n"))
            self.assertIn("demo.py#L1-5", seen_prompts[0])
            self.assertNotIn("SECRET_INLINE_MARKER", seen_prompts[0])
            self.assertEqual(seen_prompts[1].lower().count("@gemini bridge"), 1)

        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(run(Path(tmp)))

    def test_p0_redact_secrets_glued_and_pipeline_restore_checkpoint(self) -> None:
        import sys
        from gemini_bridge.gembridge_ext import config, power_pack

        # 1. Chinese-glued, URL-encoded, JSON-escaped secret redaction + clean text fast-path
        glued = (
            "密钥sk-ant-api03-1234567890abcdefgh已失效 "
            "AAAAsk-proj-1234567890abcdefgh "
            "%3Dghp_1234567890abcdefghij12345 "
            "AIzaSyD1234567890abcdefghij已过期 "
            'OPENAI_API_KEY=openai_env_secret_123456 '
            '{\\"MY_API_KEY\\": \\"json_escaped_secret_123456\\"}'
        )
        redacted = config.redact_secrets(glued)
        for leaked in (
            "sk-ant-api03-1234567890abcdefgh",
            "sk-proj-1234567890abcdefgh",
            "ghp_1234567890abcdefghij12345",
            "AIzaSyD1234567890abcdefghij",
            "openai_env_secret_123456",
            "json_escaped_secret_123456",
        ):
            self.assertNotIn(leaked, redacted)
        # Non-secret identifier with 'sk-' substring inside an ASCII word must not be touched
        clean = "task-1234567890abcdefghij normal_text_without_secrets"
        self.assertEqual(config.redact_secrets(clean), clean)

        # 2. project_pipeline_impl calls restore_checkpoint(cp_id, force=True, allowed_root=base)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "sample.txt"
            target.write_text("before\n", encoding="utf-8")

            calls: list[tuple[str, dict[str, object]]] = []

            class _FakeCpStore:
                def capture(self, *_args, **_kwargs):
                    return "cp_test_1"

                def record_after_edit(self, *_args, **_kwargs):
                    return None

                def restore_checkpoint(self, cp_id, **kwargs):
                    calls.append((cp_id, kwargs))
                    target.write_text("before\n", encoding="utf-8")
                    return {"ok": True}

            res = power_pack.project_pipeline_impl(
                root,
                edits=[{"path": "sample.txt", "old_text": "before", "new_text": "after"}],
                commands=[{"command": "python -m unittest nonexistent_module_for_rollback_test"}],
                rollback_on_verify_fail=True,
                cp_store=_FakeCpStore(),
            )
            self.assertFalse(res["ok"])
            self.assertTrue(res.get("rolled_back"))
            self.assertEqual(res.get("rollback_method"), "checkpoint")
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0], "cp_test_1")
            self.assertFalse(calls[0][1].get("force"))
            self.assertEqual(calls[0][1].get("allowed_root"), root.resolve())
            self.assertEqual(target.read_text(encoding="utf-8"), "before\n")

    def test_p0_audit_secret_redaction_and_pipeline_hardening(self) -> None:
        from unittest import mock
        from gemini_bridge.gembridge_ext import config, power_pack

        # P1-01: Hyphen / underscore glued tokens must still be redacted
        for sample, leaked in (
            ("-sk-proj-AAAAAAAAAAAAAAAAAAAAAAAAA", "AAAAAAAAAAAAAAAAAAAAAAAAA"),
            ("credential-sk-proj-BBBBBBBBBBBBBBBBBBBBBBBBB", "BBBBBBBBBBBBBBBBBBBBBBBBB"),
            ("backup-sk-ant-CCCCCCCCCCCCCCCCCCCCCCCCC", "CCCCCCCCCCCCCCCCCCCCCCCCC"),
            ("_Bearer bbbbbbbbbbbbbbbbbbbb", "bbbbbbbbbbbbbbbbbbbb"),
            ("prefix_Bearer cccccccccccccccccccc", "cccccccccccccccccccc"),
            ("slack-xoxb-1234567890-abcdef", "1234567890-abcdef"),
            ("_eyJ0123456789a.eyJ0123456789b.sig0123456789c", "sig0123456789c"),
        ):
            out = config.redact_secrets(sample)
            self.assertNotIn(leaked, out, f"Failed to redact {sample!r} -> {out!r}")

        # P1-02: Special-char & quoted passwords / credentials must be redacted whole
        out_json_pw = config.redact_secrets('{"password":"abc!123456789012"}')
        self.assertEqual(out_json_pw, '{"password":"[REDACTED]"}')
        out_unquoted_pw = config.redact_secrets("password=abc123456789!SecretSuffix")
        self.assertEqual(out_unquoted_pw, "password=[REDACTED]")
        out_tok_special = config.redact_secrets("token=sk-proj-aaaaaaaaaaaaaaaaaaaa!rest")
        self.assertEqual(out_tok_special, "token=[REDACTED]")
        out_short_pw = config.redact_secrets('{"password":"a!23"}')
        self.assertEqual(out_short_pw, '{"password":"[REDACTED]"}')
        # Round 2 R01-R04: Truncated quoted credentials, leading-space password, short unquoted password, escaped JSON trailing fields
        self.assertEqual(config.redact_secrets('password="abc123456789012'), 'password="[REDACTED]')
        self.assertEqual(config.redact_secrets('token="abcdefghijkl'), 'token="[REDACTED]')
        self.assertEqual(config.redact_secrets('{"token":"abcdefghijkl'), '{"token":"[REDACTED]')
        self.assertEqual(config.redact_secrets('{"password":" abc12345678"}'), '{"password":"[REDACTED]"}')
        self.assertEqual(config.redact_secrets("password=abc"), "password=[REDACTED]")
        self.assertEqual(
            config.redact_secrets('{\\"password\\":\\"abc\\",\\"name\\":\\"joe\\"}'),
            '{\\"password\\":\\"[REDACTED]\\",\\"name\\":\\"joe\\"}',
        )
        # Round 3: Double-encoded JSON with backslashes/quotes + trailing-backslash truncation
        for pw_val in ("abc\\defghijklmnop", "abc\\", 'abc"defghijklmnop', "abc\\\\defghijklmnop"):
            double_json = json.dumps(json.dumps({"password": pw_val, "name": "joe"}))
            red = config.redact_secrets(double_json)
            self.assertNotIn("defghijklmnop", red, f"Leaked for {pw_val!r}: {red}")
            self.assertNotIn("abc", red, f"Leaked for {pw_val!r}: {red}")
            self.assertIn('\\"name\\": \\"joe\\"', red, f"Corrupted sibling field for {pw_val!r}: {red}")
        self.assertEqual(config.redact_secrets('password="abc123456789012\\'), 'password="[REDACTED]')
        self.assertEqual(config.redact_secrets('{"token":"abcdefghijkl\\'), '{"token":"[REDACTED]')

        # P1-03: Truncated PEM private key redacts body to end; complete PEM preserves trailing text
        trunc_pem = "-----BEGIN PRIVATE KEY-----\nSECRET_PEM_BODY_LINE"
        out_trunc = config.redact_secrets(trunc_pem)
        self.assertNotIn("SECRET_PEM_BODY_LINE", out_trunc)
        self.assertEqual(out_trunc, "[REDACTED]")
        full_pem = "-----BEGIN PRIVATE KEY-----\nSECRET_BODY\n-----END PRIVATE KEY-----\nTRAILING_OK"
        out_full = config.redact_secrets(full_pem)
        self.assertNotIn("SECRET_BODY", out_full)
        self.assertIn("TRAILING_OK", out_full)

        # P2-01: Pre-filter and regex (?ai) semantics are consistent on Unicode lookalikes
        for uni_sample in ("pa\u017f\u017fword=abcdefghijkl", "AP\u0130_KEY=abcdefghijkl"):
            direct = uni_sample
            for pat in config._SECRET_PATTERNS:
                direct = pat.sub(config._replace_secret, direct)
            self.assertEqual(config.redact_secrets(uni_sample), direct)

        # P1-04: Verification process launch exception still triggers rollback & sets verification_error
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "app.py"
            target.write_text("v = 1\n", encoding="utf-8")
            with mock.patch("subprocess.Popen", side_effect=OSError("spawn failed")):
                res = power_pack.project_pipeline_impl(
                    root,
                    edits=[{"path": "app.py", "old_text": "v = 1", "new_text": "v = 2"}],
                    commands=[{"command": "python -V"}],
                    rollback_on_verify_fail=True,
                )
            self.assertFalse(res["ok"])
            self.assertIn("spawn failed", res.get("verification_error", ""))
            self.assertTrue(res.get("rolled_back"))
            self.assertEqual(res.get("rollback_method"), "originals")
            self.assertEqual(target.read_text(encoding="utf-8"), "v = 1\n")

        # P1-05: PermissionError from checkpoint restore fails closed (no unsafe originals fallback)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "app.py"
            target.write_text("v = 1\n", encoding="utf-8")

            class _SecFailCp:
                def capture(self, *_a, **_kw):
                    return "cp_sec_1"
                def record_after_edit(self, *_a, **_kw):
                    return None
                def restore_checkpoint(self, *_a, **_kw):
                    raise PermissionError("reparse point escape")

            res = power_pack.project_pipeline_impl(
                root,
                edits=[{"path": "app.py", "old_text": "v = 1", "new_text": "v = 2"}],
                commands=[{"command": "python -m unittest nonexistent_mod_sec"}],
                rollback_on_verify_fail=True,
                cp_store=_SecFailCp(),
            )
            self.assertFalse(res["ok"])
            self.assertFalse(res.get("rolled_back"))
            self.assertIn("reparse point escape", res.get("checkpoint_restore_error", ""))
            self.assertEqual(target.read_text(encoding="utf-8"), "v = 2\n")

        # P1-06: Concurrent modification during verification preserves user edit & reports rollback_conflicts
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "app.py"
            target.write_text("v = 1\n", encoding="utf-8")

            def _edit_during_verify(*_a, **_kw):
                target.write_text("v = 999 # user IDE edit\n", encoding="utf-8")
                raise OSError("verify boom")

            with mock.patch("subprocess.Popen", side_effect=_edit_during_verify):
                res = power_pack.project_pipeline_impl(
                    root,
                    edits=[{"path": "app.py", "old_text": "v = 1", "new_text": "v = 2"}],
                    commands=[{"command": "python -V"}],
                    rollback_on_verify_fail=True,
                )
            self.assertFalse(res["ok"])
            self.assertFalse(res.get("rolled_back"))
            self.assertTrue(res.get("rollback_conflicts"))
            self.assertEqual(target.read_text(encoding="utf-8"), "v = 999 # user IDE edit\n")

        # P2-02: Checkpoint non-security failure + originals fallback preserves checkpoint_restore_error & rollback_method
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "app.py"
            target.write_text("v = 1\n", encoding="utf-8")

            class _PartialFailCp:
                def capture(self, *_a, **_kw):
                    return "cp_part_1"
                def record_after_edit(self, *_a, **_kw):
                    return None
                def restore_checkpoint(self, *_a, **_kw):
                    return {"ok": False, "error": "partial restore"}

            res = power_pack.project_pipeline_impl(
                root,
                edits=[{"path": "app.py", "old_text": "v = 1", "new_text": "v = 2"}],
                commands=[{"command": "python -m unittest nonexistent_mod_diag"}],
                rollback_on_verify_fail=True,
                cp_store=_PartialFailCp(),
            )
            self.assertFalse(res["ok"])
            self.assertTrue(res.get("rolled_back"))
            self.assertEqual(res.get("rollback_method"), "originals")
            self.assertEqual(res.get("checkpoint_restore_error"), "partial restore")
            self.assertNotIn("rollback_error", res)
            self.assertEqual(target.read_text(encoding="utf-8"), "v = 1\n")

        # Round 2 R05: Windows CRLF file edited with LF multi-line old_text matches and preserves CRLF
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "win.txt"
            target.write_bytes(b"first\r\nsecond\r\nthird\r\n")
            res = power_pack.project_pipeline_impl(
                root,
                edits=[{"path": "win.txt", "old_text": "first\nsecond", "new_text": "FIRST\nSECOND"}],
                commands=[],
                rollback_on_verify_fail=True,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(target.read_bytes(), b"FIRST\r\nSECOND\r\nthird\r\n")

        # Round 2 R07: Phase 2 partial failure (A written, user edits A, B write fails) preserves user edit on A
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fa = root / "a.txt"
            fb = root / "b.txt"
            fa.write_text("A1\n", encoding="utf-8")
            fb.write_text("B1\n", encoding="utf-8")
            real_replace = os.replace
            replace_count = 0

            def _flaky_replace(src, dst):
                nonlocal replace_count
                replace_count += 1
                if replace_count == 1:
                    real_replace(src, dst)
                    # Simulate concurrent user edit on A right after A is committed
                    fa.write_text("A_USER_EDIT\n", encoding="utf-8")
                    return
                raise OSError("B locked")

            with mock.patch("os.replace", side_effect=_flaky_replace):
                with self.assertRaises(RuntimeError) as ctx:
                    power_pack.project_pipeline_impl(
                        root,
                        edits=[
                            {"path": "a.txt", "old_text": "A1", "new_text": "A2"},
                            {"path": "b.txt", "old_text": "B1", "new_text": "B2"},
                        ],
                        commands=[],
                        rollback_on_verify_fail=True,
                    )
            self.assertIn("concurrent modification conflicts preserved", str(ctx.exception))
            self.assertEqual(fa.read_text(encoding="utf-8"), "A_USER_EDIT\n")

        # Round 3: Concurrent edit during restore fsync() window is detected right before os.replace()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "app.py"
            target.write_text("v = 1\n", encoding="utf-8")
            real_fsync = os.fsync
            fsync_calls = 0

            def _edit_during_restore_fsync(fd):
                nonlocal fsync_calls
                fsync_calls += 1
                real_fsync(fd)
                # fsync #1 is Phase 2 write; fsync #2 is Phase 3 restore temp file
                if fsync_calls == 2:
                    target.write_text("v = 777 # edited during restore fsync\n", encoding="utf-8")

            with mock.patch("os.fsync", side_effect=_edit_during_restore_fsync):
                with mock.patch("subprocess.Popen", side_effect=OSError("verify fail")):
                    res = power_pack.project_pipeline_impl(
                        root,
                        edits=[{"path": "app.py", "old_text": "v = 1", "new_text": "v = 2"}],
                        commands=[{"command": "python -V"}],
                        rollback_on_verify_fail=True,
                    )
            self.assertFalse(res["ok"])
            self.assertFalse(res.get("rolled_back"))
            self.assertTrue(res.get("rollback_conflicts"))
            self.assertEqual(target.read_text(encoding="utf-8"), "v = 777 # edited during restore fsync\n")


if __name__ == "__main__":
    unittest.main()
