"""Phase 3 integration tests: wiring native gemini_web into MultiEngineManager."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from gemini_bridge.gembridge_ext.gemini_web.driver import GeminiWebResult
from gemini_bridge.gembridge_ext.multi_engine.common import VALID_ENGINES
from gemini_bridge.gembridge_ext.multi_engine.config import (
    get_multi_engine_config,
    save_multi_engine_config,
)
from gemini_bridge.gembridge_ext.multi_engine.gemini_web_runner import run_gemini_web_consult
from gemini_bridge.gembridge_ext.multi_engine.manager import MultiEngineManager


class _FakeDriver:
    def __init__(self, result: GeminiWebResult | None = None, delay: float = 0.0) -> None:
        self.calls: list[dict] = []
        self._result = result or GeminiWebResult(
            ok=True,
            text="Native Gemini Web reply!",
            thoughts="brief thought",
            status="ok",
            source="net_tap",
            protocol="process_session",
            tab_id="tab-abc",
            url="https://gemini.google.com/app/c123",
            cid="c123",
            rid="r456",
            thinking_level_applied="low",
            elapsed_s=1.2,
        )
        self._delay = delay

    async def ask(self, prompt: str, **kwargs) -> GeminiWebResult:
        self.calls.append({"prompt": prompt, **kwargs})
        cancel_ev: asyncio.Event | None = kwargs.get("cancel_event")
        if self._delay > 0:
            if cancel_ev is not None:
                try:
                    await asyncio.wait_for(cancel_ev.wait(), timeout=self._delay)
                    return GeminiWebResult(ok=False, text="", status="cancelled", tab_id="tab-abc")
                except asyncio.TimeoutError:
                    pass
            else:
                await asyncio.sleep(self._delay)
        return self._result


class TestGeminiWebPhase3Integration(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self._tmp.name) / "state"
        self.project_dir = Path(self._tmp.name) / "proj"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.project_dir.mkdir(parents=True, exist_ok=True)
        self.mgr = MultiEngineManager(self.state_dir)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_valid_engines_and_config_persistence(self) -> None:
        self.assertIn("gemini_web", VALID_ENGINES)
        cfg = get_multi_engine_config(self.state_dir)
        self.assertTrue(cfg["geminiWebEnabled"])
        self.assertEqual(cfg["geminiWebEffortPolicy"], "auto")

        updated = save_multi_engine_config(
            self.state_dir,
            {"geminiWebEnabled": False, "geminiWebEffortPolicy": "medium"},
        )
        self.assertFalse(updated["geminiWebEnabled"])
        self.assertEqual(updated["geminiWebEffortPolicy"], "medium")

    def test_rejects_write_delegate_on_gemini_web(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            self.mgr._resolve_params(
                engine="gemini_web",
                readonly=False,
                effort="low",
                model="",
                explicit_override=True,
            )
        self.assertIn("只读", str(ctx.exception))

    async def test_runner_maps_effort_and_session_reuse(self) -> None:
        fake = _FakeDriver()
        res1 = await run_gemini_web_consult(prompt="hello", effort="xhigh", driver=fake)
        self.assertEqual(res1["status"], "completed")
        self.assertEqual(res1["threadId"], "tab-abc")
        self.assertEqual(res1["assistantText"], "Native Gemini Web reply!")
        self.assertEqual(fake.calls[0]["thinking_level"], "high")
        self.assertTrue(fake.calls[0]["new_chat"])
        self.assertIsNone(fake.calls[0]["tab_id"])

        res2 = await run_gemini_web_consult(
            prompt="follow up", effort="medium", conversation_id="tab-abc", driver=fake
        )
        self.assertEqual(res2["status"], "completed")
        self.assertEqual(fake.calls[1]["thinking_level"], "medium")
        self.assertFalse(fake.calls[1]["new_chat"])
        self.assertEqual(fake.calls[1]["tab_id"], "tab-abc")

    async def test_manager_start_job_consult_and_followup(self) -> None:
        fake = _FakeDriver()
        with patch(
            "gemini_bridge.gembridge_ext.multi_engine.gemini_web_runner.get_gemini_web_driver",
            new=AsyncMock(return_value=fake),
        ):
            r1 = await self.mgr.start_job(
                project_id="proj",
                project_root=self.project_dir,
                prompt="Review this architecture",
                engine="gemini_web",
                readonly=True,
                effort="low",
                wait_sec=5,
                connection_id="conn-1",
            )
            self.assertEqual(r1["status"], "completed")
            self.assertEqual(r1["badge"], "Gemini Web · low")
            self.assertEqual(r1["threadId"], "tab-abc")
            self.assertIn("Native Gemini Web reply!", r1["digest"])

            r2 = await self.mgr.start_job(
                project_id="proj",
                project_root=self.project_dir,
                prompt="Second question",
                engine="gemini_web",
                readonly=True,
                effort="medium",
                conversation_id="tab-abc",
                wait_sec=5,
                connection_id="conn-1",
            )
            self.assertEqual(r2["status"], "completed")
            self.assertFalse(fake.calls[1]["new_chat"])
            self.assertEqual(fake.calls[1]["tab_id"], "tab-abc")

    async def test_manager_propagates_rate_limited_and_cancel(self) -> None:
        rl_driver = _FakeDriver(
            GeminiWebResult(ok=False, text="", status="rate_limited", error="HTTP 429", tab_id="tab-1")
        )
        with patch(
            "gemini_bridge.gembridge_ext.multi_engine.gemini_web_runner.get_gemini_web_driver",
            new=AsyncMock(return_value=rl_driver),
        ):
            r = await self.mgr.start_job(
                project_id="proj",
                project_root=self.project_dir,
                prompt="hi",
                engine="gemini_web",
                readonly=True,
                wait_sec=5,
            )
            self.assertEqual(r["status"], "failed")
            self.assertEqual(r["errorKind"], "rate_limited")

        slow_driver = _FakeDriver(delay=5.0)
        with patch(
            "gemini_bridge.gembridge_ext.multi_engine.gemini_web_runner.get_gemini_web_driver",
            new=AsyncMock(return_value=slow_driver),
        ):
            task = asyncio.create_task(
                self.mgr.start_job(
                    project_id="proj",
                    project_root=self.project_dir,
                    prompt="slow task",
                    engine="gemini_web",
                    readonly=True,
                    wait_sec=10,
                )
            )
            for _ in range(40):
                if slow_driver.calls:
                    break
                await asyncio.sleep(0.05)
            self.assertTrue(slow_driver.calls)
            running_ids = [jid for jid, j in self.mgr._jobs.items() if j["status"] == "running"]
            self.assertEqual(len(running_ids), 1)
            self.mgr.cancel_job(running_ids[0])
            final = await asyncio.wait_for(task, timeout=3.0)
            self.assertEqual(final["status"], "interrupted")
            await self.mgr.close()

    async def test_test_engine_gemini_web_status(self) -> None:
        with patch(
            "gemini_bridge.gembridge_ext.multi_engine.gemini_web_runner.get_cdp_version",
            new=AsyncMock(return_value={"Browser": "Chrome/135.0"}),
        ), patch(
            "gemini_bridge.gembridge_ext.multi_engine.gemini_web_runner.list_gemini_tabs",
            new=AsyncMock(return_value=[{"id": "t1"}]),
        ):
            st = await self.mgr.test_engine("gemini_web")
            self.assertTrue(st["ok"])
            self.assertEqual(st["engine"], "gemini_web")
            self.assertEqual(st["geminiTabs"], 1)


if __name__ == "__main__":
    unittest.main()
