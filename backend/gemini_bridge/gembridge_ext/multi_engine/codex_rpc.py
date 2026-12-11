from __future__ import annotations
from .common import *  # noqa
from .common import (_ANSI_RE,_CFG_LOCK,_CODEX_DISABLE_NON_CODE_PLUGINS,_EFFORT_SCALE,_FINDING_LINE_RE,_POWERSHELL_SYNTAX_RE,_facade_attr,_get_write_lock,_now_iso,_utf8_env)
from .prompt_hygiene import _normalize_token_usage, _resolve_cli_binary, _summarize_codex_command
# ---------------------------------------------------------------------------
# Official Codex JSON-RPC 2.0 Client (`codex app-server --stdio`)
# ---------------------------------------------------------------------------

class CodexRpcClient:
    """Lazy persistent JSON-RPC 2.0 client over official `codex app-server --stdio`."""

    def __init__(self) -> None:
        self._proc: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._next_id = 1
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._listeners: set[Any] = set()
        self._stderr_task: asyncio.Task[None] | None = None
        self._stderr_tail: list[str] = []
        self._initialized = False
        self._last_used = 0.0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._active_threads: set[str] = set()
        self._active_turns: int = 0

    @staticmethod
    def _kill_tree(pid: int | None) -> None:
        if not pid or pid <= 0:
            return
        if os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(pid)],
                    capture_output=True,
                    timeout=5.0,
                    creationflags=CREATE_NO_WINDOW,
                )
            except Exception:
                pass
        else:
            try:
                os.killpg(os.getpgid(pid), 9)
            except Exception:
                try:
                    os.kill(pid, 9)
                except Exception:
                    pass

    def _is_alive(self) -> bool:
        try:
            cur_loop = asyncio.get_running_loop()
        except RuntimeError:
            cur_loop = None
        return (
            self._proc is not None
            and self._proc.returncode is None
            and self._initialized
            and self._loop is cur_loop
        )

    async def ensure_initialized(self) -> None:
        async with self._lock:
            if self._is_alive():
                self._last_used = time.monotonic()
                return
            await self._close_locked()
            codex_bin = _facade_attr("_resolve_cli_binary", _resolve_cli_binary)("codex")
            if not codex_bin:
                raise RuntimeError("未找到本机 codex 命令，请先安装并登录官方 Codex CLI。")
            codex_args: list[str] = []
            for ov in _CODEX_DISABLE_NON_CODE_PLUGINS:
                codex_args.extend(["-c", ov])
            codex_args.extend(["app-server", "--stdio"])
            argv = _facade_attr("resolve_launch_argv", resolve_launch_argv)(codex_bin, codex_args)
            kwargs: dict[str, Any] = {
                "stdin": asyncio.subprocess.PIPE,
                "stdout": asyncio.subprocess.PIPE,
                "stderr": asyncio.subprocess.PIPE,
                "env": _utf8_env(),
                "limit": 8 * 1024 * 1024,
            }
            if os.name == "nt":
                kwargs["creationflags"] = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
            self._proc = await asyncio.create_subprocess_exec(*argv, **kwargs)
            self._stderr_tail = []
            self._reader_task = asyncio.create_task(self._read_loop(self._proc))
            self._stderr_task = asyncio.create_task(self._stderr_drain_loop(self._proc))
            try:
                await self._request(
                    "initialize",
                    {"clientInfo": {"name": "gemini-bridge-plus", "version": "1.0.0"}},
                    timeout=20.0,
                )
                await self._notify("initialized", {})
                self._initialized = True
                self._loop = asyncio.get_running_loop()
                self._last_used = time.monotonic()
            except Exception:
                await self._close_locked()
                raise

    async def _stderr_drain_loop(self, proc: asyncio.subprocess.Process) -> None:
        if proc.stderr is None:
            return
        try:
            while True:
                raw_line = await proc.stderr.readline()
                if not raw_line:
                    break
                line = raw_line.decode("utf-8", errors="replace").strip()
                if line:
                    self._stderr_tail.append(line)
                    if len(self._stderr_tail) > 40:
                        del self._stderr_tail[:-40]
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    async def _reply_server_request(self, req_id: Any, method: str) -> None:
        try:
            low = method.lower()
            if "elicitation" in low:
                await self._send_json({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"action": "decline", "content": None, "_meta": None},
                })
            elif "approval" in low:
                await self._send_json({"jsonrpc": "2.0", "id": req_id, "result": {"decision": "decline"}})
            else:
                await self._send_json({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Unsupported client method: {method}"},
                })
        except Exception:
            pass

    async def _read_loop(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout is not None
        try:
            while True:
                raw_line = await proc.stdout.readline()
                if not raw_line:
                    break
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line or not line.startswith("{"):
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                msg_id = msg.get("id")
                has_method = isinstance(msg.get("method"), str) and bool(msg.get("method"))
                if msg_id is not None and has_method:
                    # Server-initiated JSON-RPC request: reply immediately so peer never hangs
                    method = str(msg["method"])
                    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
                    for cb in list(self._listeners):
                        try:
                            cb(method, params)
                        except Exception:
                            pass
                    asyncio.create_task(self._reply_server_request(msg_id, method))
                elif isinstance(msg_id, int) and msg_id in self._pending:
                    fut = self._pending.pop(msg_id)
                    if not fut.done():
                        if "error" in msg and msg["error"] is not None:
                            err = msg["error"]
                            err_msg = err.get("message") if isinstance(err, dict) else str(err)
                            fut.set_exception(RuntimeError(f"Codex RPC error: {err_msg}"))
                        else:
                            fut.set_result(msg.get("result"))
                elif has_method:
                    method = str(msg["method"])
                    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
                    for cb in list(self._listeners):
                        try:
                            cb(method, params)
                        except Exception:
                            pass
        finally:
            if self._proc is proc:
                self._initialized = False
                tail_hint = " | ".join(self._stderr_tail[-3:]) if self._stderr_tail else ""
                exit_err = f"Codex app-server exited unexpectedly{(': ' + tail_hint[:240]) if tail_hint else ''}"
                for fut in list(self._pending.values()):
                    if not fut.done():
                        fut.set_exception(RuntimeError(exit_err))
                self._pending.clear()
                # Immediately wake any waiting run_turn() listeners instead of hanging until timeout_sec
                for cb in list(self._listeners):
                    try:
                        cb("turn/completed", {"turn": {"status": "failed", "error": {"message": exit_err}}})
                    except Exception:
                        pass

    async def _send_json(self, payload: dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise RuntimeError("Codex app-server is not running")
        line = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        async with self._write_lock:
            self._proc.stdin.write(line)
            await self._proc.stdin.drain()

    async def _request(self, method: str, params: dict[str, Any], *, timeout: float = 30.0) -> Any:
        req_id = self._next_id
        self._next_id += 1
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Any] = loop.create_future()
        self._pending[req_id] = fut
        try:
            await self._send_json({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
            return await asyncio.wait_for(fut, timeout=timeout)
        except Exception:
            self._pending.pop(req_id, None)
            raise

    async def _notify(self, method: str, params: dict[str, Any]) -> None:
        await self._send_json({"jsonrpc": "2.0", "method": method, "params": params})

    async def read_rate_limits(self) -> dict[str, Any]:
        await self.ensure_initialized()
        res = await self._request("account/rateLimits/read", {}, timeout=15.0)
        return res if isinstance(res, dict) else {}

    async def list_models(self) -> list[dict[str, Any]]:
        await self.ensure_initialized()
        res = await self._request("model/list", {}, timeout=15.0)
        raw_items = (res or {}).get("data") if isinstance(res, dict) else []
        models: list[dict[str, Any]] = []
        if not isinstance(raw_items, list):
            return models
        for item in raw_items:
            if not isinstance(item, dict) or item.get("hidden"):
                continue
            mid = str(item.get("id") or item.get("model") or "").strip()
            if not mid:
                continue
            display = str(item.get("displayName") or mid).strip()
            efforts: list[str] = []
            for e in item.get("supportedReasoningEfforts") or []:
                if isinstance(e, dict):
                    ev = str(e.get("reasoningEffort") or "").strip().lower()
                    if ev and ev not in efforts:
                        efforts.append(ev)
                elif isinstance(e, str) and e.strip():
                    ev = e.strip().lower()
                    if ev not in efforts:
                        efforts.append(ev)
            models.append({
                "id": mid,
                "displayName": display,
                "efforts": efforts,
                "defaultEffort": str(item.get("defaultReasoningEffort") or "medium").strip().lower(),
                "isDefault": bool(item.get("isDefault")),
            })
        return models

    async def compact_thread(self, thread_id: str) -> bool:
        """Ask codex app-server to compact a long thread's context history."""
        if not self._is_alive() or not thread_id:
            return False
        try:
            await self._request("thread/compact/start", {"threadId": thread_id}, timeout=20.0)
            return True
        except Exception:
            return False

    async def interrupt_turn(self, thread_id: str, turn_id: str) -> bool:
        if not self._is_alive() or not thread_id or not turn_id:
            return False
        try:
            await self._request("turn/interrupt", {"threadId": thread_id, "turnId": turn_id}, timeout=8.0)
            return True
        except Exception:
            return False

    async def run_turn(
        self,
        *,
        cwd: Path,
        prompt: str,
        readonly: bool,
        effort: str = "medium",
        model: str = "",
        thread_id: str = "",
        timeout_sec: int | None = DEFAULT_CODEX_TIMEOUT_SEC,
        idle_timeout_sec: float = 90.0,
        cancel_event: asyncio.Event | None = None,
        on_progress: Any = None,
        on_token_usage: Any = None,
        on_event: Any = None,
        on_text: Any = None,
    ) -> dict[str, Any]:
        await self.ensure_initialized()
        cwd_str = str(cwd.resolve())
        sandbox = "read-only" if readonly else "workspace-write"

        async with self._lock:
            self._active_turns += 1
        try:
            tid = str(thread_id or "").strip()
            if not tid:
                start_params: dict[str, Any] = {
                    "cwd": cwd_str,
                    "approvalPolicy": "never",
                    "sandbox": sandbox,
                }
                if model:
                    start_params["model"] = model
                t_res = await self._request("thread/start", start_params, timeout=30.0)
                tid = str(((t_res or {}).get("thread") or {}).get("id") or "")
                if not tid:
                    raise RuntimeError("Codex thread/start returned empty thread id")
                self._active_threads.add(tid)
            elif tid not in self._active_threads:
                resume_params: dict[str, Any] = {
                    "threadId": tid,
                    "cwd": cwd_str,
                    "approvalPolicy": "never",
                    "sandbox": sandbox,
                }
                if model:
                    resume_params["model"] = model
                try:
                    await self._request("thread/resume", resume_params, timeout=30.0)
                    self._active_threads.add(tid)
                except Exception as exc:
                    log.warning("Codex thread/resume failed for %s: %s", tid, exc)
                    raise RuntimeError(f"Codex thread/resume failed for {tid}: {exc}") from exc
        except BaseException:
            async with self._lock:
                self._active_turns = max(0, self._active_turns - 1)
            raise

        done_event = asyncio.Event()
        now_mono = time.monotonic()
        state_box: dict[str, Any] = {
            "turn_id": "",
            "status": "completed",
            "error": "",
            "delta_text": [],
            "messages": [],
            "raw_logs": [],
            "token_usage": None,
            "cumulative_token_usage": None,
            "last_event_ts": now_mono,
            "active_cmds": 0,
            "idle_timed_out": False,
        }

        live_items: dict[str, str] = {}

        def _publish_text(item_id: str, text: str, *, complete: bool = False) -> None:
            if not callable(on_text) or not text:
                return
            # A completed item replaces its own deltas instead of repeating them.
            live_items[item_id] = (text if complete else live_items.get(item_id, "") + text)[-LIVE_PREVIEW_CHARS:]
            if len(live_items) > 8:
                del live_items[next(iter(live_items))]
            try:
                on_text("\n\n".join(live_items.values())[-LIVE_PREVIEW_CHARS:])
            except Exception:
                pass

        def _touch_event() -> None:
            ts_m = time.monotonic()
            state_box["last_event_ts"] = ts_m
            if callable(on_event):
                try:
                    on_event(ts_m)
                except Exception:
                    pass

        def _idle_budget(idle_sec: float) -> float:
            return max(idle_sec, 150.0) if state_box["active_cmds"] else idle_sec

        from ..raw_log import current_log
        capture = current_log.get()

        def record(text, *, delta=False):
            if capture is None:
                state_box["raw_logs"].append(text)
            else:
                capture.write(text if delta else f"\n{text}\n")

        def _listener(method: str, params: dict[str, Any]) -> None:
            p_tid = params.get("threadId")
            if p_tid is not None and p_tid != tid:
                return
            if p_tid is None and method != "turn/completed":
                return
            active_turn = state_box["turn_id"]
            if active_turn and isinstance(params.get("turnId"), str) and params["turnId"] != active_turn:
                return
            _touch_event()
            if method == "thread/tokenUsage/updated":
                tu = params.get("tokenUsage")
                if isinstance(tu, dict):
                    last_u = tu.get("last")
                    total_u = tu.get("total")
                    raw_u = last_u if _normalize_token_usage(last_u) is not None else total_u
                    state_box["token_usage"] = raw_u
                    if isinstance(total_u, dict):
                        state_box["cumulative_token_usage"] = total_u
                    if callable(on_token_usage) and raw_u is not None:
                        try:
                            on_token_usage(raw_u)
                        except Exception:
                            pass
            elif method == "item/agentMessage/delta":
                delta = params.get("delta")
                if isinstance(delta, str):
                    state_box["delta_text"].append(delta)
                    _publish_text(str(params.get("itemId") or ""), delta)
            elif method == "item/commandExecution/outputDelta":
                delta = params.get("delta")
                if isinstance(delta, str):
                    record(delta, delta=True)
            elif method in ("item/started", "item/updated"):
                item = params.get("item")
                if isinstance(item, dict):
                    itype = str(item.get("type") or "")
                    if method == "item/started" and itype == "commandExecution":
                        state_box["active_cmds"] = int(state_box["active_cmds"]) + 1
                    if callable(on_progress):
                        if itype == "commandExecution":
                            cmd = item.get("command")
                            cmd_str = " ".join(cmd) if isinstance(cmd, list) else str(cmd or "")
                            on_progress(f"运行命令: {_summarize_codex_command(cmd_str)}")
                        elif itype == "fileChange":
                            on_progress("正在编辑工作区文件")
                        elif itype == "reasoning":
                            on_progress("正在深度推理")
            elif method == "item/completed":
                item = params.get("item")
                if isinstance(item, dict):
                    itype = str(item.get("type") or "")
                    if itype == "agentMessage" and isinstance(item.get("text"), str):
                        state_box["messages"].append(item["text"])
                        record(f"[assistant] {item['text']}")
                        _publish_text(str(item.get("id") or params.get("itemId") or ""), item["text"], complete=True)
                    else:
                        record(f"[item:{itype or 'unknown'}]")
                        if itype == "commandExecution":
                            state_box["active_cmds"] = max(0, int(state_box["active_cmds"]) - 1)
                            if state_box["active_cmds"] == 0 and callable(on_progress):
                                on_progress("命令已完成，等待模型响应...")
            elif method == "turn/completed":
                turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
                if active_turn and turn.get("id") and turn["id"] != active_turn:
                    return
                state_box["status"] = str(turn.get("status") or "completed")
                err = turn.get("error")
                if isinstance(err, dict) and err.get("message"):
                    state_box["error"] = str(err["message"])
                done_event.set()

        self._listeners.add(_listener)
        try:
            sandbox_policy: dict[str, Any] = (
                {"type": "readOnly", "networkAccess": False}
                if readonly
                else {
                    "type": "workspaceWrite",
                    "writableRoots": [cwd_str],
                    "networkAccess": False,
                    "excludeTmpdirEnvVar": False,
                    "excludeSlashTmp": False,
                }
            )
            eff = effort if effort in VALID_EFFORTS else "medium"
            recycle_proc = False
            try:
                try:
                    turn_res = await self._request(
                        "turn/start",
                        {
                            "threadId": tid,
                            "input": [{"type": "text", "text": prompt, "text_elements": []}],
                            "cwd": cwd_str,
                            "approvalPolicy": "never",
                            "sandboxPolicy": sandbox_policy,
                            "effort": eff,
                        },
                        timeout=30.0,
                    )
                except asyncio.TimeoutError:
                    recycle_proc = True
                    raise
                if isinstance(turn_res, dict) and isinstance(turn_res.get("turn"), dict):
                    state_box["turn_id"] = str(turn_res["turn"].get("id") or "")
                _touch_event()

                deadline = time.monotonic() + float(timeout_sec) if timeout_sec and timeout_sec > 0 else float("inf")
                idle_sec = float(idle_timeout_sec or 0.0)
                wait_tasks = [asyncio.create_task(done_event.wait())]
                if cancel_event is not None:
                    wait_tasks.append(asyncio.create_task(cancel_event.wait()))
                try:
                    while True:
                        now = time.monotonic()
                        remaining = deadline - now
                        if remaining <= 0:
                            state_box["status"] = "failed"
                            state_box["error"] = f"Codex turn timed out after {timeout_sec}s"
                            interrupted_ok = await self.interrupt_turn(tid, state_box["turn_id"])
                            if interrupted_ok and not done_event.is_set():
                                try:
                                    await asyncio.wait_for(done_event.wait(), timeout=4.0)
                                except asyncio.TimeoutError:
                                    pass
                            if not interrupted_ok or not done_event.is_set():
                                recycle_proc = True
                            break
                        step_timeout = min(5.0, remaining)
                        if idle_sec > 0:
                            idle_remaining = _idle_budget(idle_sec) - (now - state_box["last_event_ts"])
                            step_timeout = min(step_timeout, max(0.0, idle_remaining))
                        done_set, _ = await asyncio.wait(
                            wait_tasks,
                            timeout=step_timeout,
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        if done_set:
                            if cancel_event is not None and cancel_event.is_set() and not done_event.is_set():
                                idle_age = time.monotonic() - float(state_box["last_event_ts"])
                                state_box["status"] = "interrupted"
                                state_box["error"] = "Cancelled by user"
                                interrupted_ok = await self.interrupt_turn(tid, state_box["turn_id"])
                                if interrupted_ok and not done_event.is_set():
                                    try:
                                        await asyncio.wait_for(done_event.wait(), timeout=4.0)
                                    except asyncio.TimeoutError:
                                        pass
                                if not interrupted_ok or not done_event.is_set() or idle_age >= 30.0:
                                    recycle_proc = True
                            break
                        if idle_sec > 0:
                            idle_age = time.monotonic() - float(state_box["last_event_ts"])
                            if idle_age >= _idle_budget(idle_sec):
                                state_box["status"] = "failed"
                                state_box["idle_timed_out"] = True
                                state_box["error"] = (
                                    f"Codex 上游连接静默超时（{int(idle_age)}s 无事件），已回收连接"
                                )
                                await self.interrupt_turn(tid, state_box["turn_id"])
                                recycle_proc = True
                                break
                finally:
                    for t in wait_tasks:
                        if not t.done():
                            t.cancel()
            finally:
                async with self._lock:
                    self._active_turns = max(0, self._active_turns - 1)
                    # Always recycle on unconfirmed write-turn termination so write_lock is never released early;
                    # for read-only turns, recycle only when no other concurrent turn shares this process.
                    if recycle_proc and (not readonly or self._active_turns == 0):
                        await self._close_locked()
        finally:
            self._listeners.discard(_listener)
            self._last_used = time.monotonic()

        assistant_text = "\n\n".join(state_box["messages"]).strip() or "".join(state_box["delta_text"]).strip()
        return {
            "engine": "codex",
            "threadId": tid,
            "turnId": state_box["turn_id"],
            "status": state_box["status"],
            "assistantText": assistant_text,
            "error": state_box["error"],
            "rawLog": "\n".join(state_box["raw_logs"]),
            "tokenUsage": state_box["token_usage"],
            "cumulativeTokenUsage": state_box["cumulative_token_usage"],
            "idleTimedOut": bool(state_box["idle_timed_out"]),
            "stderrTail": list(self._stderr_tail[-10:]),
        }

    async def _close_locked(self) -> None:
        self._initialized = False
        self._active_threads.clear()
        if self._reader_task is not None:
            self._reader_task.cancel()
            self._reader_task = None
        if self._stderr_task is not None:
            self._stderr_task.cancel()
            self._stderr_task = None
        proc = self._proc
        self._proc = None
        if proc is not None and proc.returncode is None:
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except Exception:
                pass
            if os.name == "nt":
                # Kill full process tree on Windows to reap leaked child stdio MCP processes (e.g. node_repl.exe).
                self._kill_tree(proc.pid)
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except Exception:
                    pass
            else:
                try:
                    proc.terminate()
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=2.0)
                    except asyncio.TimeoutError:
                        self._kill_tree(proc.pid)
                        try:
                            await asyncio.wait_for(proc.wait(), timeout=2.0)
                        except Exception:
                            pass
                except Exception:
                    self._kill_tree(proc.pid)

    async def close(self) -> None:
        async with self._lock:
            await self._close_locked()


