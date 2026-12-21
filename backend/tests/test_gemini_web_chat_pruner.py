"""Unit tests for clone-owned Gemini Web chat pruning."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from gemini_bridge.gembridge_ext.gemini_web.chat_pruner import (  # noqa: E402
    DEFAULT_MAX_OWNED_CHATS,
    MAX_REGISTRY_RECORDS,
    extract_gemini_chat_id,
    get_prune_candidates,
    prune_old_owned_chats,
    record_owned_chat,
    remove_owned_chats,
)
from gemini_bridge.gembridge_ext.multi_engine.gemini_web_runner import (  # noqa: E402
    _maybe_prune_owned_chats,
)


class _FakeCdp:
    def __init__(self, responses: dict[str, object] | None = None, *, raise_on: str = "") -> None:
        self.responses = dict(responses or {})
        self.raise_on = raise_on
        self.evals: list[str] = []
        self.sends: list[tuple[str, dict | None]] = []

    async def send(self, method: str, params: dict | None = None, **_: object) -> dict:
        self.sends.append((method, params))
        return {}

    async def eval(self, expression: str, **_: object) -> object:
        self.evals.append(expression)
        if "hasItems" in expression:
            return {"ok": True, "opened": False}
        if "Escape" in expression:
            return {"ok": True}
        if self.raise_on and self.raise_on in expression:
            raise RuntimeError("simulated cdp failure")
        for chat_id, resp in self.responses.items():
            if f'const chatId = "{chat_id}"' in expression:
                if isinstance(resp, Exception):
                    raise resp
                return resp
        return {"status": "already_gone"}


class _FakePool:
    def __init__(self, cdp: _FakeCdp) -> None:
        self.cdp = cdp
        self.leased: list[tuple[str | None, bool]] = []

    @asynccontextmanager
    async def lease_tab(self, preferred_tab_id=None, new_chat=False, **_: object):
        self.leased.append((preferred_tab_id, bool(new_chat)))
        yield SimpleNamespace(cdp=self.cdp, tab_id=preferred_tab_id or "tab-1")


class TestExtractGeminiChatId(unittest.TestCase):
    def test_valid_urls(self) -> None:
        self.assertEqual(
            extract_gemini_chat_id("https://gemini.google.com/app/abc123def456"),
            "abc123def456",
        )
        self.assertEqual(
            extract_gemini_chat_id("https://gemini.google.com/u/1/app/xyz_789-012?hl=zh-CN#frag"),
            "xyz_789-012",
        )

    def test_invalid_and_bare_urls(self) -> None:
        self.assertIsNone(extract_gemini_chat_id("https://gemini.google.com/app"))
        self.assertIsNone(extract_gemini_chat_id("https://gemini.google.com/app/"))
        self.assertIsNone(extract_gemini_chat_id("https://gemini.google.com/app?q=1"))
        self.assertIsNone(extract_gemini_chat_id("https://example.com/app/abc123def456"))
        self.assertIsNone(extract_gemini_chat_id("http://gemini.google.com/app/abc123def456"))
        self.assertIsNone(extract_gemini_chat_id("https://gemini.google.com/app/bad$id"))
        self.assertIsNone(extract_gemini_chat_id(""))


class TestOwnedChatRegistry(unittest.TestCase):
    def _seed(self, state_dir: Path, port: int, count: int) -> list[str]:
        ids: list[str] = []
        for idx in range(1, count + 1):
            cid = f"chat_{idx:03d}"
            with patch(
                "gemini_bridge.gembridge_ext.gemini_web.chat_pruner.time.time",
                return_value=1000.0 + idx,
            ):
                recorded = record_owned_chat(state_dir, port, f"https://gemini.google.com/app/{cid}")
            self.assertEqual(recorded, cid)
            ids.append(cid)
        return ids

    def test_seven_chats_keep_five_returns_oldest_two(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            self.assertEqual(DEFAULT_MAX_OWNED_CHATS, 5)
            self._seed(state_dir, 9222, 7)
            self.assertEqual(
                get_prune_candidates(state_dir, 9222, keep=DEFAULT_MAX_OWNED_CHATS),
                ["chat_001", "chat_002"],
            )
            self.assertEqual(
                get_prune_candidates(state_dir, 9222, exclude_chat_id="chat_001"),
                ["chat_002"],
            )
            # Unregistered manual chat ID is never returned as a candidate.
            self.assertNotIn("manual_chat_999", get_prune_candidates(state_dir, 9222, keep=0))

    def test_remove_owned_chats_and_registry_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            self._seed(state_dir, 9223, 12)
            remove_owned_chats(state_dir, 9223, ["chat_001", "nonexistent_chat"])
            self.assertEqual(get_prune_candidates(state_dir, 9223, keep=10), ["chat_002"])

            self._seed(state_dir, 9224, MAX_REGISTRY_RECORDS + 15)
            data = json.loads((state_dir / "gemini_web_owned_chats_9224.json").read_text(encoding="utf-8"))
            self.assertEqual(len(data["chats"]), MAX_REGISTRY_RECORDS)
            self.assertEqual(data["chats"][0]["id"], f"chat_{MAX_REGISTRY_RECORDS + 15:03d}")


class TestPruneOldOwnedChats(unittest.IsolatedAsyncioTestCase):
    def _seed(self, state_dir: Path, port: int, count: int) -> None:
        for idx in range(1, count + 1):
            with patch(
                "gemini_bridge.gembridge_ext.gemini_web.chat_pruner.time.time",
                return_value=2000.0 + idx,
            ):
                record_owned_chat(state_dir, port, f"https://gemini.google.com/app/owned_{idx:03d}")

    async def test_deleted_and_already_gone_remove_records(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            self._seed(state_dir, 9222, 11)
            cdp = _FakeCdp({
                "owned_001": {"status": "deleted"},
                "owned_002": {"status": "already_gone"},
            })
            with patch(
                "gemini_bridge.gembridge_ext.gemini_web.chat_pruner.time.time",
                return_value=3000.0,
            ):
                summary = await prune_old_owned_chats(
                    cdp,
                    state_dir,
                    9222,
                    keep=10,
                    current_url="https://gemini.google.com/app/owned_012",
                    max_delete_per_turn=2,
                )
            self.assertEqual(summary["recorded"], "owned_012")
            self.assertEqual(summary["deleted"], ["owned_001"])
            self.assertEqual(summary["already_gone"], ["owned_002"])
            self.assertEqual(get_prune_candidates(state_dir, 9222, keep=10), [])

    async def test_pinned_skipped_and_failure_sends_escape(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            self._seed(state_dir, 9222, 12)
            cdp = _FakeCdp({
                "owned_001": {"status": "pinned"},
                "owned_002": {"status": "failed", "reason": "no_confirm_button"},
            })
            summary = await prune_old_owned_chats(cdp, state_dir, 9222, keep=10, max_delete_per_turn=2)
            self.assertEqual(summary["skipped_pinned"], ["owned_001"])
            self.assertEqual(summary["failed"], ["owned_002"])
            # Both remain in registry (pinned skipped, failed retained for retry).
            self.assertEqual(get_prune_candidates(state_dir, 9222, keep=10), ["owned_002"])
            self.assertTrue(any(m == "Input.dispatchKeyEvent" for m, _ in cdp.sends))
            self.assertTrue(any("Escape" in expr for expr in cdp.evals))

    async def test_exception_isolated_and_keeps_record(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            self._seed(state_dir, 9222, 11)
            cdp = _FakeCdp(raise_on='const chatId = "owned_001"')
            summary = await prune_old_owned_chats(cdp, state_dir, 9222, keep=10, max_delete_per_turn=2)
            self.assertEqual(summary["failed"], ["owned_001"])
            self.assertEqual(get_prune_candidates(state_dir, 9222, keep=10), ["owned_001"])

    async def test_runner_hook_skips_not_ok_and_prunes_via_pool(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            cdp = _FakeCdp({"owned_001": {"status": "deleted"}})
            pool = _FakePool(cdp)
            drv = SimpleNamespace(pool=pool)

            bad = SimpleNamespace(ok=False, url="https://gemini.google.com/app/owned_001", tab_id="t1")
            self.assertIsNone(await _maybe_prune_owned_chats(drv, bad, state_dir, 9222))
            self.assertEqual(pool.leased, [])

            self._seed(state_dir, 9222, 5)
            ok = SimpleNamespace(ok=True, url="https://gemini.google.com/app/owned_011", tab_id="t1")
            with patch(
                "gemini_bridge.gembridge_ext.gemini_web.chat_pruner.time.time",
                return_value=4000.0,
            ):
                summary = await _maybe_prune_owned_chats(drv, ok, state_dir, 9222)
            self.assertIsNotNone(summary)
            assert summary is not None
            self.assertEqual(summary["deleted"], ["owned_001"])
            self.assertEqual(pool.leased, [("t1", False)])

    async def test_manual_chat_not_claimed_and_sidebar_empty_aborts_and_pinned_untracked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            self._seed(state_dir, 9222, 10)
            # Continuing an unregistered manual chat must NOT add it to owned registry
            res_manual = record_owned_chat(
                state_dir, 9222, "https://gemini.google.com/app/manual_user_chat", create_if_missing=False,
            )
            self.assertIsNone(res_manual)
            self.assertEqual(get_prune_candidates(state_dir, 9222, keep=10), [])

            # Empty/unexpanded sidebar must abort early without dropping registry entries
            self._seed(state_dir, 9222, 12)
            cdp_empty = _FakeCdp({"owned_001": {"status": "already_gone"}})
            orig_eval = cdp_empty.eval

            async def _empty_sidebar_eval(expr: str, timeout: float = 5.0):
                if "const chatId =" not in expr:
                    return {"ok": True, "reason": "sidebar_empty"}
                return await orig_eval(expr, timeout=timeout)

            cdp_empty.eval = _empty_sidebar_eval  # type: ignore[method-assign]
            s_empty = await prune_old_owned_chats(cdp_empty, state_dir, 9222, keep=10, max_delete_per_turn=2)
            self.assertEqual(s_empty["already_gone"], [])
            self.assertEqual(get_prune_candidates(state_dir, 9222, keep=10), ["owned_001", "owned_002"])

            # Pinned oldest chat is untracked and does not starve deletion of next unpinned overflow chat
            cdp_pin = _FakeCdp({
                "owned_001": {"status": "pinned"},
                "owned_002": {"status": "deleted"},
            })
            s_pin = await prune_old_owned_chats(cdp_pin, state_dir, 9222, keep=10, max_delete_per_turn=1)
            self.assertEqual(s_pin["skipped_pinned"], ["owned_001"])
            self.assertEqual(s_pin["deleted"], ["owned_002"])
            self.assertEqual(get_prune_candidates(state_dir, 9222, keep=10), [])

    def test_delete_script_unwraps_angular_button_wrappers(self) -> None:
        from gemini_bridge.gembridge_ext.gemini_web.chat_pruner import _build_delete_chat_js

        js = _build_delete_chat_js("abc12345")
        self.assertIn('[data-test-id="actions-menu-button"] button', js)
        self.assertIn("clickTarget(menuBtn).click()", js)
        self.assertIn("clickTarget(deleteBtn).click()", js)
        self.assertIn("clickTarget(confirmBtn).click()", js)


if __name__ == "__main__":
    unittest.main()
