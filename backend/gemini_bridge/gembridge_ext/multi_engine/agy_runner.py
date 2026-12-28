from __future__ import annotations
from .common import *  # noqa
from .common import (_facade_attr)
from .runtime import TurnRuntime, _terminate_subprocess_tree, spawn_cli
from .prompt_hygiene import _resolve_cli_binary
# ---------------------------------------------------------------------------
# Official AGY Headless Runner (`agy -p ... --output-format stream-json`)
# ---------------------------------------------------------------------------

def _is_orchestrator_model(model: str) -> bool:
    return "orchestrator" in str(model or "").strip().lower()


_AGY_EFFORT_SUFFIX_RE = re.compile(r"-(low|medium|high|xhigh)$", re.IGNORECASE)
_AGY_LABEL_EFFORT_RE = re.compile(r"\s*\((Low|Medium|High|XHigh)\)\s*$", re.IGNORECASE)


def _parse_agy_models_output(raw_text: str) -> list[dict[str, Any]]:
    """Group official `agy models` lines into model families + supported efforts."""
    families: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for raw_line in (raw_text or "").splitlines():
        line = raw_line.strip()
        if not line or line.lower().startswith("fetching"):
            continue
        if "\t" in line:
            mid, label = line.split("\t", 1)
        else:
            parts = line.split(None, 1)
            mid = parts[0]
            label = parts[1] if len(parts) > 1 else parts[0]
        mid = mid.strip()
        label = label.strip() or mid
        if not mid or mid.startswith("-"):
            continue

        m = _AGY_EFFORT_SUFFIX_RE.search(mid)
        if m and not _is_orchestrator_model(mid) and not _is_orchestrator_model(label):
            eff = m.group(1).lower()
            base_id = mid[: m.start()]
            base_label = _AGY_LABEL_EFFORT_RE.sub("", label).strip() or base_id
            fam = families.get(base_id)
            if fam is None:
                fam = {
                    "id": base_id,
                    "displayName": base_label,
                    "efforts": [],
                    "effortIds": {},
                    "isOrchestrator": False,
                }
                families[base_id] = fam
                order.append(base_id)
            if eff not in fam["efforts"]:
                fam["efforts"].append(eff)
            fam["effortIds"][eff] = mid
        else:
            if mid not in families:
                families[mid] = {
                    "id": mid,
                    "displayName": label,
                    "efforts": [],
                    "effortIds": {},
                    "isOrchestrator": _is_orchestrator_model(mid) or _is_orchestrator_model(label),
                }
                order.append(mid)

    out: list[dict[str, Any]] = []
    for fid in order:
        fam = families[fid]
        if fam["efforts"]:
            fam["efforts"] = sorted(
                fam["efforts"],
                key=lambda x: AGY_EFFORT_ORDER.index(x) if x in AGY_EFFORT_ORDER else 99,
            )
        out.append(fam)
    return out


async def _fetch_agy_models_official() -> dict[str, Any]:
    agy_bin = _facade_attr("_resolve_cli_binary", _resolve_cli_binary)("agy")
    if not agy_bin:
        return {"ok": False, "models": [], "error": "agy CLI 未安装"}
    proc: asyncio.subprocess.Process | None = None
    try:
        proc = await spawn_cli(agy_bin, ["models"], env={"AGY_CLI_DISABLE_AUTO_UPDATE": "true"})
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=20.0)
        out_text = stdout_b.decode("utf-8", errors="replace")
        err_text = stderr_b.decode("utf-8", errors="replace").strip()
        models = _parse_agy_models_output(out_text)
        if proc.returncode != 0 and not models:
            return {"ok": False, "models": [], "error": err_text or f"agy models exit {proc.returncode}"}
        return {"ok": True, "models": models, "error": ""}
    except asyncio.CancelledError:
        await _terminate_subprocess_tree(proc)
        raise
    except asyncio.TimeoutError:
        await _terminate_subprocess_tree(proc)
        return {"ok": False, "models": [], "error": "agy models 超时"}
    except Exception as exc:
        await _terminate_subprocess_tree(proc)
        return {"ok": False, "models": [], "error": str(exc)}


_AGY_FILE_TOOLS = {
    "write_to_file", "replace_file_content", "multi_replace_file_content",
    "write_file", "edit_file", "create_file", "write", "edit", "multi_edit",
    "apply_edits", "fast_apply_edits", "mcp_agy-fast_fast_apply_edits",
    "apply_patch", "patch_file", "patch_project_files", "write_project_files",
    "delete_file", "remove_file", "move_file", "rename_file",
}
_AGY_SINGLE_PATH_KEYS = (
    "TargetFile", "file_path", "path", "Path", "FilePath", "filePath", "target_file",
    "source", "destination", "old_path", "new_path",
)
_AGY_ITEM_PATH_KEYS = (
    "path", "Path", "file_path", "FilePath", "filePath", "TargetFile", "target_file",
    "source", "destination", "old_path", "new_path",
)


