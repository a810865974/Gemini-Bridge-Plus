"""Session index persistence and engine quota-cooldown tracking."""
from __future__ import annotations

import copy
import logging
from pathlib import Path
import threading
import time
from typing import Any

from ...settings import read_json, write_json
from .common import COOLDOWN_FILENAME, MAX_PERSISTED_SESSIONS, SESSIONS_INDEX_FILENAME

_LOG = logging.getLogger(__name__)


class SessionStore:
    """Thread-safe persisted index of engine sessions and rate-limit cooldown windows."""

    def __init__(self, state: Path) -> None:
        self.state = state
        self.lock = threading.Lock()
        self.persistence_errors: dict[str, dict[str, Any]] = {}
        self.persistence_failure_count = 0
        self.sessions_index: dict[str, dict[str, Any]] = self.load_sessions_index()
        self.cooldowns: dict[str, dict[str, Any]] = self.load_cooldowns()

    def _persist(self, operation: str, path: Path, data: dict[str, Any]) -> None:
        """Keep best-effort API compatibility while making failed disk writes observable."""
        try:
            write_json(path, data)
        except Exception as exc:
            self.persistence_failure_count += 1
            self.persistence_errors[operation] = {
                "operation": operation,
                "path": str(path),
                "error_type": type(exc).__name__,
                "message": str(exc),
                "timestamp": time.time(),
            }
            _LOG.error(
                "session_store_persistence_failed op=%s path=%s err=%s",
                operation,
                path,
                exc,
                extra={"operation": operation, "path": str(path), "error_type": type(exc).__name__},
                exc_info=True,
            )
        else:
            self.persistence_errors.pop(operation, None)

    def persistence_status(self) -> dict[str, Any]:
        """Return a thread-safe snapshot of recent persistence failures."""
        with self.lock:
            return {
                "ok": not self.persistence_errors,
                "failure_count": self.persistence_failure_count,
                "errors": {k: dict(v) for k, v in self.persistence_errors.items()},
            }

    def sessions_path(self) -> Path:
        return self.state / SESSIONS_INDEX_FILENAME

    def load_sessions_index(self) -> dict[str, dict[str, Any]]:
        raw = read_json(self.sessions_path(), {})
        if not isinstance(raw, dict):
            return {}
        out: dict[str, dict[str, Any]] = {}
        for k, v in raw.items():
            if isinstance(k, str) and isinstance(v, dict):
                out[k] = v
        return out

    def save_session_entry(self, conv_id: str, entry: dict[str, Any]) -> None:
        cid = str(conv_id or "").strip()
        if not cid:
            return
        with self.lock:
            self.sessions_index[cid] = copy.deepcopy(entry)
            if len(self.sessions_index) > MAX_PERSISTED_SESSIONS:
                ordered = sorted(
                    self.sessions_index.items(),
                    key=lambda kv: float(kv[1].get("updatedTs") or 0.0),
                )
                for old_k, _ in ordered[:-MAX_PERSISTED_SESSIONS]:
                    self.sessions_index.pop(old_k, None)
            self._persist("sessions", self.sessions_path(), self.sessions_index)

    def get_session_entry(self, conv_id: str) -> dict[str, Any] | None:
        cid = str(conv_id or "").strip()
        if not cid:
            return None
        with self.lock:
            item = self.sessions_index.get(cid)
            return copy.deepcopy(item) if isinstance(item, dict) else None

    def apply_session_quota_delta(self, conv_id: str, delta_5h: float, turn_count: int) -> bool:
        """Atomically fold a post-run 5h quota delta into an existing session entry."""
        cid = str(conv_id or "").strip()
        if not cid or delta_5h <= 0.0:
            return False
        with self.lock:
            cur = self.sessions_index.get(cid)
            if not isinstance(cur, dict):
                return False
            if int(cur.get("turnCount") or 0) <= turn_count:
                cur["lastDelta5h"] = delta_5h
            cur["cumDelta5h"] = round(float(cur.get("cumDelta5h") or 0.0) + delta_5h, 2)
            self._persist("sessions", self.sessions_path(), self.sessions_index)
            return True

    def cooldown_path(self) -> Path:
        return self.state / COOLDOWN_FILENAME

    def load_cooldowns(self) -> dict[str, dict[str, Any]]:
        raw = read_json(self.cooldown_path(), {})
        return raw if isinstance(raw, dict) else {}

    def record_cooldown(self, engine: str, resets_at_ts: float, reason: str) -> None:
        if resets_at_ts <= time.time():
            return
        with self.lock:
            self.cooldowns[engine] = {"resetsAtTs": float(resets_at_ts), "reason": reason}
            self._persist("cooldowns", self.cooldown_path(), self.cooldowns)

    def check_cooldown(self, engine: str) -> str | None:
        with self.lock:
            entry = self.cooldowns.get(engine)
            if not isinstance(entry, dict):
                return None
            until = float(entry.get("resetsAtTs") or 0.0)
            now = time.time()
            if until <= now:
                self.cooldowns.pop(engine, None)
                self._persist("cooldowns", self.cooldown_path(), self.cooldowns)
                return None
            rem_min = max(1, int((until - now + 59) // 60))
            reason = str(entry.get("reason") or "quota_exhausted")
            return (
                f"{engine} 当前处于限流冷却期（{reason}），预计约 {rem_min} 分钟后重置。"
                "如需强制尝试请显式设置 explicit_override=True。"
            )
