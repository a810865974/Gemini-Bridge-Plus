import asyncio
from concurrent.futures import ThreadPoolExecutor
import os
import re
import subprocess
from pathlib import Path
from typing import Annotated, Literal

from mcp.types import ToolAnnotations
from pydantic import Field

from .files import build_path_guard
from .gembridge_ext.git_guard import validate_git_checkout, validate_git_init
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


def _resolve_guard_root(projects, repo_dir: Path, fallback_root: Path | None) -> tuple[Path, Path]:
    repo_resolved = repo_dir.resolve()
    cfg = getattr(projects, "config", None)
    guard_fn = getattr(projects, "guard", None)
    if isinstance(cfg, dict) and isinstance(cfg.get("projects"), dict) and callable(guard_fn):
        checkouts_fn = getattr(projects, "checkouts", None)
        for spec in cfg["projects"].values():
            raw_root = spec.get("root") if isinstance(spec, dict) else None
            if not raw_root:
                continue
            try:
                p_root = guard_fn(raw_root)
            except Exception:
                continue
            p_resolved = p_root.resolve()
            if repo_resolved.is_relative_to(p_resolved):
                return p_resolved, p_resolved
            if callable(checkouts_fn):
                try:
                    for wt in checkouts_fn(p_root):
                        wt_resolved = wt.resolve()
                        if repo_resolved.is_relative_to(wt_resolved):
                            return p_resolved, wt_resolved
                except Exception:
                    pass
    if fallback_root is not None:
        fb_resolved = Path(fallback_root).resolve()
        if repo_resolved.is_relative_to(fb_resolved):
            return fb_resolved, fb_resolved
    return repo_resolved, repo_resolved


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
        args: list[str] = Field(default_factory=list),
        timeout_seconds: Annotated[float, Field(ge=1.0, le=60.0)] = 15.0,
        max_output_chars: Annotated[int, Field(ge=500, le=MAX_GIT_OUTPUT_CHARS)] = 16000,
    ) -> dict:
        """Run read-only Git inspection commands on a local repository (查看本机 Git 仓库状态、提交日志、diff、分支、blame 等: status, log, diff, show, branches, remotes, etc.). Relative repo_path starts in the default project checkout."""
        repo_dir = projects.file_path(repo_path)
        if not repo_dir.is_dir():
            raise FileNotFoundError(f"Repository directory does not exist: {repo_dir}")
        guard_root, checkout_root = _resolve_guard_root(projects, repo_dir, root)
        validate_git_checkout(repo_dir, guard_root, checkout_root=checkout_root)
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
        args: list[str] = Field(default_factory=list),
        timeout_seconds: Annotated[float, Field(ge=1.0, le=180.0)] = 60.0,
        max_output_chars: Annotated[int, Field(ge=500, le=MAX_GIT_OUTPUT_CHARS)] = 16000,
    ) -> dict:
        """Run a state-changing or network Git command on a local repository (对本机 Git 仓库执行 fetch/pull/switch/checkout/merge/rebase/restore/tag 等操作；显式路径暂存、提交与推送请优先使用单次 git_ship). Relative repo_path starts in the default project checkout. Never passes through a shell."""
        if subcommand not in _EXEC_SUBCOMMANDS:
            raise ValueError(f"Unsupported git subcommand: {subcommand}")
        repo_dir = projects.file_path(repo_path)
        if not repo_dir.is_dir():
            raise FileNotFoundError(f"Repository directory does not exist: {repo_dir}")
        guard_root, checkout_root = _resolve_guard_root(projects, repo_dir, root)
        validate_git_checkout(repo_dir, guard_root, checkout_root=checkout_root)
        if subcommand == "init":
            validate_git_init(repo_dir, guard_root, args=args)
        _validate_args(args, blocked, subcommand=subcommand)
        git_bin = require_git()
        return await asyncio.to_thread(
            _run_git_sync, git_bin, repo_dir, [subcommand, *args], timeout_seconds, max_output_chars
        )


