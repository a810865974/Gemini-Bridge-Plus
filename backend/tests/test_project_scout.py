"""Offline tests for the read-only scout."""
from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from gemini_bridge.gembridge_ext import ai_reviewer, flash_tool_client, project_memory_ops, project_scout_tools, redactor
from gemini_bridge.gembridge_ext.flash_tool_client import run_tool_loop
from gemini_bridge.gembridge_ext.project_scout import project_scout_impl
from gemini_bridge.gembridge_ext.project_scout_tools import SCOUT_TOOL_SCHEMAS, build_scout_tool_executor

_CONFIG = dict(baseUrl="https://mock.invalid/v1", model="mock-flash", apiKey="mock")


def _sse(*deltas: dict, finish: str = "stop", prompt_tokens: int | None = None) -> httpx.Response:
    frames = []
    for delta in deltas:
        frames.append(dict(choices=[dict(delta=delta, finish_reason=None)]))
    frames.append(dict(choices=[dict(delta={}, finish_reason=finish)]))
    if prompt_tokens is not None:
        frames.append(dict(choices=[], usage=dict(prompt_tokens=prompt_tokens)))
    data = "".join(f"data: {json.dumps(frame)}\n\n" for frame in frames)
    return httpx.Response(200, text=data + "data: [DONE]\n\n", headers={"Content-Type": "text/event-stream"})


def _tools(prompt_tokens: int | None = None) -> httpx.Response:
    return _sse(
        dict(reasoning_content="定位"),
        dict(reasoning_content="代码", tool_calls=[
            dict(index=1, id="b", function=dict(name="list_files", arguments="{}")),
            dict(index=0, id="a", function=dict(name="grep_", arguments='{"que')),
        ]),
        dict(tool_calls=[dict(index=0, id="1", function=dict(name="code", arguments='ry":"probe"}'))]),
        finish="tool_calls",
        prompt_tokens=prompt_tokens,
    )


class ProjectScoutTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "repo"
        self.root.mkdir()
        self.state = Path(tmp.name) / "state"
        self.state.mkdir()
        (self.root / "example.py").write_text("Probe = 1\n", encoding="utf-8")
        ready = patch.object(ai_reviewer, "is_flash_model_ready", return_value=(True, _CONFIG, ""))
        self.ready = ready.start()
        self.addCleanup(ready.stop)
        self.evidence = []
        self.execute = build_scout_tool_executor(self.root, self.state, "p", self.evidence)
        self.requests = []

    def loop(self, *responses, **options):
        queue = iter(responses)

        def handle(request):
            self.requests.append(json.loads(request.content))
            return next(queue)

        with httpx.Client(transport=httpx.MockTransport(handle)) as client:
            result = run_tool_loop(self.state, "system", "question", SCOUT_TOOL_SCHEMAS,
                                   self.execute, http_client=client, **options)
            self.assertFalse(client.is_closed)
            return result

    def test_not_ready(self):
        self.ready.return_value = (False, None, "disabled")
        result = project_scout_impl(self.root, self.state, "p", question="test")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "flash_model_not_ready")
        self.assertEqual(result["reason"], "disabled")

    def test_stream_fragments(self):
        result = self.loop(_tools(), _sse(dict(content="结果"), dict(content=" [E01]")))
        self.assertTrue(result["ok"])
        self.assertEqual(result["answer"], "结果 [E01]")
        self.assertEqual(result["reasoning_summary"], "定位代码")
        self.assertEqual(result["finish_reason"], "stop")
        self.assertEqual((result["rounds"], result["tool_calls"]), (2, 2))
        self.assertTrue(all(body["stream"] for body in self.requests))
        messages = self.requests[1]["messages"]
        self.assertEqual(messages[-2]["tool_call_id"], "a1")
        self.assertIn("[E01] example.py:1:", messages[-2]["content"])
        self.assertIn("[E02]", messages[-1]["content"])

    def test_concurrent_failure_isolated(self):
        barrier = threading.Barrier(12, timeout=5)

        def handle(request):
            q = json.loads(request.content)["messages"][1]["content"]
            barrier.wait()
            if q == "bad":
                raise httpx.ConnectError("offline")
            return _sse(dict(content=q))

        with httpx.Client(transport=httpx.MockTransport(handle)) as client:
            qs = [" ", " first ", "bad", *[f"q{i}" for i in range(8)], "last", "extra"]
            result = project_scout_impl(self.root, self.state, "p", questions=qs, http_client=client)
        self.assertTrue(result["ok"])
        self.assertEqual(result["concurrency"], 12)
        self.assertEqual(result["dropped_questions"], 0)
        first, bad, *_, extra = result["results"]
        self.assertEqual((first["answer"], extra["answer"]), ("first", "extra"))
        self.assertEqual(bad["error"], "ConnectError")

        with httpx.Client(transport=httpx.MockTransport(lambda req: _sse(dict(content="ok")))) as client:
            capped = project_scout_impl(self.root, self.state, "p", questions=qs,
                                        max_concurrency=3, http_client=client)
        self.assertEqual(capped["concurrency"], 3)
        self.assertEqual(capped["dropped_questions"], 9)

    def test_rate_limit_429_retry(self):
        with patch.object(flash_tool_client.time, "sleep") as sleep:
            result = self.loop(
                httpx.Response(429, headers={"Retry-After": "1"}),
                _sse(dict(content="recovered")),
            )
        self.assertTrue(result["ok"])
        self.assertEqual(result["answer"], "recovered")
        sleep.assert_called_once_with(1.0)

    def test_missing_usage_counts_tool_results(self):
        result = self.loop(_tools(), _sse(dict(content="done")), max_context_tokens=100)
        self.assertTrue(result["ok"] and result["forced_wrapup"])
        self.assertNotIn("tools", self.requests[-1])
        self.assertEqual(result["prompt_tokens"], len(json.dumps(self.requests[-1]["messages"], ensure_ascii=False)) // 3)

    def test_stream_options_rejected_once(self):
        result = self.loop(httpx.Response(400), _tools(), _sse(dict(content="done")))
        self.assertTrue(result["ok"])
        self.assertEqual(["stream_options" in req for req in self.requests], [True, False, False])
        self.requests.clear()
        failed = self.loop(httpx.Response(400), httpx.Response(400))
        self.assertEqual(failed["error"], "HTTPStatusError")
        self.assertEqual(len(self.requests), 2)

    def test_native_gemini_rejected(self):
        self.ready.return_value = (True, dict(_CONFIG, provider="gemini"), "")
        self.assertEqual(self.loop()["error"], "provider_not_supported")
        self.assertFalse(self.requests)

    def test_repeated_tool_metadata_without_index(self):
        def part(args):
            return dict(tool_calls=[dict(id="call_1", function=dict(name="read_lines", arguments=args))])

        result = self.loop(_sse(part('{"path":'), part('"example.py"}'), finish="tool_calls"),
                           _sse(dict(content="ok")))
        self.assertTrue(result["ok"])
        tool = self.requests[-1]["messages"][-1]
        self.assertEqual(tool["tool_call_id"], "call_1")
        self.assertIn("L1: Probe", tool["content"])

    def test_forced_wrapup(self):
        result = self.loop(_tools(), _sse(dict(content="done")), max_rounds=2)
        self.assertTrue(result["forced_wrapup"])
        self.assertIn("tools", self.requests[0])
        self.assertNotIn("tools", self.requests[-1])
        self.assertEqual(self.requests[-1]["messages"][-1]["role"], "user")

    def test_context_token_guard(self):
        result = self.loop(
            _tools(prompt_tokens=900_000),
            _sse(dict(content="wrapped"), prompt_tokens=912_345),
        )
        self.assertTrue(result["ok"] and result["forced_wrapup"])
        self.assertEqual(result["answer"], "wrapped")
        self.assertEqual(result["prompt_tokens"], 912_345)
        self.assertEqual(self.requests[0]["stream_options"], {"include_usage": True})
        self.assertIn("tools", self.requests[0])
        self.assertNotIn("tools", self.requests[-1])
        self.assertEqual(self.requests[-1]["messages"][-1]["role"], "user")
        self.requests.clear()
        unbounded = self.loop(
            _tools(prompt_tokens=950_000),
            _sse(dict(content="ok"), prompt_tokens=960_000),
            max_context_tokens=0,
        )
        self.assertFalse(unbounded["forced_wrapup"])
        self.assertIn("tools", self.requests[-1])

    def test_call_budget_and_fallback(self):
        result = self.loop(_tools(), _sse(dict(content="partial"), finish="length"), max_calls=1)
        self.assertEqual(result["tool_calls"], 1)
        self.assertNotIn("tools", self.requests[-1])
        self.assertTrue(result["fallback_used"] and result["truncated"])
        self.assertIn("partial", result["answer"])
        self.assertIn("[已截断", result["answer"])
        empty_with_ev = self.loop(_tools(), _sse(finish="length"), max_calls=1)
        self.assertIn("example.py:1:", empty_with_ev["answer"])
        empty = self.loop(_sse(), max_rounds=1)
        self.assertTrue(empty["answer"] and empty["fallback_used"])

    def test_paths_and_literal_search(self):
        build = self.root / "build"
        build.mkdir()
        (build / "generated.py").write_text("probe", encoding="utf-8")
        for name, args in [("list_files", {"subdir": ".."}), ("grep_code", dict(query="x", subdir="../")),
                           ("read_lines", dict(path="../other.py"))]:
            self.assertEqual(self.execute(name, args), "ERROR: path outside project root")
        self.assertNotIn("build", self.execute("list_files", {}))
        self.assertNotIn("build", self.execute("grep_code", dict(query="probe")))
        self.assertEqual(self.execute("grep_code", dict(query="p.obe")), "NO_MATCH")
        self.assertIn("example.py:1:", self.execute("grep_code", dict(query="p.obe", regex=True)))

    def test_blocked_and_sensitive_paths(self):
        state = self.root / "state"
        private = self.root / "private"
        state.mkdir()
        private.mkdir()
        execute = build_scout_tool_executor(self.root, state, "p", [], blocked_roots=(private,))
        for name in ("state/data.py", "private/data.py", "Credentials.JSON", "secrets.json",
                     ".env", ".ENV.local.json", "a.PEM", "b.key", "ID_RSA.old.txt"):
            (self.root / name).write_text("hidden", encoding="utf-8")
            self.assertEqual(execute("read_lines", dict(path=name)), "ERROR: path outside project root")
        self.assertEqual(execute("grep_code", dict(query="hidden")), "NO_MATCH")
        self.assertEqual(execute("list_files", {}), "[E01] example.py")

    def test_ancestor_link_rejected(self):
        link = self.root.resolve() / "alias"
        (link / "src").mkdir(parents=True)
        (link / "src" / "example.py").write_text("hidden", encoding="utf-8")
        with patch.object(project_scout_tools, "is_link_or_junction", side_effect=lambda p, **kw: p == link):
            self.assertEqual(self.execute("read_lines", dict(path="alias/src/example.py")),
                             "ERROR: path outside project root")
            self.assertEqual(self.execute("grep_code", dict(query="hidden")), "NO_MATCH")

    def test_grep_single_file(self):
        (self.root / "other.py").write_text("Probe = 2\n", encoding="utf-8")
        found = self.execute("grep_code", dict(query="probe", subdir="example.py"))
        self.assertIn("example.py:1: Probe = 1", found)
        self.assertNotIn("other.py", found)

    def test_background_wakes_waiter(self):
        release = threading.Event()

        def handle(request):
            if not release.wait(timeout=5):
                raise RuntimeError("waiter did not arrive")
            return _sse(dict(content="done"))

        with httpx.Client(transport=httpx.MockTransport(handle)) as client:
            running = project_scout_impl(self.root, self.state, "p", question="q", wait_sec=0, http_client=client)
            self.assertEqual(running["status"], "running")
            self.assertEqual((running["completed"], running["total"]), (0, 1))
            scout_id = running["scoutId"]
            timer = threading.Timer(0.05, release.set)
            start = time.monotonic()
            timer.start()
            try:
                result = project_scout_impl(self.root, self.state, "p", scout_id=scout_id, wait_sec=2)
                self.assertLess(time.monotonic() - start, 1.0)
            finally:
                timer.join()
            self.assertFalse(client.is_closed)
        self.assertEqual((result["status"], result["scoutId"]), ("completed", scout_id))
        self.assertTrue(result["ok"])
        self.assertEqual(result["results"][0]["answer"], "done")

    def test_scout_id_project_isolation(self):
        with httpx.Client(transport=httpx.MockTransport(lambda req: _sse(dict(content="ok")))) as client:
            result = project_scout_impl(self.root, self.state, "p", question="q", wait_sec=2, http_client=client)
        self.assertEqual(result["status"], "completed")
        other = project_scout_impl(self.root, self.state, "other", scout_id=result["scoutId"])
        self.assertEqual(other, dict(ok=False, error="scout_not_found"))

    def test_stream_idle_timeout(self):
        with patch.object(flash_tool_client, "time") as clock:
            clock.monotonic.return_value = 0.0

            class StalledStream(httpx.SyncByteStream):
                def __iter__(self):
                    clock.monotonic.return_value = 0.6
                    yield b": heartbeat\n\ndata: \n\n"
                    clock.monotonic.return_value = 1.0
                    yield b"data: [DONE]\n\n"

            result = self.loop(httpx.Response(200, stream=StalledStream()), idle_timeout_sec=1.0)
        self.assertEqual(result["error"], "timeout")
        self.assertTrue(result["fallback_used"])

    def test_memory_and_redaction(self):
        with patch.object(project_memory_ops, "read_project_memory", return_value=dict(ok=True, text="Probe")) as read:
            with patch.object(redactor, "redact_text", side_effect=lambda text, **kw: text.replace("Probe", "***")):
                memory = self.execute("project_memory_read", dict(view="module", module_id="m"))
                searched = self.execute("project_memory_read", dict(view="search", query="记忆"))
                source = self.execute("read_lines", dict(path="example.py"))
            self.assertIs(read.call_args_list[0].kwargs["sync"], False)
            self.assertEqual(read.call_args_list[0].args[3]["moduleId"], "m")
            self.assertIs(read.call_args_list[1].kwargs["sync"], False)
            self.assertEqual(read.call_args_list[1].args[2], "search")
            self.assertEqual(read.call_args_list[1].args[3]["query"], "记忆")
            self.assertIn("[E01]", memory)
            self.assertIn("[E02]", searched)
            self.assertIn("L1: ***", source)
            self.assertNotIn("Probe", memory + searched + source + str(self.evidence))
            self.assertEqual(self.execute("project_memory_read", dict(view="search")), "EMPTY_MEMORY")
            read.side_effect = OSError
            self.assertEqual(self.execute("project_memory_read", {}), "EMPTY_MEMORY")

    def test_evidence_omitted_by_default(self):
        replies = iter([_tools(), _sse(dict(content="ok")), _tools(), _sse(dict(content="ok"))])
        with httpx.Client(transport=httpx.MockTransport(lambda req: next(replies))) as client:
            r_default = project_scout_impl(self.root, self.state, "p", question="q1", http_client=client)
            r_full = project_scout_impl(self.root, self.state, "p", question="q2", include_evidence=True, http_client=client)
        self.assertEqual(r_default["results"][0]["evidence"], [])
        self.assertEqual(r_default["results"][0]["evidence_count"], 2)
        self.assertEqual(len(r_full["results"][0]["evidence"]), 2)

    def test_verify_mode_uses_adversarial_system_prompt(self):
        captured: list[str] = []

        def handler(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.content.decode("utf-8"))
            captured.append(body["messages"][0]["content"])
            return _sse(dict(content="结论：【推翻】误报"))

        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            r_explore = project_scout_impl(self.root, self.state, "p", question="q1", http_client=client)
            r_verify = project_scout_impl(self.root, self.state, "p", question="q2", mode="verify", http_client=client)
        self.assertEqual(r_explore["mode"], "explore")
        self.assertEqual(r_verify["mode"], "verify")
        self.assertIn("只读项目侦察员", captured[0])
        self.assertIn("只读反证核验员", captured[1])
        self.assertIn("成立 / 推翻 / 部分成立", captured[1])

    def test_chat_log_search_redacts_before_truncating_and_caps_output(self):
        schema_map = {item["function"]["name"]: item["function"] for item in SCOUT_TOOL_SCHEMAS}
        self.assertIn("chat_log_search", schema_map)
        self.assertNotIn("chat_id", schema_map["chat_log_search"]["parameters"]["properties"])
        secret = "sk-secret-boundary-token-99999"
        long_asst = ("A" * 790) + secret + " 命中关键词 " + ("B" * 900)
        turns = [
            dict(chat_id="c1", user_text="查一下 命中关键词", ai_summary="摘要", assistant_text=long_asst, created_ts=1798500000.0),
        ] * 10
        with (
            patch.object(project_scout_tools.chat_transcripts, "search_chat_log", return_value=dict(ok=True, count=len(turns), turns=turns)),
            patch.object(project_scout_tools, "_chat_belongs_to_project", return_value=True),
            patch.object(redactor, "redact_text", side_effect=lambda text, **kw: text.replace(secret, "[REDACTED]")),
        ):
            out = self.execute("chat_log_search", dict(query="命中关键词", limit=8))
        self.assertIn("chat_id=c1", out)
        self.assertIn("命中关键词", out)
        self.assertNotIn(secret, out)
        self.assertLessEqual(len(out), project_scout_tools._MAX_CHAT_OUTPUT_CHARS + 120)
        self.assertEqual(self.execute("chat_log_search", dict(query="")), "NO_MATCH")

        with patch.object(project_scout_tools.chat_transcripts, "search_chat_log", return_value=dict(ok=False, error="no_active_chat", count=0, turns=[])):
            self.assertEqual(self.execute("chat_log_search", dict(query="命中关键词")), "NO_ACTIVE_CHAT")
        with (
            patch.object(project_scout_tools.chat_transcripts, "search_chat_log", return_value=dict(ok=True, count=1, turns=turns[:1])),
            patch.object(project_scout_tools, "_chat_belongs_to_project", return_value=False),
        ):
            self.assertEqual(self.execute("chat_log_search", dict(query="命中关键词")), "CHAT_PROJECT_MISMATCH")

        import sqlite3
        from contextlib import closing
        ctrl = self.state / "control.sqlite3"
        with closing(sqlite3.connect(ctrl)) as conn:
            conn.execute("CREATE TABLE activity (chat_id TEXT, project TEXT)")
            conn.executemany(
                "INSERT INTO activity (chat_id, project) VALUES (?, ?)",
                [
                    ("chat_only_a", "proj_a"),
                    ("chat_only_b", "proj_b"),
                    ("chat_mixed", "proj_a"),
                    ("chat_mixed", "proj_b"),
                ],
            )
            conn.commit()
        self.assertTrue(project_scout_tools._chat_belongs_to_project(self.state, "chat_only_a", "proj_a"))
        self.assertFalse(project_scout_tools._chat_belongs_to_project(self.state, "chat_only_b", "proj_a"))
        self.assertFalse(project_scout_tools._chat_belongs_to_project(self.state, "chat_mixed", "proj_a"))
        self.assertFalse(project_scout_tools._chat_belongs_to_project(self.state, "chat_only_a", ""))
        self.assertFalse(project_scout_tools._chat_belongs_to_project(self.state, "", "proj_a"))

    def test_flash_client_timeouts_and_429_429_400_no_stale_reuse(self):
        import inspect
        from gemini_bridge.gembridge_ext import project_scout

        self.assertGreater(flash_tool_client.DEFAULT_IDLE_TIMEOUT_SEC, 0.0)
        sig = inspect.signature(flash_tool_client.post_llm_completion)
        self.assertEqual(sig.parameters["timeout"].default, 120.0)

        # Even with idle_timeout_sec=0.0 and deadline=None, write and pool timeouts remain bounded.
        captured_timeouts: list[dict] = []

        def _cap_handle(request):
            captured_timeouts.append(dict(request.extensions.get("timeout") or {}))
            return _sse(dict(content="ok"))

        with httpx.Client(transport=httpx.MockTransport(_cap_handle)) as client:
            res = run_tool_loop(
                self.state, "system", "question", SCOUT_TOOL_SCHEMAS,
                self.execute, http_client=client, idle_timeout_sec=0.0, timeout_sec=0.0,
            )
        self.assertTrue(res["ok"])
        self.assertIsNotNone(captured_timeouts[0]["write"])
        self.assertIsNotNone(captured_timeouts[0]["pool"])
        self.assertLessEqual(captured_timeouts[0]["write"], 30.0)
        self.assertLessEqual(captured_timeouts[0]["pool"], 30.0)

        # 429 -> 429 -> 400 downgrades stream_options and succeeds on the extra attempt.
        with patch.object(flash_tool_client.time, "sleep"):
            ok_res = self.loop(
                httpx.Response(429, headers={"Retry-After": "0.5"}),
                httpx.Response(429, headers={"Retry-After": "0.5"}),
                httpx.Response(400),
                _sse(dict(content="recovered")),
            )
        self.assertTrue(ok_res["ok"])
        self.assertEqual(ok_res["answer"], "recovered")
        self.assertNotIn("stream_options", self.requests[-1])

        # Round 1 tool call followed by round 2 429 -> 429 -> 400 -> 400 must error, never reuse round 1 response.
        self.requests.clear()
        with patch.object(flash_tool_client.time, "sleep"):
            err_res = self.loop(
                _tools(),
                httpx.Response(429, headers={"Retry-After": "0.5"}),
                httpx.Response(429, headers={"Retry-After": "0.5"}),
                httpx.Response(400),
                httpx.Response(400),
            )
        self.assertFalse(err_res["ok"])
        self.assertEqual(err_res["error"], "HTTPStatusError")

        # Transient RemoteProtocolError retries up to 2 times and recovers; 3rd failure surfaces error.
        attempts = {"n": 0}

        def _flaky_transport(_request):
            attempts["n"] += 1
            if attempts["n"] <= 2:
                raise httpx.RemoteProtocolError("peer closed connection")
            return _sse(dict(content="reconnected"))

        with (
            patch.object(flash_tool_client.time, "sleep"),
            httpx.Client(transport=httpx.MockTransport(_flaky_transport)) as client,
        ):
            rec_res = run_tool_loop(self.state, "system", "question", SCOUT_TOOL_SCHEMAS, self.execute, http_client=client)
        self.assertTrue(rec_res["ok"])
        self.assertEqual(rec_res["answer"], "reconnected")
        self.assertEqual(attempts["n"], 3)

        def _always_drop(_request):
            raise httpx.RemoteProtocolError("peer closed connection")

        with (
            patch.object(flash_tool_client.time, "sleep"),
            httpx.Client(transport=httpx.MockTransport(_always_drop)) as client,
        ):
            drop_res = run_tool_loop(self.state, "system", "question", SCOUT_TOOL_SCHEMAS, self.execute, http_client=client)
        self.assertFalse(drop_res["ok"])
        self.assertEqual(drop_res["error"], "RemoteProtocolError")
        self.assertEqual(err_res["rounds"], 1)

        # _prune_locked removes unfinished scout jobs older than 3600s while keeping fresh ones.
        now = time.monotonic()
        with project_scout._SCOUT_LOCK:
            project_scout._SCOUT_JOBS["stale_unfinished"] = {"start": now - 3700}
            project_scout._SCOUT_JOBS["fresh_unfinished"] = {"start": now - 10}
            try:
                project_scout._prune_locked()
                self.assertNotIn("stale_unfinished", project_scout._SCOUT_JOBS)
                self.assertIn("fresh_unfinished", project_scout._SCOUT_JOBS)
            finally:
                project_scout._SCOUT_JOBS.pop("stale_unfinished", None)
                project_scout._SCOUT_JOBS.pop("fresh_unfinished", None)

    def test_grep_code_rejects_redos_skips_long_line_and_times_out(self):
        long_line = ("a" * (project_scout_tools.MAX_REGEX_LINE_CHARS + 64)) + "long_only_token"
        (self.root / "long.py").write_text(f"{long_line}\nshort_hit = 1\n", encoding="utf-8")

        with self.assertRaises(ValueError):
            list(project_scout_tools._search(self.root, self.root, dict(query="(a+)+$", regex=True), set()))
        err = self.execute("grep_code", dict(query="(a+)+$", regex=True))
        self.assertTrue(err.startswith("ERROR:"))
        self.assertIn("nested quantifiers", err.lower())

        self.assertEqual(self.execute("grep_code", dict(query="long_only_token", regex=True)), "NO_MATCH")
        found = self.execute("grep_code", dict(query="short_hit", regex=True))
        self.assertIn("long.py:2: short_hit = 1", found)

        ticks = iter([0.0, 10.0])
        with patch.object(project_scout_tools.time, "monotonic", side_effect=lambda: next(ticks, 10.0)):
            timed_out = self.execute("grep_code", dict(query="short_hit", regex=True))
        self.assertTrue(timed_out.startswith("ERROR:"))
        self.assertIn("timed out", timed_out.lower())

    def test_checked_blocks_windows_reserved_names_and_control_chars(self):
        with patch.object(project_scout_tools.os, "name", "nt"):
            for bad in ("CON", "NUL", "sub/COM1.py", "bad\x01.py", "a\x00b.py"):
                with self.assertRaises(PermissionError):
                    project_scout_tools._checked(self.root.resolve(), bad)
                self.assertEqual(
                    self.execute("read_lines", dict(path=bad)),
                    "ERROR: path outside project root",
                )

    def test_loop_guard_repeat_ping_pong_and_no_false_positives(self):
        def mk(name: str, args: str | dict) -> dict:
            raw = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
            return dict(id="c", type="function", function=dict(name=name, arguments=raw))

        # Identical signature 3x (regardless of JSON key ordering) triggers consecutive_repeat.
        g_rep = flash_tool_client._LoopGuard()
        self.assertFalse(g_rep.record(mk("read_lines", '{"path":"a.py","start":1,"end":50}')))
        self.assertFalse(g_rep.record(mk("read_lines", '{"end":50,"start":1,"path":"a.py"}')))
        self.assertTrue(g_rep.record(mk("read_lines", '{"start":1,"path":"a.py","end":50}')))
        self.assertEqual(g_rep.reason, "consecutive_repeat:3")

        # Strict A -> B -> A -> B ping-pong triggers ping_pong:ABAB.
        g_pp = flash_tool_client._LoopGuard()
        call_a = mk("grep_code", dict(query="foo", subdir="a.py"))
        call_b = mk("read_lines", dict(path="a.py", start=1, end=40))
        for call in (call_a, call_b, call_a):
            self.assertFalse(g_pp.record(call))
        self.assertTrue(g_pp.record(call_b))
        self.assertEqual(g_pp.reason, "ping_pong:ABAB")

        # Paginated read_lines on same file must NOT trigger.
        g_page = flash_tool_client._LoopGuard()
        for start in (1, 101, 201, 301, 401):
            self.assertFalse(g_page.record(mk("read_lines", dict(path="a.py", start=start, end=start + 99))))
        self.assertFalse(g_page.triggered)

        # Different keywords grep on same file must NOT trigger.
        g_grep = flash_tool_client._LoopGuard()
        for kw in ("alpha", "beta", "gamma", "delta"):
            self.assertFalse(g_grep.record(mk("grep_code", dict(query=kw, subdir="a.py"))))
        self.assertFalse(g_grep.triggered)

        # Invalid JSON arguments fall back to raw string without raising.
        g_raw = flash_tool_client._LoopGuard()
        for _ in range(2):
            self.assertFalse(g_raw.record(mk("grep_code", "{bad_json")))
        self.assertTrue(g_raw.record(mk("grep_code", "{bad_json")))

    def test_run_tool_loop_triggers_loop_guard_forced_wrapup(self):
        def call_sse(call_id: str, name: str, args: dict) -> httpx.Response:
            return _sse(
                dict(tool_calls=[dict(index=0, id=call_id, function=dict(name=name, arguments=json.dumps(args)))]),
                finish="tool_calls",
            )

        def dup(i: int) -> httpx.Response:
            return call_sse(f"c{i}", "read_lines", dict(path="example.py", start=1, end=10))

        result = self.loop(dup(1), dup(2), dup(3), _sse(dict(content="wrapped_repeat")), max_rounds=10)
        self.assertTrue(result["ok"] and result["forced_wrapup"] and result["loop_guard_triggered"])
        self.assertEqual(result["loop_guard_reason"], "consecutive_repeat:3")
        self.assertEqual(result["answer"], "wrapped_repeat")
        self.assertEqual(result["rounds"], 4)
        self.assertNotIn("tools", self.requests[-1])
        self.assertEqual(self.requests[-1]["messages"][-1]["role"], "user")

        self.requests.clear()

        def call_a(i: int) -> httpx.Response:
            return call_sse(f"a{i}", "grep_code", dict(query="probe"))

        def call_b(i: int) -> httpx.Response:
            return call_sse(f"b{i}", "read_lines", dict(path="example.py", start=1, end=5))

        pp = self.loop(call_a(1), call_b(2), call_a(3), call_b(4), _sse(dict(content="wrapped_pp")), max_rounds=10)
        self.assertTrue(pp["ok"] and pp["forced_wrapup"] and pp["loop_guard_triggered"])
        self.assertEqual(pp["loop_guard_reason"], "ping_pong:ABAB")
        self.assertEqual(pp["answer"], "wrapped_pp")
        self.assertEqual(pp["rounds"], 5)
        self.assertNotIn("tools", self.requests[-1])
