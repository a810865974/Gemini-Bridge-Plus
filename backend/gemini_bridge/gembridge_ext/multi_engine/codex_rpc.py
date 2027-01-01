from __future__ import annotations
import os
from .common import *  # noqa
from .common import (_CODEX_DISABLE_NON_CODE_PLUGINS,_facade_attr)
from .prompt_hygiene import _resolve_cli_binary
from .runtime import StderrTail, TurnRuntime, _terminate_subprocess_tree, cancel_tasks, drain_stderr, kill_tree, spawn_cli


def _build_codex_spawn_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Build subprocess env for Codex CLI with idempotent git safe.directory=*."""
    env = dict(os.environ if base_env is None else base_env)
    raw_count = str(env.get("GIT_CONFIG_COUNT") or "").strip()
    try:
        count = max(0, int(raw_count)) if raw_count else 0
    except ValueError:
        count = 0
    for idx in range(count):
        key = str(env.get(f"GIT_CONFIG_KEY_{idx}") or "").strip().lower()
        val = str(env.get(f"GIT_CONFIG_VALUE_{idx}") or "").strip()
        if key == "safe.directory" and val == "*":
            return env
    env[f"GIT_CONFIG_KEY_{count}"] = "safe.directory"
    env[f"GIT_CONFIG_VALUE_{count}"] = "*"
    env["GIT_CONFIG_COUNT"] = str(count + 1)
    return env
# ---------------------------------------------------------------------------
# Official Codex JSON-RPC 2.0 Client (`codex app-server --stdio`)
# ---------------------------------------------------------------------------

def _codex_item(turn, item, method, item_id):
    op_id = item.get("id") or item_id
    op_id_str = str(op_id) if op_id is not None else ""

    def progress(operation, **kwargs):
        if isinstance(turn, TurnRuntime):
            if op_id_str:
                return turn.progress_for_step(op_id_str, operation, **kwargs)
            return turn.progress(operation, **kwargs)
        filtered = {k: v for k, v in kwargs.items() if k in ("command", "name", "params", "started")}
        return turn.progress(operation, **filtered)

    def _extract_tool_params():
        params = item.get("arguments")
        if not isinstance(params, dict):
            action = item.get("action") if isinstance(item.get("action"), dict) else {}
            candidates: list[Any] = [
                item.get("query"),
                action.get("query"),
                action.get("url"),
                action.get("pattern"),
            ]
            raw_queries = action.get("queries")
            if isinstance(raw_queries, list):
                joined = ", ".join(q.strip() for q in raw_queries[:2] if isinstance(q, str) and q.strip())
                if joined:
                    candidates.append(joined)
            ws_target = next((v.strip() for v in candidates if isinstance(v, str) and v.strip()), None)
            params = {"query": ws_target} if ws_target else None
        return params

    kind = item.get("type")
    if method == "item/completed":
        if kind == "agentMessage" and isinstance(item.get("text"), str):
            turn.text(item["text"], str(item.get("id") or item_id or ""), complete=True)
            turn.record(f"[assistant] {item['text']}")
        else:
            turn.record(f"[item:{kind or 'unknown'}]")
            error = item.get("error")
            item_status = str(item.get("status") or "").strip().lower()
            is_failed = bool(error) or item_status in ("failed", "error", "cancelled", "canceled")
            if kind == "commandExecution":
                exit_code = item.get("exitCode")
                cmd_failed = is_failed or (isinstance(exit_code, int) and not isinstance(exit_code, bool) and exit_code != 0)
                progress("command_done", command=item.get("command") or "", name="commandExecution", failed=cmd_failed)
                turn.tool_result(
                    kind="command", name="commandExecution", command=item.get("command") or "",
                    exit_code=exit_code,
                    output=item.get("aggregatedOutput") or item.get("output") or error or "",
                    operation_id=op_id_str, failed=cmd_failed,
                )
            elif kind == "fileChange":
                fc_paths = [
                    str(change["path"])
                    for change in (item.get("changes") or ())
                    if isinstance(change, dict) and change.get("path")
                ]
                fc_failed = bool(error) or item.get("status", "completed") != "completed"
                fc_state = "failed" if fc_failed else "edited"
                for path in fc_paths:
                    turn.file_changed(path=path, state=fc_state)
                progress("edit_done", name="edit_file", paths=fc_paths, failed=fc_failed)
            elif kind in ("mcpToolCall", "dynamicToolCall", "webSearch"):
                tool_name = str(item.get("tool") or kind)
                params = _extract_tool_params()
                progress("tool_done", name=tool_name, params=params, failed=is_failed)
            if error:
                turn.tool_error = str(error.get("message") if isinstance(error, dict) else error)[:180]
    elif kind == "commandExecution":
        progress("command", command=item.get("command"), started=method == "item/started")
    elif kind == "fileChange":
        fc_paths = [
            str(change["path"])
            for change in (item.get("changes") or ())
            if isinstance(change, dict) and change.get("path")
        ]
        progress("edit", name="edit_file", paths=fc_paths)
        for path in fc_paths:
            turn.file_changed(path=path, state="editing")
    elif kind == "reasoning":
        turn.progress("reasoning")
    elif kind in ("mcpToolCall", "dynamicToolCall", "webSearch"):
        progress("tool", name=str(item.get("tool") or kind), params=_extract_tool_params())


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
        self._stderr_listeners: set[Any] = set()
        self._stderr_task: asyncio.Task[None] | None = None
        self._stderr_tail: list[str] = []
        self._initialized = False
        self._last_used = 0.0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._active_threads: set[str] = set()
        self._active_turns: int = 0

    _kill_tree = staticmethod(kill_tree)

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
            self._proc = await spawn_cli(codex_bin, codex_args, interactive=True, env=_build_codex_spawn_env())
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
            except BaseException:
                await self._close_locked()
                raise

    async def _stderr_drain_loop(self, proc: asyncio.subprocess.Process) -> None:
        diagnostics = StderrTail(self._stderr_tail)
        self._stderr_listeners.add(diagnostics)
        try:
            await drain_stderr(proc.stderr, self._stderr_listeners)
        finally:
            self._stderr_listeners.discard(diagnostics)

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
                        cb("turn/completed", {"turn": {"status": "failed", "error": {"message": exit_err}},
                                              "processExited": True})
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
        finally:
            self._pending.pop(req_id, None)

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
        timeout_sec: int | None = DEFAULT_TURN_TIMEOUT_SEC,
        idle_timeout_sec: float = DEFAULT_IDLE_TIMEOUT_SEC,
        cancel_event: asyncio.Event | None = None,
        on_progress: Any = None,
        on_token_usage: Any = None,
        on_event: Any = None,
        on_text: Any = None,
        on_stderr: Any = None,
        on_cumulative_usage: Any = None,
        on_tool_result: Any = None,
        on_file_changed: Any = None,
    ) -> dict[str, Any]:
        cwd_str = str(cwd.resolve())
        turn = TurnRuntime("codex", str(thread_id or "").strip(), model, on_progress=on_progress,
                           on_text=on_text, on_token_usage=on_token_usage, on_event=on_event,
                           on_stderr=on_stderr, on_cumulative_usage=on_cumulative_usage,
                           on_tool_result=on_tool_result, on_file_changed=on_file_changed)
        done = asyncio.Event()
        active = starting = recycle = False

        def listener(method, params):
            tid = params.get("threadId")
            if tid != turn.session and not (tid is None and method == "turn/completed"):
                return
            result = params.get("turn") if isinstance(params.get("turn"), dict) else {}
            turn_id = params.get("turnId") or result.get("id")
            if turn.turn_id and turn_id and turn_id != turn.turn_id:
                return
            turn.touch()
            if method == "thread/tokenUsage/updated":
                usage = params.get("tokenUsage")
                if isinstance(usage, dict):
                    turn.tokens(usage.get("last"), usage.get("total"))
            elif method == "item/agentMessage/delta":
                turn.text(params.get("delta"), str(params.get("itemId") or ""))
            elif method == "item/commandExecution/outputDelta":
                if isinstance(params.get("delta"), str):
                    turn.record(params["delta"], delta=True)
            elif method in ("item/started", "item/updated", "item/completed"):
                item = params.get("item")
                if isinstance(item, dict):
                    _codex_item(turn, item, method, params.get("itemId"))
            elif method == "turn/completed":
                turn.finish(result.get("status"), result.get("error"),
                            kind="process_exit" if params.get("processExited") else "upstream")
                done.set()

        async def run():
            nonlocal active, starting
            self._stderr_listeners.add(turn.stderr_sink)
            await self.ensure_initialized()
            async with self._lock:
                self._active_turns += 1
                active = True
            if turn.session not in self._active_threads:
                params = {
                    "cwd": cwd_str, "approvalPolicy": "never",
                    "sandbox": "read-only" if readonly else "workspace-write",
                }
                if model:
                    params["model"] = model
                if turn.session:
                    params["threadId"] = turn.session
                    try:
                        await self._request("thread/resume", params, timeout=30.0)
                    except Exception as exc:
                        raise RuntimeError(f"Codex thread/resume failed for {turn.session}: {exc}") from exc
                else:
                    response = await self._request("thread/start", params, timeout=30.0)
                    turn.session = str(((response or {}).get("thread") or {}).get("id") or "")
                    if not turn.session:
                        raise RuntimeError("Codex thread/start returned empty thread id")
                self._active_threads.add(turn.session)

            self._listeners.add(listener)
            starting = True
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
            response = await self._request(
                "turn/start",
                {
                    "threadId": turn.session,
                    "input": [{"type": "text", "text": prompt, "text_elements": []}],
                    "cwd": cwd_str, "approvalPolicy": "never",
                    "sandboxPolicy": sandbox_policy, "effort": eff,
                },
                timeout=30.0,
            )
            if isinstance(response, dict) and isinstance(response.get("turn"), dict):
                turn.turn_id = str(response["turn"].get("id") or "")
            turn.touch()
            await done.wait()

        async def stop(force):
            nonlocal recycle
            if not starting or done.is_set():
                return
            recycle = True
            confirmed = await self.interrupt_turn(turn.session, turn.turn_id)
            if confirmed and not force:
                try:
                    await asyncio.wait_for(done.wait(), timeout=4.0)
                    recycle = False
                except asyncio.TimeoutError:
                    pass

        try:
            return await turn.execute(run, stop, timeout_sec=timeout_sec,
                                      idle_timeout_sec=idle_timeout_sec, cancel_event=cancel_event)
        finally:
            self._listeners.discard(listener)
            self._stderr_listeners.discard(turn.stderr_sink)
            self._last_used = time.monotonic()
            if active:
                async with self._lock:
                    self._active_turns -= 1
                    # Never release the workspace lock with an unconfirmed writer.
                    if recycle and (not readonly or not self._active_turns):
                        await self._close_locked()

    async def _close_locked(self) -> None:
        self._initialized = False
        self._active_threads.clear()
        proc = self._proc
        # Keep the process attached until the reader has woken outstanding RPCs.
        await cancel_tasks(self._reader_task, self._stderr_task)
        self._reader_task = self._stderr_task = None
        self._proc = None
        if proc is not None:
            try:
                if getattr(proc, "stdin", None) is not None:
                    proc.stdin.close()
            finally:
                await _terminate_subprocess_tree(proc)

    async def close(self) -> None:
        async with self._lock:
            await self._close_locked()
