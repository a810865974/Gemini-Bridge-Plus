"""Unit tests for AgyAcpClient (`agy acp --stdio`) and minimal-intrusion fallbacks."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from gemini_bridge.gembridge_ext.multi_engine import (
    AgyAcpClient,
    MultiEngineManager,
    agy_acp,
    job_runner,
    quota_models,
)
from gemini_bridge.gembridge_ext.multi_engine.agy_acp import (
    _format_acp_models,
    _parse_agy_usage_text,
    _split_agy_model_effort,
)


class _FakeStdin:
    def __init__(self, on_message) -> None:
        self._on_message = on_message
        self._buf = bytearray()
        self.closed = False

    def write(self, data: bytes) -> None:
        self._buf.extend(data)
        while b"\n" in self._buf:
            idx = self._buf.index(b"\n")
            line = bytes(self._buf[:idx]).decode("utf-8", errors="replace").strip()
            del self._buf[: idx + 1]
            if line:
                self._on_message(json.loads(line))

    async def drain(self) -> None:
        await asyncio.sleep(0)

    def close(self) -> None:
        self.closed = True


class _FakeAcpProcess:
    """In-memory JSON-RPC 2.0 pipe harness simulating `agy acp --stdio`."""

    def __init__(self, handler) -> None:
        self.pid = 99999
        self.returncode: int | None = None
        self.stdout = asyncio.StreamReader()
        self.stderr = asyncio.StreamReader()
        self.stdin = _FakeStdin(self._handle_incoming)
        self._handler = handler
        self.received: list[dict] = []
        self._wait_event = asyncio.Event()

    def send(self, payload: dict) -> None:
        raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        self.stdout.feed_data(raw)

    def _handle_incoming(self, msg: dict) -> None:
        self.received.append(msg)
        self._handler(self, msg)

    def terminate_now(self, code: int = 0) -> None:
        if self.returncode is None:
            self.returncode = code
            self.stdout.feed_eof()
            self.stderr.feed_eof()
            self._wait_event.set()

    def kill(self) -> None:
        self.terminate_now(-9)

    async def wait(self) -> int:
        await self._wait_event.wait()
        return self.returncode if self.returncode is not None else 0


class TestAgyAcpHelpers(unittest.TestCase):
    def test_split_model_effort(self) -> None:
        self.assertEqual(_split_agy_model_effort("gemini-3.1-pro-high", "medium"), ("gemini-3.1-pro", "high"))
        self.assertEqual(_split_agy_model_effort("gemini-3.1-pro", "xhigh"), ("gemini-3.1-pro", "xhigh"))
        self.assertEqual(_split_agy_model_effort("orchestrator-v1", "high"), ("orchestrator-v1", ""))
        self.assertEqual(_split_agy_model_effort("gemini-3.1-pro", "ultra"), ("gemini-3.1-pro", "xhigh"))

    def test_format_acp_models_matches_family_schema(self) -> None:
        available = [
            {"modelId": "gemini-3.1-pro-high", "name": "Gemini 3.1 Pro (High)"},
            {"modelId": "gemini-3.1-pro-low", "name": "Gemini 3.1 Pro (Low)"},
            {"modelId": "gemini-3-flash", "name": "Gemini 3 Flash"},
            {"modelId": "orchestrator", "name": "Orchestrator"},
        ]
        cfg_opts = [
            {"id": "thought_level", "options": [{"value": "high"}, {"value": "low"}, {"value": "medium"}]},
        ]
        models = _format_acp_models(available, cfg_opts)
        by_id = {m["id"]: m for m in models}
        self.assertEqual(by_id["gemini-3.1-pro"]["efforts"], ["low", "high"])
        self.assertEqual(by_id["gemini-3.1-pro"]["effortIds"], {
            "low": "gemini-3.1-pro-low",
            "high": "gemini-3.1-pro-high",
        })
        self.assertEqual(by_id["gemini-3-flash"]["efforts"], ["low", "medium", "high"])
        self.assertTrue(by_id["orchestrator"]["isOrchestrator"])
        self.assertEqual(by_id["orchestrator"]["efforts"], [])

    def test_parse_agy_usage_text_gemini_and_3p(self) -> None:
        sample = "\n".join([
            "### Gemini Models",
            "- 5h window: 92% remaining (resets in 3h 15m)",
            "- Weekly limit: 81% remaining (resets in 4d)",
            "",
            "### Claude and GPT models",
            "- 5h: 25% used (resets in 2h)",
            "- Weekly: 64% remaining",
        ])
        parsed = _parse_agy_usage_text(sample)
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["agy5h"]["remaining"], 92)
        self.assertEqual(parsed["agy5h"]["resetsAt"], "3h 15m")
        self.assertEqual(parsed["agy7d"]["remaining"], 81)
        self.assertEqual(parsed["agy3p5h"]["remaining"], 75)
        self.assertEqual(parsed["agy3p7d"]["remaining"], 64)


class TestAgyAcpProtocol(unittest.TestCase):
    def _patch_env(self, proc_factory):
        async def _fake_term(proc):
            if proc is not None:
                proc.terminate_now(0)

        return (
            patch.object(agy_acp, "_resolve_cli_binary", return_value="agy"),
            patch.object(agy_acp, "spawn_cli", side_effect=proc_factory),
            patch.object(agy_acp, "_terminate_subprocess_tree", side_effect=_fake_term),
        )

    def test_initialize_session_new_list_models_and_usage_probe_reuse(self) -> None:
        spawn_calls: list[dict] = []
        session_new_count = 0

        def handler(proc: _FakeAcpProcess, msg: dict) -> None:
            nonlocal session_new_count
            method = msg.get("method")
            req_id = msg.get("id")
            if method == "initialize":
                proc.send({"jsonrpc": "2.0", "id": req_id, "result": {"protocolVersion": 1}})
            elif method == "session/new":
                session_new_count += 1
                proc.send({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "sessionId": f"sess_{session_new_count}",
                        "models": {
                            "availableModels": [
                                {"modelId": "gemini-3.1-pro-low", "name": "Gemini 3.1 Pro (Low)"},
                                {"modelId": "gemini-3.1-pro-high", "name": "Gemini 3.1 Pro (High)"},
                            ]
                        },
                        "modes": {"availableModes": [{"id": "plan"}, {"id": "accept-edits"}]},
                        "configOptions": [{"id": "thought_level", "options": [{"value": "low"}, {"value": "high"}]}],
                    },
                })
            elif method == "session/prompt":
                sid = msg["params"]["sessionId"]
                proc.send({
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sid,
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": "Gemini Models\n5h: 88% remaining\nWeekly: 77% remaining\nClaude and GPT models\n5h: 50% remaining\n"},
                        },
                    },
                })
                proc.send({"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "end_turn"}})

        proc_holder: list[_FakeAcpProcess] = []

        async def fake_spawn(binary, args, **kwargs):
            spawn_calls.append({"binary": binary, "args": list(args), "env": kwargs.get("env")})
            p = _FakeAcpProcess(handler)
            proc_holder.append(p)
            return p

        async def run() -> None:
            client = AgyAcpClient()
            p1, p2, p3 = self._patch_env(fake_spawn)
            with p1, p2, p3:
                models = await client.list_models()
                usage1 = await client.get_usage()
                usage2 = await client.get_usage()
                self.assertTrue(client._is_alive())
                await client.close()
                self.assertFalse(client._is_alive())
            self.assertEqual(len(spawn_calls), 1)
            self.assertEqual(spawn_calls[0]["args"], ["acp", "--stdio"])
            self.assertEqual(spawn_calls[0]["env"], {"AGY_CLI_DISABLE_AUTO_UPDATE": "true"})
            self.assertEqual(session_new_count, 1)
            self.assertEqual(models[0]["id"], "gemini-3.1-pro")
            self.assertEqual(models[0]["efforts"], ["low", "high"])
            self.assertTrue(usage1["ok"] and usage2["ok"])
            self.assertEqual(usage1["agy5h"]["remaining"], 88)
            self.assertEqual(usage1["agy7d"]["remaining"], 77)
            self.assertEqual(usage1["agy3p5h"]["remaining"], 50)

        asyncio.run(run())

    def test_run_turn_streaming_events_config_and_usage_update(self) -> None:
        config_calls: list[tuple[str, dict]] = []
        progress_log: list[str] = []
        tool_results: list[dict] = []
        file_events: list[dict] = []
        token_events: list[dict] = []
        text_previews: list[str] = []

        def handler(proc: _FakeAcpProcess, msg: dict) -> None:
            method = msg.get("method")
            req_id = msg.get("id")
            if method == "initialize":
                proc.send({"jsonrpc": "2.0", "id": req_id, "result": {"protocolVersion": 1}})
            elif method in ("session/resume", "session/load"):
                proc.send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": "not found"}})
            elif method == "session/new":
                if "additionalDirectories" in msg.get("params", {}):
                    proc.send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "unknown field"}})
                    return
                proc.send({"jsonrpc": "2.0", "id": req_id, "result": {"sessionId": "sid_stream"}})
            elif method in ("session/set_mode", "session/set_config_option"):
                config_calls.append((method, msg["params"]))
                if msg["params"].get("configId") == "thought_level":
                    proc.send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32001, "message": "unsupported level"}})
                else:
                    proc.send({"jsonrpc": "2.0", "id": req_id, "result": {}})
            elif method == "session/prompt":
                sid = msg["params"]["sessionId"]
                for update in (
                    {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "thinking"}},
                    {
                        "sessionUpdate": "tool_call",
                        "toolCallId": "tc_edit",
                        "title": "edit_file",
                        "kind": "edit",
                        "status": "in_progress",
                        "rawInput": {"Path": "src/app.py"},
                    },
                    {"sessionUpdate": "tool_call_update", "toolCallId": "tc_edit", "status": "completed"},
                    {
                        "sessionUpdate": "tool_call",
                        "toolCallId": "tc_cmd",
                        "title": "run_command",
                        "kind": "execute",
                        "status": "in_progress",
                        "rawInput": {"CommandLine": "python -V"},
                    },
                    {
                        "sessionUpdate": "tool_call_update",
                        "toolCallId": "tc_cmd",
                        "status": "completed",
                        "rawOutput": {"exitCode": 0, "stdout": "Python 3.12"},
                    },
                    {"sessionUpdate": "usage_update", "used": 4200, "size": 128000},
                    {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "All "}},
                    {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "done."}},
                ):
                    proc.send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": update}})
                proc.send({"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "end_turn"}})

        async def fake_spawn(binary, args, **kwargs):
            return _FakeAcpProcess(handler)

        async def run() -> None:
            client = AgyAcpClient()
            p1, p2, p3 = self._patch_env(fake_spawn)
            with tempfile.TemporaryDirectory() as tmp:
                spill = Path(tmp) / "spills"
                spill.mkdir()
                with p1, p2, p3, patch.object(agy_acp, "_agy_spill_dir", return_value=spill):
                    res = await client.run_turn(
                        cwd=Path(tmp),
                        prompt="fix it",
                        readonly=False,
                        model="gemini-3.1-pro-high",
                        effort="medium",
                        conversation_id="missing_prev",
                        on_progress=lambda m: progress_log.append(str(m)),
                        on_tool_result=tool_results.append,
                        on_file_changed=file_events.append,
                        on_token_usage=token_events.append,
                        on_text=text_previews.append,
                    )
                await client.close()
            self.assertEqual(res["status"], "completed")
            self.assertEqual(res["threadId"], "sid_stream")
            self.assertEqual(res["assistantText"], "All done.")
            self.assertEqual(res["contextUsage"], {"used": 4200, "size": 128000})
            self.assertEqual(config_calls[0], ("session/set_mode", {"sessionId": "sid_stream", "modeId": "accept-edits"}))
            self.assertEqual(config_calls[1], ("session/set_config_option", {"sessionId": "sid_stream", "configId": "model", "value": "gemini-3.1-pro"}))
            self.assertEqual(config_calls[2], ("session/set_config_option", {"sessionId": "sid_stream", "configId": "thought_level", "value": "high"}))
            self.assertTrue(any("深度推理" in p for p in progress_log))
            self.assertEqual([(e["path"], e["state"]) for e in file_events], [("src/app.py", "editing"), ("src/app.py", "edited")])
            self.assertEqual(len(tool_results), 1)
            self.assertEqual(tool_results[0]["kind"], "command")
            self.assertEqual(tool_results[0]["exitCode"], 0)
            self.assertEqual(token_events, [])
            self.assertEqual(text_previews[-1], "All done.")

        asyncio.run(run())

    def test_run_turn_cancel_sends_session_cancel_without_killing_process(self) -> None:
        cancel_notifications: list[dict] = []
        prompt_req_ids: list[int] = []
        prompt_started: asyncio.Event | None = None

        def handler(proc: _FakeAcpProcess, msg: dict) -> None:
            method = msg.get("method")
            req_id = msg.get("id")
            if method == "initialize":
                proc.send({"jsonrpc": "2.0", "id": req_id, "result": {"protocolVersion": 1}})
            elif method == "session/new":
                proc.send({"jsonrpc": "2.0", "id": req_id, "result": {"sessionId": "sid_cancel"}})
            elif method in ("session/set_mode", "session/set_config_option"):
                proc.send({"jsonrpc": "2.0", "id": req_id, "result": {}})
            elif method == "session/prompt":
                prompt_req_ids.append(req_id)
                proc.send({
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {"sessionId": "sid_cancel", "update": {"sessionUpdate": "agent_thought_chunk"}},
                })
                if prompt_started is not None:
                    prompt_started.set()
            elif method == "session/cancel":
                cancel_notifications.append(msg["params"])
                if prompt_req_ids:
                    proc.send({"jsonrpc": "2.0", "id": prompt_req_ids.pop(), "result": {"stopReason": "cancelled"}})

        async def fake_spawn(binary, args, **kwargs):
            return _FakeAcpProcess(handler)

        async def run() -> None:
            nonlocal prompt_started
            prompt_started = asyncio.Event()
            client = AgyAcpClient()
            cancel_ev = asyncio.Event()
            p1, p2, p3 = self._patch_env(fake_spawn)
            with tempfile.TemporaryDirectory() as tmp, p1, p2, p3:
                task = asyncio.create_task(
                    client.run_turn(cwd=Path(tmp), prompt="long task", readonly=True, cancel_event=cancel_ev)
                )
                await asyncio.wait_for(prompt_started.wait(), timeout=2.0)
                cancel_ev.set()
                res = await task
                self.assertEqual(res["status"], "interrupted")
                self.assertEqual(cancel_notifications, [{"sessionId": "sid_cancel"}])
                self.assertTrue(client._is_alive())
                await client.close()

        asyncio.run(run())

    def test_request_permission_readonly_rejects_and_writable_approves(self) -> None:
        perm_replies: dict[str, dict] = {}
        pending_prompts: dict[int, tuple[str, int]] = {}
        next_sid = 0

        def handler(proc: _FakeAcpProcess, msg: dict) -> None:
            nonlocal next_sid
            method = msg.get("method")
            req_id = msg.get("id")
            if method is None and req_id in pending_prompts:
                sid, prompt_id = pending_prompts.pop(req_id)
                perm_replies[sid] = msg.get("result") or {}
                opt = ((msg.get("result") or {}).get("outcome") or {}).get("optionId", "")
                if "allow" in opt:
                    proc.send({
                        "jsonrpc": "2.0",
                        "method": "session/update",
                        "params": {"sessionId": sid, "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "written"}}},
                    })
                proc.send({"jsonrpc": "2.0", "id": prompt_id, "result": {"stopReason": "end_turn"}})
                return
            if method == "initialize":
                proc.send({"jsonrpc": "2.0", "id": req_id, "result": {"protocolVersion": 1}})
            elif method == "session/new":
                next_sid += 1
                proc.send({"jsonrpc": "2.0", "id": req_id, "result": {"sessionId": f"sid_perm_{next_sid}"}})
            elif method in ("session/set_mode", "session/set_config_option"):
                proc.send({"jsonrpc": "2.0", "id": req_id, "result": {}})
            elif method == "session/prompt":
                sid = msg["params"]["sessionId"]
                perm_req_id = 900 + next_sid
                pending_prompts[perm_req_id] = (sid, req_id)
                proc.send({
                    "jsonrpc": "2.0",
                    "id": perm_req_id,
                    "method": "session/request_permission",
                    "params": {
                        "sessionId": sid,
                        "toolCall": {"toolCallId": "tc_w", "title": "write_file", "kind": "edit"},
                        "options": [
                            {"optionId": "allow_once", "name": "Allow once", "kind": "allow_once"},
                            {"optionId": "reject_once", "name": "Reject", "kind": "reject_once"},
                        ],
                    },
                })

        async def fake_spawn(binary, args, **kwargs):
            return _FakeAcpProcess(handler)

        async def run() -> None:
            client = AgyAcpClient()
            p1, p2, p3 = self._patch_env(fake_spawn)
            with tempfile.TemporaryDirectory() as tmp, p1, p2, p3:
                ro_res = await client.run_turn(cwd=Path(tmp), prompt="try write", readonly=True)
                rw_res = await client.run_turn(cwd=Path(tmp), prompt="do write", readonly=False)
                await client.close()
            self.assertEqual(perm_replies["sid_perm_1"], {"outcome": {"outcome": "selected", "optionId": "reject_once"}})
            self.assertEqual(ro_res["status"], "failed")
            self.assertEqual(ro_res["errorKind"], "permission_denied")
            self.assertEqual(perm_replies["sid_perm_2"], {"outcome": {"outcome": "selected", "optionId": "allow_once"}})
            self.assertEqual(rw_res["status"], "completed")
            self.assertEqual(rw_res["assistantText"], "written")

        asyncio.run(run())


class TestAgyAcpFallbacks(unittest.TestCase):
    def test_job_runner_falls_back_to_headless_on_acp_startup_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            repo = Path(tmp) / "repo"
            repo.mkdir()
            mgr = MultiEngineManager(state)
            acp_mock = AsyncMock(side_effect=RuntimeError("agy acp handshake failed"))
            headless_mock = AsyncMock(return_value={
                "engine": "agy",
                "threadId": "headless_tid",
                "status": "completed",
                "assistantText": "headless ok",
            })

            async def run() -> dict:
                with (
                    patch.object(mgr.agy, "run_turn", new=acp_mock),
                    patch.object(job_runner, "run_agy_headless", new=headless_mock),
                    patch.object(mgr, "_capture_post_run_quota", new=AsyncMock(return_value=None)),
                ):
                    res = await mgr.start_job(
                        project_id="demo",
                        project_root=repo,
                        prompt="inspect code",
                        engine="agy",
                        readonly=True,
                        explicit_override=True,
                        wait_sec=10,
                    )
                    await mgr.close()
                    return res

            res = asyncio.run(run())
            self.assertEqual(res["status"], "completed")
            self.assertEqual(res["threadId"], "headless_tid")
            acp_mock.assert_awaited_once()
            headless_mock.assert_awaited_once()

    def test_quota_and_models_prefer_acp_and_fallback_on_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = MultiEngineManager(Path(tmp))
            acp_usage = AsyncMock(return_value={
                "ok": True,
                "agy5h": {"remaining": 91, "resetsAt": None},
                "agy7d": {"remaining": 84, "resetsAt": None},
                "error": "",
            })
            official_usage = AsyncMock(return_value={
                "ok": True,
                "agy5h": {"remaining": 60, "resetsAt": None},
                "agy7d": {"remaining": 55, "resetsAt": None},
                "error": "",
            })
            acp_models = AsyncMock(side_effect=RuntimeError("acp down"))
            official_models = AsyncMock(return_value={
                "ok": True,
                "models": [{"id": "gemini-3-flash", "displayName": "Gemini 3 Flash", "efforts": [], "effortIds": {}, "isOrchestrator": False}],
                "error": "",
            })

            async def run() -> None:
                with (
                    patch.object(mgr.agy, "get_usage", new=acp_usage),
                    patch.object(quota_models, "_fetch_agy_quota_official", new=official_usage),
                ):
                    snap = await mgr.get_dual_quota(force=True, engine="agy")
                    self.assertEqual(snap["agy5h"]["remaining"], 91)
                    official_usage.assert_not_awaited()

                with (
                    patch.object(mgr.agy, "get_usage", new=AsyncMock(side_effect=RuntimeError("boom"))),
                    patch.object(quota_models, "_fetch_agy_quota_official", new=official_usage),
                ):
                    snap2 = await mgr.get_dual_quota(force=True, engine="agy")
                    self.assertEqual(snap2["agy5h"]["remaining"], 60)
                    official_usage.assert_awaited_once()

                with (
                    patch.object(mgr.agy, "list_models", new=acp_models),
                    patch.object(quota_models, "_fetch_agy_models_official", new=official_models),
                ):
                    res_m = await mgr._quota_models._fetch_agy_models()
                    self.assertTrue(res_m["ok"])
                    self.assertEqual(res_m["models"][0]["id"], "gemini-3-flash")
                    official_models.assert_awaited_once()
                await mgr.close()

            asyncio.run(run())

    def test_acp_meta_turn_usage_live_and_cached_read_tokens(self) -> None:
        from gemini_bridge.gembridge_ext.multi_engine.usage import _normalize_token_usage

        norm = _normalize_token_usage({
            "inputTokens": 30_000,
            "outputTokens": 2_000,
            "cachedReadTokens": 70_000,
            "thoughtTokens": 1_500,
            "totalTokens": 103_500,
        })
        self.assertIsNotNone(norm)
        assert norm is not None
        self.assertEqual(norm["cachedInputTokens"], 70_000)
        self.assertEqual(norm["reasoningTokens"], 1_500)
        self.assertEqual(norm["cacheHitPct"], 70.0)

        live_tokens: list[dict] = []

        def handler(proc: _FakeAcpProcess, msg: dict) -> None:
            method, req_id = msg.get("method"), msg.get("id")
            if method == "initialize":
                proc.send({"jsonrpc": "2.0", "id": req_id, "result": {"protocolVersion": 1}})
            elif method == "session/new":
                proc.send({"jsonrpc": "2.0", "id": req_id, "result": {"sessionId": "sid_u"}})
            elif method in ("session/set_mode", "session/set_config_option"):
                proc.send({"jsonrpc": "2.0", "id": req_id, "result": {}})
            elif method == "session/prompt":
                proc.send({
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": "sid_u",
                        "update": {
                            "sessionUpdate": "usage_update",
                            "used": 100_000,
                            "size": 1_048_576,
                            "usage": {
                                "inputTokens": 30_000,
                                "outputTokens": 1_000,
                                "cachedReadTokens": 70_000,
                                "totalTokens": 101_000,
                            },
                        },
                    },
                })
                proc.send({
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": "sid_u",
                        "update": {
                            "sessionUpdate": "usage_update",
                            "used": 100_000,
                            "size": 1_048_576,
                            "_meta": {
                                "antigravity": {
                                    "turnUsage": {
                                        "inputTokens": 30_000,
                                        "outputTokens": 1_000,
                                        "cachedReadTokens": 70_000,
                                        "thoughtTokens": 500,
                                        "totalTokens": 101_500,
                                    }
                                }
                            },
                        },
                    },
                })
                proc.send({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "stopReason": "end_turn",
                        "usage": {
                            "inputTokens": 40_000,
                            "outputTokens": 2_000,
                            "cachedReadTokens": 160_000,
                            "thoughtTokens": 1_000,
                            "totalTokens": 203_000,
                        },
                    },
                })

        async def fake_spawn(binary, args, **kwargs):
            return _FakeAcpProcess(handler)

        async def run() -> None:
            client = AgyAcpClient()
            with tempfile.TemporaryDirectory() as tmp:
                spill = Path(tmp) / "spills"
                spill.mkdir()
                with (
                    patch.object(agy_acp, "spawn_cli", new=fake_spawn),
                    patch.object(agy_acp, "_resolve_cli_binary", return_value="agy"),
                    patch.object(agy_acp, "_agy_spill_dir", return_value=spill),
                ):
                    res = await client.run_turn(
                        cwd=Path(tmp),
                        prompt="check",
                        readonly=True,
                        model="gemini-4-neon",
                        effort="medium",
                        on_token_usage=live_tokens.append,
                    )
                await client.close()
            self.assertTrue(len(live_tokens) >= 2)
            # Both usage_update shapes share step_key="acp_turn" so TurnUsage overwrites instead of double-counting.
            from gemini_bridge.gembridge_ext.multi_engine.usage import TurnUsage
            tu = TurnUsage("agy", None)
            for sample in live_tokens:
                tu.update(sample, None)
            self.assertEqual(tu.turn_usage["cachedInputTokens"], 160_000)
            self.assertEqual(tu.turn_usage["totalTokens"], 203_000)
            live_norm = _normalize_token_usage(live_tokens[0])
            assert live_norm is not None
            self.assertEqual(live_norm["cachedInputTokens"], 70_000)
            self.assertEqual(live_norm["cacheHitPct"], 70.0)
            self.assertIsNone(res["cumulativeTokenUsage"])
            final_norm = _normalize_token_usage(res["tokenUsage"])
            assert final_norm is not None
            self.assertEqual(final_norm["cachedInputTokens"], 160_000)
            self.assertEqual(final_norm["reasoningTokens"], 1_000)
            self.assertEqual(final_norm["cacheHitPct"], 80.0)

        asyncio.run(run())

    def test_extract_agy_paths_and_acp_mcp_variants_empty_raw_input(self) -> None:
        from gemini_bridge.gembridge_ext.multi_engine.agy_runner import _extract_agy_file_paths
        from gemini_bridge.gembridge_ext.multi_engine.runtime import TurnRuntime

        paths = _extract_agy_file_paths({
            "cwd": "E:/repo/sub",
            "edits": [{"path": "a.py"}],
            "files": [{"path": "b.py"}],
            "paths": ["c.py"],
            "source": "old.py",
            "destination": "new.py",
        })
        norm = [p.replace("\\", "/") for p in paths]
        for expected in ("E:/repo/sub/a.py", "E:/repo/sub/b.py", "E:/repo/sub/c.py", "E:/repo/sub/old.py", "E:/repo/sub/new.py"):
            self.assertIn(expected, norm)

        file_events: list[dict] = []
        turn = TurnRuntime(
            "agy", "sid", "gemini-4-neon",
            on_text=None, on_progress=None, on_event=None, on_token_usage=None,
            on_file_changed=file_events.append,
        )
        tool_calls: dict[str, dict] = {}
        # 1) MCP variant name + initial rawInput, then completed frame with empty rawInput: {}
        agy_acp._handle_acp_tool_call(turn, {
            "toolCallId": "tc1",
            "toolName": "agy-fast_fast/apply_edits",
            "kind": "other",
            "status": "in_progress",
            "rawInput": {"edits": [{"path": "src/app.py"}]},
        }, "tool_call", tool_calls)
        agy_acp._handle_acp_tool_call(turn, {
            "toolCallId": "tc1",
            "status": "completed",
            "rawInput": {},
        }, "tool_call_update", tool_calls)
        # 2) Double-underscore MCP name + rawOutput path fallback
        agy_acp._handle_acp_tool_call(turn, {
            "toolCallId": "tc2",
            "toolName": "mcp__agy-fast__fast_apply_edits",
            "status": "completed",
            "rawInput": {},
            "rawOutput": {"files": [{"path": "src/out.py"}]},
        }, "tool_call_update", tool_calls)
        # 3) Unknown tool name but diff content triggers file_changed
        agy_acp._handle_acp_tool_call(turn, {
            "toolCallId": "tc3",
            "toolName": "custom_tool",
            "status": "completed",
            "content": [{"type": "diff", "path": "src/diff.py"}],
        }, "tool_call_update", tool_calls)
        self.assertEqual(
            [(e["path"], e["state"]) for e in file_events],
            [
                ("src/app.py", "editing"),
                ("src/app.py", "edited"),
                ("src/out.py", "edited"),
                ("src/diff.py", "edited"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
