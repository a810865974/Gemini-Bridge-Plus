"""Unit tests for DesktopRuntime, BackgroundOpCache, desktop_prefs SSOT, and shared gemini_uia primitives."""

from __future__ import annotations

from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from gemini_bridge.desktop_ui import (
    ApprovalWatcher,
    BackgroundOpCache,
    DesktopRuntime,
    ServiceController,
    load_desktop_prefs,
    load_hud_max_items,
    normalize_hud_page_size,
    save_desktop_prefs,
)
from gemini_bridge.gembridge_ext.desktop_prefs import (
    CONSOLE_SETTING_KEYS,
    DEFAULT_DESKTOP_PREFS,
    DEFAULT_HUD_MAX_ITEMS,
    update_desktop_pref,
    update_desktop_prefs,
)
from gemini_bridge.gembridge_ext.gemini_uia import (
    EDIT_PROMPT_LABELS,
    USER_QUERY_AID_RE,
    is_awaiting_consent_name,
    is_generating_node,
    is_user_prompt_name,
    parse_user_query_turn_seq,
)
from gemini_bridge.gembridge_ext.mention_pill import AutoMentionController
from gemini_bridge.gembridge_ext.win32_dock import Win32DockFollower


class _FakeWindow:
    def __init__(self, hwnd: int) -> None:
        self.hwnd = hwnd


class _FakeWatcher:
    def __init__(self, active_calls: int = 0, pending: bool = False) -> None:
        self._active = active_calls
        self._pending = pending

    @property
    def active_calls_count(self) -> int:
        return self._active

    @property
    def has_pending_approvals(self) -> bool:
        return self._pending


class DesktopPrefsSsotTests(unittest.TestCase):
    def test_normalize_and_load_hud_max_items(self) -> None:
        self.assertEqual(normalize_hud_page_size(None), DEFAULT_HUD_MAX_ITEMS)
        self.assertEqual(normalize_hud_page_size(0), 20)
        self.assertEqual(normalize_hud_page_size(25), 20)
        self.assertEqual(normalize_hud_page_size(50), 50)
        self.assertEqual(normalize_hud_page_size(60), 50)
        self.assertEqual(normalize_hud_page_size(200), 100)

        with tempfile.TemporaryDirectory() as tmp:
            sd = Path(tmp)
            self.assertEqual(load_hud_max_items(sd), 20)
            update_desktop_pref(sd, "hudMaxItems", 50)
            self.assertEqual(load_hud_max_items(sd), 50)

    def test_update_desktop_prefs_respects_allowed_keys_and_live_service_reads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sd = Path(tmp)
            save_desktop_prefs(sd, {"mode": "serve", "port": 48111, "theme": "sage"})
            updated = update_desktop_prefs(
                sd,
                {"theme": "dark", "mode": "tunnel", "hudMaxItems": 100},
                allowed_keys=CONSOLE_SETTING_KEYS,
            )
            self.assertEqual(updated["theme"], "dark")
            self.assertEqual(updated["hudMaxItems"], 100)
            self.assertEqual(updated["mode"], "serve")

            ctrl = ServiceController(sd, runner=lambda *a, **kw: None)
            self.assertFalse(hasattr(ctrl, "_prefs"))
            self.assertEqual(ctrl.status()["prefs"]["theme"], "dark")

            # Live disk edits are immediately visible in status() without stale shadow copies
            update_desktop_pref(sd, "theme", "light")
            update_desktop_pref(sd, "autoMentionPillVisible", False)
            live = ctrl.status()["prefs"]
            self.assertEqual(live["theme"], "light")
            self.assertFalse(live["autoMentionPillVisible"])

    def test_task_detail_filter_and_diff_mode_persisted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sd = Path(tmp)
            updated = update_desktop_prefs(
                sd,
                {"taskDetailFileFilter": {"prod": True, "test": False}, "taskDetailDiffMode": "split"},
                allowed_keys=CONSOLE_SETTING_KEYS,
            )
            self.assertEqual(updated["taskDetailFileFilter"], {"prod": True, "test": False})
            self.assertEqual(updated["taskDetailDiffMode"], "split")
            reloaded = load_desktop_prefs(sd)
            self.assertEqual(reloaded["taskDetailFileFilter"], {"prod": True, "test": False})
            self.assertEqual(reloaded["taskDetailDiffMode"], "split")
            fallback = update_desktop_prefs(
                sd,
                {"taskDetailFileFilter": "bad", "taskDetailDiffMode": "invalid"},
                allowed_keys=CONSOLE_SETTING_KEYS,
            )
            self.assertEqual(fallback["taskDetailFileFilter"], {"prod": True, "test": True})
            self.assertEqual(fallback["taskDetailDiffMode"], "unified")

    def test_animation_prefs_persisted_zero_preserved_and_clamped(self) -> None:
        defaults = DEFAULT_DESKTOP_PREFS["animationPrefs"]
        with tempfile.TemporaryDirectory() as tmp:
            sd = Path(tmp)
            self.assertEqual(load_desktop_prefs(sd)["animationPrefs"], defaults)

            updated = update_desktop_prefs(
                sd,
                {
                    "animationPrefs": {
                        "enterMs": 0,
                        "drawerMs": -50,
                        "viewMs": 2500,
                        "morphMs": True,
                        "staggerMs": False,
                        "loadDelayMs": "bad",
                    }
                },
                allowed_keys=CONSOLE_SETTING_KEYS,
            )
            expected = {
                "enterMs": 0,
                "drawerMs": 0,
                "viewMs": 1000,
                "morphMs": defaults["morphMs"],
                "staggerMs": defaults["staggerMs"],
                "loadDelayMs": defaults["loadDelayMs"],
            }
            self.assertEqual(updated["animationPrefs"], expected)
            self.assertEqual(load_desktop_prefs(sd)["animationPrefs"], expected)

            fallback = update_desktop_prefs(
                sd,
                {"animationPrefs": "invalid"},
                allowed_keys=CONSOLE_SETTING_KEYS,
            )
            self.assertEqual(fallback["animationPrefs"], defaults)


