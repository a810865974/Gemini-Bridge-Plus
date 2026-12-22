"""Thread-safe, bounded-LRU GEMINI.md instruction attachment for file_access_scope."""

from __future__ import annotations

import codecs
from collections import OrderedDict
import hashlib
import os
from pathlib import Path
import stat
import threading

from ..platform_files import open_read

MAX_INSTRUCTION_BYTES = 16384
_MAX_CACHE_ENTRIES = 512
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_TRUNCATION_NOTICE = "\n...[truncated: exceeded 16384 bytes]"
_TRUNCATION_NOTICE_BYTES = len(_TRUNCATION_NOTICE.encode("utf-8"))

_CACHE_LOCK = threading.Lock()
_INSTRUCTION_CACHE: OrderedDict[tuple[str, str], str] = OrderedDict()


def clear_instruction_cache() -> None:
    """Clear the per-session instruction SHA256 cache (primarily for tests)."""
    with _CACHE_LOCK:
        _INSTRUCTION_CACHE.clear()


def _read_safe_instructions(checkout_root: Path) -> str | None:
    gemini_md = checkout_root / "GEMINI.md"
    try:
        if gemini_md.is_symlink():
            return None
        st = gemini_md.lstat()
        if stat.S_ISLNK(st.st_mode):
            return None
        if getattr(st, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT:
            return None
        if not stat.S_ISREG(st.st_mode):
            return None
        fd = open_read(gemini_md)
        with os.fdopen(fd, "rb") as fh:
            fst = os.fstat(fh.fileno())
            if not stat.S_ISREG(fst.st_mode):
                return None
            if (fst.st_dev, fst.st_ino) != (st.st_dev, st.st_ino):
                return None
            raw = fh.read(MAX_INSTRUCTION_BYTES + 1)
    except OSError:
        return None

    decoded = raw.decode("utf-8", errors="replace").strip()
    if not decoded:
        return None
    if len(raw) > MAX_INSTRUCTION_BYTES or len(decoded.encode("utf-8")) > MAX_INSTRUCTION_BYTES:
        body_limit = max(0, MAX_INSTRUCTION_BYTES - _TRUNCATION_NOTICE_BYTES)
        encoded = decoded.encode("utf-8")[:body_limit]
        decoder = codecs.getincrementaldecoder("utf-8")(errors="ignore")
        body = decoder.decode(encoded, final=False).strip()
        text = f"{body}{_TRUNCATION_NOTICE}" if body else _TRUNCATION_NOTICE.lstrip()
    else:
        text = decoded

    return text or None


def attach_checkout_instructions(
    result: dict,
    checkout_root: Path | str,
    cid: str | None,
) -> None:
    """Attach checkout GEMINI.md instructions with per-(cid, checkout) SHA256 dedup."""
    root = Path(checkout_root)
    text = _read_safe_instructions(root)
    if text is None:
        return

    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if not cid:
        result["project_instructions"] = text
        result["project_instructions_sha256"] = digest
        return

    try:
        resolved_root = str(root.resolve())
    except OSError:
        resolved_root = str(root)
    cache_key = (str(cid), resolved_root)

    with _CACHE_LOCK:
        prev = _INSTRUCTION_CACHE.get(cache_key)
        if prev == digest:
            _INSTRUCTION_CACHE.move_to_end(cache_key)
            result["project_instructions_sha256"] = digest
            result["project_instructions_unchanged"] = True
            return
        _INSTRUCTION_CACHE[cache_key] = digest
        _INSTRUCTION_CACHE.move_to_end(cache_key)
        while len(_INSTRUCTION_CACHE) > _MAX_CACHE_ENTRIES:
            _INSTRUCTION_CACHE.popitem(last=False)

    result["project_instructions"] = text
    result["project_instructions_sha256"] = digest