def _extract_agy_file_paths(args: dict[str, Any]) -> list[str]:
    if not isinstance(args, dict):
        return []
    paths: list[str] = []
    raw_cwd = args.get("cwd")
    base_cwd = Path(raw_cwd.strip()) if isinstance(raw_cwd, str) and raw_cwd.strip() else None

    def _add(val: Any) -> None:
        if not isinstance(val, str):
            return
        s = val.strip()
        if not s:
            return
        if base_cwd is not None and not Path(s).is_absolute():
            s = str(base_cwd / s)
        if s not in paths:
            paths.append(s)

    for key in _AGY_SINGLE_PATH_KEYS:
        _add(args.get(key))
    for list_key in ("edits", "files", "paths"):
        seq = args.get(list_key)
        if isinstance(seq, str) and seq.strip().startswith("["):
            try:
                seq = json.loads(seq)
            except json.JSONDecodeError:
                seq = None
        if not isinstance(seq, list):
            continue
        for item in seq:
            if isinstance(item, str):
                _add(item)
            elif isinstance(item, dict):
                for ikey in _AGY_ITEM_PATH_KEYS:
                    _add(item.get(ikey))
    return paths


def _agy_event(turn: TurnRuntime, event: dict[str, Any]) -> None:
    kind = str(event.get("event") or event.get("type") or "").lower()
    result = event["result"] if isinstance(event.get("result"), dict) else {}
    step = event["step_update"] if isinstance(event.get("step_update"), dict) else {}
    for data in (event, result, step):
        cid = data.get("conversation_id") or data.get("conversationId") or data.get("session_id")
        if isinstance(cid, str) and cid.strip():
            turn.session = cid.strip()
    step_usage = step.get("usage")
    if isinstance(step_usage, dict):
        step_key = step.get("step_id")
        if step_key is None:
            step_key = step.get("step_index")
        if step_key is None:
            step_key = event.get("step_id")
        if step_key is None:
            step_key = event.get("step_index")
        turn.tokens(step_usage, None, step_key=step_key)
    for summary_data in (event, result):
        summary_usage = summary_data.get("usage")
        if isinstance(summary_usage, dict):
            turn.tokens(None, summary_usage)

    if kind in ("result", "final", "turn_completed", "error"):
        text = result.get("response") or result.get("text") or event.get("response") or event.get("text") or event.get("result")
        if isinstance(text, str) and text.strip():
            turn.text(text.strip(), final=True)
        denied = result.get("denied_actions") or event.get("denied_actions")
        if isinstance(denied, list):
            for action in denied:
                if isinstance(action, dict):
                    action = action.get("display_name") or action.get("action")
                if isinstance(action, str) and action.strip():
                    turn.denied.append(action.strip())
        error = result.get("error") or event.get("error")
        if kind == "error" or event.get("is_error") or result.get("is_error"):
            error = error or event.get("message") or text or "AGY error"
        if turn.status == "completed":
            turn.finish(result.get("status") or event.get("status"), error)
    elif kind == "step_update":
        step_id = step.get("step_id")
        if step_id is None:
            step_id = event.get("step_id")

        def progress(operation, **kwargs):
            if step_id is not None and isinstance(turn, TurnRuntime):
                return turn.progress_for_step(str(step_id), operation, **kwargs)
            return turn.progress(operation, **kwargs)

        typ = str(step.get("step_type") or "").lower()
        state = str(step.get("state") or "").upper()
        info = step["tool_info"] if isinstance(step.get("tool_info"), dict) else {}
        params = info.get("parameters")
        args = params if isinstance(params, dict) else {}
        name = str(step.get("tool_name") or info.get("name") or step.get("name") or typ).strip()
        command = args.get("CommandLine") or args.get("command") or args.get("command_line")
        completed = state in ("COMPLETED", "DONE", "FINISHED", "SUCCESS")
        failed = state in ("ERROR", "FAILED")
        error = info.get("error") or step.get("error")
        if failed:
            if isinstance(error, dict):
                error = error.get("message")
            if error:
                turn.tool_error = str(error).splitlines()[0][:180]
        if typ == "agent_response":
            turn.text(step.get("text_delta") or step.get("text"))
        elif typ == "thinking" or step.get("thinking_delta"):
            turn.progress("reasoning")
        elif command or name.lower() in ("run_command", "command_execution", "run_shell_command"):
            if completed or failed:
                turn.progress("command_done")
                result_data = info.get("result") or step.get("result") or info.get("output")
                data = result_data if isinstance(result_data, dict) else {}
                sources = (data, info, step)
                code = next((src[k] for src in sources for k in ("exit_code", "exitCode", "ExitCode")
                             if src.get(k) is not None), None)
                try:
                    exit_code = int(code)
                except (ValueError, TypeError):
                    exit_code = 1 if failed or error else 0
                output = next((src[k] for src in sources for k in ("output", "stderr", "stdout")
                               if isinstance(src.get(k), str) and src[k]), None)
                turn.tool_result(
                    kind="command", name=name, command=command or name, exit_code=exit_code,
                    output=output or error or result_data or "",
                )
            else:
                progress("command", command=command or name, started=not turn.commands)
        else:
            if name.lower() in _AGY_FILE_TOOLS:
                if failed or error:
                    for path in _extract_agy_file_paths(args):
                        turn.file_changed(path=path, state="failed")
                elif completed:
                    for path in _extract_agy_file_paths(args):
                        turn.file_changed(path=path, state="edited")
                else:
                    for path in _extract_agy_file_paths(args):
                        turn.file_changed(path=path, state="editing")
            if completed or failed:
                if typ not in ("", "user_input", "system_message"):
                    turn.progress("tool_done", name=name)
            elif typ not in ("", "user_input", "system_message"):
                progress("tool", name=name, params=params)
    elif kind in ("assistant", "message", "delta", "text"):
        piece = event.get("delta") or event.get("text") or event.get("content")
        if isinstance(piece, list):
            for part in piece:
                if isinstance(part, dict):
                    turn.text(part.get("text"))
        else:
            turn.text(piece)
    elif kind in ("tool_use", "tool_call", "tool"):
        turn.progress("tool", name=str(event.get("name") or event.get("tool") or "tool"),
                      params=event.get("input") or event.get("arguments"))


