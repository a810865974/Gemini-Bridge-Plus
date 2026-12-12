from __future__ import annotations
from .common import *  # noqa
from .common import (_ANSI_RE,_CFG_LOCK,_CODEX_DISABLE_NON_CODE_PLUGINS,_EFFORT_SCALE,_FINDING_LINE_RE,_POWERSHELL_SYNTAX_RE,_facade_attr,_get_write_lock,_now_iso,_utf8_env)
from .codex_rpc import CodexRpcClient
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


async def _terminate_subprocess_tree(proc: asyncio.subprocess.Process | None) -> None:
    if proc is None:
        return
    if proc.returncode is None:
        CodexRpcClient._kill_tree(proc.pid)
        try:
            await asyncio.wait_for(proc.wait(), timeout=3.0)
        except Exception:
            pass


async def _fetch_agy_models_official() -> dict[str, Any]:
    agy_bin = _facade_attr("_resolve_cli_binary", _resolve_cli_binary)("agy")
    if not agy_bin:
        return {"ok": False, "models": [], "error": "agy CLI 未安装"}
    argv = _facade_attr("resolve_launch_argv", resolve_launch_argv)(agy_bin, ["models"])
    kwargs: dict[str, Any] = {
        "stdin": asyncio.subprocess.DEVNULL,
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
        "env": _utf8_env({"AGY_CLI_DISABLE_AUTO_UPDATE": "true"}),
    }
    if os.name == "nt":
        kwargs["creationflags"] = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    proc: asyncio.subprocess.Process | None = None
    try:
        proc = await asyncio.create_subprocess_exec(*argv, **kwargs)
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=20.0)
        out_text = stdout_b.decode("utf-8", errors="replace")
        err_text = stderr_b.decode("utf-8", errors="replace").strip()
        models = _parse_agy_models_output(out_text)
        if proc.returncode != 0 and not models:
            return {"ok": False, "models": [], "error": err_text or f"agy models exit {proc.returncode}"}
        return {"ok": True, "models": models, "error": ""}
    except asyncio.TimeoutError:
        await _terminate_subprocess_tree(proc)
        return {"ok": False, "models": [], "error": "agy models 超时"}
    except Exception as exc:
        await _terminate_subprocess_tree(proc)
        return {"ok": False, "models": [], "error": str(exc)}


def _summarize_agy_tool_step(nested_step: dict[str, Any], st_type: str) -> str:
    tname = str(nested_step.get("tool_name") or nested_step.get("name") or st_type).strip() or "tool"
    tinfo = nested_step.get("tool_info") if isinstance(nested_step.get("tool_info"), dict) else {}
    params = tinfo.get("parameters") if isinstance(tinfo.get("parameters"), dict) else {}
    target = ""
    for key in ("Path", "path", "file_path", "TargetFile", "DirectoryPath", "Query", "query", "Pattern", "CommandLine", "command"):
        val = params.get(key)
        if isinstance(val, str) and val.strip():
            raw = val.strip()
            if key in ("Path", "path", "file_path", "TargetFile", "DirectoryPath"):
                target = Path(raw).name or raw
            else:
                target = raw.splitlines()[0][:50]
            break
    label = f"{tname} {target}".strip() if target else tname
    return f"AGY: {label[:80]}"


