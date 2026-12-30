"""Phase 2 tests for unified HUD 304 versioning, StateBroadcastCoalescer, ops.detail, and acyclic hub_runtime."""
from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from gemini_bridge import desktop_ui, native_host
from gemini_bridge.control_store import Store
from gemini_bridge.gembridge_ext import (
    hub_bridge,
    hub_hud_ops,
    hub_mcp_tools,
    hub_native_ops,
    hub_runtime,
    hud_ai_summary,
    multi_engine,
)


class TestHudPerfPhase2(unittest.TestCase):
    def test_delta_tracker_removed_and_hud_batch_304_short_circuit(self) -> None:
        self.assertFalse(hasattr(hub_hud_ops, "HudDeltaTracker"))
        self.assertFalse(hasattr(hub_hud_ops, "_HUD_DELTA_TRACKER"))
        self.assertFalse(hasattr(hub_hud_ops, "build_hud_delta"))
        self.assertFalse(hasattr(hub_hud_ops, "query_sqlite_core_watermarks"))
        self.assertFalse(hasattr(hub_hud_ops, "_HUD_DB_SIG_SQL"))
        self.assertFalse(hasattr(hub_hud_ops, "_CORE_WATERMARK_SQL"))
        self.assertFalse(hasattr(hub_bridge, "_hud_delta"))
        self.assertFalse(hasattr(hub_native_ops, "_DEP_OVERRIDES"))
        self.assertFalse(hasattr(hub_native_ops, "_dep"))

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            instance = "inst-p2-304"
            store = Store(state / "control.sqlite3")
            with store.tx() as db:
                db.execute("INSERT INTO catalogs VALUES (?, ?)", (instance, '{"projects": {}}'))

            with (
                patch.object(native_host, "health", return_value=(instance, {"origin": instance})),
                patch.object(multi_engine, "get_multi_engine_manager") as manager,
                patch.object(hub_hud_ops, "_active_chat_for_hud", return_value=None),
            ):
                manager.return_value.list_jobs.return_value = []

                full = hub_bridge._hud_batch(state, {"lang": "zh-CN"})
                ver = full["stateVersion"]
                self.assertTrue(isinstance(ver, str) and ver.startswith("v1:"))

                # Matching ifNoneMatch short-circuits with 304 unchanged
                not_modified = hub_bridge._hud_batch(state, {"lang": "zh-CN", "ifNoneMatch": ver})
                self.assertEqual(not_modified, {"unchanged": True, "stateVersion": ver})

                # Dashboard-only DB mutation (sync_links without activity) MUST invalidate 304 ETag
                store.sync_links(instance, {"cid-304": "Gemini · demo"})
                after_links = hub_bridge._hud_batch(state, {"lang": "zh-CN", "ifNoneMatch": ver})
                self.assertFalse(after_links.get("unchanged"))
                ver_links = after_links["stateVersion"]
                self.assertNotEqual(ver_links, ver)

                # Mutating activity also invalidates stateVersion and returns fresh full batch
                with store.tx() as db:
                    db.execute(
                        """INSERT INTO activity
                           (aid, cid, project, action, status, created, summary, log, job_id, chat_id, chat_title, turn_id, turn_prompt, call_id, started)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            "aid-304-1", "cid-304", "demo", "read_lines", "ok", 1700000200.0,
                            "read file", "", "", "chat-304", "Chat 304",
                            "turn-304-1", "check 304", "call-304-1", 1700000199.0,
                        ),
                    )
                updated = hub_bridge._hud_batch(state, {"lang": "zh-CN", "ifNoneMatch": ver_links})
                self.assertFalse(updated.get("unchanged"))
                self.assertNotEqual(updated["stateVersion"], ver_links)
                self.assertEqual(len(updated["ops"]["items"]), 1)

                # Unified hud_rev version source advances on raw SQL writes across all 5 core tables
                with store.read_snapshot() as db:
                    dv = hub_hud_ops.read_sqlite_data_version(db)
                    rev0 = hub_hud_ops.read_hud_rev(db)
                self.assertGreater(dv, 0)
                self.assertGreater(rev0, 0)

                # Verify triggers on activity, approvals, active_tool_calls, engine_usage_records, engine_live_prompts
                with store.tx() as db:
                    db.execute("UPDATE activity SET summary='updated' WHERE aid='aid-304-1'")
                with store.read_snapshot() as db:
                    rev1 = hub_hud_ops.read_hud_rev(db)
                self.assertGreater(rev1, rev0)

                with store.tx() as db:
                    db.execute(
                        "INSERT INTO approvals(id, instance, status, expires) VALUES ('ap-1', ?, 'pending', 9999999999.0)",
                        (instance,),
                    )
                with store.read_snapshot() as db:
                    rev2 = hub_hud_ops.read_hud_rev(db)
                self.assertGreater(rev2, rev1)

                with store.tx() as db:
                    db.execute(
                        "INSERT INTO active_tool_calls(instance, id, project, action, started) "
                        "VALUES (?, 'atc-1', 'demo', 'read_file', 1700000200.0)",
                        (instance,),
                    )
                with store.read_snapshot() as db:
                    rev3 = hub_hud_ops.read_hud_rev(db)
                self.assertGreater(rev3, rev2)

                with store.tx() as db:
                    db.execute(
                        "INSERT INTO engine_usage_records(job_id, started_ts, finished_ts, engine, status) "
                        "VALUES ('j-rev-1', 100.0, 101.0, 'codex', 'completed')"
                    )
                with store.read_snapshot() as db:
                    rev4 = hub_hud_ops.read_hud_rev(db)
                self.assertGreater(rev4, rev3)

                with store.tx() as db:
                    db.execute(
                        "INSERT INTO engine_live_prompts(job_id, runtime_key, projection_json) "
                        "VALUES ('j-lp-1', 'rt-1', '{}')"
                    )
                with store.read_snapshot() as db:
                    rev5 = hub_hud_ops.read_hud_rev(db)
                self.assertGreater(rev5, rev4)

                with store.tx() as db:
                    db.execute("DELETE FROM engine_live_prompts WHERE job_id='j-lp-1'")
                with store.read_snapshot() as db:
                    rev6 = hub_hud_ops.read_hud_rev(db)
                self.assertGreater(rev6, rev5)

    def test_coalescer_quota_merge_nonblocking_and_multi_window_broadcast(self) -> None:
        # 1. Quota payload merging preserves single engine and clears conflicting engines
        merged_single = desktop_ui.StateBroadcastCoalescer._merge_payload(
            {"reason": "state"},
            {"reason": "quota", "engine": "codex"},
        )
        self.assertEqual(merged_single, {"reason": "quota", "engine": "codex", "reasons": ["state", "quota"]})

        merged_same = desktop_ui.StateBroadcastCoalescer._merge_payload(
            {"reason": "quota", "engine": "codex"},
            {"reason": "state"},
        )
        self.assertEqual(merged_same, {"reason": "quota", "engine": "codex", "reasons": ["quota", "state"]})

        merged_diff = desktop_ui.StateBroadcastCoalescer._merge_payload(
            {"reason": "quota", "engine": "codex"},
            {"reason": "quota", "engine": "agy"},
        )
        self.assertEqual(merged_diff, {"reason": "quota", "reasons": ["quota"]})

        # A subsequent single-engine quota event must NOT narrow an already-wildcarded quota payload
        merged_after_wildcard = desktop_ui.StateBroadcastCoalescer._merge_payload(
            merged_diff,
            {"reason": "quota", "engine": "codex"},
        )
        self.assertEqual(merged_after_wildcard, {"reason": "quota", "reasons": ["quota"]})

        # Incoming wildcard quota event also widens a single-engine pending quota payload
        merged_in_wildcard = desktop_ui.StateBroadcastCoalescer._merge_payload(
            {"reason": "quota", "engine": "codex"},
            {"reason": "quota"},
        )
        self.assertEqual(merged_in_wildcard, {"reason": "quota", "reasons": ["quota"]})

        # 2. Non-blocking submit dispatches identical lightweight payload to all windows
        main_calls: list[str] = []
        hud_calls: list[str] = []
        worker_threads: list[int] = []
        main_done = threading.Event()
        hud_done = threading.Event()

        class _Win:
            def __init__(self, sink: list[str], done_ev: threading.Event, delay: float = 0.0):
                self._sink = sink
                self._delay = delay
                self._done_ev = done_ev

            def evaluate_js(self, js: str) -> None:
                worker_threads.append(threading.get_ident())
                if self._delay:
                    time.sleep(self._delay)
                self._sink.append(js)
                self._done_ev.set()

        main_win = _Win(main_calls, main_done, delay=0.05)
        hud_win = _Win(hud_calls, hud_done)
        coalescer = desktop_ui.StateBroadcastCoalescer(lambda: [main_win, hud_win])
        try:
            main_tid = threading.get_ident()
            t0 = time.monotonic()
            coalescer.submit({"reason": "quota", "engine": "codex"})
            self.assertLess(time.monotonic() - t0, 0.04)
            self.assertTrue(hud_done.wait(timeout=2.0))
            self.assertTrue(main_done.wait(timeout=2.0))
            self.assertEqual(len(main_calls), 1)
            self.assertEqual(len(hud_calls), 1)
            self.assertEqual(main_calls[0], hud_calls[0])
            self.assertNotIn(main_tid, worker_threads)
            prefix = "(window.__gbOnStateChanged ? window.__gbOnStateChanged("
            suffix = ") : (window.__gbRefreshArchive && window.__gbRefreshArchive()))"
            decoded = json.loads(hud_calls[0].removeprefix(prefix).removesuffix(suffix))
            self.assertEqual(decoded, {"reason": "quota", "engine": "codex"})
        finally:
            coalescer.stop()

    def test_acyclic_hub_runtime_and_bridge_facade(self) -> None:
        for mod in (hub_native_ops, hub_mcp_tools, hud_ai_summary, hub_hud_ops):
            self.assertFalse(hasattr(mod, "_bridge"), f"{mod.__name__} must not keep _bridge() cycle helper")
        for attr in (
            "_HUB_CACHE",
            "_HUB_CACHE_LOCK",
            "get_hub",
            "_run_coro_sync",
            "close_cached_hubs",
            "get_disabled_tool_map",
            "_ui_status",
            "_ui_mutation",
        ):
            self.assertTrue(hasattr(hub_runtime, attr), f"hub_runtime missing {attr}")
            self.assertTrue(hasattr(hub_bridge, attr), f"hub_bridge missing re-export {attr}")
        self.assertIs(hub_bridge._HUB_CACHE, hub_runtime._HUB_CACHE)
        self.assertIs(hub_bridge._HUB_CACHE_LOCK, hub_runtime._HUB_CACHE_LOCK)
        self.assertIs(hub_bridge.get_hub, hub_runtime.get_hub)
        self.assertIs(hub_bridge.close_cached_hubs, hub_runtime.close_cached_hubs)
        self.assertIs(hub_bridge.register_extensions, hub_mcp_tools.register_extensions)
        self.assertIs(hub_bridge.handle_native_op, hub_native_ops.handle_native_op)
        self.assertIs(hub_bridge._hud_batch, hub_hud_ops.hud_batch)
        self.assertIs(hub_bridge._ops_activity, hub_hud_ops._ops_activity)
        self.assertIs(hub_bridge._hud_cards, hub_hud_ops._hud_cards)

    def test_ops_detail_fast_path_and_per_chat_pagination(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            instance = "inst-fast-perchat"
            store = Store(state / "control.sqlite3")
            store.sync_links(instance, {"cid-1": "Gemini · demo"})
            (state / "desktop_prefs.json").write_text(json.dumps({"hudMaxItems": 20}), encoding="utf-8")

            # Seed 25 turns in chat-big (newer) and 5 turns in chat-small (older)
            base_ts = 1700010000.0
            with store.tx() as db:
                db.execute("INSERT INTO catalogs VALUES (?, ?)", (instance, '{"projects": {}}'))
                for i in range(5):
                    ts = base_ts + i * 10
                    db.execute(
                        """INSERT INTO activity
                           (aid, cid, project, action, status, created, summary, log, job_id, chat_id, chat_title, turn_id, turn_prompt, call_id, started)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            f"aid-s-{i}", "cid-1", "demo", "read_lines", "ok", ts,
                            f"small step {i}", "full log small", "", "chat-small", "Small Chat",
                            f"turn-s-{i}", f"small prompt {i}", f"call-s-{i}", ts - 1.0,
                        ),
                    )
                for i in range(25):
                    ts = base_ts + 1000.0 + i * 10
                    jid = f"job-b-{i}" if i == 24 else ""
                    db.execute(
                        """INSERT INTO activity
                           (aid, cid, project, action, status, created, summary, log, job_id, chat_id, chat_title, turn_id, turn_prompt, call_id, started)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            f"aid-b-{i}", "cid-1", "demo", "agent_consult" if jid else "read_lines", "ok", ts,
                            f"big step {i}", f"full log big {i}", jid, "chat-big", "Big Chat",
                            f"turn-b-{i}", f"big prompt {i}", f"call-b-{i}", ts - 1.0,
                        ),
                    )
            store.record_engine_usage({
                "jobId": "job-b-24",
                "projectId": "demo",
                "engine": "gemini_web_2",
                "model": "auto",
                "effort": "low",
                "status": "completed",
                "startedTs": base_ts + 1238.0,
                "finishedTs": base_ts + 1241.0,
                "promptPreview": "P" * 500,
                "summaryPreview": "R" * 500,
            })

            with (
                patch.object(native_host, "health", return_value=(instance, {"origin": instance})),
                patch.object(multi_engine, "get_multi_engine_manager") as manager,
                patch.object(hub_hud_ops, "_active_chat_for_hud", return_value=None),
            ):
                manager.return_value.list_jobs.return_value = []

                # 1. Per-chat pagination isolates chat-big (20) from chat-small (all 5 shown!)
                res = hub_bridge.handle_native_op("ops.groups", {"lang": "zh-CN", "perChat": True}, state)
                self.assertTrue(res.get("perChat"))
                self.assertEqual(res.get("pageSize"), 20)
                by_chat: dict[str, list[dict]] = {}
                for it in res["items"]:
                    by_chat.setdefault(it["chatId"], []).append(it)
                self.assertEqual(len(by_chat.get("chat-big", [])), 20)
                self.assertEqual(len(by_chat.get("chat-small", [])), 5)
                self.assertEqual(res.get("chatHasMore"), {"chat-big": True})
                self.assertFalse(res.get("hasMore"))

                # 2. Expanding only chat-big via chatLimits loads all 25 turns of chat-big
                res2 = hub_bridge.handle_native_op(
                    "ops.groups",
                    {"lang": "zh-CN", "perChat": True, "chatLimits": {"chat-big": 40}},
                    state,
                )
                by_chat2: dict[str, list[dict]] = {}
                for it in res2["items"]:
                    by_chat2.setdefault(it["chatId"], []).append(it)
                self.assertEqual(len(by_chat2.get("chat-big", [])), 25)
                self.assertEqual(len(by_chat2.get("chat-small", [])), 5)
                self.assertEqual(res2.get("chatHasMore"), {})

                # 3. ops.detail uses targeted fast path without calling full-scan Store.activity
                target_card = by_chat["chat-big"][0]
                with patch.object(Store, "activity", side_effect=AssertionError("must use activity_for_detail fast path")):
                    det = hub_bridge.handle_native_op("ops.detail", {"groupId": target_card["id"], "lang": "zh-CN"}, state)
                self.assertIsNotNone(det.get("card"))
                self.assertEqual(det["card"]["id"], target_card["id"])
                self.assertEqual(det["card"]["steps"][0]["promptPreview"], "P" * 500)


if __name__ == "__main__":
    unittest.main()
