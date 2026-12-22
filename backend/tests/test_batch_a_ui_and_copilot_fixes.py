"""Unit tests for Batch A: chat bubble UI contracts, Copilot live model callback,
Copilot owned-chat pruner, and HUD scroll-preservation fixes."""
from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from gemini_bridge.gembridge_ext.copilot_web import chat_pruner
from gemini_bridge.gembridge_ext.copilot_web.driver import CopilotWebDriver, CopilotWebResult
from gemini_bridge.gembridge_ext.multi_engine import copilot_web_runner

REPO_ROOT = Path(__file__).resolve().parents[2]


class TestCopilotLiveModelCallback(unittest.TestCase):
    def test_runner_emits_initial_model_before_ask_finishes(self) -> None:
        events: list[tuple[str, str]] = []

        async def fake_ensure(*_args, **_kwargs):
            return False, 120.0

        async def fake_ask(self, prompt, **kwargs):
            # Initial model label should already have been emitted before ask completes.
            self.seen_events_at_ask = list(events)
            cb = kwargs.get("on_model_applied")
            if cb:
                cb("Think Deeper", "")
            return CopilotWebResult(
                status="ok",
                text="done",
                tab_id="tab-1",
                url="https://copilot.cloud.microsoft/chats/abc123",
                model_label="Think Deeper",
            )

        with (
            patch.object(copilot_web_runner, "_ensure_copilot_chrome", side_effect=fake_ensure),
            patch.object(CopilotWebDriver, "ask", autospec=True, side_effect=fake_ask),
            patch.object(copilot_web_runner, "_maintain_owned_chats"),
        ):
            out = asyncio.run(
                copilot_web_runner.run_copilot_web_consult(
                    prompt="check model",
                    model="deep",
                    on_model_applied=lambda m, e: events.append((m, e)),
                )
            )

        self.assertEqual(out["status"], "completed")
        self.assertGreaterEqual(len(events), 2)
        self.assertEqual(events[0], ("深度思考", ""))
        self.assertEqual(events[1], ("Think Deeper", ""))

    def test_driver_prepare_and_submit_emits_selected_model_immediately(self) -> None:
        drv = CopilotWebDriver(port=9222)
        applied: list[tuple[str, str]] = []
        call_order: list[str] = []

        async def fake_wait_ready(*_args, **_kwargs):
            return {"ready": True, "url": "https://copilot.cloud.microsoft/chats/c1", "model_label": "快速响应"}

        async def fake_select_model(*_args, **_kwargs):
            call_order.append("select")
            return "深度思考"

        async def fake_submit(*_args, **_kwargs):
            call_order.append("submit")
            return True

        def on_model(m: str, e: str) -> None:
            call_order.append("callback")
            applied.append((m, e))

        with (
            patch.object(drv, "_wait_chat_ready", side_effect=fake_wait_ready),
            patch.object(drv, "_select_model", side_effect=fake_select_model),
            patch.object(drv, "_submit_prompt", side_effect=fake_submit),
        ):
            res = asyncio.run(
                drv._prepare_and_submit(
                    cdp=AsyncMock(),
                    tab={"id": "t1", "url": "https://copilot.cloud.microsoft/"},
                    clean_prompt="hello",
                    model="deep",
                    files=None,
                    attach_repo_root=None,
                    cancel_event=None,
                    on_progress=None,
                    total_deadline=9999999999.0,
                    t0=0.0,
                    cancelled=lambda: CopilotWebResult(status="cancelled"),
                    timed_out=lambda _u="": CopilotWebResult(status="timeout"),
                    on_model_applied=on_model,
                )
            )

        self.assertIsInstance(res, dict)
        self.assertEqual(applied, [("深度思考", "")])
        self.assertEqual(call_order, ["select", "callback", "submit"])


