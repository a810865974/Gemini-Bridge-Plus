"""Project-local cold start, cooperative historical distillation and FTS repair."""
from pathlib import Path
from threading import Condition, Lock, Thread

from . import hud_card_marks, project_memory_distiller
from .project_memory_cycles import sync_project_memory_facts
from .project_memory_store import ProjectMemoryStore, UNASSIGNED, resolve_scope


def rebuild_project_index(state_dir, project_id):
    scope, _ = resolve_scope(state_dir, project_id)
    path = Path(state_dir) / "project_memory" / scope / "memory.sqlite3"
    if not path.is_file():
        return {"ok": True, "rebuilt": False}
    ProjectMemoryStore(state_dir, project_id).rebuild_derived_index()
    return {"ok": True, "rebuilt": True}


def _card_ready(db, chat, key):
    rows = project_memory_distiller._rows(db, [key], chat)
    if not rows:
        return False
    try:
        return bool(project_memory_distiller._cached_row(rows, allow_stale=False)[1])
    except (ValueError, TypeError, KeyError):
        return False


def _pending(store):
    with store.connection() as db:
        rows = db.execute("""
            SELECT chat_id,card_key,max(shared) AS shared,
                   max(EXISTS(SELECT 1 FROM json_each(kind_flags) WHERE value='change')) AS changed
            FROM memory_cycles
            WHERE visible AND card_key<>''
            GROUP BY chat_id,card_key
            ORDER BY max(occurred_at) DESC,chat_id,card_key
        """).fetchall()
        return [r for r in rows if not _card_ready(db, r["chat_id"], r["card_key"])]


def _representatives(store, limit):
    rows = _pending(store)
    marks = hud_card_marks.get_marks_map(store.state, [r["card_key"] for r in rows if not r["shared"]])
    pinned, changes, rest = [], [], []
    for row in rows:
        card = row["chat_id"], row["card_key"]
        mark = {} if row["shared"] else marks.get(card[1], {})
        if mark.get("starred") or (mark.get("note") or "").strip():
            pinned.append(card)
        elif row["changed"]:
            changes.append(card)
        else:
            rest.append(card)
    selected = pinned[:limit]
    covered = set()
    if len(selected) < limit and changes:
        with store.connection() as db:
            areas = {card: set(db.execute("""
                SELECT 'file',lower(path) FROM memory_cycles JOIN event_files USING(cycle_id)
                WHERE visible AND chat_id=? AND card_key=?
                UNION SELECT 'module',module_id FROM memory_cycles JOIN cycle_modules USING(cycle_id)
                WHERE visible AND chat_id=? AND card_key=?
            """, card + card)) for card in selected + changes}
        for card in selected:
            covered.update(areas[card])
        while changes and len(selected) < limit:
            card = max(changes, key=lambda c: bool(areas[c] - covered))
            selected.append(card)
            changes.remove(card)
            covered.update(areas[card])
    return selected + rest[:limit - len(selected)]


def _distill(store, chat, key):
    with store.connection() as db:
        rows = project_memory_distiller._rows(db, [key], chat)
        if not rows:
            return "skipped", None
        try:
            ready = bool(project_memory_distiller._cached_row(rows, allow_stale=False)[1])
        except (ValueError, TypeError, KeyError):
            ready = False
    if ready:
        return "skipped", None
    result = project_memory_distiller.distill_card_memory(
        store.state, store.project_id, key, chat, mode="generate", force=False)
    if result["ok"]:
        return ("skipped" if result.get("cached") else "succeeded"), None
    return "failed", dict(result["error"], cardKey=key)


def bootstrap_project_tree(state_dir, project_id, *, max_cards=12):
    result = dict(ok=True, projectId=project_id, selected=0, succeeded=0, failed=0, skipped=0, errors=[])
    if project_id == UNASSIGNED:
        return dict(result, ok=False, error=dict(code="unassigned", message="未归属区不支持建树。"))
    sync_project_memory_facts(state_dir, project_id)
    store = ProjectMemoryStore(state_dir, project_id)
    cards = _representatives(store, max(0, int(max_cards)))
    result["selected"] = len(cards)
    for chat, key in cards:
        outcome, error = _distill(store, chat, key)
        result[outcome] += 1
        if error:
            result["errors"].append(error)
            if error["code"] == "ai_model_not_ready":
                return dict(result, ok=False, error=error)
    return result


def _status(state):
    return dict(state=state, total=0, processed=0, succeeded=0, failed=0, skipped=0,
                currentCardKey="", lastError=None)


class BackfillManager:
    def __init__(self, directory, pid):
        self.directory = directory
        self.pid = pid
        self.condition = Condition()
        self.progress = _status("idle")
        self.active = False

    def control(self, action, delay=0.25):
        with self.condition:
            state = self.progress["state"]
            if action == "start" and state == "cancelled" and not self.progress["currentCardKey"]:
                previous = self.progress
                self.condition.wait_for(lambda: not self.active or self.progress is not previous)
                state = self.progress["state"]
            if action == "start" and not self.active:
                self.progress = _status("running")
                self.active = True
                try:
                    Thread(target=self._run, args=(delay,), daemon=True, name="memory-backfill").start()
                except RuntimeError as exc:
                    self.active = False
                    self.progress.update(state="failed", lastError=dict(code="thread_error", message=str(exc)))
            elif action == "start" and state == "paused":
                self.progress["state"] = "running"
            elif action == "pause" and state == "running":
                self.progress["state"] = "paused"
            elif action == "cancel" and self.active:
                self.progress["state"] = "cancelled"
            if action != "status":
                self.condition.notify_all()
            return dict(self.progress)

    def _run(self, delay):
        p = self.progress
        final = "completed"
        try:
            sync_project_memory_facts(self.directory, self.pid)
            store = ProjectMemoryStore(self.directory, self.pid)
            cards = _pending(store)
            with self.condition:
                p["total"] = len(cards)
            for row in cards:
                with self.condition:
                    if p["processed"]:
                        self.condition.wait_for(lambda: p["state"] != "running", timeout=delay)
                    self.condition.wait_for(lambda: p["state"] != "paused")
                    if p["state"] == "cancelled":
                        return
                    p["currentCardKey"] = row["card_key"]
                outcome, error = _distill(store, row["chat_id"], row["card_key"])
                with self.condition:
                    p["currentCardKey"] = ""
                    p["processed"] += 1
                    p[outcome] += 1
                    if error:
                        p["lastError"] = error
                        if error["code"] == "ai_model_not_ready":
                            final = "failed"
                            return
        except Exception as exc:
            final = "failed"
            with self.condition:
                p["lastError"] = dict(code="memory_error", message=str(exc))
        finally:
            with self.condition:
                if p["state"] != "cancelled":
                    p["state"] = final
                p["currentCardKey"] = ""
                self.active = False
                self.condition.notify_all()


_managers = {}
_lock = Lock()


def _manager(state_dir, project_id):
    directory = Path(state_dir).resolve()
    resolve_scope(directory, project_id)
    key = directory, project_id
    with _lock:
        if key not in _managers:
            _managers[key] = BackfillManager(*key)
        return _managers[key]


def get_backfill_status(state_dir, project_id):
    return _manager(state_dir, project_id).control("status")


def start_backfill(state_dir, project_id, *, step_delay=0.25):
    return _manager(state_dir, project_id).control("start", max(0, float(step_delay)))


def pause_backfill(state_dir, project_id):
    return _manager(state_dir, project_id).control("pause")


def cancel_backfill(state_dir, project_id):
    return _manager(state_dir, project_id).control("cancel")
