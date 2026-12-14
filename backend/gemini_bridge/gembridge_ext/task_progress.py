"""Persistent multi-task checklist, progress reports & unified checkpoint timeline (MIT, clean-room).

Backs ``ctl_todo`` and ``ctl_report`` MCP tools as well as the unified
"Tasks & Timeline" view in the Sidecar HUD and Overview progress summary.
"""
from __future__ import annotations

import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..settings import read_json, write_json
from .gemini_chat_probe import clean_gemini_chat_title, clean_turn_prompt, summarize_turn_prompt

STORE_FILENAME = "task_progress.json"
VALID_STATUSES = {"pending", "in_progress", "completed"}
VALID_PRIORITIES = {"low", "medium", "high"}
MAX_TASKS = 40
MAX_TODOS = 80
MAX_REPORTS_PER_TASK = 25
GROUP_WINDOW_SECONDS = 600.0

_LOCK = threading.RLock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_iso_ts(raw: str | None) -> float:
    s = str(raw or "").strip()
    if not s:
        return 0.0
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        return 0.0


def _task_stats(todos: list[dict[str, Any]]) -> dict[str, int]:
    total = len(todos)
    completed = sum(1 for item in todos if item.get("status") == "completed")
    in_progress = sum(1 for item in todos if item.get("status") == "in_progress")
    pending = total - completed - in_progress
    percent = int(round((completed / total) * 100)) if total else 0
    return {
        "total": total,
        "completed": completed,
        "inProgress": in_progress,
        "pending": pending,
        "percent": percent,
    }


def _derive_title(todos: list[dict[str, Any]], reports: list[dict[str, Any]], explicit: str = "") -> str:
    clean = str(explicit or "").strip()[:120]
    if clean:
        return clean
    if reports:
        phase = str(reports[0].get("phase") or "").strip()
        if phase:
            return phase[:100]
        msg = str(reports[0].get("message") or "").strip()
        if msg:
            return msg[:64]
    for item in todos:
        if item.get("status") == "in_progress" and item.get("content"):
            return str(item["content"])[:64]
    if todos and todos[0].get("content"):
        return str(todos[0]["content"])[:64]
    return "Workspace Task"


