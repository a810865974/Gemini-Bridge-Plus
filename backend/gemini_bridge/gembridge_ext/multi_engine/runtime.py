"""One per-turn lifecycle. Adapters translate wire messages and stop their own transport."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import subprocess
import time
from collections.abc import Awaitable, Callable
from typing import Any

from ..raw_log import current_log
from .common import (
    CREATE_NEW_PROCESS_GROUP, CREATE_NO_WINDOW, LIVE_PREVIEW_CHARS,
    _facade_attr, _utf8_env, resolve_launch_argv,
)
from .prompt_hygiene import _summarize_command
from .usage import _normalize_token_usage


async def spawn_cli(binary, args, *, cwd=None, interactive=False, env=None) -> asyncio.subprocess.Process:
    argv = _facade_attr("resolve_launch_argv", resolve_launch_argv)(binary, args)
    options = {}
    if os.name == "nt":
        options["creationflags"] = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    else:
        options["start_new_session"] = True
    return await asyncio.create_subprocess_exec(
        *argv, cwd=str(cwd.resolve()) if cwd else None, env=_utf8_env(env),
        stdin=asyncio.subprocess.PIPE if interactive else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        limit=8 * 1024 * 1024, **options,
    )


def kill_tree(pid: int | None) -> None:
    if not pid or pid <= 0:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                       capture_output=True, timeout=5.0, creationflags=CREATE_NO_WINDOW, check=True)
    elif os.getpgid(pid) == pid:
        os.killpg(pid, 9)
    else:
        os.kill(pid, 9)


async def _terminate_subprocess_tree(proc: asyncio.subprocess.Process | None) -> None:
    if proc is None or proc.returncode is not None:
        return
    try:
        await asyncio.to_thread(kill_tree, proc.pid)
        await asyncio.wait_for(proc.wait(), timeout=3.0)
    except Exception:
        if proc.returncode is None:
            try:
                proc.kill()
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except (OSError, asyncio.TimeoutError):
                if proc.returncode is None:
                    raise RuntimeError(f"Unable to stop CLI process {proc.pid}")


async def cancel_tasks(*tasks):
    local = []
    for task in tasks:
        if task is not None and not task.get_loop().is_closed():
            task.cancel()
            if task.get_loop() is asyncio.get_running_loop():
                local.append(task)
    if local:
        await asyncio.gather(*local, return_exceptions=True)


def _emit(callback: Callable | None, value: Any) -> None:
    if callable(callback):
        try:
            callback(value)
        except Exception:
            pass  # A HUD callback must never stop the stream.


class StderrTail:
    """A separate buffer per subscriber prevents replaying earlier turns on a shared pipe."""

    def __init__(self, lines, callback=None):
        self.lines = lines
        self.callback = callback
        self.pending = b""

    def feed(self, block: bytes) -> None:
        if self.pending:
            self.lines.pop()
        parts = (self.pending + block).split(b"\n")
        self.pending = parts.pop()[-8192:]
        self.lines.extend(line.decode("utf-8", "replace").strip() for line in parts if line.strip())
        if self.pending:
            self.lines.append(self.pending.decode("utf-8", "replace").strip())
        del self.lines[:-40]
        _emit(self.callback, [line for line in self.lines if line][-10:])


async def drain_stderr(stream, listeners, capture=None, raw=None):
    """Stderr provides diagnostics, never a heartbeat."""
    if stream is None:
        return
    while block := await stream.read(8192):
        if capture is not None:
            capture.write(block, True)
        elif raw is not None:
            raw.extend(block)
        for sink in tuple(listeners):
            sink.feed(block)


_READ_TOOLS = {
    "read_file", "read_slices", "view_file", "read_lines", "read_project_files",
    "read", "view", "open", "cat", "grep", "rg", "search", "batch_search",
    "glob", "find", "list_dir", "outline", "quick_outline", "web_search",
    "websearch", "google_search", "googlesearch", "select-string", "get-content",
}
_READ_COMMAND = re.compile(
    r"(?<![\w.-])(?:get-content|select-string|get-childitem|cat|rg|grep|findstr|"
    r"head|tail|ls|dir|gc|sls|read_text|read_bytes)\b|\.read_(?:text|bytes)\(",
    re.IGNORECASE,
)
_COMMAND_NAMES = {"run_command", "command_execution", "run_shell_command", "commandexecution", "command"}
_PATH_KEYS = {"path", "paths", "file", "files", "filepath", "filepaths", "targetfile",
              "targetfiles", "directory", "directorypath", "dir", "cwd", "root", "searchpath",
              "absolutepath", "searchdirectory"}
_TARGET_SUFFIXES = ("path", "paths", "file", "files", "dir", "directory", "query", "queries",
                    "pattern", "patterns", "url", "urls", "symbol", "symbols", "range", "ranges")
_TARGET_KEYS = _PATH_KEYS | {"query", "queries", "pattern", "patterns", "glob", "url",
                             "urls", "target", "symbol", "symbols", "lineranges", "outlines",
                             "text", "searchterm", "id", "uri"}


def _canonical_args(value, key=""):
    if isinstance(value, dict):
        return {str(k): _canonical_args(v, str(k).replace("_", "").lower()) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_canonical_args(v, key) for v in value]
    if isinstance(value, (str, os.PathLike)) and key in _PATH_KEYS:
        return str(value).replace("\\", "/")
    return value


def _has_target(value, target=None):
    if isinstance(value, dict):
        for k, v in value.items():
            key = str(k).replace("_", "").lower()
            if _has_target(v, target or key in _TARGET_KEYS or key.endswith(_TARGET_SUFFIXES)):
                return True
        return False
    if isinstance(value, (list, tuple)):
        return any(_has_target(v, target) for v in value)
    return target is not False and (bool(value.strip()) if isinstance(value, str) else value is not None)


def build_operation_signature(kind, *, command="", name="", params=None) -> tuple[str, bool, bool]:
    """Return stable identity, read classification and whether the target is unknown."""
    if kind == "command":
        payload = [str(part) for part in command] if isinstance(command, (list, tuple)) else str(command or "")
        text = " ".join(payload) if isinstance(payload, list) else payload
        opaque = not text.strip() or text.strip().casefold() in _COMMAND_NAMES or text.strip() == name
        is_read = bool(_READ_COMMAND.search(text))
        prefix = "op:v1:command:"
    elif kind == "tool":
        tool = str(name or "tool").strip()
        payload = [tool, _canonical_args(params)]
        is_read = tool.casefold() in _READ_TOOLS
        opaque = is_read and not _has_target(params)
        prefix = f"op:v1:tool:{tool}:"
    else:
        return "", False, False
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return prefix + hashlib.sha256(raw.encode("utf-8")).hexdigest(), is_read, opaque


class ProgressMessage(str):
    """HUD-compatible text with immutable operation metadata."""
    __slots__ = (
        "kind", "signature", "is_read", "opaque", "operation_id",
        "name", "command", "params", "paths", "status", "failed",
    )

    def __new__(
        cls, display, *, kind, signature="", is_read=False, opaque=False,
        operation_id="", name="", command="", params=None, paths=(), status="", failed=False,
    ):
        obj = super().__new__(cls, display)
        object.__setattr__(obj, "kind", kind)
        object.__setattr__(obj, "signature", signature)
        object.__setattr__(obj, "is_read", is_read)
        object.__setattr__(obj, "opaque", opaque)
        object.__setattr__(obj, "operation_id", str(operation_id or ""))
        object.__setattr__(obj, "name", str(name or ""))
        object.__setattr__(obj, "command", str(command or ""))
        object.__setattr__(obj, "params", params)
        object.__setattr__(obj, "paths", tuple(str(p) for p in (paths or ()) if p))
        object.__setattr__(obj, "status", str(status or ""))
        object.__setattr__(obj, "failed", bool(failed))
        return obj

    def __setattr__(self, key, value):
        raise AttributeError("immutable progress metadata")

    def __delattr__(self, key):
        raise AttributeError("immutable progress metadata")


_TOOL_NAME_ZH: dict[str, str] = {
    "batch_search": "批量搜索代码",
    "quick_outline": "读取符号大纲",
    "read_slices": "读取代码片段",
    "apply_edits": "批量修改文件",
    "run_checks": "运行检查",
    "read_file": "读取文件",
    "view_file": "读取文件",
    "read_lines": "读取文件",
    "read_project_files": "读取文件",
    "view_file_outline": "读取符号大纲",
    "view_code_item": "读取代码符号",
    "edit_file": "修改文件",
    "replace_file_content": "修改文件",
    "multi_replace_file_content": "修改文件",
    "write_to_file": "修改文件",
    "write_file": "修改文件",
    "apply_patch": "修改文件",
    "patch_project_files": "修改文件",
    "write_project_files": "修改文件",
    "grep_search": "搜索代码",
    "find_by_name": "搜索代码",
    "search_files": "搜索代码",
    "list_dir": "查看目录",
    "list_directory": "查看目录",
    "run_command": "执行命令",
    "command_execution": "执行命令",
    "run_task": "执行命令",
    "search_web": "检索网页",
    "read_url_content": "读取网页",
    "project_inspect": "探测项目",
    "git_read": "查询 Git",
    "git_exec": "执行 Git",
    "git_ship": "提交代码",
    "update_steps": "更新步骤",
    "invoke_subagent": "调用子代理",
}


def _friendly_tool_name(name: str) -> str:
    raw = str(name or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    if low in _TOOL_NAME_ZH:
        return _TOOL_NAME_ZH[low]
    stripped = re.sub(r"^mcp_[^_]+_", "", raw, flags=re.IGNORECASE)
    low_stripped = stripped.lower()
    if low_stripped in _TOOL_NAME_ZH:
        return _TOOL_NAME_ZH[low_stripped]
    if low_stripped.startswith("fast_"):
        no_fast = low_stripped[5:]
        if no_fast in _TOOL_NAME_ZH:
            return _TOOL_NAME_ZH[no_fast]
    return stripped


def _raw_tool_label(name, params):
    label = str(name or "tool").strip()
    if not isinstance(params, dict):
        return label[:80]
    for key in ("Path", "path", "file_path", "TargetFile", "DirectoryPath",
                "Query", "query", "Pattern", "CommandLine", "command"):
        value = params.get(key)
        if isinstance(value, str) and value.strip():
            target = value.strip().splitlines()[0]
            if key in ("CommandLine", "command"):
                target = _summarize_command(target)
            elif key in ("Path", "path", "file_path", "TargetFile", "DirectoryPath"):
                target = target.replace("\\", "/").rsplit("/", 1)[-1] or target
            return f"{label} {target[:50]}"[:80]
    return label[:80]


def tool_label(name, params):
    label = _friendly_tool_name(name) or str(name or "tool").strip()
    return _raw_tool_label(label, params)


_SUBSTEP_ACTION_MAP: dict[str, str] = {
    "read_file": "read_file", "view_file": "read_file", "read_lines": "read_file",
    "read_project_files": "read_file", "read_slices": "read_file", "view_code_item": "read_file",
    "read": "read_file", "quick_outline": "read_file", "view_file_outline": "read_file",
    "outline": "read_file",
    "batch_search": "search_files", "grep_search": "search_files", "find_by_name": "search_files",
    "search_files": "search_files", "grep": "search_files", "rg": "search_files",
    "glob": "search_files", "find": "search_files",
    "list_dir": "list_directory", "list_directory": "list_directory",
    "apply_edits": "edit_file", "edit_file": "edit_file", "replace_file_content": "edit_file",
    "multi_replace_file_content": "edit_file", "write_to_file": "edit_file",
    "write_file": "edit_file", "apply_patch": "edit_file", "patch_project_files": "edit_file",
    "write_project_files": "edit_file",
    "run_command": "run_command", "command_execution": "run_command",
    "run_shell_command": "run_command", "commandexecution": "run_command",
    "bash": "run_command", "powershell": "run_command", "terminal": "run_command",
    "execute_command": "run_command", "run_task": "run_command",
    "run_checks": "run_checks",
    "search_web": "search_web", "web_search": "search_web", "websearch": "search_web",
    "google_search": "search_web", "googlesearch": "search_web", "read_url_content": "search_web",
    "git_read": "git_read", "git_exec": "git_exec", "git_ship": "git_ship",
    "project_inspect": "project_inspect", "parse_doc": "parse_doc", "inspect_visual": "inspect_visual",
}


def normalize_substep_action(kind: str, name: str = "") -> str:
    if kind in ("command", "command_done"):
        return "run_command"
    if kind in ("edit", "edit_done"):
        return "edit_file"
    raw = str(name or "").strip()
    if not raw:
        return "tool"
    low = raw.lower()
    if low in _SUBSTEP_ACTION_MAP:
        return _SUBSTEP_ACTION_MAP[low]
    stripped = re.sub(r"^mcp_[^_]+_", "", raw, flags=re.IGNORECASE).lower()
    if stripped in _SUBSTEP_ACTION_MAP:
        return _SUBSTEP_ACTION_MAP[stripped]
    if stripped.startswith("fast_") and stripped[5:] in _SUBSTEP_ACTION_MAP:
        return _SUBSTEP_ACTION_MAP[stripped[5:]]
    return "tool"


def extract_substep_paths(paths: Any = None, params: Any = None) -> list[str]:
    out: list[str] = []

    def _add(val: Any) -> None:
        if isinstance(val, str):
            s = val.strip()
            if s and s not in out:
                out.append(s)

    for p in (paths or ()):
        _add(p)
    if isinstance(params, dict):
        for k in ("Path", "path", "file_path", "TargetFile", "DirectoryPath", "file", "target_file"):
            _add(params.get(k))
        for k in ("paths", "files", "outlines"):
            seq = params.get(k)
            if isinstance(seq, (list, tuple)):
                for item in seq:
                    _add(item)
        for k in ("edits", "slices", "queries"):
            seq = params.get(k)
            if isinstance(seq, (list, tuple)):
                for item in seq:
                    if isinstance(item, dict):
                        _add(item.get("path") or item.get("Path"))
    return out[:12]


def _normalize_substep_paths(raw_paths: list[str], project_root: Any, resolve_path_fn: Any) -> list[str]:
    out: list[str] = []
    for raw in raw_paths:
        rel = ""
        if project_root is not None and callable(resolve_path_fn):
            resolved = resolve_path_fn(project_root, raw)
            if resolved is not None:
                rel = resolved[1]
        if not rel:
            cleaned = re.sub(r"^(?:\./)+", "", raw.replace("\\", "/"))
            parts = cleaned.split("/")
            if cleaned and not cleaned.startswith("/") and ".." not in parts and ":" not in cleaned[:3]:
                rel = cleaned
        if rel and rel not in out:
            out.append(rel)
    return out[:12]


def record_substep_progress(
    job: dict[str, Any], msg: Any, idx_map: dict[str, int], started_map: dict[str, float],
    seq_box: list[int], *, project_root: Any, resolve_path_fn: Any, now_iso_fn: Any,
) -> None:
    if not isinstance(msg, ProgressMessage):
        return
    if msg.kind not in ("command", "command_done", "tool", "tool_done", "edit", "edit_done"):
        return
    steps = job.setdefault("subSteps", [])
    action = normalize_substep_action(msg.kind, msg.name)
    is_done = msg.kind.endswith("_done")
    call_id = msg.operation_id.strip()
    if not call_id:
        if is_done:
            for i in range(len(steps) - 1, -1, -1):
                if steps[i].get("running") and steps[i].get("action") == action:
                    call_id = str(steps[i].get("callId") or steps[i].get("id") or "")
                    break
            if not call_id:
                return
        else:
            seq_box[0] += 1
            call_id = f"step_{seq_box[0]}"
    norm_paths = _normalize_substep_paths(extract_substep_paths(msg.paths, msg.params), project_root, resolve_path_fn)
    if msg.kind in ("command", "command_done"):
        summary = _summarize_command(msg.command) if msg.command else ""
    elif msg.kind in ("edit", "edit_done"):
        names = [p.rsplit("/", 1)[-1] for p in norm_paths[:3]]
        summary = (", ".join(names) + (f" (+{len(norm_paths) - 3})" if len(norm_paths) > 3 else "")) if names else "编辑工作区文件"
    else:
        summary = tool_label(msg.name or "tool", msg.params) if not is_done else ""
    status = ("error" if msg.failed else "ok") if is_done else "running"
    idx = idx_map.get(call_id)
    if idx is not None and 0 <= idx < len(steps):
        entry = steps[idx]
        if norm_paths:
            merged = list(entry.get("paths") or [])
            for p in norm_paths:
                if p not in merged and len(merged) < 12:
                    merged.append(p)
            entry["paths"] = merged
        if summary and (not is_done or not entry.get("summary")):
            entry["summary"] = summary[:240]
        if is_done:
            entry["status"] = status
            entry["running"] = False
            if call_id in started_map:
                entry["durationMs"] = max(0, int(round((time.monotonic() - started_map[call_id]) * 1000)))
        return
    if len(steps) >= 80:
        return
    idx_map[call_id] = len(steps)
    started_map[call_id] = time.monotonic()
    steps.append({
        "id": call_id, "callId": call_id, "action": action,
        "summary": (summary or str(msg))[:240], "status": status, "running": not is_done,
        "createdAt": now_iso_fn(), "durationMs": 0, "paths": norm_paths, "exitCode": None,
    })


def record_substep_result(
    job: dict[str, Any], evt: dict[str, Any], idx_map: dict[str, int], started_map: dict[str, float],
) -> None:
    steps = job.get("subSteps")
    if not isinstance(steps, list) or not steps:
        return
    call_id = str(evt.get("operationId") or "").strip()
    idx = idx_map.get(call_id) if call_id else None
    if idx is None and not call_id and evt.get("kind") == "command":
        for i in range(len(steps) - 1, -1, -1):
            if steps[i].get("running") and steps[i].get("action") == "run_command":
                idx, call_id = i, str(steps[i].get("callId") or "")
                break
        if idx is None:
            for i in range(len(steps) - 1, -1, -1):
                if steps[i].get("action") == "run_command" and steps[i].get("exitCode") is None:
                    idx, call_id = i, str(steps[i].get("callId") or "")
                    break
    if idx is None or not (0 <= idx < len(steps)):
        return
    entry = steps[idx]
    exit_code = evt.get("exitCode")
    failed = bool(evt.get("failed"))
    if isinstance(exit_code, int) and not isinstance(exit_code, bool):
        entry["exitCode"] = exit_code
        if exit_code != 0 or failed:
            entry["status"] = "error"
        elif entry.get("status") != "error":
            entry["status"] = "ok"
    elif failed:
        entry["status"] = "error"
    elif entry.get("running") and entry.get("status") != "error":
        entry["status"] = "ok"
    entry["running"] = False
    if call_id in started_map:
        entry["durationMs"] = max(0, int(round((time.monotonic() - started_map[call_id]) * 1000)))


def close_running_substeps(job: dict[str, Any], final_status: str, started_map: dict[str, float]) -> None:
    steps = job.get("subSteps")
    if not isinstance(steps, list) or not steps:
        return
    terminal_status = "ok" if final_status == "completed" else "error"
    now_mono = time.monotonic()
    for entry in steps:
        if isinstance(entry, dict) and entry.get("running"):
            entry["running"] = False
            entry["status"] = terminal_status
            cid = str(entry.get("callId") or entry.get("id") or "")
            if cid in started_map and not entry.get("durationMs"):
                entry["durationMs"] = max(0, int(round((now_mono - started_map[cid]) * 1000)))


class TurnRuntime:
    def __init__(self, engine, session, model, *, on_text, on_progress, on_event,
                 on_token_usage, on_stderr=None, on_cumulative_usage=None,
                 on_tool_result=None, on_file_changed=None):
        self.engine = engine
        self.label = "Codex" if engine == "codex" else "AGY"
        self.session = session
        self.model = model
        self.turn_id = ""
        self.on_text = on_text
        self.on_progress = on_progress
        self.on_event = on_event
        self.on_token_usage = on_token_usage
        self.on_cumulative_usage = on_cumulative_usage
        self.on_stderr = on_stderr
        self.on_tool_result = on_tool_result
        self.on_file_changed = on_file_changed
        self.capture = current_log.get()
        self.raw: list[str] = []
        self.stderr: list[str] = []
        self.stderr_sink = StderrTail([], self.set_stderr)
        self.chunks: list[str] = []
        self.messages: list[str] = []
        self.preview: dict[str, str] = {}
        self.usage = self.total = None
        self.last_event = time.monotonic()
        self.commands = 0
        self.status = "completed"
        self.error = ""
        self.error_kind = ""
        self.idle = False
        self.denied: list[str] = []
        self.tool_error = ""

    def touch(self):
        self.last_event = time.monotonic()
        _emit(self.on_event, self.last_event)

    def record(self, text, *, delta=False):
        if self.capture is None:
            self.raw.append(text)
        else:
            self.capture.write(text if delta else f"\n{text}\n")

    def set_stderr(self, lines):
        self.stderr = lines
        _emit(self.on_stderr, list(lines))

    def tokens(self, last, total=None, *, step_key=None):
        has_last = bool(_normalize_token_usage(last))
        has_total = bool(_normalize_token_usage(total))
        if has_total:
            self.total = total
        if has_last:
            self.usage = last
        elif has_total and self.usage is None:
            self.usage = total
        sample = last if has_last else (total if has_total else None)
        if isinstance(sample, dict):
            _emit(self.on_cumulative_usage, self.total)
            emitted = {**sample, "_stepKey": str(step_key)} if (has_last and step_key is not None) else sample
            _emit(self.on_token_usage, emitted)

    def text(self, piece, item_id="", *, complete=False, final=False):
        if not isinstance(piece, str) or not piece:
            return
        if final:
            self.preview.clear()
            self.messages.clear()
        if complete or final:
            self.messages.append(piece)
        else:
            self.chunks.append(piece)
        prefix = "" if complete or final else self.preview.get(item_id, "")
        self.preview[item_id] = (prefix + piece)[-LIVE_PREVIEW_CHARS:]
        if len(self.preview) > 8:
            del self.preview[next(iter(self.preview))]
        _emit(self.on_text, "\n\n".join(self.preview.values())[-LIVE_PREVIEW_CHARS:])

    def progress(self, kind, *, command="", name="", params=None, started=False,
                 status="", paths=None, failed=False):
        return self.progress_for_step(
            "", kind, command=command, name=name, params=params, started=started,
            status=status, paths=paths, failed=failed,
        )

    def progress_for_step(self, operation_id, kind, *, command="", name="", params=None,
                          started=False, status="", paths=None, failed=False):
        signature, is_read, opaque = build_operation_signature(kind, command=command, name=name, params=params)
        cmd_str = " ".join(map(str, command)) if isinstance(command, (list, tuple)) else str(command or "")
        if kind == "command":
            if started:
                self.commands += 1
            message = f"运行命令: {_summarize_command(cmd_str)}"
        elif kind == "command_done":
            self.commands = max(0, self.commands - 1)
            if self.commands:
                return
            message = "命令已完成，等待模型响应..."
        elif kind == "tool_done":
            short = _friendly_tool_name(name)
            message = f"已完成{short}，模型思考中..." if short else "工具已完成，模型思考中..."
        elif kind == "reasoning":
            message = "正在深度推理"
        elif kind == "edit":
            message = "正在编辑工作区文件"
        elif kind == "edit_done":
            message = "已完成文件编辑，模型思考中..."
        else:
            raw_name = str(name or "tool").strip()
            disp = tool_label(raw_name, params) if raw_name.lower().startswith("mcp_") else _raw_tool_label(raw_name, params)
            message = f"{self.label}: {disp}"
        norm_paths = tuple(str(p).strip() for p in (paths or ()) if str(p or "").strip())
        msg = ProgressMessage(
            message, kind=kind, signature=signature, is_read=is_read,
            opaque=opaque, operation_id=str(operation_id or ""),
            name=str(name or ""), command=cmd_str, params=params,
            paths=norm_paths, status=str(status or ""), failed=bool(failed),
        )
        _emit(self.on_progress, msg)
        return msg

    def tool_result(
        self,
        *,
        kind: str = "tool",
        name: str = "",
        command: str = "",
        exit_code: int | None = None,
        output: str = "",
        params: Any = None,
        operation_id: str = "",
        failed: bool = False,
    ) -> None:
        result = {
            "kind": str(kind or "tool"),
            "name": str(name or ""),
            "command": str(command or ""),
            "exitCode": exit_code,
            "output": str(output or ""),
            "params": params,
            "operationId": str(operation_id or ""),
            "failed": bool(failed),
        }
        if kind == "command":
            result["commandSig"] = build_operation_signature("command", command=command)[0]
        _emit(self.on_tool_result, result)

    def file_changed(self, path: str, *, content_hash: str | None = None, state: str = "edited") -> None:
        rel = str(path or "").strip()
        if rel:
            _emit(self.on_file_changed, {"path": rel, "contentHash": content_hash, "state": state or "edited"})

    def finish(self, status, error=None, *, kind="upstream"):
        if isinstance(error, dict):
            error = error.get("message") or error.get("detail") or (str(error) if error else "")
        self.error = str(error or "")
        self.status = str(status or ("failed" if self.error else "completed")).lower()
        if self.status in ("cancelled", "canceled", "interrupted"):
            self.status = "interrupted"
            self.error_kind = "cancelled"
            self.error = self.error or "Cancelled by user"
        elif self.status in ("error", "failure", "failed", "aborted", "timeout", "timed_out") or self.error:
            self.error_kind = "timeout" if self.status in ("timeout", "timed_out") else kind
            self.status = "failed"
            self.error = self.error or f"{self.label} turn failed"
        else:
            self.status = "completed"

    def result(self):
        text = "\n\n".join(self.messages).strip() or "".join(self.chunks).strip()
        if self.status == "completed" and not text:
            details = []
            if self.denied:
                details.append("headless permission denied: " + ", ".join(self.denied[:5]))
            if self.tool_error:
                details.append(self.tool_error)
            if self.stderr:
                details.append("\n".join(self.stderr)[-300:])
            if details:
                kind = "permission_denied" if self.denied else "tool_error" if self.tool_error else "stderr"
                self.finish("failed", " | ".join(details)[:500], kind=kind)
        return {
            "engine": self.engine, "threadId": self.session, "turnId": self.turn_id,
            "model": self.model, "status": self.status, "assistantText": text,
            "error": self.error, "errorKind": self.error_kind, "rawLog": "\n".join(self.raw),
            "tokenUsage": self.usage, "cumulativeTokenUsage": self.total,
            "idleTimedOut": self.idle, "stderrTail": list(self.stderr),
        }

    async def execute(
        self, run: Callable[[], Awaitable[None]], stop: Callable[[bool], Awaitable[None]], *,
        timeout_sec: int | None, idle_timeout_sec: float, cancel_event: asyncio.Event | None,
    ) -> dict[str, Any]:
        """Race the entire transport (including EOF/exit) against cancellation and inactivity."""
        if cancel_event is not None and cancel_event.is_set():
            self.finish("interrupted")
            return self.result()
        deadline = time.monotonic() + timeout_sec if timeout_sec and timeout_sec > 0 else None
        idle = float(idle_timeout_sec or 0)
        local_stop = None
        work = asyncio.create_task(run())
        tasks = [work]
        if cancel_event is not None:
            tasks.append(asyncio.create_task(cancel_event.wait()))
        try:
            while not work.done():
                now = time.monotonic()
                age = now - self.last_event
                budget = max(idle, 150.0) if self.commands else idle
                if cancel_event is not None and cancel_event.is_set():
                    status, error = "interrupted", "Cancelled by user"
                elif deadline is not None and now >= deadline:
                    status, error = "failed", f"{self.label} turn timed out after {timeout_sec}s"
                elif idle > 0 and age >= budget:
                    self.idle = True
                    status, error = "failed", f"{self.label} 上游连接静默超时（{int(age)}s 无事件），已回收连接"
                else:
                    delay = deadline - now if deadline is not None else None
                    if idle > 0:
                        delay = min(5.0, budget - age, delay if delay is not None else idle)
                    await asyncio.wait(tasks, timeout=delay, return_when=asyncio.FIRST_COMPLETED)
                    continue
                local_stop = status, error
                await stop(self.idle or (status == "interrupted" and age >= 30))
                break
            else:
                work.result()
        except asyncio.CancelledError:
            await stop(True)
            raise
        except Exception:
            if local_stop is None:
                await stop(True)
            raise
        finally:
            await cancel_tasks(*tasks)
        if local_stop:
            # Keep the local reason even if interrupt acknowledgement raced cleanup.
            self.finish(*local_stop, kind="idle_timeout" if self.idle else "timeout")
        return self.result()

    async def run_stream_process(self, spawn, translate, **limits):
        """Supervise a single-use CLI and keep draining both pipes until it exits."""
        proc = None
        stderr = bytearray()

        async def read_events():
            while line := await proc.stdout.readline():
                self.touch()
                text = line.decode("utf-8", "replace").strip()
                self.record(line if self.capture is not None else text, delta=True)
                if not text:
                    continue
                try:
                    event = json.loads(text) if text.startswith("{") else None
                except json.JSONDecodeError:
                    event = None
                if isinstance(event, dict):
                    translate(self, event)
                else:
                    self.text(text + "\n")

        async def run():
            nonlocal proc
            proc = await spawn()
            readers = [
                asyncio.create_task(read_events()),
                asyncio.create_task(drain_stderr(proc.stderr, [self.stderr_sink], self.capture, stderr)),
                asyncio.create_task(proc.wait()),
            ]
            try:
                await asyncio.gather(*readers)
            finally:
                await cancel_tasks(*readers)
            if proc.returncode and self.status == "completed":
                detail = "\n".join(self.stderr)[-400:]
                self.finish("failed", detail or f"{self.engine} exited with code {proc.returncode}",
                            kind="process_exit")

        async def stop(force):
            await _terminate_subprocess_tree(proc)

        result = await self.execute(run, stop, **limits)
        if stderr:
            result["rawLog"] += "\n[stderr]\n" + stderr.decode("utf-8", "replace").strip()
        return result