class DesktopRuntimeTests(unittest.TestCase):
    def test_window_handles_excludes_broadcasts_and_watcher_queries(self) -> None:
        main_w = _FakeWindow(101)
        hud_w = _FakeWindow(202)
        detail_w = _FakeWindow(303)
        archive_w = _FakeWindow(404)
        pill_w = _FakeWindow(505)

        rt = DesktopRuntime(
            hwnd_resolver=lambda w: w.hwnd if w is not None else 0,
            main_window=main_w,
            main_visible=True,
        )
        rt.set_hud_window(hud_w, visible=True)
        rt.set_detail_window(detail_w, visible=False)
        rt.set_archive_window(archive_w, visible=True)
        rt.set_pill_window(pill_w)

        self.assertEqual(rt.get_main_hwnd(), 101)
        self.assertEqual(rt.get_hud_hwnd(), 202)
        self.assertEqual(rt.get_pill_hwnd(), 505)
        # HUD hwnd is intentionally excluded from get_exclude_hwnds (Win32DockFollower adds it)
        self.assertEqual(rt.get_exclude_hwnds(), {101, 303, 404, 505})
        self.assertEqual(rt.collect_broadcast_targets(), [main_w, hud_w, archive_w])
        self.assertTrue(rt.is_hud_open())
        self.assertTrue(rt.is_archive_open())
        self.assertEqual(rt.secondary_windows(), (archive_w, detail_w, hud_w))

        # Detail hide sequence guard
        seq1 = rt.bump_detail_hide_seq()
        self.assertTrue(rt.should_hide_detail(seq1))
        rt.set_detail_visible(True)
        self.assertFalse(rt.should_hide_detail(seq1))
        rt.clear_detail_window_if(detail_w)
        self.assertIsNone(rt.detail_window)

        # Watcher read-only queries & notifier isolation
        self.assertFalse(rt.has_active_calls())
        self.assertFalse(rt.has_pending_approvals())
        rt.set_watcher(_FakeWatcher(active_calls=2, pending=True))
        self.assertTrue(rt.has_active_calls())
        self.assertTrue(rt.has_pending_approvals())

        seen: list[dict] = []
        rt.set_state_notifier(seen.append)
        rt.notify_state_change({"reason": "auto_mention_pref"})
        self.assertEqual(seen, [{"reason": "auto_mention_pref"}])

        rt.set_state_notifier(lambda _p: (_ for _ in ()).throw(RuntimeError("boom")))
        rt.notify_state_change({"reason": "ignored"})

    def test_public_readonly_apis_on_dock_follower_and_approval_watcher(self) -> None:
        follower = Win32DockFollower(
            get_hud_hwnd=lambda: 99,
            get_exclude_hwnds=lambda: {11, 22},
        )
        self.assertFalse(follower.is_enabled())
        self.assertFalse(follower.minimized_by_target)
        self.assertEqual(follower.get_last_target_hwnd(), 0)
        self.assertEqual(follower.get_exclude_hwnds(), {11, 22, 99})

        with tempfile.TemporaryDirectory() as tmp:
            watcher = ApprovalWatcher(
                Path(tmp),
                on_new_pending=lambda _ids: None,
                on_all_cleared=lambda: None,
            )
            self.assertEqual(watcher.active_calls_count, 0)
            self.assertFalse(watcher.has_pending_approvals)

    def test_auto_mention_controller_fallback_tracking_and_master_toggle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sd = Path(tmp)
            rt = DesktopRuntime(hwnd_resolver=lambda w: w.hwnd if w is not None else 0, main_window=_FakeWindow(10))
            follower = Win32DockFollower(get_hud_hwnd=lambda: 0, get_exclude_hwnds=rt.get_exclude_hwnds)
            events: list[dict] = []
            rt.set_state_notifier(events.append)

            ctrl = AutoMentionController(
                sd, follower, rt, load_prefs=load_desktop_prefs, update_pref=update_desktop_pref,
            )
            bounds_updates: list[tuple] = []
            ctrl.pill.update_bounds = lambda th, rect, vis: bounds_updates.append((th, rect, vis))  # type: ignore[method-assign]

            # Dock disabled -> falls back to find_gemini_target_hwnd + get_window_rect
            with (
                patch("gemini_bridge.gembridge_ext.win32_dock.find_gemini_target_hwnd", return_value={"hwnd": 777, "minimized": False}),
                patch("gemini_bridge.gembridge_ext.win32_dock.get_window_rect", return_value=(0, 0, 1200, 800)),
            ):
                self.assertEqual(ctrl._get_target_hwnd(), 777)
            self.assertEqual(bounds_updates[-1], (777, (0, 0, 1200, 800), True))

            # Plan A master toggle off via _hide_pill syncs pref, watcher, pill, and runtime notifier
            ctrl._hide_pill()
            self.assertFalse(load_desktop_prefs(sd)["autoMentionPillVisible"])
            self.assertFalse(ctrl.watcher.state.enabled)
            self.assertEqual(events[-1], {"reason": "auto_mention_pref"})

            # stop() clears the dock follower's bounds callback cleanly
            follower.set_on_target_bounds(lambda *a: None)
            self.assertIsNotNone(follower._on_target_bounds)
            ctrl.stop()
            self.assertIsNone(follower._on_target_bounds)


