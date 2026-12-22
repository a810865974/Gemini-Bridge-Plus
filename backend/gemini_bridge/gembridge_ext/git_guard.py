"""Security validation for Git checkouts, .git pointers, commondir, and git init."""
from __future__ import annotations

import os
from pathlib import Path
import stat

_MAX_POINTER_BYTES = 4096
_WIN_REPARSE_ATTR = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)


_IS_WINDOWS = os.name == "nt"


def _is_symlink_or_reparse(path: Path) -> bool:
    """Return True if path is a symlink or Windows reparse point (fail closed on OSError)."""
    try:
        if path.is_symlink():
            return True
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if stat.S_ISLNK(st.st_mode):
        return True
    if _IS_WINDOWS and (getattr(st, "st_file_attributes", 0) & _WIN_REPARSE_ATTR):
        return True
    return False


def _walk_up_to_root(checkout_resolved: Path, main_resolved: Path) -> list[Path]:
    if checkout_resolved == main_resolved:
        return [checkout_resolved]
    if checkout_resolved.is_relative_to(main_resolved):
        dirs: list[Path] = []
        cur = checkout_resolved
        while True:
            dirs.append(cur)
            if cur == main_resolved or cur.parent == cur:
                break
            cur = cur.parent
        return dirs
    return [checkout_resolved]


def _read_pointer_text(path: Path) -> str:
    try:
        with path.open("rb") as fh:
            raw = fh.read(_MAX_POINTER_BYTES + 1)
    except OSError as exc:
        raise PermissionError(f"Unable to read Git metadata pointer: {path}") from exc
    if len(raw) > _MAX_POINTER_BYTES or b"\x00" in raw:
        raise PermissionError(f"Invalid Git metadata pointer file: {path}")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PermissionError(f"Non-UTF-8 Git metadata pointer file: {path}") from exc


def _has_symlink_or_reparse_in_chain(target: Path, stop_at: Path) -> bool:
    """Check target and every ancestor down from stop_at (inclusive of target) for symlinks/reparse points."""
    norm = Path(os.path.normpath(str(target)))
    cur = norm
    while True:
        if _is_symlink_or_reparse(cur):
            return True
        if cur == stop_at or cur.parent == cur:
            break
        cur = cur.parent
    return False


def _validate_main_git(main_resolved: Path) -> Path:
    """Ensure main_root/.git (if present) is not a symlink/reparse point and stays within main_root."""
    main_git = main_resolved / ".git"
    if _is_symlink_or_reparse(main_git):
        raise PermissionError(f"Main .git cannot be a symlink or reparse point: {main_git}")
    resolved_main_git = main_git.resolve()
    if not resolved_main_git.is_relative_to(main_resolved):
        raise PermissionError(f"Main .git escapes project root: {resolved_main_git}")
    return resolved_main_git


def _validate_commondir(gitdir: Path, main_resolved: Path) -> None:
    commondir_file = gitdir / "commondir"
    try:
        cd_st = os.lstat(commondir_file)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise PermissionError(f"Unable to inspect Git commondir: {commondir_file}") from exc
    if _is_symlink_or_reparse(commondir_file):
        raise PermissionError(f"Git commondir cannot be a symlink or reparse point: {commondir_file}")
    if not stat.S_ISREG(cd_st.st_mode):
        raise PermissionError(f"Invalid Git commondir entry: {commondir_file}")
    raw_cd = _read_pointer_text(commondir_file).strip()
    if not raw_cd or "\n" in raw_cd or "\r" in raw_cd:
        raise PermissionError(f"Invalid Git commondir content: {commondir_file}")
    cd_candidate = Path(raw_cd) if Path(raw_cd).is_absolute() else (gitdir / raw_cd)
    norm_cd = Path(os.path.normpath(str(cd_candidate)))
    if _has_symlink_or_reparse_in_chain(norm_cd, main_resolved):
        raise PermissionError(f"Git commondir target cannot traverse a symlink or reparse point: {norm_cd}")
    resolved_cd = norm_cd.resolve()
    if _is_symlink_or_reparse(resolved_cd):
        raise PermissionError(f"Git commondir target cannot be a symlink or reparse point: {resolved_cd}")
    main_git = _validate_main_git(main_resolved)
    allowed_root = main_git if main_git.is_dir() else main_resolved
    if not resolved_cd.is_relative_to(allowed_root):
        raise PermissionError(f"Git commondir escapes project root: {resolved_cd}")


