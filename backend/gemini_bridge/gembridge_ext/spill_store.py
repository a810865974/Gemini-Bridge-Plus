"""Thread-safe short-handle registry for spilled command logs inside cmd_logs/."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import os
from pathlib import Path
import re
import stat
import threading
import time
from typing import Any
import uuid

MAX_ENTRIES = 256
TTL_SECONDS = 86400
_HANDLE_RE = re.compile(r"^spill:[0-9a-f]{6}$")
_REPARSE_ATTR = 0x400

_LOCK = threading.Lock()
_ENTRIES: OrderedDict[str, dict[str, Any]] = OrderedDict()


@dataclass(frozen=True)
class SpillEntry:
    path: Path
    project: str | None
    dev: int
    ino: int


def is_spill_handle(value: object) -> bool:
    """Return True if value uses the case-insensitive `spill:` handle prefix."""
    return isinstance(value, str) and value.lower().startswith("spill:")


def _is_link_or_reparse(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            return True
        if os.name == "nt" and getattr(info, "st_file_attributes", 0) & _REPARSE_ATTR:
            return True
    except OSError:
        return True
    return False


def _validate_cmd_log_path(path: Path) -> tuple[Path, os.stat_result] | None:
    """Verify path is a regular non-symlink file directly inside a cmd_logs/ directory."""
    p = Path(path)
    if _is_link_or_reparse(p) or _is_link_or_reparse(p.parent):
        return None
    try:
        parent_resolved = p.parent.resolve(strict=True)
        resolved = p.resolve(strict=True)
        info = resolved.lstat()
    except OSError:
        return None
    if parent_resolved.name != "cmd_logs":
        return None
    if resolved.parent != parent_resolved:
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    if os.name == "nt" and getattr(info, "st_file_attributes", 0) & _REPARSE_ATTR:
        return None
    return resolved, info


def _prune_locked(now: float) -> None:
    expired = [k for k, entry in _ENTRIES.items() if now - entry["created_at"] > TTL_SECONDS]
    for k in expired:
        _ENTRIES.pop(k, None)
    while len(_ENTRIES) > MAX_ENTRIES:
        _ENTRIES.popitem(last=False)


def register_spill(path: Path, cid: str | None, *, project: str | None = None) -> str:
    """Register a spilled cmd_logs/ file and return its `spill:<6-hex>` handle."""
    if not isinstance(cid, str) or not cid.strip():
        raise ValueError("Spill handle requires a non-empty connection id.")
    validated = _validate_cmd_log_path(Path(path))
    if validated is None:
        raise ValueError("Spill path must be a regular non-symlink file inside cmd_logs/.")
    resolved, info = validated
    clean_project = project.strip() if isinstance(project, str) and project.strip() else None
    now = time.time()
    with _LOCK:
        _prune_locked(now)
        handle = f"spill:{uuid.uuid4().hex[:6]}"
        while handle in _ENTRIES:
            handle = f"spill:{uuid.uuid4().hex[:6]}"
        _ENTRIES[handle] = {
            "path": resolved,
            "cid": cid,
            "project": clean_project,
            "dev": info.st_dev,
            "ino": info.st_ino,
            "created_at": now,
        }
        if len(_ENTRIES) > MAX_ENTRIES:
            _ENTRIES.popitem(last=False)
        return handle


def resolve_spill_entry(handle: str, cid: str | None) -> SpillEntry | None:
    """Resolve a `spill:<6-hex>` handle with connection, project, and inode identity checks."""
    if not isinstance(handle, str):
        return None
    key = handle.lower()
    if not _HANDLE_RE.fullmatch(key):
        return None
    now = time.time()
    with _LOCK:
        _prune_locked(now)
        entry = _ENTRIES.get(key)
        if entry is None:
            return None
        if not isinstance(cid, str) or not cid.strip() or entry["cid"] != cid:
            raise PermissionError("Spill log handle belongs to a different connection.")
        target = entry["path"]
        expected_dev = entry["dev"]
        expected_ino = entry["ino"]
        project = entry["project"]
    validated = _validate_cmd_log_path(target)
    if validated is None:
        with _LOCK:
            _ENTRIES.pop(key, None)
        return None
    resolved, info = validated
    if (info.st_dev, info.st_ino) != (expected_dev, expected_ino):
        with _LOCK:
            _ENTRIES.pop(key, None)
        return None
    return SpillEntry(path=resolved, project=project, dev=expected_dev, ino=expected_ino)


def resolve_spill(handle: str, cid: str | None) -> Path | None:
    """Resolve a `spill:<6-hex>` handle to its verified Path if owned by `cid`."""
    entry = resolve_spill_entry(handle, cid)
    return entry.path if entry is not None else None


def clear_spills() -> None:
    """Clear all registered spill handles (intended for unit tests)."""
    with _LOCK:
        _ENTRIES.clear()