class BackgroundOpCacheTests(unittest.TestCase):
    def test_ttl_version_and_invalidate_discards_stale_inflight_result(self) -> None:
        entered = threading.Event()
        release = threading.Event()
        calls: list[dict] = []

        def fake_dispatch(req: dict) -> dict:
            calls.append(dict(req))
            if len(calls) == 1:
                entered.set()
                release.wait(timeout=2.0)
                return {"v": 1, "ok": True, "data": {"seq": 1}}
            return {"v": 1, "ok": True, "data": {"seq": len(calls)}}

        cache = BackgroundOpCache(fake_dispatch, ttls={"hub.status": 5.0})

        with patch("gemini_bridge.desktop_ui.time.monotonic", return_value=100.0) as clock:
            r1 = cache.request("hub.status", {"v": 1, "op": "hub.status"}, refresh=True)
            self.assertTrue(r1["data"]["pending"])
            self.assertEqual(r1["data"]["version"], 0)
            self.assertTrue(entered.wait(timeout=1.0))

            # Invalidate with fresh snapshot while worker #1 is still in flight
            ver = cache.invalidate("hub.status", snapshot={"seq": 99})
            self.assertEqual(ver, 1)

            # Release worker #1; its stale result must NOT overwrite snapshot={"seq": 99}
            release.set()
            for _ in range(30):
                polled = cache.request("hub.status", {"v": 1, "op": "hub.status"}, refresh=False)
                if not polled["data"]["pending"]:
                    break
                threading.Event().wait(0.01)
            self.assertEqual(polled["data"], {"pending": False, "snapshot": {"seq": 99}, "version": 1})

            # Within TTL, refresh=True reuses cached snapshot without launching a worker
            r_fresh = cache.request("hub.status", {"v": 1, "op": "hub.status"}, refresh=True)
            self.assertFalse(r_fresh["data"]["pending"])
            self.assertEqual(len(calls), 1)

            # After TTL expires, refresh=True triggers a new worker and bumps version to 2
            clock.return_value = 106.0
            cache.request("hub.status", {"v": 1, "op": "hub.status"}, refresh=True)
            final = None
            for _ in range(40):
                final = cache.request("hub.status", {"v": 1, "op": "hub.status"}, refresh=False)
                if not final["data"]["pending"] and final["data"]["version"] == 2:
                    break
                threading.Event().wait(0.01)
            self.assertIsNotNone(final)
            self.assertEqual(final["data"], {"pending": False, "snapshot": {"seq": 2}, "version": 2})


class SharedGeminiUiaPrimitivesTests(unittest.TestCase):
    def test_predicates_and_constants(self) -> None:
        self.assertIn("edit prompt", EDIT_PROMPT_LABELS)

        self.assertTrue(is_generating_node("", "foo thinking-header bar"))
        self.assertFalse(is_generating_node("", "thinking-header done"))
        self.assertTrue(is_generating_node("修改", "mat-mdc-button mat-mdc-button-disabled"))
        self.assertFalse(is_generating_node("修改", "mat-mdc-button"))

        self.assertEqual(parse_user_query_turn_seq("user-query-content-42"), 42)
        self.assertIsNone(parse_user_query_turn_seq("other-id-42"))
        self.assertIsNotNone(USER_QUERY_AID_RE.match("user-query-content-0"))

        self.assertTrue(is_user_prompt_name("你说 你好"))
        self.assertTrue(is_user_prompt_name("You said hi"))
        self.assertFalse(is_user_prompt_name("Gemini replied"))
        self.assertTrue(is_awaiting_consent_name("正在等待你输入"))
        self.assertTrue(is_awaiting_consent_name("Waiting for your input"))


if __name__ == "__main__":
    unittest.main()
