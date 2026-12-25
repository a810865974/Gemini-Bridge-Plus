"""Outbound credential filtering with per-state-directory snapshots."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Any

from ..settings import state_dir as default_state_dir

_FILES = ("desktop_prefs.json", "secret_url.json", "ai_reviewer.json", "config.json")
_FIELDS = frozenset({
    "tunneltoken", "token", "apikey", "secret", "accesstoken", "refreshtoken",
    "clientsecret", "authtoken", "secretkey", "password", "passwd", "privatekey",
    "bearertoken", "cfapitoken", "apitoken", "awssecretaccesskey",
})
_PLACEHOLDER = re.compile(
    r"(?i)(?:\[?redacted\]?|<[^>]+>|\$\{[^}]+\}|[*•●]+|x+|changeme|placeholder|"
    r"your[-_ ](?:api[-_ ]?)?(?:key|token|secret)(?:[-_ ]here)?)"
)
_MASK = "[REDACTED]"
_EXTRA_ANCHORS = (
    "asia", "aiza", "eyj", "cfat_", "cfut_", "v1.0-", "token", "secret", "key", "bearer",
)
_EXTRA = re.compile(
    r"(?<![A-Za-z0-9])(?:ASIA[A-Z0-9]{16}|AIza[0-9A-Za-z_-]{35}|eyJ[\w-]+\.[\w-]+\.[\w-]+|"
    r"(?:cfat_|cfut_|v1\.0-)[A-Za-z0-9_-]{16,}|eyJhIjoi[A-Za-z0-9+/=_-]{32,})"
    r"|(?P<label>(?i:\b(?:(?:cf|cloudflare)[_-]?(?:api|tunnel)?[_-]?token|"
    r"tunnelToken|client_secret|refresh_token|api[_-]?key)['\"]?\s*[:=]\s*['\"]?|"
    r"\bBearer\s+|--token[= ]+))(?P<val>[\w.~+/=-]{8,})"
)


def _replace_extra(match: re.Match[str]) -> str:
    label = match.group("label")
    if label:
        val = match.group("val") or ""
        if _PLACEHOLDER.fullmatch(val):
            return match.group(0)
        if val.replace("_", "").isalpha() and val.islower() and len(val) < 20:
            return match.group(0)
        return label + _MASK
    return _MASK


def _extract(obj):
    if isinstance(obj, dict):
        for key, value in obj.items():
            if isinstance(value, str):
                if key.lower().replace("_", "").replace("-", "") in _FIELDS:
                    value = value.strip()
                    if len(value) >= 8 and not _PLACEHOLDER.fullmatch(value):
                        yield value
            else:
                yield from _extract(value)
    elif isinstance(obj, list):
        for item in obj:
            yield from _extract(item)


class _Pool:
    def __init__(self, directory):
        self.paths = tuple(directory / name for name in _FILES)
        self._refresh_lock = threading.Lock()
        self._initialized = False
        self.files = {}
        self.snapshot = ((), None)
        self.used = time.monotonic()

    def refresh(self):
        with self._refresh_lock:
            changed = False
            for path in self.paths:
                try:
                    info = path.stat()
                    stamp = (info.st_mtime_ns, info.st_size)
                    if path in self.files and self.files[path][0] == stamp:
                        continue
                    values = tuple(_extract(json.loads(path.read_text(encoding="utf-8-sig"))))
                except FileNotFoundError:
                    if self.files.pop(path, None) is not None:
                        changed = True
                    continue
                except (OSError, ValueError, RecursionError):
                    # Keep the last good values during partial writes and retry next tick.
                    continue
                self.files[path] = stamp, values
                changed = True
            if changed:
                values = {v for _, group in self.files.values() for v in group}
                ordered = tuple(sorted(values, key=len, reverse=True))
                pattern = re.compile("|".join(map(re.escape, ordered))) if ordered else None
                self.snapshot = ordered, pattern
            self._initialized = True


_lock = threading.Lock()
_pools: dict[Path, _Pool] = {}


def _watch():
    # One writer publishes immutable snapshots. Never hold the cache lock while polling.
    while True:
        time.sleep(0.25)
        with _lock:
            for directory, pool in list(_pools.items()):
                if time.monotonic() - pool.used > 60:
                    del _pools[directory]
            if not _pools:
                return
            active = tuple(_pools.values())
        for pool in active:
            pool.refresh()


def _snapshot(directory):
    if directory is None:
        directory = os.environ.get("GEMINI_BRIDGE_STATE_DIR") or default_state_dir()
    key = Path(directory).expanduser().absolute()
    with _lock:
        pool = _pools.get(key)
        if pool is None:
            pool = _pools[key] = _Pool(key)
            if len(_pools) == 1:
                threading.Thread(target=_watch, name="redactor", daemon=True).start()
        pool.used = time.monotonic()
    if not pool._initialized:
        pool.refresh()
    return pool.snapshot


def max_secret_length(state_dir=None) -> int:
    secrets, _ = _snapshot(state_dir)
    return len(secrets[0]) if secrets else 0


def safe_stream_cut(buf: str, cut: int, *, state_dir=None) -> int:
    """Pull `cut` backward if any secret match straddles `cut`, keeping the secret intact in carry."""
    if cut <= 0 or cut >= len(buf):
        return max(0, min(cut, len(buf)))
    from .config import _SECRET_ANCHORS, _SECRET_PATTERNS

    secrets, exact_pat = _snapshot(state_dir)
    radius = max(4096, (len(secrets[0]) if secrets else 0) + 512)
    win_start = max(0, cut - radius)
    win_end = min(len(buf), cut + radius)
    window = buf[win_start:win_end]
    safe_rel = cut - win_start

    def _pull_back(pattern: re.Pattern[str]) -> None:
        nonlocal safe_rel
        for match in pattern.finditer(window):
            if match.start() < safe_rel < match.end():
                safe_rel = match.start()

    if exact_pat is not None and any(s in window for s in secrets):
        _pull_back(exact_pat)
    low = window.lower()
    if any(anchor in low for anchor in _SECRET_ANCHORS):
        for pat in _SECRET_PATTERNS:
            _pull_back(pat)
    if any(anchor in low for anchor in _EXTRA_ANCHORS):
        _pull_back(_EXTRA)
    return win_start + safe_rel


def _mask(text, snapshot):
    from .config import redact_secrets

    secrets, pattern = snapshot
    if pattern and any(s in text for s in secrets):
        text = pattern.sub(_MASK, text)
    text = redact_secrets(text)
    low = text.lower()
    if any(anchor in low for anchor in _EXTRA_ANCHORS):
        text = _EXTRA.sub(_replace_extra, text)
    return text


def refresh_secret_pool(state_dir=None) -> None:
    if state_dir is None:
        state_dir = os.environ.get("GEMINI_BRIDGE_STATE_DIR") or default_state_dir()
    key = Path(state_dir).expanduser().absolute()
    with _lock:
        pool = _pools.get(key)
    if pool is not None:
        pool.refresh()


def redact_text(text: str, *, state_dir=None) -> str:
    return _mask(text, _snapshot(state_dir)) if text else text


def redact_json(obj: Any, *, state_dir=None) -> Any:
    snapshot = _snapshot(state_dir)

    def visit(value):
        if isinstance(value, str):
            return _mask(value, snapshot)
        if isinstance(value, dict):
            return {k: visit(v) for k, v in value.items()}
        if isinstance(value, list):
            return [visit(item) for item in value]
        if isinstance(value, tuple):
            return tuple(visit(item) for item in value)
        return value

    return visit(obj)


def contains_secret(text: str, *, state_dir=None) -> bool:
    return redact_text(text, state_dir=state_dir) != text
