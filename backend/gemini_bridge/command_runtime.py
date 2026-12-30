"""Run owner-approved local development commands and track their process sessions."""
import asyncio
from collections import OrderedDict
import contextlib
from dataclasses import dataclass, field
import logging
import os
from pathlib import Path
import re
from .gembridge_ext.raw_log import RawLog
import shutil
import signal
import subprocess
import sys
import time
from typing import Annotated
import uuid

import anyio
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from .command_cancellation import CommandCancellation
from .command_policy import command_prefix
from .permission_scope import Scope

logger = logging.getLogger(__name__)

ACTIONS = {"run_command", "run_checks", "command_status", "stop_command"}
MAX_ACTIVE = 6
MAX_HISTORY = 48
LOG_LIMIT = 64_000
STATUS_WAIT_MAX = 35.0
WINDOWS_TERMINATE_TIMEOUT = 3.0
WINDOWS_DRAIN_TIMEOUT = 1.5


_NESTED_SHELL_RE = re.compile(r"^\s*(?:powershell|pwsh|cmd)(?:\.exe)?\b", re.IGNORECASE)
_INLINE_SCRIPT_RE = re.compile(r"\b(?:python|python3|py|node)\b[^\n]*\s-(?:c|e)\b", re.IGNORECASE)
_SOURCE_EXT_RE = re.compile(
    r"""['"`]?[^\s'"`]+\.(?:py|js|mjs|cjs|ts|tsx|jsx|html|css|scss|vue|svelte|md|toml|yaml|yml|rs|go|java|cs|cpp|c|h)\b""",
    re.IGNORECASE,
)
_PY_WRITE_RE = re.compile(
    r"""(?:\.write_text\s*\(|\.write_bytes\s*\(|\bopen\s*\([^)\n]*,\s*['"][wa][b+]*['"]\s*\))""",
    re.IGNORECASE,
)
_PS_WRITE_RE = re.compile(
    r"""\b(?:Set-Content|Out-File|Add-Content)\b""",
    re.IGNORECASE,
)
_EXEMPT_PATH_RE = re.compile(
    r"""(?:tempfile|TemporaryDirectory|[/\\](?:tmp|temp|_work_[^/\\]*|\.runs|artifacts)[/\\]|AppData[/\\])""",
    re.IGNORECASE,
)


def _detect_source_overwrite_command(command: str, stdin: str | None) -> str | None:
    """Block obvious shell/python source-file overwrites so edits go through apply_patch/write_file."""
    cmd = str(command or "").strip()
    body = str(stdin or "")
    combined = f"{cmd}\n{body}" if body else cmd
    if not combined:
        return None
    if _EXEMPT_PATH_RE.search(combined):
        return None
    if _PY_WRITE_RE.search(combined) or _PS_WRITE_RE.search(combined):
        m_ext = _SOURCE_EXT_RE.search(combined)
        if m_ext:
            return m_ext.group(0).strip("'\"`")
    return None


def _windows_shell_hint() -> tuple[str, str]:
    """Return (tool_description_suffix, stderr_syntax_hint) for Windows PowerShell."""
    if os.name != "nt":
        return "", ""
    flavor = "powershell51"
    try:
        from .windows_jobs import powershell_shell_flavor
        flavor = powershell_shell_flavor()
    except Exception:
        pass
    if flavor == "pwsh":
        return (
            " Host shell: Windows PowerShell 7 (pwsh, UTF-8; supports && and ||). "
            "Commands already run directly in PowerShell — do NOT wrap in 'powershell -Command', 'pwsh -Command', or 'cmd /c'. "
            "For multi-line Python/Node/scripts or complex quotes, pass raw source via the 'stdin' parameter "
            "(e.g. command='python -' or 'node -', stdin='...') instead of -c/-e or bash escaping.",
            "[Hint] Host shell is Windows PowerShell 7 (pwsh): avoid bash escaping ('\\''), -c/-e quoting traps, "
            "or wrapping in powershell/cmd. Pass multi-line scripts via the 'stdin' parameter with command='python -' or 'node -'.",
        )
    return (
        " Host shell: Windows PowerShell 5.1 (UTF-8; do NOT use && or || — use ';' or newlines). "
        "Commands already run directly in PowerShell — do NOT wrap in 'powershell -Command' or 'cmd /c'. "
        "For multi-line Python/Node/scripts or complex quotes, pass raw source via the 'stdin' parameter "
        "(e.g. command='python -' or 'node -', stdin='...').",
        "[Hint] Host shell is Windows PowerShell 5.1: '&&'/'||' are invalid syntax (use ';' or newlines), "
        "and for multi-line scripts/quotes pass raw code via the 'stdin' parameter (e.g. command='python -', stdin='...').",
    )


