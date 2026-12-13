import asyncio
from concurrent.futures import ThreadPoolExecutor
import os
import subprocess
from pathlib import Path
from typing import Annotated, Literal

from mcp.types import ToolAnnotations
from pydantic import Field

from .files import build_path_guard
from .project_registry import require_git


MAX_GIT_OUTPUT_CHARS = 32000

_READ_SUBCOMMANDS = {
    "status": ["status"],
    "log": ["log", "--no-ext-diff", "--no-textconv"],
    "diff": ["diff", "--no-ext-diff", "--no-textconv"],
    "show": ["show", "--no-ext-diff", "--no-textconv"],
    "rev-parse": ["rev-parse"],
    "ls-files": ["ls-files"],
    "grep": ["grep"],
    "blame": ["blame", "--no-textconv"],
    "branches": ["branch", "-a", "-vv"],
    "remotes": ["remote", "-v"],
    "tags": ["tag", "--list"],
    "stash_list": ["stash", "list"],
}

_EXEC_SUBCOMMANDS = {
    "add",
    "branch",
    "checkout",
    "cherry-pick",
    "commit",
    "fetch",
    "init",
    "merge",
    "pull",
    "push",
    "rebase",
    "reset",
    "restore",
    "rm",
    "switch",
    "tag",
}

_BLOCKED_FLAG_PREFIXES = (
    "-c",
    "--config",
    "--config-env",
    "--exec-path",
    "--git-dir",
    "--work-tree",
    "--namespace",
    "--super-prefix",
    "--template",
    "--upload-pack",
    "--receive-pack",
    "--exec",
    "--ext-diff",
    "--textconv",
    "--output",
    "-o",
    "--no-index",
    "--separate-git-dir",
    "--reference",
    "--reference-if-able",
    "--gui",
    "-C",
)


def _is_git_status_verbose_flag(tok: str) -> bool:
    """Return True for `-v`/`-vv`/`--verbose` (and unambiguous prefixes like `--ver`) on `git status`."""
    low = tok.lower()
    if low.startswith("--"):
        opt = low.split("=", 1)[0]
        return len(opt) >= 3 and "--verbose".startswith(opt)
    return tok.startswith("-") and "v" in tok[1:]


_GIT_ENV_ALLOWLIST = (
    "HOME",
    "PATH",
    "USER",
    "LOGNAME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "SSH_AUTH_SOCK",
    "SSH_AGENT_PID",
    "GPG_TTY",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_CACHE_HOME",
    "GIT_AUTHOR_NAME",
    "GIT_AUTHOR_EMAIL",
    "GIT_COMMITTER_NAME",
    "GIT_COMMITTER_EMAIL",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
)


def _build_git_env() -> dict[str, str]:
    if os.name == "nt":
        from .windows_jobs import environment
        env = environment()
        for key in _GIT_ENV_ALLOWLIST:
            if key in os.environ and key not in env:
                env[key] = os.environ[key]
    else:
        env = {key: os.environ[key] for key in _GIT_ENV_ALLOWLIST if key in os.environ}
    extra_bins = [str(Path.home() / "bin"), str(Path.home() / ".local/bin")]
    path_parts = [p for p in env.get("PATH", "").split(os.pathsep) if p]
    for b in reversed(extra_bins):
        if b not in path_parts:
            path_parts.insert(0, b)
    env["PATH"] = os.pathsep.join(path_parts)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.setdefault("LC_ALL", "C.UTF-8")
    return env


def _validate_args(args: list[str], blocked: tuple[Path, ...], *, subcommand: str | None = None) -> None:
    after_double_dash = False
    skip_flag_check = False
    for arg in args:
        is_message_value = False
        if skip_flag_check:
            skip_flag_check = False
            is_message_value = True
        elif after_double_dash:
            pass
        elif arg == "--":
            after_double_dash = True
        else:
            if any(
                arg == p or arg.startswith(p + "=") or (len(p) == 2 and arg.startswith(p))
                for p in _BLOCKED_FLAG_PREFIXES
            ):
                raise ValueError(f"Disallowed git flag for security reasons: {arg}")
            if subcommand == "status" and _is_git_status_verbose_flag(arg):
                raise ValueError(f"Disallowed git status flag for security reasons: {arg}")
            if subcommand == "rebase" and (arg == "-x" or arg.startswith("-x")):
                raise ValueError(f"Disallowed git rebase flag for security reasons: {arg}")
            if subcommand in (None, "commit", "tag", "merge") and arg in ("-m", "--message"):
                skip_flag_check = True
        low = arg.lower()
        if not after_double_dash and not is_message_value and "file://" in low:
            raise ValueError("file:// remotes are not allowed.")
        for b in blocked:
            if str(b) in arg:
                raise PermissionError(f"Argument references a protected path: {arg}")


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n...(truncated {len(text) - limit} chars)..."


