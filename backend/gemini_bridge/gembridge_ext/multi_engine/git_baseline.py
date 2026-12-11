from __future__ import annotations
from .common import *  # noqa
from .common import (_ANSI_RE,_CFG_LOCK,_CODEX_DISABLE_NON_CODE_PLUGINS,_EFFORT_SCALE,_FINDING_LINE_RE,_POWERSHELL_SYNTAX_RE,_facade_attr,_get_write_lock,_now_iso,_utf8_env)
# ---------------------------------------------------------------------------
# Zero-Intrusion Git Baseline & Diff + Checkpoint Capture
# ---------------------------------------------------------------------------

def _run_git(cwd: Path, args: list[str], *, env_extra: dict[str, str] | None = None, timeout: float = 20.0) -> tuple[int, str, str]:
    git_bin = shutil.which("git")
    if not git_bin:
        return 127, "", "git not found"
    kwargs: dict[str, Any] = {
        "cwd": str(cwd),
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "env": _utf8_env(env_extra),
        "timeout": timeout,
    }
    if os.name == "nt":
        kwargs["creationflags"] = CREATE_NO_WINDOW
    try:
        proc = subprocess.run([git_bin, "--no-optional-locks", *args], **kwargs)
        return (
            proc.returncode,
            proc.stdout.decode("utf-8", errors="replace"),
            proc.stderr.decode("utf-8", errors="replace"),
        )
    except Exception as exc:
        return 1, "", str(exc)


def _capture_git_baseline(cwd: Path) -> str | None:
    """Capture current working-tree snapshot via temporary GIT_INDEX_FILE (zero intrusion)."""
    rc, top, _ = _run_git(cwd, ["rev-parse", "--show-toplevel"])
    if rc != 0 or not top.strip():
        return None
    tmp_dir = Path(tempfile.mkdtemp(prefix="gbp_idx_"))
    tmp_idx = tmp_dir / "index"
    try:
        env_extra = {"GIT_INDEX_FILE": str(tmp_idx)}
        rc_read, _, _ = _run_git(cwd, ["read-tree", "HEAD"], env_extra=env_extra)
        if rc_read != 0:
            # Repo may have no commits yet; ignore read-tree failure
            pass
        rc_add, _, _ = _run_git(cwd, ["add", "-A", "."], env_extra=env_extra)
        if rc_add != 0:
            return None
        rc_wt, tree_hash, _ = _run_git(cwd, ["write-tree"], env_extra=env_extra)
        if rc_wt == 0 and tree_hash.strip():
            return tree_hash.strip()
        return None
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _capture_git_ignored_paths(cwd: Path) -> set[Path] | None:
    """Remember files Git may have omitted from the working-tree baseline."""
    rc, output, _ = _run_git(
        cwd, ["ls-files", "-z", "--cached", "--others", "--ignored", "--exclude-standard", "--", "."]
    )
    if rc != 0:
        return None
    return {
        Path(p) for p in output.split("\0") if p and ((cwd / p).exists() or (cwd / p).is_symlink())
    }


def _git_created_paths(cwd: Path, baseline_tree: str, ignored_before: set[Path]) -> list[Path]:
    after_tree = _capture_git_baseline(cwd)
    if not after_tree or after_tree == baseline_tree:
        return []
    rc, output, _ = _run_git(
        cwd,
        [
            "diff-tree", "-r", "--relative", "--no-commit-id", "--name-only", "-z",
            "--no-renames", "--diff-filter=A", baseline_tree, after_tree, "--", ".",
        ],
    )
    if rc != 0:
        return []
    return [cwd / path for p in output.split("\0") if p and (path := Path(p)) not in ignored_before]


def _compute_git_diff_since_baseline(cwd: Path, baseline_tree: str | None) -> dict[str, Any]:
    """Compute changed files and bounded unified diff against baseline tree without touching user's index."""
    if not baseline_tree:
        return {"changedFiles": [], "diffSummary": "", "diffTruncated": False}
    tmp_dir = Path(tempfile.mkdtemp(prefix="gbp_idx_"))
    tmp_idx = tmp_dir / "index"
    try:
        env_extra = {"GIT_INDEX_FILE": str(tmp_idx)}
        _run_git(cwd, ["read-tree", baseline_tree], env_extra=env_extra)
        _run_git(cwd, ["add", "-A", "."], env_extra=env_extra)
        rc_wt, after_tree, _ = _run_git(cwd, ["write-tree"], env_extra=env_extra)
        if rc_wt != 0 or not after_tree.strip():
            return {"changedFiles": [], "diffSummary": "", "diffTruncated": False}
        after = after_tree.strip()
        if after == baseline_tree:
            return {"changedFiles": [], "diffSummary": "", "diffTruncated": False}

        rc_ns, ns_out, _ = _run_git(cwd, ["diff-tree", "-r", "--name-status", "--no-commit-id", baseline_tree, after])
        changed_files: list[str] = []
        if rc_ns == 0:
            for ln in ns_out.splitlines():
                parts = ln.split("\t")
                if len(parts) >= 2:
                    changed_files.append(parts[-1].strip())

        rc_df, df_out, _ = _run_git(cwd, ["diff-tree", "-p", "--no-commit-id", "-U2", baseline_tree, after])
        diff_text = df_out if rc_df == 0 else ""
        truncated = len(diff_text) > MAX_DIFF_CHARS
        if truncated:
            diff_text = diff_text[:MAX_DIFF_CHARS] + "\n... [diff truncated]"
        return {
            "changedFiles": changed_files,
            "diffSummary": diff_text,
            "diffTruncated": truncated,
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