def _compute_ps_hint(err_text: str, returncode: int | None, command: str = "") -> str:
    if os.name != "nt" or not returncode:
        return ""
    if command and _NESTED_SHELL_RE.match(command):
        return (
            "[Hint] Command already runs inside Windows PowerShell. "
            "Run the inner command directly without wrapping in powershell/pwsh/cmd /c."
        )
    if not err_text:
        return ""
    syntax_markers = (
        "SyntaxError",
        "ParserError",
        "TerminatorExpectedAtEndOfString",
        "MissingEndCurlyBrace",
        "MissingExpressionAfterOperator",
        "UnexpectedToken",
        "Unterminated",
    )
    if command and ("'\\''" in command or _INLINE_SCRIPT_RE.search(command)):
        if any(m in err_text for m in syntax_markers):
            return (
                "[Hint] Avoid bash-style escaping ('\\'') or inline -c/-e quoting in PowerShell; "
                "pass raw source via the 'stdin' parameter (e.g. command='python -' or 'node -', stdin='...')."
            )
    ps_markers = (
        "is not a valid statement separator",
        "ParserError",
        "TerminatorExpectedAtEndOfString",
        "MissingEndCurlyBrace",
        "UnexpectedToken",
    )
    if not any(m in err_text for m in ps_markers):
        return ""
    _, hint = _windows_shell_hint()
    return hint


def _maybe_append_ps_hint(err_text: str, returncode: int | None, command: str = "") -> str:
    hint = _compute_ps_hint(err_text, returncode, command)
    if not hint or hint in err_text:
        return err_text
    return (err_text.rstrip() + "\n" + hint) if err_text else hint