def _run_git_sync(
    git_bin: str,
    repo_dir: Path,
    cmd_args: list[str],
    timeout_seconds: float,
    output_limit: int,
) -> dict:
    command = [git_bin, "-C", str(repo_dir), *cmd_args]
    def drain(stream):
        prefix = stream.read(output_limit)
        excess = 0
        while chunk := stream.read(65536):
            excess += len(chunk)
        return prefix + (f"\n...(truncated {excess} chars)..." if excess else "")

    timed_out = False
    with subprocess.Popen(command, cwd=str(repo_dir), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          encoding="utf-8", errors="replace", env=_build_git_env(),
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc, \
            ThreadPoolExecutor(max_workers=2) as readers:
        stdout = readers.submit(drain, proc.stdout)
        stderr = readers.submit(drain, proc.stderr)
        try:
            proc.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.kill()
            proc.wait()
    return {
        "repo_path": str(repo_dir), "command": ["git", *cmd_args],
        "exit_code": None if timed_out else proc.returncode, "timed_out": timed_out,
        "stdout": stdout.result(), "stderr": stderr.result(),
    }


def add_git_tools(mcp, root: Path, bridge_dir: Path, projects) -> None:
    """Register safe read-only and user-approved mutating Git tools."""
    _, blocked = build_path_guard(root, bridge_dir)
    read_only = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
    mutating = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True)

    @mcp.tool(annotations=read_only)
    async def git_read(
        repo_path: str,
        action: Literal[
            "status",
            "log",
            "diff",
            "show",
            "rev-parse",
            "ls-files",
            "grep",
            "blame",
            "branches",
            "remotes",
            "tags",
            "stash_list",
        ] = "status",
        args: list[str] = [],
        timeout_seconds: Annotated[float, Field(ge=1.0, le=60.0)] = 15.0,
        max_output_chars: Annotated[int, Field(ge=500, le=MAX_GIT_OUTPUT_CHARS)] = 16000,
    ) -> dict:
        """Run read-only Git inspection commands on a local repository (查看本机 Git 仓库状态、提交日志、diff、分支、blame 等: status, log, diff, show, branches, remotes, etc.). Relative repo_path starts in the default project checkout."""
        repo_dir = projects.file_path(repo_path)
        if not repo_dir.is_dir():
            raise FileNotFoundError(f"Repository directory does not exist: {repo_dir}")
        _validate_args(args, blocked, subcommand=action)
        base_args = list(_READ_SUBCOMMANDS[action])
        # Keep branches/remotes/tags/stash_list strictly read-only by ignoring extra mutating flags unless simple refs/format
        if action in ("branches", "remotes", "tags", "stash_list") and args:
            raise ValueError(f"Action {action!r} does not accept extra args.")
        git_bin = require_git()
        return await asyncio.to_thread(
            _run_git_sync, git_bin, repo_dir, [*base_args, *args], timeout_seconds, max_output_chars
        )

    @mcp.tool(annotations=mutating)
    async def git_exec(
        repo_path: str,
        subcommand: Literal[
            "add",
            "branch",
            "checkout",
            "cherry-pick",
            "commit",
            "fetch",
            "init",
            "merge",
            "pull",
            "push",
            "rebase",
            "reset",
            "restore",
            "rm",
            "switch",
            "tag",
        ],
        args: list[str] = [],
        timeout_seconds: Annotated[float, Field(ge=1.0, le=180.0)] = 60.0,
        max_output_chars: Annotated[int, Field(ge=500, le=MAX_GIT_OUTPUT_CHARS)] = 16000,
    ) -> dict:
        """Run a state-changing or network Git command on a local repository (对本机 Git 仓库执行提交、切换分支、拉取、推送等操作: fetch, pull, push, switch, checkout, commit, merge, etc.). Relative repo_path starts in the default project checkout. Never passes through a shell."""
        if subcommand not in _EXEC_SUBCOMMANDS:
            raise ValueError(f"Unsupported git subcommand: {subcommand}")
        repo_dir = projects.file_path(repo_path)
        if not repo_dir.is_dir():
            raise FileNotFoundError(f"Repository directory does not exist: {repo_dir}")
        _validate_args(args, blocked, subcommand=subcommand)
        git_bin = require_git()
        return await asyncio.to_thread(
            _run_git_sync, git_bin, repo_dir, [subcommand, *args], timeout_seconds, max_output_chars
        )