def _agy_spill_dir() -> Path | None:
    """Return the agy-fast search spill cache directory when present on disk."""
    spills_dir = Path.home() / ".gemini" / "cache" / "agy-fast" / "spills"
    return spills_dir if spills_dir.is_dir() else None


async def run_agy_headless(
    *,
    cwd: Path,
    prompt: str,
    readonly: bool,
    model: str = "",
    effort: str = "",
    conversation_id: str = "",
    timeout_sec: int | None = DEFAULT_TURN_TIMEOUT_SEC,
    cancel_event: asyncio.Event | None = None,
    on_progress: Any = None,
    on_token_usage: Any = None,
    on_event: Any = None,
    on_text: Any = None,
    idle_timeout_sec: float = DEFAULT_IDLE_TIMEOUT_SEC,
    on_stderr: Any = None,
    on_cumulative_usage: Any = None,
    on_tool_result: Any = None,
    on_file_changed: Any = None,
) -> dict[str, Any]:
    agy_bin = _facade_attr("_resolve_cli_binary", _resolve_cli_binary)("agy")
    if not agy_bin:
        raise RuntimeError("未找到本机 agy 命令，请先安装并登录官方 Antigravity CLI。")

    effective_timeout = int(timeout_sec) if (timeout_sec is not None and int(timeout_sec) > 0) else 0
    session_settings = (
        {"permissions": {"allow": []}}
        if readonly
        else {"permissions": {"allow": ["mcp(*)", "command(*)"]}}
    )
    args: list[str] = [
        "-p",
        prompt,
        "--output-format",
        "stream-json",
        "--disable-slash-commands",
        "--print-timeout",
        f"{effective_timeout}s",
        "--mode",
        "plan" if readonly else "accept-edits",
        "--settings",
        json.dumps(session_settings, separators=(",", ":")),
    ]
    if not readonly:
        spill_dir = _agy_spill_dir()
        if spill_dir is not None:
            args.extend(["--add-dir", str(spill_dir)])
    if model:
        args.extend(["--model", model])
    if (
        effort
        and effort in VALID_EFFORTS
        and not _is_orchestrator_model(model)
        and not _AGY_EFFORT_SUFFIX_RE.search(model or "")
    ):
        args.extend(["--effort", effort])
    if conversation_id:
        args.extend(["--conversation", conversation_id])

    turn = TurnRuntime("agy", conversation_id, model, on_progress=on_progress, on_text=on_text,
                       on_token_usage=on_token_usage, on_event=on_event,
                       on_stderr=on_stderr, on_cumulative_usage=on_cumulative_usage,
                       on_tool_result=on_tool_result, on_file_changed=on_file_changed)

    async def spawn():
        return await spawn_cli(agy_bin, args, cwd=cwd, env={"AGY_CLI_DISABLE_AUTO_UPDATE": "true"})

    return await turn.run_stream_process(
        spawn, _agy_event, timeout_sec=effective_timeout, idle_timeout_sec=idle_timeout_sec,
        cancel_event=cancel_event,
    )