_GIT_REMOTE_RE = re.compile(r"^[A-Za-z0-9_][\w.-]*$")
_GIT_BRANCH_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./-]*$")
_EMPTY_TREE_OID = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


def _is_valid_branch_name(name: str) -> bool:
    if not name or not _GIT_BRANCH_RE.fullmatch(name):
        return False
    if ".." in name or "//" in name or name.endswith("/") or name.endswith(".lock") or name.endswith("."):
        return False
    return True


def _normalize_ship_paths(paths: list[str], repo_dir: Path, blocked: tuple[Path, ...]) -> list[str]:
    if not isinstance(paths, (list, tuple)) or not paths:
        raise ValueError("paths must be a non-empty list of explicit file paths.")
    clean: list[str] = []
    seen: set[str] = set()
    repo_resolved = repo_dir.resolve()
    blocked_resolved = [Path(b).resolve() for b in blocked]
    for raw in paths:
        s = str(raw or "").strip()
        if not s:
            raise ValueError("paths cannot contain empty entries.")
        if s.startswith("-") or s.startswith(":") or any(c in s for c in "*?["):
            raise ValueError(f"Explicit file path required (no flags/globs/pathspec): {s!r}")
        p = Path(s)
        if ".." in p.parts or any(part.casefold() == ".git" for part in p.parts):
            raise ValueError(f"Path must stay inside repository and outside .git: {s!r}")
        resolved = (p if p.is_absolute() else (repo_resolved / p)).resolve()
        try:
            rel = resolved.relative_to(repo_resolved)
        except ValueError as exc:
            raise ValueError(f"Path escapes repository root: {s!r}") from exc
        if any(part.casefold() == ".git" for part in rel.parts):
            raise ValueError(f"Path cannot target .git metadata: {s!r}")
        for b_res in blocked_resolved:
            if resolved.is_relative_to(b_res) or b_res.is_relative_to(resolved):
                raise ValueError(f"Path overlaps a protected directory: {s!r}")
        rel_posix = rel.as_posix()
        if rel_posix in ("", "."):
            raise ValueError(f"Explicit file path required (repository root '.' is not allowed): {s!r}")
        if rel_posix not in seen:
            seen.add(rel_posix)
            clean.append(rel_posix)
    if not clean:
        raise ValueError("paths must contain at least one valid file path.")
    return clean


