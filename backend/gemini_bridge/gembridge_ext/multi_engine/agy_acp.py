"""Lazy persistent JSON-RPC 2.0 client over official `agy acp --stdio` (ACP v1)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
from typing import Any

from .agy_runner import (
    _AGY_EFFORT_SUFFIX_RE, _AGY_FILE_TOOLS, _agy_spill_dir,
    _extract_agy_file_paths, _is_orchestrator_model, _parse_agy_models_output,
)
from .common import (
    _ANSI_RE, AGY_EFFORT_ORDER, DEFAULT_IDLE_TIMEOUT_SEC,
    DEFAULT_TURN_TIMEOUT_SEC, _facade_attr, log,
)
from .prompt_hygiene import _resolve_cli_binary
from .runtime import (
    StderrTail, TurnRuntime, _terminate_subprocess_tree,
    cancel_tasks, drain_stderr, spawn_cli,
)

_ACP_CMD_TOOLS = {"run_command", "command_execution", "run_shell_command", "bash", "powershell", "terminal", "execute_command"}
_WIN_5H_RE = re.compile(r"\b(?:5\s*h(?:our|r)?s?|5-hour|five[\s-]*hour|gemini-5h|3p-5h|session)\b", re.I)
_WIN_7D_RE = re.compile(r"\b(?:7\s*d(?:ay)?s?|7-day|week(?:ly)?|gemini-weekly|3p-weekly)\b", re.I)
_PCT_REM_RE = re.compile(
    r"(?:(\d{1,3}(?:\.\d+)?)\s*%\s*(?:remaining|left|available)|(?:remaining|left|available)[:\s]+(\d{1,3}(?:\.\d+)?)\s*%)",
    re.I,
)
_PCT_USED_RE = re.compile(r"(?:(\d{1,3}(?:\.\d+)?)\s*%\s*used|used[:\s]+(\d{1,3}(?:\.\d+)?)\s*%)", re.I)
_PCT_ANY_RE = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*%")
_RESET_RE = re.compile(r"resets?\s*(?:at|in|:)?\s*([^|\n\)\]]+)", re.I)
_RESET_DT_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2})(?::(\d{2}))?\s*(UTC|GMT|Z|CST|PST|PDT|EST|EDT)?$", re.I)
_TZ_OFFSETS_H = {"UTC": 0, "GMT": 0, "Z": 0, "CST": 8, "PST": -8, "PDT": -7, "EST": -5, "EDT": -4}


class AgyAcpRpcError(RuntimeError):
    """JSON-RPC error returned by `agy acp --stdio`."""

    def __init__(self, message: str, *, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


class AgyAcpProcessExitedError(RuntimeError):
    """Raised when the persistent `agy acp --stdio` subprocess exits unexpectedly."""


def _split_agy_model_effort(model: str, effort: str) -> tuple[str, str]:
    """Strip `-low/-medium/-high/-xhigh` from model IDs for ACP `model` + `thought_level`."""
    raw_model, raw_effort = str(model or "").strip(), str(effort or "").strip().lower()
    if raw_model and not _is_orchestrator_model(raw_model):
        match = _AGY_EFFORT_SUFFIX_RE.search(raw_model)
        base_model = raw_model[: match.start()] if match else raw_model
        resolved = match.group(1).lower() if match else raw_effort
    else:
        base_model = raw_model
        resolved = "" if _is_orchestrator_model(raw_model) else raw_effort
    if resolved in ("max", "ultra"):
        resolved = "xhigh"
    elif resolved not in AGY_EFFORT_ORDER:
        resolved = ""
    return base_model, resolved


def _extract_content_text(node: Any) -> str:
    if isinstance(node, str):
        return node
    if not isinstance(node, dict):
        return ""
    content = node.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        if isinstance(content.get("text"), str):
            return content["text"]
        inner = content.get("content")
        return inner["text"] if isinstance(inner, dict) and isinstance(inner.get("text"), str) else ""
    if isinstance(content, list):
        parts = [
            item if isinstance(item, str)
            else (item.get("text") if isinstance(item.get("text"), str)
                  else (item.get("content", {}).get("text") if isinstance(item.get("content"), dict) else ""))
            for item in content if isinstance(item, (str, dict))
        ]
        if joined := "".join(p for p in parts if isinstance(p, str) and p):
            return joined
    for key in ("text", "delta"):
        if isinstance(node.get(key), str):
            return node[key]
    return ""


def _extract_thought_levels(config_options: Any) -> list[str]:
    levels: list[str] = []
    for opt in (config_options if isinstance(config_options, list) else ()):
        if not isinstance(opt, dict) or str(opt.get("id") or opt.get("configId") or "").strip().lower() != "thought_level":
            continue
        for choice in opt.get("options") or opt.get("values") or []:
            val = choice.get("value") or choice.get("id") if isinstance(choice, dict) else choice
            norm = str(val or "").strip().lower()
            if norm in AGY_EFFORT_ORDER and norm not in levels:
                levels.append(norm)
    return sorted(levels, key=AGY_EFFORT_ORDER.index)


def _format_acp_models(available_models: Any, config_options: Any = None) -> list[dict[str, Any]]:
    """Format ACP `models.availableModels` into `_parse_agy_models_output()` family format."""
    if not isinstance(available_models, list):
        return []
    lines: list[str] = []
    explicit_effs: dict[str, list[str]] = {}
    for item in available_models:
        if not isinstance(item, dict):
            continue
        mid = str(item.get("modelId") or item.get("id") or "").strip()
        label = str(item.get("name") or item.get("displayName") or item.get("label") or mid).strip() or mid
        if not mid:
            continue
        lines.append(f"{mid}\t{label}")
        raw_effs = item.get("efforts") or item.get("supportedEfforts") or item.get("thoughtLevels")
        if isinstance(raw_effs, list):
            effs = list(dict.fromkeys(
                ev for e in raw_effs if (ev := str(e or "").strip().lower()) in AGY_EFFORT_ORDER
            ))
            if effs:
                explicit_effs[mid] = effs
    out = _parse_agy_models_output("\n".join(lines))
    shared_levels = _extract_thought_levels(config_options)
    for fam in out:
        if not fam["efforts"] and not fam["isOrchestrator"]:
            effs = explicit_effs.get(fam["id"]) or list(shared_levels)
            if effs:
                fam["efforts"] = sorted(effs, key=AGY_EFFORT_ORDER.index)
                fam["effortIds"] = {e: f"{fam['id']}-{e}" for e in fam["efforts"]}
    return out


def _normalize_reset_str(raw: str | None) -> str | None:
    text = str(raw or "").strip().rstrip(".,;")
    if not text:
        return None
    m = _RESET_DT_RE.match(text)
    if not m:
        return text
    dt_str = f"{m.group(1)} {m.group(2)}:{m.group(3) or '00'}"
    tz_key = (m.group(4) or "").upper()
    try:
        dt = datetime.strptime(dt_str, "%Y-%m-%d %H:%M:%S")
        if tz_key in _TZ_OFFSETS_H:
            dt = dt.replace(tzinfo=timezone(timedelta(hours=_TZ_OFFSETS_H[tz_key]))).astimezone(timezone.utc)
            return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        pass
    return text


def _extract_pct_remaining(text: str) -> int | None:
    if m := _PCT_REM_RE.search(text):
        return max(0, min(100, int(round(float(m.group(1) or m.group(2))))))
    if m := _PCT_USED_RE.search(text):
        return max(0, min(100, int(round(100.0 - float(m.group(1) or m.group(2))))))
    if m := _PCT_ANY_RE.search(text):
        return max(0, min(100, int(round(float(m.group(1))))))
    return None


def _parse_agy_usage_text(raw_text: str) -> dict[str, Any]:
    """Parse ACP `/usage` response text into `_fetch_agy_quota_official()`-compatible dict."""
    cleaned = _ANSI_RE.sub("", str(raw_text or "")).strip()
    if not cleaned:
        return {"ok": False, "agy5h": None, "agy7d": None, "error": "empty /usage output"}
    slots: dict[str, dict[str, Any] | None] = {k: None for k in ("gemini_5h", "gemini_7d", "3p_5h", "3p_7d", "fb_5h", "fb_7d")}
    group = group_label = prev_window = ""

    def _assign(target_group: str, win: str, seg: str) -> None:
        rem = _extract_pct_remaining(seg)
        if rem is None:
            return
        prefix = target_group or "fb"
        m_reset = _RESET_RE.search(seg)
        key = f"{prefix}_{win}"
        if slots.get(key) is None:
            slots[key] = {
                "remaining": rem,
                "resetsAt": _normalize_reset_str(m_reset.group(1)) if m_reset else None,
                "label": f"{prefix}-{win}",
                "group": group_label or ("Gemini Models" if prefix == "gemini" else ("Claude and GPT models" if prefix == "3p" else "")),
            }

    for raw_line in cleaned.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        low = line.lower()
        if "gemini" in low and "claude" not in low and "gpt" not in low:
            group, group_label, prev_window = "gemini", "Gemini Models", ""
        elif any(tok in low for tok in ("claude", "gpt", "third-party", "third party", "3p")):
            group, group_label, prev_window = "3p", "Claude and GPT models", ""
        m5, m7, has_pct = _WIN_5H_RE.search(line), _WIN_7D_RE.search(line), bool(_PCT_ANY_RE.search(line))
        if m5 and m7 and has_pct:
            first, second = (("5h", m5), ("7d", m7)) if m5.start() < m7.start() else (("7d", m7), ("5h", m5))
            _assign(group, first[0], line[first[1].start():second[1].start()])
            _assign(group, second[0], line[second[1].start():])
            prev_window = ""
        elif has_pct:
            if win := ("5h" if m5 else ("7d" if m7 else prev_window)):
                _assign(group, win, line)
            prev_window = ""
        elif m5 or m7:
            prev_window = "5h" if m5 else "7d"

    agy5h, agy7d = slots["gemini_5h"] or slots["fb_5h"], slots["gemini_7d"] or slots["fb_7d"]
    out: dict[str, Any] = {
        "ok": bool(agy5h or agy7d), "agy5h": agy5h, "agy7d": agy7d,
        "error": "" if (agy5h or agy7d) else "无法从 agy ACP /usage 解析额度桶",
    }
    if slots["3p_5h"] is not None:
        out["agy3p5h"] = slots["3p_5h"]
    if slots["3p_7d"] is not None:
        out["agy3p7d"] = slots["3p_7d"]
    return out


def _choose_permission_outcome(params: dict[str, Any], *, readonly: bool) -> dict[str, Any]:
    """Select an ACP permission outcome: reject in readonly mode, auto-approve when writable."""
    parsed = [
        (oid, str(opt.get("kind") or "").strip().lower(), str(opt.get("name") or "").strip().lower())
        for opt in (params.get("options") if isinstance(params.get("options"), list) else [])
        if isinstance(opt, dict) and (oid := str(opt.get("optionId") or opt.get("id") or "").strip())
    ]
    preferred = ("reject_once", "reject_always") if readonly else ("allow_always", "allow_once")
    tokens = ("reject", "deny", "decline", "cancel") if readonly else ("allow", "approve", "accept")
    for want in preferred:
        for oid, kind, _ in parsed:
            if kind == want:
                return {"outcome": {"outcome": "selected", "optionId": oid}}
    for oid, kind, name in parsed:
        if any(tok in f"{kind} {oid.lower()} {name}" for tok in tokens):
            return {"outcome": {"outcome": "selected", "optionId": oid}}
    return {"outcome": {"outcome": "cancelled"}} if readonly else {"outcome": {"outcome": "selected", "optionId": parsed[0][0] if parsed else "allow_once"}}


def _is_agy_file_tool_name(name: str) -> bool:
    raw = str(name or "").strip().lower()
    if not raw:
        return False
    head = raw.split("(", 1)[0].strip().rsplit("/", 1)[-1].rsplit(":", 1)[-1].strip()
    stripped = re.sub(r"^mcp_+(?:[^_]+_+)?", "", head)
    if raw in _AGY_FILE_TOOLS or head in _AGY_FILE_TOOLS or stripped in _AGY_FILE_TOOLS:
        return True
    if stripped.startswith("fast_") and stripped[5:] in _AGY_FILE_TOOLS:
        return True
    return any(stripped.endswith("_" + t) or stripped.endswith("__" + t) for t in (
        "apply_edits", "write_file", "edit_file", "write_to_file", "replace_file_content",
        "multi_replace_file_content", "apply_patch", "delete_file", "move_file",
    ))


def _collect_acp_file_paths(args: dict[str, Any], locations: list[str], content: Any, out_dict: dict[str, Any] | None = None) -> list[str]:
    paths = list(_extract_agy_file_paths(args))
    for loc in locations:
        if loc and loc not in paths:
            paths.append(loc)
    for item in (content if isinstance(content, list) else ()):
        if isinstance(item, dict) and item.get("type") == "diff" and (p := str(item.get("path") or "").strip()) and p not in paths:
            paths.append(p)
    for p in (_extract_agy_file_paths(out_dict) if isinstance(out_dict, dict) and out_dict else ()):
        if p not in paths:
            paths.append(p)
    return paths


def _handle_acp_tool_call(turn: TurnRuntime, update: dict[str, Any], kind: str, tool_calls: dict[str, dict[str, Any]]) -> bool:
    tc_id = str(update.get("toolCallId") or update.get("id") or "").strip()
    default_state = {"name": "", "kind": "", "args": {}, "locations": [], "paths": [], "started": False}
    state = tool_calls.setdefault(tc_id, default_state) if tc_id else default_state
    meta = update.get("_meta") if isinstance(update.get("_meta"), dict) else {}
    raw_name = update.get("toolName") or update.get("name") or meta.get("toolName") or update.get("title")
    if isinstance(raw_name, str) and raw_name.strip():
        state["name"] = raw_name.strip()
    if raw_kind := str(update.get("kind") or "").strip().lower():
        state["kind"] = raw_kind
    raw_input = update.get("rawInput") if "rawInput" in update else update.get("input")
    if isinstance(raw_input, dict) and raw_input:
        state["args"] = {**state["args"], **raw_input}
    elif isinstance(raw_input, str) and raw_input.strip().startswith("{"):
        try:
            if isinstance(parsed_in := json.loads(raw_input), dict) and parsed_in:
                state["args"] = {**state["args"], **parsed_in}
        except json.JSONDecodeError:
            pass
    for item in (update.get("locations") if isinstance(update.get("locations"), list) else ()):
        p = item.get("path") if isinstance(item, dict) else (item if isinstance(item, str) else "")
        if isinstance(p, str) and p.strip() and p.strip() not in state["locations"]:
            state["locations"].append(p.strip())

    name, tc_kind = state["name"] or state["kind"] or "tool", state["kind"]
    args = state["args"] if isinstance(state["args"], dict) else {}
    status = str(update.get("status") or ("in_progress" if kind == "tool_call" else "")).strip().lower()
    completed, failed = status in ("completed", "done", "finished", "success"), status in ("failed", "error", "cancelled", "canceled")
    raw_content = update.get("content")
    has_diff_content = isinstance(raw_content, list) and any(isinstance(i, dict) and i.get("type") == "diff" for i in raw_content)
    is_file_tool = _is_agy_file_tool_name(name) or tc_kind in ("edit", "delete", "move") or has_diff_content
    cmd = args.get("CommandLine") or args.get("command") or args.get("command_line") or args.get("cmd")
    is_cmd = not is_file_tool and (tc_kind == "execute" or bool(cmd) or name.lower() in _ACP_CMD_TOOLS)
    raw_out = update.get("rawOutput") if "rawOutput" in update else update.get("output")
    out_dict = raw_out if isinstance(raw_out, dict) else {}
    content_text = _extract_content_text(update)
    error_val = update.get("error") or out_dict.get("error")
    if failed and (err_msg := error_val.get("message") if isinstance(error_val, dict) else (error_val or content_text or raw_out)):
        turn.tool_error = str(err_msg).splitlines()[0][:180]

    def progress(op: str, **kw: Any) -> Any:
        return turn.progress_for_step(tc_id, op, **kw) if tc_id else turn.progress(op, **kw)

    if is_cmd:
        if completed or failed:
            code = next((src[k] for src in (out_dict, update) for k in ("exit_code", "exitCode", "ExitCode") if src.get(k) is not None), None)
            try:
                exit_code = int(code)
            except (TypeError, ValueError):
                exit_code = 1 if failed or error_val else 0
            output = next((src[k] for src in (out_dict, update) for k in ("output", "stdout", "stderr") if isinstance(src.get(k), str) and src[k]), None)
            cmd_failed = bool(failed or error_val or (exit_code is not None and exit_code != 0))
            progress("command_done", command=cmd or name, name=name, failed=cmd_failed)
            turn.tool_result(
                kind="command", name=name, command=str(cmd or name), exit_code=exit_code,
                output=str(output or content_text or error_val or raw_out or ""),
                operation_id=tc_id, failed=cmd_failed,
            )
        else:
            started, state["started"] = not state["started"], True
            progress("command", command=cmd or name, name=name, started=started)
        return True

    for p in _collect_acp_file_paths(args, state["locations"], raw_content, out_dict):
        if p not in state["paths"]:
            state["paths"].append(p)
    tool_paths = list(state["paths"])
    if is_file_tool:
        fstate = "failed" if (failed or error_val) else ("edited" if completed else "editing")
        for path in tool_paths:
            turn.file_changed(path=path, state=fstate)
    if completed or failed:
        progress("tool_done", name=name, params=args or None, paths=tool_paths, failed=bool(failed or error_val))
    else:
        progress("tool", name=name, params=args or None, paths=tool_paths)
    return True


def _acp_session_update(turn: TurnRuntime, params: dict[str, Any], tool_calls: dict[str, dict[str, Any]], context_usage: dict[str, int]) -> bool:
    """Translate an ACP `session/update` payload onto `TurnRuntime`."""
    update = params.get("update") if isinstance(params.get("update"), dict) else params
    kind = str(update.get("sessionUpdate") or update.get("type") or update.get("kind") or "").strip().lower()
    if kind == "agent_message_chunk":
        if piece := _extract_content_text(update):
            turn.text(piece)
            return True
        return False
    if kind == "agent_thought_chunk":
        turn.progress("reasoning")
        return True
    if kind in ("tool_call", "tool_call_update"):
        return _handle_acp_tool_call(turn, update, kind, tool_calls)
    if kind == "usage_update":
        for k in ("used", "size"):
            if isinstance(v := update.get(k), (int, float)) and not isinstance(v, bool):
                context_usage[k] = max(0, int(round(float(v))))
        meta = update.get("_meta")
        ag_meta = meta.get("antigravity") if isinstance(meta, dict) else None
        turn_usage = ag_meta.get("turnUsage") if isinstance(ag_meta, dict) else None
        if isinstance(turn_usage, dict) and turn_usage:
            turn.tokens(turn_usage, None, step_key="acp_turn")
            return False
        sample: dict[str, Any] = dict(update["usage"]) if isinstance(update.get("usage"), dict) else {}
        for k in (
            "input_tokens", "inputTokens",
            "cache_read_tokens", "cachedReadTokens", "cachedInputTokens",
            "output_tokens", "outputTokens",
            "thoughtTokens", "thinkingTokens",
            "total_tokens", "totalTokens",
        ):
            if k in update:
                sample[k] = update[k]
        if sample:
            turn.tokens(sample, None, step_key="acp_turn")
    return False


class AgyAcpClient:
    """Lazy persistent JSON-RPC 2.0 client over official `agy acp --stdio`."""

    def __init__(self) -> None:
        self._proc: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._reply_tasks: set[asyncio.Task[None]] = set()
        self._lock, self._write_lock, self._probe_lock = asyncio.Lock(), asyncio.Lock(), asyncio.Lock()
        self._next_id = 1
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._listeners: set[Any] = set()
        self._stderr_listeners: set[Any] = set()
        self._stderr_tail: list[str] = []
        self._initialized = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._active_sessions: set[str] = set()
        self._session_readonly: dict[str, bool] = {}
        self._active_turns = 0
        self._pending_recycle = False
        self._probe_session_id = ""
        self._cached_models_raw: list[dict[str, Any]] = []
        self._cached_config_options: list[dict[str, Any]] = []
        self._supports_additional_dirs = True

    def _is_alive(self) -> bool:
        try:
            cur_loop = asyncio.get_running_loop()
        except RuntimeError:
            cur_loop = None
        return self._proc is not None and self._proc.returncode is None and self._initialized and self._loop is cur_loop

    async def _ensure_initialized_locked(self) -> None:
        if self._is_alive():
            return
        await self._close_locked()
        agy_bin = _facade_attr("_resolve_cli_binary", _resolve_cli_binary)("agy")
        if not agy_bin:
            raise RuntimeError("未找到本机 agy 命令，请先安装并登录官方 Antigravity CLI。")
        self._proc = await spawn_cli(agy_bin, ["acp", "--stdio"], interactive=True, env={"AGY_CLI_DISABLE_AUTO_UPDATE": "true"})
        self._stderr_tail = []
        self._reader_task = asyncio.create_task(self._read_loop(self._proc))
        self._stderr_task = asyncio.create_task(self._stderr_drain_loop(self._proc))
        try:
            await self._request("initialize", {"protocolVersion": 1, "clientCapabilities": {}}, timeout=20.0)
            self._initialized, self._loop = True, asyncio.get_running_loop()
        except BaseException:
            await self._close_locked()
            raise

    async def ensure_initialized(self) -> None:
        async with self._lock:
            await self._ensure_initialized_locked()

    async def _stderr_drain_loop(self, proc: asyncio.subprocess.Process) -> None:
        diagnostics = StderrTail(self._stderr_tail)
        self._stderr_listeners.add(diagnostics)
        try:
            await drain_stderr(proc.stderr, self._stderr_listeners)
        finally:
            self._stderr_listeners.discard(diagnostics)

    async def _reply_server_request(self, req_id: Any, method: str, params: dict[str, Any]) -> None:
        try:
            if method == "session/request_permission":
                sid = str(params.get("sessionId") or params.get("session_id") or "").strip()
                outcome = _choose_permission_outcome(params, readonly=self._session_readonly.get(sid, True))
                await self._send_json({"jsonrpc": "2.0", "id": req_id, "result": outcome})
            else:
                await self._send_json({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unsupported client method: {method}"}})
        except Exception:
            pass

    def _dispatch_listeners(self, method: str, params: dict[str, Any]) -> None:
        for cb in list(self._listeners):
            try:
                cb(method, params)
            except Exception:
                pass

    async def _read_loop(self, proc: asyncio.subprocess.Process) -> None:
        if proc.stdout is None:
            return
        try:
            while raw_line := await proc.stdout.readline():
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line or not line.startswith("{"):
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                msg_id, has_method = msg.get("id"), isinstance(msg.get("method"), str) and bool(msg.get("method"))
                if msg_id is not None and has_method:
                    method, params = str(msg["method"]), (msg.get("params") if isinstance(msg.get("params"), dict) else {})
                    self._dispatch_listeners(method, params)
                    task = asyncio.create_task(self._reply_server_request(msg_id, method, params))
                    self._reply_tasks.add(task)
                    task.add_done_callback(self._reply_tasks.discard)
                elif isinstance(msg_id, int) and msg_id in self._pending:
                    fut = self._pending.pop(msg_id)
                    if not fut.done():
                        if msg.get("error") is not None:
                            err = msg["error"]
                            fut.set_exception(AgyAcpRpcError(
                                f"AGY ACP error: {err.get('message') if isinstance(err, dict) else err}",
                                code=err.get("code") if isinstance(err, dict) else None,
                            ))
                        else:
                            fut.set_result(msg.get("result"))
                elif has_method:
                    self._dispatch_listeners(str(msg["method"]), msg.get("params") if isinstance(msg.get("params"), dict) else {})
        finally:
            if self._proc is proc:
                self._initialized = False
                self._probe_session_id = ""
                self._active_sessions.clear()
                self._session_readonly.clear()
                tail_hint = " | ".join(self._stderr_tail[-3:]) if self._stderr_tail else ""
                exit_err = f"AGY ACP exited unexpectedly{(': ' + tail_hint[:240]) if tail_hint else ''}"
                for fut in list(self._pending.values()):
                    if not fut.done():
                        fut.set_exception(AgyAcpProcessExitedError(exit_err))
                self._pending.clear()
                self._dispatch_listeners("_process_exited", {"message": exit_err})

    async def _send_json(self, payload: dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise AgyAcpProcessExitedError("AGY ACP process is not running")
        line = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        async with self._write_lock:
            self._proc.stdin.write(line)
            await self._proc.stdin.drain()

    async def _request(self, method: str, params: dict[str, Any], *, timeout: float | None = 30.0) -> Any:
        req_id = self._next_id
        self._next_id += 1
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[req_id] = fut
        try:
            await self._send_json({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
            return await fut if (timeout is None or timeout <= 0) else await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._pending.pop(req_id, None)

    async def _notify(self, method: str, params: dict[str, Any]) -> None:
        await self._send_json({"jsonrpc": "2.0", "method": method, "params": params})

    def _capture_session_metadata(self, res: Any) -> None:
        if not isinstance(res, dict):
            return
        models_obj = res.get("models")
        avail = models_obj.get("availableModels") if isinstance(models_obj, dict) else res.get("availableModels")
        if isinstance(avail, list) and avail:
            self._cached_models_raw = list(avail)
        if isinstance(res.get("configOptions"), list) and res["configOptions"]:
            self._cached_config_options = list(res["configOptions"])

    async def _create_session(self, *, cwd: Path, readonly: bool) -> tuple[str, dict[str, Any]]:
        base_params: dict[str, Any] = {"cwd": str(cwd.resolve()), "mcpServers": []}
        spill_dir = None if readonly else _agy_spill_dir()
        if spill_dir is not None and self._supports_additional_dirs:
            try:
                res = await self._request("session/new", {**base_params, "additionalDirectories": [str(spill_dir)]}, timeout=30.0)
            except AgyAcpRpcError:
                self._supports_additional_dirs = False
                res = await self._request("session/new", base_params, timeout=30.0)
        else:
            res = await self._request("session/new", base_params, timeout=30.0)
        sid = str((res or {}).get("sessionId") or (res or {}).get("session_id") or "").strip() if isinstance(res, dict) else ""
        if not sid:
            raise RuntimeError("AGY ACP session/new returned empty sessionId")
        self._capture_session_metadata(res)
        self._session_readonly[sid] = readonly
        self._active_sessions.add(sid)
        return sid, res

    async def _ensure_session(self, *, cwd: Path, readonly: bool, conversation_id: str) -> str:
        cid = str(conversation_id or "").strip()
        if cid and cid in self._active_sessions:
            self._session_readonly[cid] = readonly
            return cid
        if cid:
            cwd_str = str(cwd.resolve())
            for method in ("session/resume", "session/load"):
                try:
                    res = await self._request(method, {"sessionId": cid, "cwd": cwd_str, "mcpServers": []}, timeout=30.0)
                    sid = str((res or {}).get("sessionId") or (res or {}).get("session_id") or cid).strip() if isinstance(res, dict) else cid
                    self._capture_session_metadata(res)
                    self._session_readonly[sid] = readonly
                    self._active_sessions.add(sid)
                    return sid
                except AgyAcpProcessExitedError:
                    raise
                except Exception as exc:
                    log.debug("AGY ACP %s failed for %s: %s", method, cid, exc)
        sid, _ = await self._create_session(cwd=cwd, readonly=readonly)
        return sid

    async def _configure_session(self, sid: str, *, readonly: bool, model: str, effort: str) -> None:
        base_model, resolved_effort = _split_agy_model_effort(model, effort)
        calls: list[tuple[str, dict[str, Any]]] = [("session/set_mode", {"sessionId": sid, "modeId": "plan" if readonly else "accept-edits"})]
        if base_model:
            calls.append(("session/set_config_option", {"sessionId": sid, "configId": "model", "value": base_model}))
        if resolved_effort:
            calls.append(("session/set_config_option", {"sessionId": sid, "configId": "thought_level", "value": resolved_effort}))
        for method, params in calls:
            try:
                await self._request(method, params, timeout=15.0)
            except AgyAcpProcessExitedError:
                raise
            except Exception as exc:
                log.warning("AGY ACP %s failed for %s: %s", method, sid, exc)

    async def _ensure_probe_session(self) -> str:
        await self.ensure_initialized()
        if self._probe_session_id and self._probe_session_id in self._active_sessions:
            return self._probe_session_id
        sid, _ = await self._create_session(cwd=Path.cwd(), readonly=True)
        self._probe_session_id = sid
        return sid

    async def list_models(self) -> list[dict[str, Any]]:
        async with self._probe_lock:
            await self.ensure_initialized()
            if not self._cached_models_raw:
                await self._ensure_probe_session()
            return _format_acp_models(self._cached_models_raw, self._cached_config_options)

    async def get_usage(self, *, timeout: float = 15.0) -> dict[str, Any]:
        async with self._probe_lock:
            last_err = ""
            for attempt in range(2):
                reused_probe = bool(self._probe_session_id and self._probe_session_id in self._active_sessions)
                try:
                    sid = await self._ensure_probe_session()
                    chunks: list[str] = []

                    def _probe_listener(method: str, params: dict[str, Any]) -> None:
                        if method != "session/update" or str(params.get("sessionId") or params.get("session_id") or "") != sid:
                            return
                        upd = params.get("update") if isinstance(params.get("update"), dict) else params
                        if str(upd.get("sessionUpdate") or upd.get("type") or "").strip().lower() == "agent_message_chunk":
                            if piece := _extract_content_text(upd):
                                chunks.append(piece)

                    self._listeners.add(_probe_listener)
                    try:
                        await self._request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "/usage"}]}, timeout=timeout)
                    finally:
                        self._listeners.discard(_probe_listener)
                    return _parse_agy_usage_text("".join(chunks))
                except Exception as exc:
                    last_err, self._probe_session_id = str(exc), ""
                    if attempt == 0 and reused_probe:
                        continue
                    break
            return {"ok": False, "agy5h": None, "agy7d": None, "error": last_err or "AGY ACP /usage failed"}

    async def cancel_session(self, session_id: str) -> bool:
        if not self._is_alive() or not session_id:
            return False
        try:
            await self._notify("session/cancel", {"sessionId": session_id})
            return True
        except Exception:
            return False

    async def run_turn(
        self, *, cwd: Path, prompt: str, readonly: bool, model: str = "", effort: str = "",
        conversation_id: str = "", timeout_sec: int | None = DEFAULT_TURN_TIMEOUT_SEC,
        idle_timeout_sec: float = DEFAULT_IDLE_TIMEOUT_SEC, cancel_event: asyncio.Event | None = None,
        on_progress: Any = None, on_token_usage: Any = None, on_event: Any = None,
        on_text: Any = None, on_stderr: Any = None, on_cumulative_usage: Any = None,
        on_tool_result: Any = None, on_file_changed: Any = None,
    ) -> dict[str, Any]:
        turn = TurnRuntime(
            "agy", str(conversation_id or "").strip(), model,
            on_progress=on_progress, on_text=on_text, on_token_usage=on_token_usage,
            on_event=on_event, on_stderr=on_stderr, on_cumulative_usage=on_cumulative_usage,
            on_tool_result=on_tool_result, on_file_changed=on_file_changed,
        )
        tool_calls: dict[str, dict[str, Any]] = {}
        context_usage: dict[str, int] = {}
        prompt_done = asyncio.Event()
        active = prompting = cancelling = recycle = had_output = False

        def listener(method: str, params: dict[str, Any]) -> None:
            nonlocal had_output
            if method == "_process_exited" or str(params.get("sessionId") or params.get("session_id") or "") != turn.session:
                return
            turn.touch()
            if method == "session/request_permission" and readonly:
                tc = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
                if label := str(tc.get("title") or tc.get("kind") or "permission").strip():
                    turn.denied.append(label)
            elif method == "session/update" and _acp_session_update(turn, params, tool_calls, context_usage):
                had_output = True

        async def run() -> None:
            nonlocal active, prompting
            self._stderr_listeners.add(turn.stderr_sink)
            async with self._lock:
                await self._ensure_initialized_locked()
                self._active_turns += 1
                active = True
            turn.session = await self._ensure_session(cwd=cwd, readonly=readonly, conversation_id=turn.session)
            await self._configure_session(turn.session, readonly=readonly, model=model, effort=effort)
            self._listeners.add(listener)
            prompting = True
            turn.touch()
            try:
                res = await self._request("session/prompt", {"sessionId": turn.session, "prompt": [{"type": "text", "text": prompt}]}, timeout=None)
            except Exception as exc:
                if not had_output and not cancelling:
                    raise
                turn.finish("failed", str(exc), kind="process_exit" if isinstance(exc, AgyAcpProcessExitedError) else "upstream")
                return
            finally:
                prompt_done.set()
            if isinstance(res, dict):
                if isinstance(res.get("usage"), dict):
                    turn.tokens(res["usage"], None, step_key="acp_turn")
                stop_reason = str(res.get("stopReason") or res.get("stop_reason") or "").strip().lower()
                if stop_reason in ("cancelled", "canceled"):
                    turn.finish("interrupted")
                elif stop_reason in ("error", "failed", "refusal"):
                    turn.finish("failed", f"AGY ACP stopReason: {stop_reason}")

        async def stop(force: bool) -> None:
            nonlocal cancelling, recycle
            if not prompting or prompt_done.is_set():
                return
            cancelling = True
            if await self.cancel_session(turn.session):
                try:
                    await asyncio.wait_for(prompt_done.wait(), timeout=1.0 if force else 4.0)
                    return
                except asyncio.TimeoutError:
                    pass
            recycle = True

        try:
            result = await turn.execute(run, stop, timeout_sec=timeout_sec, idle_timeout_sec=idle_timeout_sec, cancel_event=cancel_event)
            if context_usage:
                result["contextUsage"] = dict(context_usage)
            return result
        finally:
            self._listeners.discard(listener)
            self._stderr_listeners.discard(turn.stderr_sink)
            if active:
                async with self._lock:
                    self._active_turns -= 1
                    if recycle:
                        self._pending_recycle = True
                    if self._pending_recycle and self._active_turns <= 0:
                        self._pending_recycle = False
                        await self._close_locked()

    async def _close_locked(self) -> None:
        self._initialized = False
        self._pending_recycle = False
        self._active_sessions.clear()
        self._session_readonly.clear()
        self._probe_session_id = ""
        proc = self._proc
        await cancel_tasks(self._reader_task, self._stderr_task, *list(self._reply_tasks))
        self._reply_tasks.clear()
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


def _should_use_agy_acp(agy_client: Any, *, method_name: str, fallback_fn: Any, default_fallback: Any) -> bool:
    """Use ACP by default unless a test explicitly monkeypatched only the legacy fallback."""
    if agy_client is None or not hasattr(agy_client, method_name):
        return False
    if fallback_fn is default_fallback:
        return True
    return (callable(getattr(agy_client, "_is_alive", None)) and agy_client._is_alive()) or (
        method_name in getattr(agy_client, "__dict__", {})
    )


async def run_agy_acp_probe(mgr: Any, fn: Any, *, method_name: str) -> Any:
    """Run an ACP probe on the persistent client when alive on the same loop, else a temporary client."""
    agy = getattr(mgr, "agy", None) if mgr is not None else None
    if agy is not None and (agy._is_alive() or method_name in getattr(agy, "__dict__", {})):
        return await fn(agy)
    probe = AgyAcpClient()
    try:
        return await fn(probe)
    finally:
        await probe.close()