class TestCopilotChatPruner(unittest.TestCase):
    def test_prune_opens_sidebar_deletes_and_handles_pinned_and_already_gone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            port = 9222
            for idx in range(1, 9):
                chat_pruner.record_owned_chat(
                    state_dir, port, f"https://copilot.cloud.microsoft/chats/chat_{idx}"
                )
            # Keep newest 5 (chat_8..chat_4); candidates oldest-first: chat_1, chat_2, chat_3
            cands = chat_pruner.get_prune_candidates(state_dir, port, keep=5, exclude_chat_id="chat_8")
            self.assertEqual(cands, ["chat_1", "chat_2", "chat_3"])

            cdp = AsyncMock()
            eval_calls: list[str] = []

            async def fake_eval(expr: str, timeout: float = 4.0):
                eval_calls.append(expr)
                if len(eval_calls) == 1:
                    return {"ok": True, "opened": True}
                if "chat_1" in expr:
                    return {"status": "pinned"}
                if "chat_2" in expr:
                    return {"status": "deleted"}
                if "chat_3" in expr:
                    return {"status": "already_gone"}
                return {"status": "failed", "reason": "unexpected"}

            cdp.eval.side_effect = fake_eval
            summary = asyncio.run(
                chat_pruner.prune_old_owned_chats(
                    cdp, state_dir, port, keep=5, max_delete_per_turn=2, exclude_chat_id="chat_8"
                )
            )
            self.assertEqual(summary["skipped_pinned"], ["chat_1"])
            self.assertEqual(summary["deleted"], ["chat_2"])
            self.assertEqual(summary["already_gone"], ["chat_3"])
            self.assertEqual(summary["failed"], [])
            remaining = chat_pruner.get_prune_candidates(state_dir, port, keep=5)
            self.assertEqual(remaining, [])

    def test_prune_stops_cleanly_when_sidebar_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            port = 9222
            for idx in range(1, 7):
                chat_pruner.record_owned_chat(
                    state_dir, port, f"https://copilot.cloud.microsoft/chats/c_{idx}"
                )
            cdp = AsyncMock()
            cdp.eval.return_value = {"ok": False, "reason": "no_sidebar_toggle"}
            summary = asyncio.run(chat_pruner.prune_old_owned_chats(cdp, state_dir, port, keep=5))
            self.assertEqual(summary["deleted"], [])
            self.assertEqual(cdp.eval.await_count, 1)
            self.assertEqual(chat_pruner.get_prune_candidates(state_dir, port, keep=5), ["c_1"])

    def test_prune_dismisses_popups_on_delete_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            port = 9222
            for idx in range(1, 7):
                chat_pruner.record_owned_chat(
                    state_dir, port, f"https://copilot.cloud.microsoft/chats/c_{idx}"
                )
            cdp = AsyncMock()
            cdp.eval.side_effect = [
                {"ok": True, "opened": False},
                {"status": "failed", "reason": "no_menu_opened"},
                {"ok": True},  # _DISMISS_POPUPS_JS
            ]
            summary = asyncio.run(chat_pruner.prune_old_owned_chats(cdp, state_dir, port, keep=5))
            self.assertEqual(summary["failed"], ["c_1"])
            self.assertEqual(summary["deleted"], [])
            self.assertGreaterEqual(cdp.send.await_count, 2)  # Escape keyDown + keyUp

    def test_delete_script_supports_hover_and_fluent_ui_menus(self) -> None:
        self.assertIn("pointerenter", chat_pruner._DELETE)
        self.assertIn(".fui-MenuPopover", chat_pruner._DELETE)
        self.assertIn(".fui-MenuItem", chat_pruner._DELETE)
        self.assertIn(".fui-DialogSurface", chat_pruner._DELETE)
        self.assertIn("sidebar-toggle", chat_pruner._ENSURE_SIDEBAR_JS)


class TestUiBatchAContracts(unittest.TestCase):
    def test_ops_chat_and_task_detail_have_stop_and_dispatch_header(self) -> None:
        ops_chat = (REPO_ROOT / "desktop_ui_v2" / "ops_chat.js").read_text(encoding="utf-8")
        task_detail = (REPO_ROOT / "desktop_ui_v2" / "task_detail.js").read_text(encoding="utf-8")
        task_css = (REPO_ROOT / "desktop_ui_v2" / "task_detail.css").read_text(encoding="utf-8")

        self.assertIn("data-cancel-job-id", ops_chat)
        self.assertIn("td-chat-stop-btn", ops_chat)
        self.assertIn("td-dispatch-head", ops_chat)
        self.assertIn("td-dispatch-pill", ops_chat)
        self.assertIn("td-dispatch-err-icon", ops_chat)
        self.assertIn("Gemini · 派发", ops_chat)
        self.assertIn("Gemini · Dispatch", ops_chat)
        self.assertIn("planTurnNodes", ops_chat)

        self.assertIn("[data-cancel-job-id]", task_detail)
        self.assertIn("multi_engine.jobs.cancel", task_detail)
        self.assertIn("e.stopPropagation()", task_detail)

        self.assertIn(".td-chat-stop-btn", task_css)
        self.assertIn(".td-dispatch-head", task_css)
        self.assertIn(".td-dispatch-pill.is-error", task_css)

    def test_hud_scroll_preservation_contracts(self) -> None:
        collapse_js = (REPO_ROOT / "desktop_ui_v2" / "collapse_anim.js").read_text(encoding="utf-8")
        hud_cards = (REPO_ROOT / "desktop_ui_v2" / "hud_cards.js").read_text(encoding="utf-8")
        hud_js = (REPO_ROOT / "desktop_ui_v2" / "hud.js").read_text(encoding="utf-8")

        self.assertIn("captureScrollAncestors", collapse_js)
        self.assertIn("restoreScrollAncestors", collapse_js)
        self.assertIn("captureScrollPositions", hud_cards)
        self.assertIn("restoreScrollPositions", hud_cards)
        self.assertIn("_suppressWaterfallScrollUntil", hud_js)


if __name__ == "__main__":
    unittest.main()
