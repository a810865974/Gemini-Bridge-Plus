"""Event-driven live line stats and on-demand unified diff for running jobs."""
from __future__ import annotations

import difflib
from pathlib import Path
from typing import Any

from ..checkpoints import CheckpointStore
from .common import MAX_DIFF_CHARS
from .git_baseline import _git_bytes

MAX_LIVE_DIFF_BYTES = 512 * 1024
MAX_LIVE_DIFF_LINES = 4000
AUTOJUNK_LINE_THRESHOLD = 400


def resolve_safe_live_path(project_root: Path, raw_path: str) -> tuple[Path, str] | None:
    raw = str(raw_path or "").strip()
    if not raw or "\x00" in raw:
        return None
    try:
        root = Path(project_root).resolve()
        cand = Path(raw)
        resolved = cand.resolve() if cand.is_absolute() else (root / cand).resolve()
        rel = resolved.relative_to(root).as_posix()
    except Exception:
        return None
    if not rel or rel == ".":
        return None
    if not CheckpointStore._path_within_root(str(resolved), root):
        return None
    return resolved, rel


def _decode_text_bytes(raw: bytes) -> str | None:
    if len(raw) > MAX_LIVE_DIFF_BYTES or b"\x00" in raw[:4096]:
        return None
    return raw.decode("utf-8", errors="replace")


def _read_disk_text(path: Path) -> tuple[str, bool, bool]:
    """Return (text, exists, is_binary_or_large)."""
    try:
        if not path.is_file():
            return "", False, False
        st_size = path.stat().st_size
        if st_size > MAX_LIVE_DIFF_BYTES:
            return "", True, True
        with path.open("rb") as fh:
            raw = fh.read(MAX_LIVE_DIFF_BYTES + 1)
    except OSError:
        return "", False, False
    decoded = _decode_text_bytes(raw)
    if decoded is None:
        return "", True, True
    return decoded, True, False


def _is_git_repo(root: Path) -> bool:
    rc, out, _ = _git_bytes(root, ["rev-parse", "--is-inside-work-tree"], timeout=2.0)
    return rc == 0 and out.strip().lower() == b"true"


def read_baseline_text(
    project_root: Path,
    rel_posix: str,
    *,
    baselines: dict[Path, tuple[str, set[Path] | None]] | None = None,
) -> tuple[str, str, bool]:
    """Read pre-task baseline text. Returns (text, state, is_binary_or_large).

    state is one of:
    - "present": file existed in baseline
    - "missing": confirmed absent in baseline (new file)
    - "unknown": baseline unavailable (e.g. non-Git directory)
    """
    root = Path(project_root).resolve()
    target = (root / rel_posix).resolve()
    if isinstance(baselines, dict) and baselines:
        for repo_root, info in baselines.items():
            try:
                repo_rel = target.relative_to(Path(repo_root).resolve()).as_posix()
            except ValueError:
                continue
            tree_sha = info[0] if isinstance(info, (tuple, list)) and info else ""
            if not tree_sha:
                continue
            rc, out, _ = _git_bytes(Path(repo_root), ["show", f"{tree_sha}:{repo_rel}"], timeout=5.0)
            if rc == 0:
                decoded = _decode_text_bytes(out)
                if decoded is None:
                    return "", "present", True
                return decoded, "present", False
            return "", "missing", False
    rc, out, _ = _git_bytes(root, ["show", f"HEAD:{rel_posix}"], timeout=5.0)
    if rc == 0:
        decoded = _decode_text_bytes(out)
        if decoded is None:
            return "", "present", True
        return decoded, "present", False
    if _is_git_repo(root):
        return "", "missing", False
    return "", "unknown", False


def _normalize_baseline_entry(entry: tuple[Any, ...]) -> tuple[str, str, bool]:
    if len(entry) == 3:
        text, state, is_bin = entry
        return str(text or ""), str(state or "unknown"), bool(is_bin)
    if len(entry) == 2:
        text, existed = entry
        return str(text or ""), ("present" if existed else "missing"), False
    return "", "unknown", False


def _get_cached_baseline(
    project_root: Path,
    rel_posix: str,
    *,
    baseline_cache: dict[str, tuple[Any, ...]] | None = None,
    baselines: dict[Path, tuple[str, set[Path] | None]] | None = None,
) -> tuple[str, str, bool]:
    if baseline_cache is not None and rel_posix in baseline_cache:
        return _normalize_baseline_entry(baseline_cache[rel_posix])
    triple = read_baseline_text(project_root, rel_posix, baselines=baselines)
    if baseline_cache is not None:
        baseline_cache[rel_posix] = triple
    return triple