async def signal_tree(pid, sig):
    try:
        os.killpg(pid, sig)
    except ProcessLookupError:
        pass
    if sys.platform.startswith("linux") and (pkill := shutil.which("pkill")):
        command = await asyncio.create_subprocess_exec(
            pkill, "-" + sig.name[3:], "-s", str(pid),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        await command.wait()


class CommandResult(BaseModel):
    job_id: str
    project: str
    cwd: str
    state: str
    exit_code: int | None
    stdout_tail: str
    stderr_tail: str
    elapsed_seconds: float
    compacted: dict | None = None
    full_log_path: str | None = None
    full_log_lines: int | None = None
    spill_handle: str | None = None


def _align_utf8_start(buf: bytearray, idx: int) -> int:
    """Advance idx past UTF-8 continuation bytes (0x80..0xBF) so slices never split a character."""
    n = len(buf)
    if idx <= 0 or idx >= n:
        return max(0, min(idx, n))
    # Only skip up to 3 continuation bytes to avoid advancing past corrupt binary runs.
    for _ in range(3):
        if idx < n and (buf[idx] & 0xC0) == 0x80:
            idx += 1
        else:
            break
    return idx


def _align_utf8_end(buf: bytearray, end: int) -> int:
    """Hold back an incomplete trailing UTF-8 sequence so live incremental polls never corrupt multi-byte chars."""
    if end <= 0 or end > len(buf):
        return max(0, min(end, len(buf)))
    scan_floor = max(0, end - 4)
    lead = end - 1
    while lead >= scan_floor and (buf[lead] & 0xC0) == 0x80:
        lead -= 1
    if lead < scan_floor:
        return end
    b = buf[lead]
    if b < 0x80:
        return end
    if 0xC2 <= b <= 0xDF:
        expected = 2
    elif 0xE0 <= b <= 0xEF:
        expected = 3
    elif 0xF0 <= b <= 0xF4:
        expected = 4
    else:
        return end
    return lead if (end - lead) < expected else end


def _slice_and_redact(
    buf: bytearray,
    total: int,
    sent: int,
    tail_bytes: int,
    *,
    incremental: bool,
    state_dir,
    final: bool = True,
) -> tuple[str, int]:
    from .gembridge_ext.redactor import redact_text

    effective_total = max(total, len(buf))
    raw_end = len(buf)
    aligned_end = raw_end if final else _align_utf8_end(buf, raw_end)
    held_back = raw_end - aligned_end
    if not incremental:
        effective_end = max(0, effective_total - held_back)
        guard_bytes = tail_bytes + 512
        start = _align_utf8_start(buf, max(0, aligned_end - guard_bytes))
        text = redact_text(
            bytes(buf[start:aligned_end]).decode("utf-8", "replace"),
            state_dir=state_dir,
        )[-tail_bytes:]
        return text, effective_end

    unread = max(0, effective_total - sent)
    if unread == 0 or not buf:
        return "", effective_total

    effective_end = max(sent, effective_total - held_back)

    take = min(max(0, effective_end - sent), aligned_end, tail_bytes)
    if take <= 0:
        return "", effective_end

    new_start = _align_utf8_start(buf, aligned_end - take)
    if new_start >= aligned_end:
        return "", effective_end
    guard_start = _align_utf8_start(buf, max(0, new_start - 512))
    if guard_start >= new_start:
        text = redact_text(bytes(buf[new_start:aligned_end]).decode("utf-8", "replace"), state_dir=state_dir)
        return text, effective_end

    prefix_text = bytes(buf[guard_start:new_start]).decode("utf-8", "replace")
    new_text = bytes(buf[new_start:aligned_end]).decode("utf-8", "replace")
    redacted_window = redact_text(prefix_text + new_text, state_dir=state_dir)
    redacted_prefix = redact_text(prefix_text, state_dir=state_dir)
    if redacted_window.startswith(redacted_prefix):
        return redacted_window[len(redacted_prefix) :], effective_end

    cut = 0
    limit = min(len(redacted_window), len(redacted_prefix))
    while cut < limit and redacted_window[cut] == redacted_prefix[cut]:
        cut += 1
    return redacted_window[cut:], effective_end


async def _wait_for_job_status(job: "Job", wait_seconds: float, ctx, cid: str) -> None:
    deadline = time.monotonic() + min(float(wait_seconds), STATUS_WAIT_MAX)
    while not job.done.is_set():
        await anyio.lowlevel.checkpoint_if_cancelled()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            await asyncio.wait_for(job.done.wait(), timeout=min(0.25, remaining))
            break
        except TimeoutError:
            continue


@dataclass
class Job:
    id: str
    cid: str
    project: str
    cwd: Path
    proc: asyncio.subprocess.Process
    started: float = field(default_factory=time.monotonic)
    stdout: bytearray = field(default_factory=bytearray)
    stderr: bytearray = field(default_factory=bytearray)
    stdout_total: int = 0
    stderr_total: int = 0
    stdout_sent: int = 0
    stderr_sent: int = 0
    done: asyncio.Event = field(default_factory=asyncio.Event)
    finished: float | None = None
    stop_reason: str | None = None
    windows_job: object | None = None
    command: str = ""
    log: RawLog = field(default_factory=RawLog)

    def __post_init__(self):
        if self.log.cid is None and self.cid is not None:
            self.log.cid = self.cid
        if self.log.project is None and self.project:
            self.log.project = self.project

    def state_label(self) -> str:
        if self.done.is_set():
            return self.stop_reason or ("succeeded" if self.proc.returncode == 0 else "failed")
        return "running"

    def result(self, tail_bytes=8000, *, compact=False, incremental=False):
        state = self.state_label()
        from .gembridge_ext.redactor import redact_json, redact_text

        state_dir_hint = self.log.directory.parent if self.log.directory else None
        is_final = self.done.is_set()
        out, self.stdout_sent = _slice_and_redact(
            self.stdout, self.stdout_total, self.stdout_sent, tail_bytes,
            incremental=incremental, state_dir=state_dir_hint, final=is_final,
        )
        err, self.stderr_sent = _slice_and_redact(
            self.stderr, self.stderr_total, self.stderr_sent, tail_bytes,
            incremental=incremental, state_dir=state_dir_hint, final=is_final,
        )
        compacted = None
        full_log_path = None
        full_log_lines = None
        spill_handle = None
        if self.done.is_set():
            if not self.log.closed:
                if not self.log.size:
                    self.log.write(self.stdout)
                    self.log.write(self.stderr, True)
                self.log.finish()
            if self.log.path:
                full_log_path = self.log.path
                full_log_lines = self.log.lines
                spill_handle = self.log.handle
            total_bytes = len(self.stdout) + len(self.stderr)
            auto_compact = False
            if not compact:
                from .gembridge_ext.compact import should_auto_compact
                from .gembridge_ext.config import is_token_saving_enabled

                auto_compact = (
                    is_token_saving_enabled("commandAutoCompact", state_dir_hint)
                    and should_auto_compact(self.command, total_bytes)
                )
            if compact or auto_compact:
                from .gembridge_ext.compact import compact_command_output

                full_out = redact_text(self.stdout.decode("utf-8", "replace"), state_dir=state_dir_hint)
                full_err = redact_text(self.stderr.decode("utf-8", "replace"), state_dir=state_dir_hint)
                spill_info = {"log_path": full_log_path} if full_log_path else None
                if spill_info is not None and spill_handle:
                    spill_info["spill_handle"] = spill_handle
                compacted = redact_json(
                    compact_command_output(
                        full_out,
                        full_err,
                        exit_code=self.proc.returncode or 0,
                        state_directory=state_dir_hint,
                        spill_info=spill_info,
                    ),
                    state_dir=state_dir_hint,
                )
                if auto_compact:
                    compacted["auto_compacted"] = True
                hint = _compute_ps_hint(full_err, self.proc.returncode, self.command)
                if hint:
                    compacted["hint"] = hint
                out = ""
                err = ""
        if self.done.is_set() and not compacted:
            err = _maybe_append_ps_hint(err, self.proc.returncode, self.command)
        return CommandResult(
            job_id=self.id, project=self.project, cwd=str(self.cwd), state=state,
            exit_code=self.proc.returncode if self.done.is_set() else None,
            stdout_tail=out, stderr_tail=err,
            elapsed_seconds=round((self.finished or time.monotonic()) - self.started, 3),
            compacted=compacted,
            full_log_path=full_log_path,
            full_log_lines=full_log_lines,
            spill_handle=spill_handle,
        )


class CommandJobs:
    def __init__(self):
        self.jobs = OrderedDict()
        self.starting = 0
        self._watch_tasks = set()

    def lookup(self, job_id, cid):
        job = self.jobs.get(job_id)
        if job is None or job.cid != cid:
            raise PermissionError("Unknown command job for this connection.")
        return job

    async def run(self, command, cwd, cid, project, timeout, background, bind_job=None, prepare_command=None, *, compact=False, stdin=None, checkout=None):
        active = self.starting + sum(not job.done.is_set() for job in self.jobs.values())
        if active >= MAX_ACTIVE:
            raise ValueError("Too many commands are running. Stop a job and retry.")
        await anyio.lowlevel.checkpoint_if_cancelled()
        self.starting += 1
        job = None
        try:
            try:
                env = {key: os.environ[key] for key in (
                    "HOME", "PATH", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR",
                ) if key in os.environ}
                reply_env = {}
                if prepare_command:
                    command, reply_env = prepare_command(cid, command)
                argv = ["/bin/sh", "-c", command]
                options = {"start_new_session": True}
                handle = None
                if os.name == "nt":
                    from . import windows_jobs
                    env = windows_jobs.environment(cwd=cwd, checkout=checkout)
                    direct = windows_jobs.direct_exec_job(command, cwd=cwd, env=env)
                    if direct is not None:
                        handle, argv = direct
                    else:
                        handle, argv = windows_jobs.powershell_job(command)
                    options = {
                        "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP
                        | getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    }
                env.update(reply_env)
                stdin_bytes = stdin.encode("utf-8") if stdin is not None else None
                stdin_pipe = asyncio.subprocess.PIPE if stdin_bytes is not None else asyncio.subprocess.DEVNULL
                # Register the spawned process even if cancellation arrives during startup.
                with anyio.CancelScope(shield=True):
                    try:
                        proc = await asyncio.create_subprocess_exec(
                            *argv, cwd=cwd, env=env, **options,
                            stdin=stdin_pipe,
                            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                        )
                    except BaseException:
                        if handle is not None:
                            handle.close()
                        raise
                    job = Job(
                        uuid.uuid4().hex, cid, project, cwd, proc,
                        windows_job=handle, command=command, log=RawLog(cid=cid, project=project),
                    )
                    self.jobs[job.id] = job
                    watch_task = asyncio.create_task(self.watch(job, stdin_bytes=stdin_bytes))
                    self._watch_tasks.add(watch_task)
                    watch_task.add_done_callback(self._watch_tasks.discard)
                    if bind_job:
                        try:
                            bind_job(lambda: self.stop(job, "interrupted"), lambda: job.state_label())
                        except Exception:
                            await self._stop_after_failure(job)
                            raise
            finally:
                self.starting -= 1
            if not background:
                with anyio.move_on_after(timeout):
                    await job.done.wait()
            await anyio.lowlevel.checkpoint_if_cancelled()
            return job.result(compact=compact)
        except asyncio.CancelledError:
            if job is not None:
                with anyio.CancelScope(shield=True):
                    await self._stop_after_failure(job)
            raise

    async def _stop_after_failure(self, job):
        try:
            await self.stop(job)
        except Exception:
            logger.warning("command_runtime stop cleanup failed for job=%s", job.id, exc_info=True)

    async def watch(self, job, *, stdin_bytes: bytes | None = None):
        async def capture(stream, buffer):
            is_stderr = buffer is job.stderr
            while chunk := await stream.read(8192):
                job.log.write(chunk, is_stderr)
                buffer.extend(chunk)
                if is_stderr:
                    job.stderr_total += len(chunk)
                else:
                    job.stdout_total += len(chunk)
                del buffer[:-LOG_LIMIT]

        async def feed_stdin():
            if stdin_bytes is None or job.proc.stdin is None:
                return
            try:
                job.proc.stdin.write(stdin_bytes)
                await job.proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                with contextlib.suppress(Exception):
                    job.proc.stdin.close()

        drains = asyncio.gather(
            capture(job.proc.stdout, job.stdout),
            capture(job.proc.stderr, job.stderr),
            feed_stdin(),
        )
        try:
            if job.proc.returncode is None:
                await job.proc.wait()
            if job.windows_job is not None:
                job.windows_job.terminate()
                deadline = time.monotonic() + WINDOWS_TERMINATE_TIMEOUT
                while job.windows_job.active_processes() and time.monotonic() < deadline:
                    await asyncio.sleep(.03)
                try:
                    await asyncio.wait_for(drains, WINDOWS_DRAIN_TIMEOUT)
                except TimeoutError:
                    drains.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await drains
                return
            await signal_tree(job.proc.pid, signal.SIGTERM)
            try:
                await asyncio.wait_for(asyncio.shield(drains), .5)
            except TimeoutError:
                await signal_tree(job.proc.pid, signal.SIGKILL)
                try:
                    await asyncio.wait_for(drains, .5)
                except TimeoutError:
                    pass
            else:
                await signal_tree(job.proc.pid, signal.SIGKILL)
        except asyncio.CancelledError:
            if job.windows_job is not None:
                job.stop_reason = "failed"
            raise
        except Exception as exc:
            if job.windows_job is None:
                raise
            job.stop_reason = "failed"
            err_bytes = str(exc).encode("utf-8", "replace")
            job.stderr.extend(err_bytes)
            job.stderr_total += len(err_bytes)
            job.log.write(str(exc), True)
        finally:
            try:
                if not drains.done():
                    drains.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await drains
                if job.windows_job is not None:
                    try:
                        job.windows_job.close()
                    except Exception:
                        logger.warning("command_runtime windows_job.close failed for job=%s", job.id, exc_info=True)
                try:
                    await asyncio.to_thread(job.log.finish)
                except Exception:
                    logger.warning("command_runtime log.finish failed for job=%s", job.id, exc_info=True)
            finally:
                job.finished = time.monotonic()
                job.done.set()
                finished = [key for key, value in self.jobs.items() if value.done.is_set()]
                for key in finished[:-MAX_HISTORY]:
                    self.jobs.pop(key, None)

    async def stop(self, job, reason="cancelled"):
        if not job.done.is_set():
            if job.proc.returncode is None and job.stop_reason is None:
                job.stop_reason = reason
            if job.windows_job is not None:
                if job.proc.returncode is None:
                    job.windows_job.terminate()
                    # The launched process may still be starting the shell.
                    if job.proc.returncode is None:
                        try:
                            job.proc.kill()
                        except ProcessLookupError:
                            pass
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(job.done.wait(), 5)
                return job.result()
            await signal_tree(job.proc.pid, signal.SIGTERM)
            try:
                await asyncio.wait_for(job.done.wait(), 1)
            except TimeoutError:
                await signal_tree(job.proc.pid, signal.SIGKILL)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(job.done.wait(), 3)
        return job.result()

    async def shutdown(self):
        await asyncio.gather(*(self.stop(job) for job in list(self.jobs.values())
                               if not job.done.is_set()), return_exceptions=True)


def _format_check_item(cmd: str, res: CommandResult, *, compact: bool) -> dict:
    ok = res.state == "succeeded" and res.exit_code == 0
    item = {
        "command": cmd,
        "ok": ok,
        "state": res.state,
        "exit_code": res.exit_code,
        "elapsed_seconds": res.elapsed_seconds,
    }
    if not ok or not compact:
        if res.compacted:
            item["compacted"] = res.compacted
        item["stdout_tail"] = res.stdout_tail
        item["stderr_tail"] = res.stderr_tail
        if res.full_log_path:
            item["full_log_path"] = res.full_log_path
    if res.spill_handle:
        item["spill_handle"] = res.spill_handle
    return item


def _resolve_command_scope(jobs: CommandJobs, resolver, cid, action, arguments) -> Scope:
    if action not in ("run_command", "run_checks"):
        job = jobs.lookup(arguments["job_id"], cid)
        return Scope(job.project, (), [], f"{action} {job.id}")
    if action == "run_checks":
        commands = arguments.get("commands") or []
        if not isinstance(commands, list) or not commands or len(commands) > 6:
            raise ValueError("Provide 1 to 6 non-empty commands for run_checks.")
        for cmd in commands:
            if not str(cmd or "").strip() or "\0" in str(cmd):
                raise ValueError("Provide non-empty shell commands without NUL characters.")
        project, _, checkout = resolver.projects.select(arguments["project"], arguments["worktree"])
        cwd = resolver.projects.path(checkout, arguments["cwd"])
        if not cwd.is_dir() or resolver.owner(cwd) != project:
            raise PermissionError("Command working directory must belong to the registered project.")
        cmd_preview = "; ".join(str(c).strip() for c in commands)
        return Scope(
            project, ("command",), [str(cwd)], f"run_checks ({len(commands)}): {cmd_preview} · {cwd}"[:1800],
            impact_key="approval.impact.run_command",
            impact_args={"cwd": str(cwd)},
        )
    command = arguments["command"]
    if not command.strip() or "\0" in command:
        raise ValueError("Provide a non-empty shell command without NUL characters.")
    project, _, checkout = resolver.projects.select(arguments["project"], arguments["worktree"])
    cwd = resolver.projects.path(checkout, arguments["cwd"])
    if not cwd.is_dir() or resolver.owner(cwd) != project:
        raise PermissionError("Command working directory must belong to the registered project.")
    stdin_val = arguments.get("stdin")
    has_stdin = stdin_val is not None
    summary_suffix = f" [stdin {len(stdin_val)}B]" if has_stdin else ""
    return Scope(project, ("command",), [str(cwd)], f"{action} · {cwd}{summary_suffix}"[:1800],
                 command_prefix=None if has_stdin else command_prefix(command),
                 impact_key="approval.impact.run_command",
                 impact_args={"cwd": str(cwd)})


def register_commands(ctx):
    jobs = CommandJobs()
    mcp = ctx.mcp
    mcp.command_cancellation = CommandCancellation()

    def resolve(resolver, cid, action, arguments):
        return _resolve_command_scope(jobs, resolver, cid, action, arguments)

    _shell_suffix, _ = _windows_shell_hint()
    _run_cmd_desc = (
        "在本地项目目录以当前系统账户运行通用 Shell 命令或长进程。独立验证用 run_checks，注册任务用 run_task。"
        "文件和 Git 操作用专用工具。后台服务设 background=true，精简日志用 compact=true。"
        "前台等待超时后凭 job_id 调用 command_status 或 stop_command。"
        + _shell_suffix
    )

    @mcp.tool(
        description=_run_cmd_desc,
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True),
    )
    async def run_command(command: Annotated[str, Field(min_length=1, max_length=4000)],
                          cwd: str = ".",
                          timeout_seconds: Annotated[float, Field(
                              gt=0, le=1800, description="前台等待秒数。"
                          )] = 60,
                          background: bool = False, compact: bool = False,
                          stdin: Annotated[str | None, Field(
                              max_length=65536,
                              description="Optional raw UTF-8 text piped to process stdin then EOF. For multi-line Python/Node scripts, use command='python -' or 'node -' and put raw source here.",
                          )] = None,
                          project: str | None = None,
                          worktree: str | None = None) -> CommandResult:
        overwrite_target = _detect_source_overwrite_command(command, stdin)
        if overwrite_target:
            raise ValueError(
                f"检测到通过终端直接覆写项目源码（{overwrite_target}）。"
                "请改用专用文件工具 apply_patch / patch_project_files / write_file，"
                "以保留 Sidecar 变更文件统计、Diff 预览与时光机 Checkpoint。"
            )
        cid, scope, _ = ctx.current_call()
        checkout = None
        if getattr(ctx, "projects", None) is not None:
            try:
                _, _, checkout = ctx.projects.select(project, worktree)
            except Exception:
                checkout = None
        return await jobs.run(command, Path(scope.targets[0]), cid, scope.project, timeout_seconds, background,
                              bind_job=getattr(ctx.mcp.permissions, "bind_job", None),
                              prepare_command=getattr(ctx.mcp.permissions, "prepare_command", None),
                              compact=compact, stdin=stdin, checkout=checkout)

    @mcp.tool(
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True),
    )
    async def run_checks(
        commands: Annotated[list[str], Field(min_length=1, max_length=6)],
        cwd: str = ".",
        timeout_seconds: Annotated[float, Field(gt=0, le=600)] = 120,
        compact: bool = True,
        project: str | None = None,
        worktree: str | None = None,
    ) -> dict:
        """并发运行相互独立的验证命令，汇总各项成败。注册任务用 run_task，通用 Shell 或长进程用 run_command。"""
        clean_cmds = [str(c or "").strip() for c in commands if str(c or "").strip()]
        if not clean_cmds:
            raise ValueError("Provide at least one non-empty command.")
        for cmd in clean_cmds:
            overwrite_target = _detect_source_overwrite_command(cmd, None)
            if overwrite_target:
                raise ValueError(
                    f"检测到通过终端直接覆写项目源码（{overwrite_target}）。请改用专用文件工具。"
                )
        cid, scope, _ = ctx.current_call()
        checkout = None
        if getattr(ctx, "projects", None) is not None:
            try:
                _, _, checkout = ctx.projects.select(project, worktree)
            except Exception:
                checkout = None
        cwd_path = Path(scope.targets[0])

        async def _one(cmd: str) -> dict:
            try:
                res = await jobs.run(
                    cmd, cwd_path, cid, scope.project, timeout_seconds, False,
                    bind_job=None,
                    prepare_command=getattr(ctx.mcp.permissions, "prepare_command", None),
                    compact=compact, stdin=None, checkout=checkout,
                )
            except Exception as exc:
                return {
                    "command": cmd,
                    "ok": False,
                    "state": "failed",
                    "exit_code": -1,
                    "elapsed_seconds": 0.0,
                    "stderr_tail": str(exc),
                }
            return _format_check_item(cmd, res, compact=compact)

        items = await asyncio.gather(*(_one(cmd) for cmd in clean_cmds))
        failed = sum(1 for item in items if not item["ok"])
        return {
            "ok": failed == 0,
            "all_passed": failed == 0,
            "total": len(items),
            "failed": failed,
            "results": items,
        }

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
    async def command_status(
        job_id: str,
        tail_bytes: Annotated[int, Field(ge=1, le=LOG_LIMIT)] = 8000,
        compact: bool = False,
        wait_seconds: Annotated[float, Field(ge=0, le=STATUS_WAIT_MAX)] = 0,
    ) -> CommandResult:
        """查询命令状态、退出码和上次读取后的增量 stdout/stderr。wait_seconds 可等待完成或超时。"""
        cid, _, _ = ctx.current_call()
        job = jobs.lookup(job_id, cid)
        if wait_seconds > 0 and not job.done.is_set():
            await _wait_for_job_status(job, wait_seconds, ctx, cid)
        return job.result(tail_bytes, compact=compact, incremental=True)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False))
    async def stop_command(job_id: str) -> CommandResult:
        """Stop your command's local process session and retain its last output."""
        cid, _, _ = ctx.current_call()
        return await jobs.stop(jobs.lookup(job_id, cid))

    ctx.register_tools(ACTIONS, resolve)
    ctx.shutdown.append(jobs.shutdown)