def _validate_dot_git_entry(cur: Path, main_resolved: Path) -> None:
    dot_git = cur / ".git"
    try:
        st = os.lstat(dot_git)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise PermissionError(f"Unable to inspect .git entry: {dot_git}") from exc
    if _is_symlink_or_reparse(dot_git):
        raise PermissionError(f".git cannot be a symlink or reparse point: {dot_git}")
    if stat.S_ISDIR(st.st_mode):
        _validate_commondir(dot_git.resolve(), main_resolved)
        return
    if not stat.S_ISREG(st.st_mode):
        raise PermissionError(f"Unsupported .git entry type: {dot_git}")

    text = _read_pointer_text(dot_git).strip()
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) != 1 or not lines[0].lower().startswith("gitdir:"):
        raise PermissionError(f"Invalid .git gitdir pointer file: {dot_git}")
    target_str = lines[0].split(":", 1)[1].strip()
    if not target_str:
        raise PermissionError(f"Empty gitdir pointer in: {dot_git}")

    target_candidate = Path(target_str) if Path(target_str).is_absolute() else (cur / target_str)
    norm_target = Path(os.path.normpath(str(target_candidate)))
    if _has_symlink_or_reparse_in_chain(norm_target, main_resolved):
        raise PermissionError(f"gitdir target cannot traverse a symlink or reparse point: {norm_target}")
    resolved_target = norm_target.resolve()
    if _is_symlink_or_reparse(resolved_target):
        raise PermissionError(f"gitdir target cannot be a symlink or reparse point: {resolved_target}")
    main_git = _validate_main_git(main_resolved)
    if not cur.is_relative_to(main_resolved):
        # External linked worktree must point inside main_root/.git (e.g. .git/worktrees/<name>)
        if not main_git.is_dir() or not resolved_target.is_relative_to(main_git):
            raise PermissionError(f"External worktree gitdir escapes main .git directory: {resolved_target}")
    elif not resolved_target.is_relative_to(main_resolved):
        raise PermissionError(f"gitdir pointer escapes project root: {resolved_target}")
    _validate_commondir(resolved_target, main_resolved)


def validate_git_checkout(
    checkout: Path,
    main_root: Path,
    *,
    checkout_root: Path | None = None,
) -> None:
    """Validate .git entries, gitdir pointers, and commondir from checkout up to its checkout_root/main_root."""
    checkout_resolved = Path(checkout).resolve()
    main_resolved = Path(main_root).resolve()
    walk_root = Path(checkout_root).resolve() if checkout_root is not None else main_resolved
    _validate_main_git(main_resolved)
    for cur in _walk_up_to_root(checkout_resolved, walk_root):
        _validate_dot_git_entry(cur, main_resolved)


def validate_git_init(
    checkout: Path,
    main_root: Path,
    *,
    args: list[str] | tuple[str, ...] = (),
) -> None:
    """Disallow git init outside main_root or nested inside an existing Git repository."""
    checkout_resolved = Path(checkout).resolve()
    main_resolved = Path(main_root).resolve()
    targets = [checkout_resolved]
    for tok in args:
        s = str(tok).strip()
        if not s or s.startswith("-"):
            continue
        cand = Path(s) if Path(s).is_absolute() else (checkout_resolved / s)
        targets.append(Path(os.path.normpath(str(cand))).resolve())
    for target in targets:
        if not target.is_relative_to(main_resolved):
            raise PermissionError(f"git init target escapes project root: {target}")
        for cur in _walk_up_to_root(target, main_resolved):
            dot_git = cur / ".git"
            try:
                os.lstat(dot_git)
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise PermissionError(f"Unable to inspect .git before git init: {dot_git}") from exc
            raise PermissionError(f"git init is not allowed inside an existing Git repository: {cur}")