def compute_line_stats(before_text: str, after_text: str) -> tuple[int, int]:
    """Compute (added, removed) line counts with quadratic-time protection."""
    before_lines = before_text.splitlines()
    after_lines = after_text.splitlines()
    if max(len(before_lines), len(after_lines)) > MAX_LIVE_DIFF_LINES:
        return 0, 0
    added = 0
    removed = 0
    use_autojunk = (len(before_lines) + len(after_lines)) > AUTOJUNK_LINE_THRESHOLD
    matcher = difflib.SequenceMatcher(None, before_lines, after_lines, autojunk=use_autojunk)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "insert":
            added += j2 - j1
        elif tag == "delete":
            removed += i2 - i1
        elif tag == "replace":
            removed += i2 - i1
            added += j2 - j1
    return added, removed


def compute_live_file_stats(
    project_root: Path,
    rel_posix: str,
    *,
    baseline_cache: dict[str, tuple[Any, ...]] | None = None,
    baselines: dict[Path, tuple[str, set[Path] | None]] | None = None,
) -> tuple[int, int, bool]:
    """Return (added, removed, has_content) for one file relative to its task baseline."""
    resolved_pair = resolve_safe_live_path(project_root, rel_posix)
    if resolved_pair is None:
        return 0, 0, False
    resolved, rel = resolved_pair
    before_text, base_state, base_bin = _get_cached_baseline(
        project_root, rel, baseline_cache=baseline_cache, baselines=baselines,
    )
    after_text, disk_exists, skip_bin = _read_disk_text(resolved)
    if base_bin or skip_bin or base_state == "unknown":
        return 0, 0, False
    existed = base_state == "present"
    if not existed and not disk_exists:
        return 0, 0, False
    if max(len(before_text.splitlines()), len(after_text.splitlines())) > MAX_LIVE_DIFF_LINES:
        return 0, 0, False
    added, removed = compute_line_stats(before_text, after_text)
    return added, removed, True


def build_live_file_diff(
    project_root: Path,
    raw_path: str,
    *,
    baseline_cache: dict[str, tuple[Any, ...]] | None = None,
    baselines: dict[Path, tuple[str, set[Path] | None]] | None = None,
) -> dict[str, Any]:
    """Generate on-demand unified diff for a single file within project_root."""
    resolved_pair = resolve_safe_live_path(project_root, raw_path)
    if resolved_pair is None:
        raise PermissionError(f"Path outside project root: {raw_path!r}")
    resolved, rel = resolved_pair
    before_text, base_state, base_bin = _get_cached_baseline(
        project_root, rel, baseline_cache=baseline_cache, baselines=baselines,
    )
    after_text, disk_exists, skip_bin = _read_disk_text(resolved)
    existed = base_state == "present"
    if base_state == "missing" and disk_exists:
        status = "created"
    elif existed and not disk_exists:
        status = "deleted"
    else:
        status = "modified"
    if base_bin or skip_bin or base_state == "unknown":
        return {
            "path": rel,
            "status": status,
            "diff": "",
            "added": 0,
            "removed": 0,
            "truncated": False,
        }
    before_lines = before_text.splitlines(keepends=True)
    after_lines = after_text.splitlines(keepends=True)
    if max(len(before_lines), len(after_lines)) > MAX_LIVE_DIFF_LINES:
        return {
            "path": rel,
            "status": status,
            "diff": "",
            "added": 0,
            "removed": 0,
            "truncated": True,
        }
    added, removed = compute_line_stats(before_text, after_text)
    diff_iter = difflib.unified_diff(
        before_lines,
        after_lines,
        fromfile="/dev/null" if not existed else f"a/{rel}",
        tofile="/dev/null" if not disk_exists else f"b/{rel}",
        n=3,
    )
    diff_text = "".join(diff_iter)
    truncated = len(diff_text) > MAX_DIFF_CHARS
    if truncated:
        diff_text = diff_text[:MAX_DIFF_CHARS]
    return {
        "path": rel,
        "status": status,
        "diff": diff_text,
        "added": added,
        "removed": removed,
        "truncated": truncated,
    }