def git_ship_sync(
    git_bin: str,
    repo_dir: Path,
    paths: list[str],
    message: str,
    *,
    blocked: tuple[Path, ...] = (),
    remote: str = "origin",
    branch: str | None = None,
    expected_head: str | None = None,
    push: bool = False,
    allow_existing_staged: bool = False,
    timeout_seconds: float = 60.0,
    max_output_chars: int = 16000,
) -> dict:
    """Controlled staged add -> commit -> optional push with explicit partial-success reporting."""
    clean_paths = _normalize_ship_paths(paths, repo_dir, blocked)
    clean_msg = str(message or "").strip()
    if not clean_msg:
        raise ValueError("Commit message cannot be empty.")
    if "\x00" in clean_msg:
        raise ValueError("Commit message cannot contain NUL bytes.")
    clean_remote = str(remote or "origin").strip()
    clean_branch = str(branch or "").strip() or None
    if clean_branch is not None and not _is_valid_branch_name(clean_branch):
        raise ValueError(f"Invalid branch name: {clean_branch!r}")
    if push and clean_branch == "HEAD":
        raise ValueError("Cannot push to literal branch name 'HEAD'.")
    if push and not _GIT_REMOTE_RE.fullmatch(clean_remote):
        raise ValueError(f"Invalid remote name: {clean_remote!r}")

    # 1. Pre-flight: single batched rev-parse for toplevel, branch, and HEAD OID
    current_head = ""
    current_branch = ""
    toplevel_str = ""
    preflight_res = _run_git_sync(
        git_bin, repo_dir, ["rev-parse", "--show-toplevel", "HEAD", "--abbrev-ref", "HEAD"],
        min(15.0, timeout_seconds), 4096,
    )
    if preflight_res["exit_code"] == 0:
        pf_lines = [ln.strip() for ln in (preflight_res.get("stdout") or "").splitlines() if ln.strip()]
        if len(pf_lines) >= 3:
            toplevel_str, current_head, current_branch = pf_lines[0], pf_lines[1], pf_lines[2]
    if not current_head:
        # Unborn HEAD fallback: resolve toplevel and symbolic branch cleanly.
        top_res = _run_git_sync(
            git_bin, repo_dir, ["rev-parse", "--show-toplevel"], min(15.0, timeout_seconds), 2048
        )
        if not top_res["timed_out"] and top_res["exit_code"] == 0:
            toplevel_str = top_res["stdout"].strip()
        sym_res = _run_git_sync(
            git_bin, repo_dir, ["symbolic-ref", "--short", "HEAD"], min(15.0, timeout_seconds), 1024
        )
        if sym_res["exit_code"] == 0:
            current_branch = sym_res["stdout"].strip()
    if expected_head and str(expected_head).strip():
        exp = str(expected_head).strip().lower()
        if not current_head or not current_head.lower().startswith(exp):
            return {
                "ok": False,
                "status": "failed",
                "step": "preflight",
                "error": f"HEAD mismatch: expected prefix {exp!r}, current HEAD is {current_head or '(none)'}.",
                "repo_path": str(repo_dir),
            }

    if clean_branch is not None and (not current_branch or current_branch != clean_branch):
        return {
            "ok": False,
            "status": "failed",
            "step": "preflight",
            "error": f"Branch mismatch: expected {clean_branch!r}, current branch is {current_branch or '(unknown)'!r}.",
            "repo_path": str(repo_dir),
        }
    target_branch = clean_branch or current_branch
    if push and (not target_branch or target_branch == "HEAD"):
        return {
            "ok": False,
            "status": "failed",
            "step": "preflight",
            "error": "Cannot push from detached HEAD without an explicit matching branch.",
            "repo_path": str(repo_dir),
        }

    if push:
        rem_res = _run_git_sync(git_bin, repo_dir, ["remote"], min(15.0, timeout_seconds), 4096)
        remotes = [ln.strip() for ln in (rem_res.get("stdout") or "").splitlines() if ln.strip()]
        if clean_remote not in remotes:
            return {
                "ok": False,
                "status": "failed",
                "step": "preflight",
                "error": f"Remote {clean_remote!r} is not configured in this repository.",
                "repo_path": str(repo_dir),
            }

    if not allow_existing_staged:
        if not toplevel_str:
            return {
                "ok": False,
                "status": "failed",
                "step": "preflight",
                "error": "Unable to resolve repository toplevel for staged-index check.",
                "stderr": preflight_res.get("stderr") or "",
                "repo_path": str(repo_dir),
            }
        toplevel = Path(toplevel_str).resolve()
        repo_resolved = repo_dir.resolve()
        diff_args = (
            ["-c", "core.quotepath=false", "diff", "--cached", "--name-only"]
            if current_head
            else ["-c", "core.quotepath=false", "diff", "--cached", "--name-only", _EMPTY_TREE_OID]
        )
        staged_res = _run_git_sync(git_bin, repo_dir, diff_args, min(15.0, timeout_seconds), 16384)
        if staged_res["timed_out"] or staged_res["exit_code"] != 0:
            return {
                "ok": False,
                "status": "failed",
                "step": "preflight",
                "error": "Failed to inspect existing staged index before staging.",
                "stderr": staged_res.get("stderr") or "",
                "repo_path": str(repo_dir),
            }
        wanted_from_top: set[str] = set()
        for rel in clean_paths:
            try:
                rel_top = (repo_resolved / rel).resolve().relative_to(toplevel).as_posix()
            except ValueError:
                rel_top = rel
            wanted_from_top.add(rel_top.casefold() if os.name == "nt" else rel_top)
        existing_staged = [
            ln.strip().replace("\\", "/")
            for ln in (staged_res.get("stdout") or "").splitlines()
            if ln.strip()
        ]
        unrelated = [
            p for p in existing_staged
            if (p.casefold() if os.name == "nt" else p) not in wanted_from_top
        ]
        if unrelated:
            return {
                "ok": False,
                "status": "failed",
                "step": "preflight",
                "error": "Unrelated files are already staged in index; pass allow_existing_staged=True or unstage them first.",
                "existing_staged_files": unrelated[:20],
                "repo_path": str(repo_dir),
            }

    # 2. git add -- <paths>
    add_res = _run_git_sync(git_bin, repo_dir, ["add", "--", *clean_paths], timeout_seconds, max_output_chars)
    if add_res["timed_out"] or add_res["exit_code"] != 0:
        add_state = "timed_out" if add_res["timed_out"] else "failed"
        return {
            "ok": False,
            "status": "failed",
            "step": "add",
            "error": f"git add {add_state}: {(add_res.get('stderr') or add_res.get('stdout') or '').strip()[:300]}".rstrip(": "),
            "stderr": add_res.get("stderr") or "",
            "repo_path": str(repo_dir),
            "paths": clean_paths,
            "add": add_state,
            "addResult": add_res,
        }

    # 3. git commit -m <message>
    commit_res = _run_git_sync(git_bin, repo_dir, ["commit", "-m", clean_msg], timeout_seconds, max_output_chars)
    if commit_res["timed_out"] or commit_res["exit_code"] != 0:
        commit_state = "timed_out" if commit_res["timed_out"] else "failed"
        return {
            "ok": False,
            "status": "failed",
            "step": "commit",
            "error": f"git commit {commit_state}: {(commit_res.get('stderr') or commit_res.get('stdout') or '').strip()[:300]}".rstrip(": "),
            "stderr": commit_res.get("stderr") or "",
            "repo_path": str(repo_dir),
            "paths": clean_paths,
            "add": "completed",
            "commit": commit_state,
            "commitResult": commit_res,
        }

    short_res = _run_git_sync(git_bin, repo_dir, ["rev-parse", "--short", "HEAD"], min(15.0, timeout_seconds), 256)
    commit_id = short_res["stdout"].strip() if short_res["exit_code"] == 0 else ""

    if not push:
        return {
            "ok": True,
            "status": "completed",
            "repo_path": str(repo_dir),
            "branch": target_branch,
            "paths": clean_paths,
            "commitId": commit_id,
            "add": "completed",
            "commit": "completed",
            "push": "skipped",
            "stdout": commit_res.get("stdout") or "",
            "stderr": commit_res.get("stderr") or "",
        }

    # 4. git push <remote> <branch> (non-atomic: commit already exists locally if push fails/times out)
    push_res = _run_git_sync(
        git_bin, repo_dir, ["push", clean_remote, target_branch], timeout_seconds, max_output_chars
    )
    if push_res["timed_out"] or push_res["exit_code"] != 0:
        push_state = "timed_out" if push_res["timed_out"] else "failed"
        note = (
            "Local commit succeeded; push timed out — verify remote state before retrying push."
            if push_res["timed_out"]
            else "Local commit succeeded; push failed — fix remote rejection and retry push only."
        )
        return {
            "ok": False,
            "status": "partial",
            "step": "push",
            "resumeFrom": "push",
            "error": f"{note} {(push_res.get('stderr') or '').strip()[:240]}".strip(),
            "stderr": push_res.get("stderr") or "",
            "repo_path": str(repo_dir),
            "branch": target_branch,
            "remote": clean_remote,
            "paths": clean_paths,
            "commitId": commit_id,
            "add": "completed",
            "commit": "completed",
            "push": push_state,
            "note": note,
            "pushResult": push_res,
        }

    return {
        "ok": True,
        "status": "completed",
        "repo_path": str(repo_dir),
        "branch": target_branch,
        "remote": clean_remote,
        "paths": clean_paths,
        "commitId": commit_id,
        "add": "completed",
        "commit": "completed",
        "push": "completed",
        "stdout": commit_res.get("stdout") or "",
        "stderr": push_res.get("stderr") or "",
    }