async def run_agy_headless(
    *,
    cwd: Path,
    prompt: str,
    readonly: bool,
    model: str = "",
    effort: str = "",
    conversation_id: str = "",
    timeout_sec: int | None = DEFAULT_AGY_TIMEOUT_SEC,
    cancel_event: asyncio.Event | None = None,
    on_progress: Any = None,
    on_token_usage: Any = None,
    on_event: Any = None,
    on_text: Any = None,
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

    argv = _facade_attr("resolve_launch_argv", resolve_launch_argv)(agy_bin, args)
    kwargs: dict[str, Any] = {
        "cwd": str(cwd.resolve()),
        "stdin": asyncio.subprocess.DEVNULL,
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
        "env": _utf8_env({"AGY_CLI_DISABLE_AUTO_UPDATE": "true"}),
        "limit": 8 * 1024 * 1024,
    }
    if os.name == "nt":
        kwargs["creationflags"] = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP

    proc = await asyncio.create_subprocess_exec(*argv, **kwargs)
    raw_lines: list[str] = []
    from ..raw_log import current_log
    capture = current_log.get()
    text_chunks: list[str] = []
    denied_actions: list[str] = []
    tool_errors: list[str] = []
    final_result_text = ""
    detected_conv_id = conversation_id
    token_usage: Any = None
    cancelled = False
    timed_out = False

    async def _kill_proc() -> None:
        if proc.returncode is not None:
            return
        try:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                CodexRpcClient._kill_tree(proc.pid)
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except Exception:
                    pass
        except Exception:
            CodexRpcClient._kill_tree(proc.pid)

    def _emit_event() -> None:
        if callable(on_event):
            try:
                on_event(time.monotonic())
            except Exception:
                pass

    def _emit_text(piece: str, *, replace_full: bool = False) -> None:
        if not replace_full:
            text_chunks.append(piece)
        if callable(on_text):
            try:
                preview = piece if replace_full else "".join(text_chunks)
                if preview:
                    on_text(preview[-LIVE_PREVIEW_CHARS:])
            except Exception:
                pass

    async def _read_stdout() -> None:
        nonlocal final_result_text, detected_conv_id, token_usage
        assert proc.stdout is not None
        while True:
            line_b = await proc.stdout.readline()
            if not line_b:
                break
            _emit_event()
            if capture is not None:
                capture.write(line_b)
            line = line_b.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            if capture is None:
                raw_lines.append(line)
            if not line.startswith("{"):
                _emit_text(line + "\n")
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                _emit_text(line + "\n")
                continue
            if not isinstance(ev, dict):
                continue
            etype = str(ev.get("event") or ev.get("type") or "").lower()
            nested_res = ev.get("result") if isinstance(ev.get("result"), dict) else None
            nested_step = ev.get("step_update") if isinstance(ev.get("step_update"), dict) else None
            cid = (
                ev.get("conversation_id")
                or ev.get("conversationId")
                or ev.get("session_id")
                or (nested_res.get("conversation_id") if nested_res else None)
                or (nested_step.get("conversation_id") if nested_step else None)
            )
            if isinstance(cid, str) and cid.strip():
                detected_conv_id = cid.strip()
            for u_cand in (
                ev.get("usage"),
                nested_res.get("usage") if nested_res else None,
                nested_step.get("usage") if nested_step else None,
            ):
                if isinstance(u_cand, dict):
                    token_usage = u_cand
                    if callable(on_token_usage):
                        try:
                            on_token_usage(u_cand)
                        except Exception:
                            pass
            if etype in ("result", "final", "turn_completed"):
                res_txt = (
                    (nested_res.get("response") or nested_res.get("text"))
                    if nested_res
                    else (ev.get("result") or ev.get("response") or ev.get("text"))
                )
                if isinstance(res_txt, str) and res_txt.strip():
                    final_result_text = res_txt.strip()
                    _emit_text(final_result_text, replace_full=True)
                raw_denied = (nested_res.get("denied_actions") if nested_res else None) or ev.get("denied_actions")
                if isinstance(raw_denied, list):
                    for d in raw_denied:
                        if isinstance(d, dict):
                            lbl = str(d.get("display_name") or d.get("action") or "").strip()
                            if lbl:
                                denied_actions.append(lbl)
                        elif isinstance(d, str) and d.strip():
                            denied_actions.append(d.strip())
            elif etype == "step_update" and nested_step is not None:
                st_type = str(nested_step.get("step_type") or "").lower()
                st_state = str(nested_step.get("state") or "").upper()
                delta = nested_step.get("text_delta") or nested_step.get("text")
                if st_type == "agent_response" and isinstance(delta, str) and delta:
                    _emit_text(delta)
                elif st_type == "thinking" or nested_step.get("thinking_delta"):
                    if callable(on_progress):
                        on_progress("正在深度推理")
                elif st_state == "ERROR":
                    tinfo = nested_step.get("tool_info") if isinstance(nested_step.get("tool_info"), dict) else {}
                    terr = tinfo.get("error") if isinstance(tinfo.get("error"), dict) else {}
                    tmsg = str(terr.get("message") or "").strip()
                    if tmsg:
                        tool_errors.append(tmsg.splitlines()[0][:180])
                elif st_type not in ("", "user_input", "system_message", "agent_response") and callable(on_progress):
                    on_progress(_summarize_agy_tool_step(nested_step, st_type))
            elif etype in ("assistant", "message", "delta", "text"):
                piece = ev.get("delta") or ev.get("text") or ev.get("content")
                if isinstance(piece, str) and piece:
                    _emit_text(piece)
                elif isinstance(piece, list):
                    for part in piece:
                        if isinstance(part, dict) and isinstance(part.get("text"), str) and part["text"]:
                            _emit_text(part["text"])
            elif etype in ("tool_use", "tool_call", "tool") and callable(on_progress):
                tname = str(ev.get("name") or ev.get("tool") or "tool")
                on_progress(f"AGY 调用: {tname[:80]}")

    read_task = asyncio.create_task(_read_stdout())
    async def drain_stderr():
        if proc.stderr is None:
            return b""
        if capture is None:
            return await proc.stderr.read()
        preview = bytearray()
        while block := await proc.stderr.read(8192):
            capture.write(block, True)
            preview.extend(block[:max(0, 8192 - len(preview))])
        return preview

    stderr_task = asyncio.create_task(drain_stderr())
    wait_list: list[asyncio.Task[Any]] = [read_task]
    if cancel_event is not None:
        wait_list.append(asyncio.create_task(cancel_event.wait()))

    wait_timeout = (float(effective_timeout) + 10.0) if effective_timeout > 0 else None
    try:
        done_set, pending_set = await asyncio.wait(
            wait_list,
            timeout=wait_timeout,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if not done_set:
            timed_out = True
            await _kill_proc()
        elif cancel_event is not None and cancel_event.is_set() and not read_task.done():
            cancelled = True
            await _kill_proc()
        for p in pending_set:
            p.cancel()
        if not read_task.done():
            read_task.cancel()
        await proc.wait()
        stderr_bytes = await stderr_task if not stderr_task.done() else stderr_task.result()
    except Exception:
        await _kill_proc()
        raise

    stderr_text = stderr_bytes.decode("utf-8", errors="replace").strip() if isinstance(stderr_bytes, (bytes, bytearray)) else ""
    assistant_text = final_result_text or "".join(text_chunks).strip()
    status = "completed"
    err_msg = ""
    if cancelled:
        status = "interrupted"
        err_msg = "Cancelled by user"
    elif timed_out:
        status = "failed"
        err_msg = f"AGY timed out after {effective_timeout}s"
    elif proc.returncode != 0:
        status = "failed"
        err_msg = stderr_text[:400] or f"agy exited with code {proc.returncode}"
    elif not assistant_text and (denied_actions or tool_errors or stderr_text):
        status = "failed"
        detail_parts: list[str] = []
        if denied_actions:
            detail_parts.append("headless permission denied: " + ", ".join(denied_actions[:5]))
        if tool_errors:
            detail_parts.append(tool_errors[-1])
        if stderr_text:
            detail_parts.append(stderr_text[:300])
        err_msg = " | ".join(detail_parts)[:500]

    return {
        "engine": "agy",
        "threadId": detected_conv_id,
        "turnId": "",
        "status": status,
        "assistantText": assistant_text,
        "error": err_msg,
        "stderrTail": [ln.strip() for ln in stderr_text.splitlines() if ln.strip()][-10:],
        "rawLog": "" if capture is not None else "\n".join(raw_lines) + (f"\n[stderr]\n{stderr_text}" if stderr_text else ""),
        "tokenUsage": token_usage,
    }


