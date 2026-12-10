"""Persistent task checklist and progress report store (MIT, clean-room).

Backs the ``ctl_todo`` and ``ctl_report`` MCP tools as well as the Sidecar HUD
Tasks tab and main console Overview progress summary.
"""
from __future__ import annotations

import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..settings import read_json, write_json

STORE_FILENAME = "task_progress.json"
VALID_STATUSES = {"pending", "in_progress", "completed"}
VALID_PRIORITIES = {"low", "medium", "high"}
MAX_TODOS = 80
MAX_REPORTS = 30

_LOCK = threading.RLock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class TaskProgressStore:
    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self.path = self.directory / STORE_FILENAME

    def _load(self) -> dict[str, Any]:
        raw = read_json(self.path, {})
        if not isinstance(raw, dict):
            raw = {}
        todos = raw.get("todos") if isinstance(raw.get("todos"), list) else []
        reports = raw.get("reports") if isinstance(raw.get("reports"), list) else []
        return {
            "todos": todos,
            "reports": reports,
            "updatedAt": str(raw.get("updatedAt") or ""),
        }

    def _save(self, data: dict[str, Any]) -> None:
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        data["updatedAt"] = _now_iso()
        write_json(self.path, data)

    @staticmethod
    def _build_state(data: dict[str, Any]) -> dict[str, Any]:
        todos = data.get("todos") or []
        reports = data.get("reports") or []
        total = len(todos)
        completed = sum(1 for item in todos if item.get("status") == "completed")
        in_progress = sum(1 for item in todos if item.get("status") == "in_progress")
        pending = total - completed - in_progress
        percent = int(round((completed / total) * 100)) if total else 0
        latest_report = reports[0] if reports else None
        return {
            "todos": todos,
            "reports": reports,
            "stats": {
                "total": total,
                "completed": completed,
                "inProgress": in_progress,
                "pending": pending,
                "percent": percent,
            },
            "latestReport": latest_report,
            "updatedAt": data.get("updatedAt") or "",
        }

    def get_state(self) -> dict[str, Any]:
        with _LOCK:
            return self._build_state(self._load())

    def update_todos(self, todos: list[dict[str, Any]], *, replace: bool = True) -> dict[str, Any]:
        if not isinstance(todos, list):
            raise ValueError("todos must be a list of objects")
        now = _now_iso()
        normalized: list[dict[str, Any]] = []
        for idx, item in enumerate(todos[:MAX_TODOS]):
            if not isinstance(item, dict):
                continue
            content = str(item.get("content") or item.get("title") or "").strip()[:300]
            if not content:
                continue
            tid = str(item.get("id") or f"t{idx + 1}").strip()[:64]
            status = str(item.get("status") or "pending").strip().lower()
            if status not in VALID_STATUSES:
                status = "pending"
            priority = str(item.get("priority") or "medium").strip().lower()
            if priority not in VALID_PRIORITIES:
                priority = "medium"
            normalized.append({
                "id": tid,
                "content": content,
                "status": status,
                "priority": priority,
                "updatedAt": now,
            })

        with _LOCK:
            data = self._load()
            if replace:
                data["todos"] = normalized
            else:
                by_id = {str(x.get("id")): x for x in data["todos"] if isinstance(x, dict)}
                order = [str(x.get("id")) for x in data["todos"] if isinstance(x, dict)]
                for item in normalized:
                    tid = item["id"]
                    if tid not in by_id:
                        order.append(tid)
                    by_id[tid] = item
                data["todos"] = [by_id[k] for k in order[:MAX_TODOS] if k in by_id]
            self._save(data)
            return self._build_state(data)

    def report_progress(
        self,
        message: str,
        *,
        phase: str = "",
        progress: int | None = None,
        project: str = "",
    ) -> dict[str, Any]:
        msg = str(message or "").strip()[:600]
        if not msg:
            raise ValueError("message is required")
        pct: int | None = None
        if progress is not None:
            try:
                pct = max(0, min(100, int(progress)))
            except (TypeError, ValueError):
                pct = None
        entry = {
            "id": uuid.uuid4().hex[:12],
            "phase": str(phase or "").strip()[:80],
            "message": msg,
            "progress": pct,
            "project": str(project or "").strip()[:120],
            "createdAt": _now_iso(),
            "ts": time.time(),
        }
        with _LOCK:
            data = self._load()
            reports = [entry, *(data.get("reports") or [])][:MAX_REPORTS]
            data["reports"] = reports
            self._save(data)
            return self._build_state(data)

    def clear(self, *, completed_only: bool = True) -> dict[str, Any]:
        with _LOCK:
            data = self._load()
            if completed_only:
                data["todos"] = [item for item in data["todos"] if item.get("status") != "completed"]
            else:
                data["todos"] = []
                data["reports"] = []
            self._save(data)
            return self._build_state(data)
