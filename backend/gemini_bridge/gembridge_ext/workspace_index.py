"""Bounded cross-request (path, mtime_ns, size) file text, SHA256 & symbol outline cache.

Shared across ``power_pack`` (``project_inspect``) and prompt/review helpers so
unchanged files skip redundant disk reads, SHA256 hashing, and Python ``ast.parse``.
"""
from __future__ import annotations

import os
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable

_MAX_ENTRIES = 256
_MAX_TOTAL_BYTES = 24 * 1024 * 1024  # 24 MiB total UTF-8 cache budget


class _CacheEntry:
    __slots__ = ("mtime_ns", "size", "max_bytes", "text", "sha256", "lines", "byte_cost", "outlines", "py_symbols")

    def __init__(
        self,
        mtime_ns: int,
        size: int,
        max_bytes: int,
        text: str,
        sha256: str,
        lines: list[str],
    ) -> None:
        self.mtime_ns = mtime_ns
        self.size = size
        self.max_bytes = max_bytes
        self.text = text
        self.sha256 = sha256
        self.lines = lines
        self.byte_cost = max(1, len(text.encode("utf-8", errors="ignore")))
        self.outlines: dict[tuple[str, int], tuple[list[str], bool, str | None]] = {}
        self.py_symbols: Any = None


class WorkspaceFileIndex:
    """Thread-safe LRU cache keyed by resolved path, validated on (mtime_ns, size)."""

    def __init__(self, *, max_entries: int = _MAX_ENTRIES, max_total_bytes: int = _MAX_TOTAL_BYTES) -> None:
        self._max_entries = max(8, int(max_entries))
        self._max_total_bytes = max(1024 * 1024, int(max_total_bytes))
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, _CacheEntry] = OrderedDict()
        self._total_bytes = 0
        self.hits = 0
        self.misses = 0

    def _evict_locked(self) -> None:
        while self._entries and (
            len(self._entries) > self._max_entries or self._total_bytes > self._max_total_bytes
        ):
            _, old = self._entries.popitem(last=False)
            self._total_bytes = max(0, self._total_bytes - old.byte_cost)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._total_bytes = 0

    def get_or_read(
        self,
        path: Path,
        max_bytes: int,
        reader: Callable[[Path, int], tuple[str, str]],
    ) -> tuple[str, str, list[str]]:
        try:
            st = os.stat(path)
            mtime_ns = int(st.st_mtime_ns)
            size = int(st.st_size)
        except OSError:
            text, digest = reader(path, max_bytes)
            return text, digest, text.splitlines()

        key = os.path.normcase(str(path))
        with self._lock:
            entry = self._entries.get(key)
            if (
                entry is not None
                and entry.mtime_ns == mtime_ns
                and entry.size == size
                and entry.size <= max_bytes
            ):
                self._entries.move_to_end(key)
                self.hits += 1
                return entry.text, entry.sha256, entry.lines

        text, digest = reader(path, max_bytes)
        lines = text.splitlines()
        new_entry = _CacheEntry(mtime_ns, size, max_bytes, text, digest, lines)
        with self._lock:
            self.misses += 1
            old = self._entries.pop(key, None)
            if old is not None:
                self._total_bytes = max(0, self._total_bytes - old.byte_cost)
            if new_entry.byte_cost <= self._max_total_bytes:
                self._entries[key] = new_entry
                self._total_bytes += new_entry.byte_cost
                self._evict_locked()
        return text, digest, lines

    def get_or_outline(
        self,
        path: Path,
        text: str,
        ext: str,
        max_syms: int,
        outliner: Callable[[str, str, int], tuple[list[str], bool, str | None]],
    ) -> tuple[list[str], bool, str | None]:
        key = os.path.normcase(str(path))
        outline_key = (ext.casefold(), int(max_syms))
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None and entry.text is text:
                cached = entry.outlines.get(outline_key)
                if cached is not None:
                    self._entries.move_to_end(key)
                    return cached
        result = outliner(text, ext, max_syms)
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None and entry.text is text:
                entry.outlines[outline_key] = result
        return result

    def get_or_py_symbols(
        self,
        path: Path,
        text: str,
        builder: Callable[[str], Any],
    ) -> Any:
        key = os.path.normcase(str(path))
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None and entry.text is text and entry.py_symbols is not None:
                self._entries.move_to_end(key)
                return entry.py_symbols
        result = builder(text)
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None and entry.text is text:
                entry.py_symbols = result
        return result


_SHARED_INDEX = WorkspaceFileIndex()


def get_shared_workspace_index() -> WorkspaceFileIndex:
    return _SHARED_INDEX