class TaskProgressStore:
    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self.path = self.directory / STORE_FILENAME

    def _load(self) -> dict[str, Any]:
        raw = read_json(self.path, {})
        if not isinstance(raw, dict):
            raw = {}
        # Migrate legacy flat {todos, reports} schema seamlessly
        tasks = raw.get("tasks")
        if not isinstance(tasks, list):
            tasks = []
            legacy_todos = raw.get("todos") if isinstance(raw.get("todos"), list) else []
            legacy_reports = raw.get("reports") if isinstance(raw.get("reports"), list) else []
            if legacy_todos or legacy_reports:
                st = _task_stats(legacy_todos)
                done = st["total"] > 0 and st["completed"] == st["total"]
                now = str(raw.get("updatedAt") or _now_iso())
                tasks.append({
                    "id": f"task_{uuid.uuid4().hex[:8]}",
                    "title": _derive_title(legacy_todos, legacy_reports),
                    "project": "",
                    "status": "completed" if done else "in_progress",
                    "todos": legacy_todos,
                    "reports": legacy_reports,
                    "createdAt": now,
                    "updatedAt": now,
                    "completedAt": now if done else "",
                })
        active_id = str(raw.get("activeTaskId") or "")
        if not active_id and tasks and tasks[0].get("status") == "in_progress":
            active_id = str(tasks[0].get("id") or "")
        return {
            "activeTaskId": active_id,
            "tasks": tasks[:MAX_TASKS],
            "updatedAt": str(raw.get("updatedAt") or ""),
        }

    def _save(self, data: dict[str, Any]) -> None:
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        data["tasks"] = (data.get("tasks") or [])[:MAX_TASKS]
        data["updatedAt"] = _now_iso()
        write_json(self.path, data)

    @staticmethod
    def _find_task(data: dict[str, Any], task_id: str) -> dict[str, Any] | None:
        for tk in data.get("tasks") or []:
            if isinstance(tk, dict) and tk.get("id") == task_id:
                return tk
        return None

    @staticmethod
    def _build_state(data: dict[str, Any]) -> dict[str, Any]:
        tasks = data.get("tasks") or []
        active = TaskProgressStore._find_task(data, data.get("activeTaskId") or "")
        if active is None and tasks:
            active = tasks[0]
        todos = (active.get("todos") or []) if active else []
        reports = (active.get("reports") or []) if active else []
        stats = _task_stats(todos)
        return {
            "activeTaskId": active.get("id") if active else "",
            "activeTask": active,
            "title": (active.get("title") or "") if active else "",
            "tasks": tasks,
            "todos": todos,
            "reports": reports,
            "stats": stats,
            "latestReport": reports[0] if reports else None,
            "updatedAt": data.get("updatedAt") or "",
        }

    def get_state(self) -> dict[str, Any]:
        with _LOCK:
            return self._build_state(self._load())

    def get_progress(self) -> dict[str, Any]:
        state = self.get_state()
        return {key: state[key] for key in ("title", "stats", "latestReport")}

    def update_todos(
        self,
        todos: list[dict[str, Any]],
        *,
        title: str = "",
        replace: bool = True,
        project: str = "",
    ) -> dict[str, Any]:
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
            active = self._find_task(data, data.get("activeTaskId") or "")
            clean_title = str(title or "").strip()[:120]

            start_new = False
            if active is None:
                start_new = True
            elif replace and active.get("status") == "completed":
                start_new = True
            elif replace and clean_title and active.get("title") and clean_title != active.get("title"):
                # Finish previous active task before starting a distinctly titled new task
                active["status"] = "completed"
                active["completedAt"] = now
                start_new = True

            if start_new:
                new_id = f"task_{uuid.uuid4().hex[:8]}"
                active = {
                    "id": new_id,
                    "title": _derive_title(normalized, [], clean_title),
                    "project": str(project or "").strip()[:120],
                    "status": "in_progress",
                    "todos": normalized,
                    "reports": [],
                    "createdAt": now,
                    "updatedAt": now,
                    "completedAt": "",
                }
                data["tasks"].insert(0, active)
                data["activeTaskId"] = new_id
            else:
                assert active is not None
                if replace:
                    active["todos"] = normalized
                else:
                    by_id = {str(x.get("id")): x for x in active.get("todos") or [] if isinstance(x, dict)}
                    order = [str(x.get("id")) for x in active.get("todos") or [] if isinstance(x, dict)]
                    for item in normalized:
                        tid = item["id"]
                        if tid not in by_id:
                            order.append(tid)
                        by_id[tid] = item
                    active["todos"] = [by_id[k] for k in order[:MAX_TODOS] if k in by_id]
                if clean_title:
                    active["title"] = clean_title
                elif not active.get("title"):
                    active["title"] = _derive_title(active["todos"], active.get("reports") or [])
                if project and not active.get("project"):
                    active["project"] = str(project).strip()[:120]
                active["updatedAt"] = now

            st = _task_stats(active["todos"])
            if st["total"] > 0 and st["completed"] == st["total"]:
                active["status"] = "completed"
                active["completedAt"] = now
            else:
                active["status"] = "in_progress"
                active["completedAt"] = ""

            self._save(data)
            return self._build_state(data)

    def report_progress(
        self,
        message: str,
        *,
        phase: str = "",
        progress: int | None = None,
        title: str = "",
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
        now = _now_iso()
        entry = {
            "id": uuid.uuid4().hex[:12],
            "phase": str(phase or "").strip()[:80],
            "message": msg,
            "progress": pct,
            "project": str(project or "").strip()[:120],
            "createdAt": now,
            "ts": time.time(),
        }
        with _LOCK:
            data = self._load()
            active = self._find_task(data, data.get("activeTaskId") or "")
            clean_title = str(title or "").strip()[:120]
            if active is None or (active.get("status") == "completed" and (pct is None or pct < 100)):
                new_id = f"task_{uuid.uuid4().hex[:8]}"
                active = {
                    "id": new_id,
                    "title": _derive_title([], [entry], clean_title),
                    "project": str(project or "").strip()[:120],
                    "status": "in_progress",
                    "todos": [],
                    "reports": [entry],
                    "createdAt": now,
                    "updatedAt": now,
                    "completedAt": "",
                }
                data["tasks"].insert(0, active)
                data["activeTaskId"] = new_id
            else:
                active["reports"] = [entry, *(active.get("reports") or [])][:MAX_REPORTS_PER_TASK]
                if clean_title:
                    active["title"] = clean_title
                if project and not active.get("project"):
                    active["project"] = str(project).strip()[:120]
                active["updatedAt"] = now

            if pct == 100:
                st = _task_stats(active.get("todos") or [])
                if st["total"] == 0 or st["completed"] == st["total"]:
                    active["status"] = "completed"
                    active["completedAt"] = now

            self._save(data)
            return self._build_state(data)

    def clear(self, *, completed_only: bool = True) -> dict[str, Any]:
        with _LOCK:
            data = self._load()
            if completed_only:
                data["tasks"] = [tk for tk in data["tasks"] if tk.get("status") != "completed"]
            else:
                data["tasks"] = []
                data["activeTaskId"] = ""
            if data["activeTaskId"] and not self._find_task(data, data["activeTaskId"]):
                data["activeTaskId"] = data["tasks"][0]["id"] if data["tasks"] else ""
            self._save(data)
            return self._build_state(data)


def _format_synthetic_title(files: list[str], action: str) -> str:
    if action == "pre-restore":
        return "回滚前防悔快照" if files else "Undo Snapshot"
    names: list[str] = []
    for p in files:
        base = Path(p).name
        if base and base not in names:
            names.append(base)
    if not names:
        return f"文件修改（{action}）"
    if len(names) == 1:
        return f"修改 {names[0]}"
    if len(names) == 2:
        return f"修改 {names[0]}、{names[1]}"
    return f"修改 {names[0]} 等 {len(names)} 个文件"


def build_unified_timeline(
    directory: Path,
    cp_store: Any,
    *,
    limit: int | None = 40,
    checkpoints: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Merge persistent tasks and pre-edit checkpoints into task-grouped timeline cards."""
    task_state = TaskProgressStore(directory).get_state()
    raw_tasks = [dict(tk) for tk in (task_state.get("tasks") or [])]
    if checkpoints is None:
        checkpoints = cp_store.list_checkpoints(limit=100) if cp_store is not None else []

    # Prepare task windows
    task_cards: list[dict[str, Any]] = []
    for tk in raw_tasks:
        todos = tk.get("todos") or []
        reports = tk.get("reports") or []
        stats = _task_stats(todos)
        start_ts = _parse_iso_ts(tk.get("createdAt"))
        end_ts = _parse_iso_ts(tk.get("completedAt")) if tk.get("completedAt") else (
            time.time() + 60.0 if tk.get("status") == "in_progress" else _parse_iso_ts(tk.get("updatedAt")) + 20.0
        )
        task_cards.append({
            "id": tk.get("id") or f"task_{uuid.uuid4().hex[:8]}",
            "kind": "task",
            "title": tk.get("title") or _derive_title(todos, reports),
            "project": tk.get("project") or "",
            "status": tk.get("status") or "completed",
            "isActive": tk.get("status") == "in_progress",
            "todos": todos,
            "reports": reports,
            "stats": stats,
            "createdAt": tk.get("createdAt") or "",
            "updatedAt": tk.get("updatedAt") or tk.get("createdAt") or "",
            "completedAt": tk.get("completedAt") or "",
            "checkpoints": [],
            "_startTs": start_ts,
            "_endTs": end_ts,
        })

    # Attach checkpoints to matching tasks; keep unmatched checkpoints for auto-grouping
    unmatched: list[dict[str, Any]] = []
    for cp in checkpoints:
        cp_ts = _parse_iso_ts(cp.get("createdAt"))
        action = str(cp.get("action") or "edit")
        if action == "pre-restore":
            unmatched.append(cp)
            continue
        attached = False
        for card in task_cards:
            if card["_startTs"] - 5.0 <= cp_ts <= card["_endTs"] + 15.0:
                card["checkpoints"].append(cp)
                attached = True
                break
        if not attached:
            unmatched.append(cp)

    # Auto-group consecutive unmatched checkpoints into per-reply / time-window synthetic cards
    # checkpoints are newest-first; iterate newest-first and fold adjacent non-undo checkpoints
    synthetic_cards: list[dict[str, Any]] = []
    for cp in unmatched:
        cp_ts = _parse_iso_ts(cp.get("createdAt"))
        action = str(cp.get("action") or "edit")
        proj = str(cp.get("project") or "")
        cp_chat_id = str(cp.get("chatId") or "").strip()
        cp_chat_full = str(cp.get("chatTitle") or "").strip()
        cp_chat_title = clean_gemini_chat_title(cp_chat_full, max_len=16) if cp_chat_full else ""
        cp_turn_id = str(cp.get("turnId") or "").strip()
        cp_turn_prompt = clean_turn_prompt(cp.get("turnPrompt") or "")
        is_undo = action == "pre-restore"

        can_merge = False
        if not is_undo and synthetic_cards and synthetic_cards[-1]["status"] != "undo":
            prev = synthetic_cards[-1]
            same_proj = prev["project"] == proj
            same_chat = not (cp_chat_id and prev.get("chatId") and cp_chat_id != prev.get("chatId"))
            if same_proj and same_chat:
                if cp_turn_id and prev.get("turnId"):
                    can_merge = cp_turn_id == prev.get("turnId")
                elif cp_turn_id or prev.get("turnId"):
                    can_merge = False
                else:
                    can_merge = abs(prev["_oldestTs"] - cp_ts) <= GROUP_WINDOW_SECONDS

        if can_merge:
            grp = synthetic_cards[-1]
            grp["checkpoints"].append(cp)
            grp["_oldestTs"] = min(grp["_oldestTs"], cp_ts)
            grp["createdAt"] = cp.get("createdAt") or grp["createdAt"]
            if cp_chat_id and not grp.get("chatId"):
                grp["chatId"] = cp_chat_id
            if cp_chat_title and not grp.get("chatTitle"):
                grp["chatTitle"] = cp_chat_title
                grp["chatTitleFull"] = cp_chat_full
            if cp_turn_prompt and not grp.get("turnPrompt"):
                grp["turnPrompt"] = cp_turn_prompt
        else:
            synthetic_cards.append({
                "id": f"grp_{cp['id']}",
                "kind": "undo" if is_undo else "edit_group",
                "title": "",
                "project": proj,
                "chatId": cp_chat_id,
                "chatTitle": cp_chat_title,
                "chatTitleFull": cp_chat_full,
                "turnId": cp_turn_id,
                "turnPrompt": cp_turn_prompt,
                "status": "undo" if is_undo else "completed",
                "isActive": False,
                "todos": [],
                "reports": [],
                "stats": {"total": 0, "completed": 0, "inProgress": 0, "pending": 0, "percent": 0},
                "createdAt": cp.get("createdAt") or "",
                "updatedAt": cp.get("createdAt") or "",
                "completedAt": cp.get("createdAt") or "",
                "checkpoints": [cp],
                "_oldestTs": cp_ts,
                "_newestTs": cp_ts,
            })

    # Finalize files, counts, and titles on all cards
    all_cards: list[dict[str, Any]] = []
    for card in [*task_cards, *synthetic_cards]:
        seen_files: list[str] = []
        for cp in card["checkpoints"]:
            if not card.get("chatId") and cp.get("chatId"):
                card["chatId"] = str(cp["chatId"]).strip()
            if not card.get("chatTitle") and cp.get("chatTitle"):
                full_t = str(cp["chatTitle"]).strip()
                card["chatTitleFull"] = full_t
                card["chatTitle"] = clean_gemini_chat_title(full_t, max_len=16)
            if not card.get("turnId") and cp.get("turnId"):
                card["turnId"] = str(cp["turnId"]).strip()
            if not card.get("turnPrompt") and cp.get("turnPrompt"):
                card["turnPrompt"] = clean_turn_prompt(cp["turnPrompt"])
            for f in cp.get("files") or []:
                p = str(f.get("path") if isinstance(f, dict) else f)
                if p and p not in seen_files:
                    seen_files.append(p)
        card.setdefault("chatId", "")
        card.setdefault("chatTitle", "")
        card.setdefault("chatTitleFull", card.get("chatTitle") or "")
        card.setdefault("turnId", "")
        card.setdefault("turnPrompt", "")
        card["files"] = seen_files
        card["fileCount"] = len(seen_files)
        card["checkpointIds"] = [cp["id"] for cp in card["checkpoints"]]
        card["canRollback"] = bool(card["checkpointIds"])
        if not card["title"]:
            first_action = card["checkpoints"][0].get("action", "edit") if card["checkpoints"] else "edit"
            prompt_title = (
                summarize_turn_prompt(card.get("turnPrompt") or "", max_len=80, max_width=80)
                if first_action != "pre-restore" else ""
            )
            card["title"] = prompt_title or _format_synthetic_title(seen_files, str(first_action))
        sort_ts = _parse_iso_ts(card.get("updatedAt") or card.get("createdAt"))
        card["_sortTs"] = sort_ts
        card.pop("_startTs", None)
        card.pop("_endTs", None)
        card.pop("_oldestTs", None)
        card.pop("_newestTs", None)
        all_cards.append(card)

    # Active tasks pinned at top, then newest first
    all_cards.sort(key=lambda c: (1 if c["isActive"] else 0, c["_sortTs"]), reverse=True)
    for c in all_cards:
        c.pop("_sortTs", None)

    items = all_cards[:limit]
    return {
        "items": items,
        "count": len(items),
        "activeCount": sum(1 for c in items if c["isActive"]),
        "activeTask": task_state.get("activeTask"),
        "stats": task_state.get("stats"),
        "latestReport": task_state.get("latestReport"),
    }
