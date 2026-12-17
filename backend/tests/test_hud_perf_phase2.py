"""Phase 2 tests for HUD dirty-card delta tracking and StateBroadcastCoalescer enrichment."""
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
from gemini_bridge.gembridge_ext import hub_bridge, hub_hud_ops


def _make_card(card_id: str, title: str = "Card", status: str = "ok", extra: str = "") -> dict:
    card = {
        "id": card_id,
        "title": title,
        "status": status,
        "isActive": status == "running",
        "steps": [{"id": f"step-{card_id}", "summary": title}],
    }
    if extra:
        card["extra"] = extra
    return card


def _make_batch(
    version: str,
    cards: list[dict],
    *,
    archived_count: int = 0,
    active_calls: list[dict] | None = None,
    projects: list[dict] | None = None,
    approvals: list[dict] | None = None,
) -> dict:
    return {
        "dashboard": {
            "projects": projects if projects is not None else [{"id": "demo", "path": "E:/demo"}],
            "activeCalls": active_calls if active_calls is not None else [],
        },
        "approvals": approvals if approvals is not None else [],
        "ops": {
            "items": cards,
            "count": len(cards),
            "activeCount": sum(1 for c in cards if c.get("isActive")),
            "archivedCount": archived_count,
        },
        "timeline": None,
        "stateVersion": version,
    }


class TestHudPerfPhase2(unittest.TestCase):
    def tearDown(self) -> None:
        hub_hud_ops._HUD_DELTA_TRACKER.clear()

    def test_delta_no_baseline_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            tracker = hub_hud_ops.HudDeltaTracker()
            called = False

            def fake_batch(_dir: Path, _req: dict) -> dict:
                nonlocal called
                called = True
                return _make_batch("v1:aaa", [_make_card("c1")])

            res = hub_hud_ops.build_hud_delta(state, lang="zh-CN", _hud_batch_fn=fake_batch, tracker=tracker)
            self.assertIsNone(res)
            self.assertFalse(called)

    def test_delta_single_card_upsert_unchanged_and_remove(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            tracker = hub_hud_ops.HudDeltaTracker()

            c1 = _make_card("c1", "First")
            c2 = _make_card("c2", "Second")
            baseline = _make_batch("v1:100", [c1, c2], archived_count=2)
            tracker.update(state, "zh-CN", baseline)

            # 1. Single card changed -> upserts len=1, accurate versions, no projects/approvals
            c2_mod = _make_card("c2", "Second Updated", status="running")
            seen_reqs: list[dict] = []

            def fake_batch_mod(_dir: Path, req: dict) -> dict:
                seen_reqs.append(dict(req))
                return _make_batch(
                    "v1:200",
                    [c2_mod, c1],
                    archived_count=2,
                    active_calls=[{"callId": "call-1"}],
                )

            delta = hub_hud_ops.build_hud_delta(state, lang="zh-CN", _hud_batch_fn=fake_batch_mod, tracker=tracker)
            self.assertEqual(
                seen_reqs,
                [{"lang": "zh-CN", "ifNoneMatch": "v1:100", "_skipDeltaTracker": True}],
            )
            self.assertIsNotNone(delta)
            assert delta is not None
            self.assertEqual(delta["mode"], "delta")
            self.assertEqual(delta["lang"], "zh-CN")
            self.assertEqual(delta["prevStateVersion"], "v1:100")
            self.assertEqual(delta["stateVersion"], "v1:200")
            self.assertEqual(len(delta["upserts"]), 1)
            self.assertEqual(delta["upserts"][0]["id"], "c2")
            self.assertEqual(delta["upserts"][0]["title"], "Second Updated")
            self.assertEqual(delta["removedIds"], [])
            self.assertEqual(delta["orderIds"], ["c2", "c1"])
            self.assertEqual(delta["archivedCount"], 2)
            self.assertEqual(delta["activeCalls"], [{"callId": "call-1"}])
            self.assertNotIn("projects", delta)
            self.assertNotIn("approvals", delta)

            # 2. Unchanged (304) -> returns None
            def fake_batch_unchanged(_dir: Path, req: dict) -> dict:
                self.assertEqual(req["ifNoneMatch"], "v1:200")
                return {"unchanged": True, "stateVersion": "v1:200"}

            self.assertIsNone(
                hub_hud_ops.build_hud_delta(state, lang="zh-CN", _hud_batch_fn=fake_batch_unchanged, tracker=tracker)
            )

            # 3. Card removed + projects/approvals changed -> removedIds populated and optional fields attached
            def fake_batch_removed(_dir: Path, req: dict) -> dict:
                self.assertEqual(req["ifNoneMatch"], "v1:200")
                return _make_batch(
                    "v1:300",
                    [c1],
                    archived_count=3,
                    projects=[{"id": "demo", "path": "E:/demo"}, {"id": "p2", "path": "E:/p2"}],
                    approvals=[{"id": "apr-1", "status": "pending"}],
                )

            delta_rm = hub_hud_ops.build_hud_delta(
                state, lang="zh-CN", _hud_batch_fn=fake_batch_removed, tracker=tracker
            )
            self.assertIsNotNone(delta_rm)
            assert delta_rm is not None
            self.assertEqual(delta_rm["prevStateVersion"], "v1:200")
            self.assertEqual(delta_rm["stateVersion"], "v1:300")
            self.assertEqual(delta_rm["upserts"], [])
            self.assertEqual(delta_rm["removedIds"], ["c2"])
            self.assertEqual(delta_rm["orderIds"], ["c1"])
            self.assertEqual(delta_rm["archivedCount"], 3)
            self.assertEqual(len(delta_rm["projects"]), 2)
            self.assertEqual(delta_rm["approvals"], [{"id": "apr-1", "status": "pending"}])

    def test_delta_overflow_upserts_and_bytes_fall_back_to_none_and_update_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            tracker = hub_hud_ops.HudDeltaTracker()
            tracker.update(state, "zh-CN", _make_batch("v1:init", [_make_card("c0")]))

            # > 12 changed cards falls back to None, but updates baseline to v1:many
            many_cards = [_make_card(f"c{i}", f"Card {i}") for i in range(13)]
            res_many = hub_hud_ops.build_hud_delta(
                state,
                lang="zh-CN",
                _hud_batch_fn=lambda _d, _r: _make_batch("v1:many", many_cards),
                tracker=tracker,
            )
            self.assertIsNone(res_many)
            snap_after_many = tracker.get(state, "zh-CN")
            self.assertIsNotNone(snap_after_many)
            assert snap_after_many is not None
            self.assertEqual(snap_after_many["stateVersion"], "v1:many")

            # > 65536 bytes falls back to None, but updates baseline to v1:huge
            huge_card = _make_card("c0", "Huge", extra="X" * 70000)
            res_huge = hub_hud_ops.build_hud_delta(
                state,
                lang="zh-CN",
                _hud_batch_fn=lambda _d, _r: _make_batch("v1:huge", [huge_card, *many_cards[1:]]),
                tracker=tracker,
            )
            self.assertIsNone(res_huge)
            snap_after_huge = tracker.get(state, "zh-CN")
            self.assertIsNotNone(snap_after_huge)
            assert snap_after_huge is not None
            self.assertEqual(snap_after_huge["stateVersion"], "v1:huge")

    def test_hud_batch_auto_updates_baseline_only_without_custom_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            instance = "inst-p2"
            store = Store(state / "control.sqlite3")
            with store.tx() as db:
                db.execute("INSERT INTO catalogs VALUES (?, ?)", (instance, '{"projects": {}}'))

            with (
                patch.object(native_host, "health", return_value=(instance, {"origin": instance})),
                patch.object(hub_bridge, "get_multi_engine_manager") as manager,
                patch.object(hub_hud_ops, "_active_chat_for_hud", return_value=None),
            ):
                manager.return_value.list_jobs.return_value = []

                # Custom limit must NOT populate delta baseline
                hub_bridge._hud_batch(state, {"limit": 5, "lang": "zh-CN"})
                self.assertIsNone(hub_hud_ops._HUD_DELTA_TRACKER.get(state, "zh-CN"))

                # Default hud_batch populates baseline
                full = hub_bridge._hud_batch(state, {"lang": "zh-CN"})
                snap = hub_hud_ops._HUD_DELTA_TRACKER.get(state, "zh-CN")
                self.assertIsNotNone(snap)
                assert snap is not None
                self.assertEqual(snap["stateVersion"], full["stateVersion"])

                # Unchanged state via hub_bridge._hud_delta returns None
                self.assertIsNone(hub_bridge._hud_delta(state, lang="zh-CN"))

                # Mutate DB with a new activity row -> hub_bridge._hud_delta returns delta dict with 1 upsert
                store.sync_links(instance, {"cid-delta": "Gemini · demo"})
                with store.tx() as db:
                    db.execute(
                        """INSERT INTO activity
                           (aid, cid, project, action, status, created, summary, log, job_id, chat_id, chat_title, turn_id, turn_prompt, call_id, started)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            "aid-delta-1", "cid-delta", "demo", "read_lines", "ok", 1700000200.0,
                            "read delta file", "", "", "chat-delta", "Delta Chat",
                            "turn-delta-1", "check delta", "call-delta-1", 1700000199.0,
                        ),
                    )
                delta = hub_bridge._hud_delta(state, lang="zh-CN")
                self.assertIsNotNone(delta)
                assert delta is not None
                self.assertEqual(delta["mode"], "delta")
                self.assertEqual(delta["prevStateVersion"], full["stateVersion"])
                self.assertNotEqual(delta["stateVersion"], full["stateVersion"])
                self.assertEqual(len(delta["upserts"]), 1)

    def test_coalescer_payload_enricher_nonblocking_attach_and_fallback(self) -> None:
        # 1. _merge_payload clears stale delta
        merged = desktop_ui.StateBroadcastCoalescer._merge_payload(
            {"reason": "state", "delta": {"mode": "delta", "stateVersion": "v1:old"}},
            {"reason": "quota", "engine": "codex", "delta": {"mode": "delta", "stateVersion": "v1:in"}},
        )
        self.assertEqual(merged["reason"], "quota")
        self.assertEqual(merged["engine"], "codex")
        self.assertNotIn("delta", merged)

        # 2. Enricher runs on background thread (non-blocking submit) and attaches delta
        eval_calls: list[str] = []
        done = threading.Event()
        enricher_threads: list[int] = []

        class _FakeWin:
            def evaluate_js(self, js: str) -> None:
                eval_calls.append(js)
                done.set()

        fake_win = _FakeWin()

        def slow_enricher(payload: dict) -> dict:
            enricher_threads.append(threading.get_ident())
            time.sleep(0.08)
            payload["delta"] = {"mode": "delta", "stateVersion": "v1:abc", "upserts": [{"id": "c1"}]}
            return payload

        coalescer = desktop_ui.StateBroadcastCoalescer(
            lambda: [fake_win],
            payload_enricher=slow_enricher,
        )
        try:
            main_tid = threading.get_ident()
            t0 = time.monotonic()
            coalescer.submit({"reason": "state"})
            submit_elapsed = time.monotonic() - t0
            self.assertLess(submit_elapsed, 0.05)
            self.assertTrue(done.wait(timeout=2.0))
            self.assertEqual(len(enricher_threads), 1)
            self.assertNotEqual(enricher_threads[0], main_tid)
            self.assertEqual(len(eval_calls), 1)
            js_payload = eval_calls[0]
            self.assertIn('"mode": "delta"', js_payload)
            self.assertIn('"stateVersion": "v1:abc"', js_payload)
        finally:
            coalescer.stop()

        # 3. Enricher raising exception falls back cleanly to original payload
        eval_calls2: list[str] = []
        done2 = threading.Event()

        class _FakeWin2:
            def evaluate_js(self, js: str) -> None:
                eval_calls2.append(js)
                done2.set()

        fake_win2 = _FakeWin2()

        def failing_enricher(_payload: dict) -> dict:
            raise RuntimeError("boom")

        coalescer2 = desktop_ui.StateBroadcastCoalescer(
            lambda: [fake_win2],
            payload_enricher=failing_enricher,
        )
        try:
            coalescer2.submit({"reason": "state", "tag": "orig"})
            self.assertTrue(done2.wait(timeout=2.0))
            self.assertEqual(len(eval_calls2), 1)
            prefix = "(window.__gbOnStateChanged ? window.__gbOnStateChanged("
            suffix = ") : (window.__gbRefreshArchive && window.__gbRefreshArchive()))"
            raw_json = eval_calls2[0].removeprefix(prefix).removesuffix(suffix)
            decoded = json.loads(raw_json)
            self.assertEqual(decoded, {"reason": "state", "tag": "orig"})
        finally:
            coalescer2.stop()

    def test_delta_stale_snapshot_guard_transient_none_and_hud_only_broadcast(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            tracker = hub_hud_ops.HudDeltaTracker()
            snap_new = tracker.build_snapshot(
                {
                    "stateVersion": "v1:new",
                    "dashboard": {"activeCalls": [], "projects": [{"id": "p1"}]},
                    "approvals": {"items": [{"id": "a1"}]},
                    "ops": {"items": [{"id": "c1", "title": "New"}], "archivedCount": 0},
                },
                captured_ns=2000,
            )
            snap_old = tracker.build_snapshot(
                {
                    "stateVersion": "v1:old",
                    "dashboard": {"activeCalls": [], "projects": []},
                    "approvals": {"items": []},
                    "ops": {"items": [{"id": "c1", "title": "Old"}], "archivedCount": 0},
                },
                captured_ns=1000,
            )
            assert snap_new is not None and snap_old is not None
            self.assertTrue(tracker.set_snapshot(state, "zh-CN", snap_new))
            self.assertFalse(tracker.set_snapshot(state, "zh-CN", snap_old))
            self.assertEqual(tracker.get(state, "zh-CN")["stateVersion"], "v1:new")

            # Transient dashboard=None and approvals=None must omit those fields instead of clearing HUD
            delta = hub_hud_ops.build_hud_delta(
                state,
                lang="zh-CN",
                tracker=tracker,
                _hud_batch_fn=lambda _d, req: {
                    "stateVersion": "v1:next",
                    "dashboard": None,
                    "approvals": None,
                    "ops": {"items": [{"id": "c1", "title": "Updated"}], "archivedCount": 0},
                } if req.get("_skipDeltaTracker") else {},
            )
            self.assertIsNotNone(delta)
            assert delta is not None
            self.assertNotIn("projects", delta)
            self.assertNotIn("activeCalls", delta)
            self.assertNotIn("approvals", delta)

        # Multi-window broadcast sends delta ONLY to HUD window
        main_calls: list[str] = []
        hud_calls: list[str] = []
        done = threading.Event()

        class _Win:
            def __init__(self, sink: list[str], mark_done: bool = False):
                self._sink = sink
                self._mark_done = mark_done

            def evaluate_js(self, js: str) -> None:
                self._sink.append(js)
                if self._mark_done:
                    done.set()

        main_win = _Win(main_calls)
        hud_win = _Win(hud_calls, mark_done=True)
        coalescer = desktop_ui.StateBroadcastCoalescer(
            lambda: [main_win, hud_win],
            payload_enricher=lambda p: {**p, "delta": {"mode": "delta", "stateVersion": "v1:x"}},
            delta_target_predicate=lambda w: w is hud_win,
        )
        try:
            coalescer.submit({"reason": "state"})
            self.assertTrue(done.wait(timeout=2.0))
            self.assertEqual(len(main_calls), 1)
            self.assertEqual(len(hud_calls), 1)
            self.assertNotIn('"delta"', main_calls[0])
            self.assertIn('"delta"', hud_calls[0])
        finally:
            coalescer.stop()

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
                patch.object(hub_bridge, "get_multi_engine_manager") as manager,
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
