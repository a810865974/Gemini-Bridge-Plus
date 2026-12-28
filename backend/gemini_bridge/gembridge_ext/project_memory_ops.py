"""Project-scoped native operations for the desktop memory panel."""
from contextlib import closing
from datetime import date
from functools import partial
import json
import sqlite3

from ..settings import read_json
from . import chat_sync_store, hud_card_marks, project_memory_backfill as maintenance, project_memory_distiller
from .project_memory_cycles import sync_project_memory_facts
from .project_memory_search import parse_digest
from .project_memory_store import ProjectMemoryStore, UNASSIGNED, merge_file_kind, resolve_scope, tally_file_counts


_MAINTENANCE = {
    "bootstrap": maintenance.bootstrap_project_tree,
    "backfill.status": maintenance.get_backfill_status,
    "backfill.start": maintenance.start_backfill,
    "backfill.pause": maintenance.pause_backfill,
    "backfill.cancel": maintenance.cancel_backfill,
    "rebuild_index": maintenance.rebuild_project_index,
}


class _MemoryReader(ProjectMemoryStore):
    """Use the existing guarded read-only connection without initializing the schema."""
    def __init__(self, directory, pid):
        self.state = directory
        self.project_id = pid

    def connection(self):
        return project_memory_distiller._readonly(self.state, self.project_id)


def _overview(directory, store, removed, summarized_only):
    stats = dict(totalCards=0, starredCount=0, readyDigestCount=0, moduleCount=0)
    tree = []
    if store:
        tree = store.query_overview(include_removed=removed, summarized_only=summarized_only)
        nodes = {n["module_id"]: n for root in tree for n in [root, *root["children"]]}
        stats["moduleCount"] = len(nodes)
        for node in nodes.values():
            node["aliases"] = []
        with store.connection() as db:
            for mid, alias in db.execute("SELECT module_id,alias FROM module_aliases ORDER BY alias"):
                if mid in nodes:
                    nodes[mid]["aliases"].append(alias)
            cards = db.execute("""SELECT card_key,max(shared),max(coalesce(status='ready',0))
                FROM memory_cycles LEFT JOIN cycle_digests USING(cycle_id)
                WHERE visible AND (?=0 OR status='ready') GROUP BY chat_id,card_key""", (summarized_only,)).fetchall()
        marks = hud_card_marks.get_marks_map(directory, [key for key, shared, _ in cards if not shared])
        stats.update(totalCards=len(cards), readyDigestCount=sum(row[2] for row in cards),
                     starredCount=sum(bool(marks.get(key, {}).get("starred"))
                                      for key, shared, _ in cards if not shared))
    return dict(tree=tree, stats=stats)


def _digest(row):
    if row is None:
        return None
    parsed = parse_digest(row["digest_json"])
    if isinstance(parsed, dict):
        parsed.setdefault("tags", [])
    return dict(status=row["status"], digest=parsed,
                inputMode=row["input_mode"], model=row["model"])


def _resolve_detail_task_ids(directory, items):
    targets = {}
    for item in items:
        item["detailTaskId"] = ""
        key = str(item.get("card_key") or "").strip()
        if not key or key.startswith("chat_turn:"):
            continue
        if key.startswith("ops_") and key[4:].isascii() and key[4:].isdigit():
            targets[key] = ("seq", int(key[4:]), key)
        elif key.startswith("activity:") and key[9:].isascii() and key[9:].isdigit():
            targets[key] = ("seq", int(key[9:]), key)
        elif key.startswith("job:"):
            if jid := key[4:].strip():
                targets[key] = ("job_id", jid, key)
        else:
            targets[key] = ("turn_id", key, f"ops_turn:{key}")
    ctrl = directory / "control.sqlite3"
    if not targets or not ctrl.is_file():
        return
    visible = set()
    try:
        with closing(sqlite3.connect(ctrl.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)) as conn:
            hidden_sql, params = chat_sync_store.hidden_ops_actions_sql(conn)
            for column in ("seq", "job_id", "turn_id"):
                values = {value for field, value, _ in targets.values() if field == column}
                if not values:
                    continue
                rows = conn.execute(
                    f"SELECT {column} FROM activity WHERE {column} IN (SELECT value FROM json_each(?)){hidden_sql}",  # noqa: S608
                    (json.dumps(list(values)), *params),
                )
                visible.update((column, value) for value, in rows)
                if column == "job_id":
                    missing = {value for value in values if ("job_id", value) not in visible}
                    if missing:
                        rows = conn.execute(
                            f"SELECT job_id FROM activity WHERE instr(job_id, ',') > 0{hidden_sql}",  # noqa: S608
                            params,
                        )
                        for raw, in rows:
                            for part in str(raw or "").split(","):
                                jid = part.strip()
                                if jid in missing:
                                    visible.add(("job_id", jid))
    except sqlite3.Error:
        return
    for item in items:
        target = targets.get(str(item.get("card_key") or "").strip())
        if target and target[:2] in visible:
            item["detailTaskId"] = target[2]


def _annotate_with_db(db, items, *, digest_rows=None):
    names = dict(db.execute("SELECT module_id,name FROM modules"))
    if digest_rows is None:
        digest_rows = {row["cycle_id"]: row for row in db.execute(
            "SELECT * FROM cycle_digests WHERE cycle_id IN (SELECT value FROM json_each(?))",
            (json.dumps([item["cycle_id"] for item in items]),))}
    for item in items:
        item["digest"] = _digest(digest_rows.get(item["cycle_id"]))
        info = item["digest"] or {}
        item["hasDiscussionSummary"] = info.get("status") == "ready" and bool((info["digest"] or {}).get("discussion"))
        item["moduleNames"] = [names[mid] for mid in item["module_ids"] if mid in names]


def _annotate(store, items, *, view="full", digest_rows=None):
    if not items:
        return
    with store.connection() as db:
        _annotate_with_db(db, items, digest_rows=digest_rows)
    if view != "catalog":
        _resolve_detail_task_ids(store.state, items)


def _group_cards(items):
    # Keep the first cycle_id for detail navigation: most relevant for queries, newest otherwise.
    cards = {}
    for item in items:
        card = cards.setdefault((item["chat_id"], item["card_key"]), item)
        if card is item:
            continue
        for field in ("changed_files", "module_ids", "moduleNames", "kind_flags"):
            if field in card:
                card[field] = list(dict.fromkeys(card[field] + item[field]))
        if "_file_kinds" in card and "_file_kinds" in item:
            merged = card["_file_kinds"]
            for path_key, kind in item["_file_kinds"].items():
                merged[path_key] = merge_file_kind(merged.get(path_key, ""), kind)
            card["file_counts"] = tally_file_counts(merged)
        for field in ("starred", "note", "hasDiscussionSummary", "detailTaskId"):
            if field in card:
                card[field] = card[field] or item[field]
        card["started_at"] = min(card["started_at"], item["started_at"])
        if not card["digest"] or (card["digest"]["status"] != "ready" and item["digest"]):
            card["digest"] = item["digest"]
            if item["digest"] and item["digest"]["status"] == "ready" and item["cycle_id"] != card["cycle_id"]:
                card["digestCycleId"] = item["cycle_id"]
    for card in cards.values():
        if "changed_files" in card:
            paths = {}
            for path in card["changed_files"]:
                paths.setdefault(path.casefold(), path)
            card["changed_files"] = list(paths.values())
        card.pop("_file_kinds", None)
    return list(cards.values())


def _project(item, view):
    item.pop("_file_kinds", None)
    if view == "full":
        return item
    if view == "timeline":
        item.pop("excerpt", None)
        return item
    result = {key: item[key] for key in (
        "cycle_id", "card_key", "chat_id", "occurred_at", "moduleNames", "starred", "note",
        "hasDiscussionSummary", "changedFilesCount", "digestCycleId") if key in item}
    info = item["digest"] or {}
    if info.get("status") == "ready":
        digest = info["digest"] or {}
        conclusion = str(digest.get("conclusion") or "")
        result.update(title=digest.get("title", ""), tags=digest.get("tags", []),
                      conclusion=conclusion[:120] + ("…" if len(conclusion) > 120 else ""))
    else:
        excerpt = item.get("excerpt", "")
        result["excerpt"] = excerpt[:200]
        if len(excerpt) > 200:
            result["excerptTruncated"] = True
    return result


def _complete_page(store, groups, view, *, digest_rows=None, grouped=False):
    items = [item for group in groups for item in group]
    if not items:
        return items
    with store.connection() as db:
        store._complete(db, items, include_files=view != "catalog",
                        include_file_kinds=grouped and view != "catalog")
        if view == "catalog":
            positions = {item["cycle_id"]: i for i, group in enumerate(groups) for item in group}
            counts = dict(db.execute("""
                SELECT page.value, count(DISTINCT f.path) FROM json_each(?) page
                JOIN event_files f ON f.cycle_id=page.key GROUP BY page.value""", (json.dumps(positions),)))
            for i, group in enumerate(groups):
                group[0]["changedFilesCount"] = counts.get(i, 0)
        _annotate_with_db(db, items, digest_rows=digest_rows)
    if view != "catalog":
        _resolve_detail_task_ids(store.state, items)
    return items


def _read(op, directory, store, req):
    module = req.get("moduleId")
    view = req.get("view", "full")
    if view not in ("catalog", "timeline", "full"):
        raise ValueError("Expected view catalog, timeline or full")
    summarized = bool(req.get("summarizedOnly"))
    digest_rows = {} if summarized else None
    if op == "overview":
        return _overview(directory, store, bool(req.get("includeRemoved")), bool(req.get("summarizedOnly")))
    if op == "detail":
        detail = store.get_cycle_detail(req["cycleId"]) if store else None
        if detail is None:
            return {"ok": False, "error": {"code": "not_found", "message": "找不到该记录。"}}
        detail["digest"] = _digest(detail["digest"])
        return {"detail": detail}
    if op == "day":
        summary = (store.query_day_summary(req["day"], module_id=module, summarized_only=summarized,
                                           view=view, digest_rows=digest_rows) if store else
                   dict(day=req["day"], counts={}, cycles=[]))
        _annotate(store, summary["cycles"], view=view, digest_rows=digest_rows)
        summary["cycles"] = [_project(item, view) for item in summary["cycles"]]
        return summary
    grouped = bool(req.get("groupByCard"))
    limit, offset = max(0, int(req.get("limit", 100))), max(0, int(req.get("offset", 0)))
    items = store.search_memory(
        req.get("query") or "", module_id=module, path_prefix=req.get("pathPrefix") or "",
        starred_only=bool(req.get("starredOnly")), exact_path=bool(req.get("exactPath")),
        summarized_only=summarized, search_scope=req.get("searchScope"), hydrate=False, digest_rows=digest_rows,
        include_excerpt=view == "full" or (view == "catalog" and not summarized),
        limit=None if grouped else limit + 1, offset=0 if grouped else offset) if store else []
    if grouped:
        groups = {}
        for item in items:
            groups.setdefault((item["chat_id"], item["card_key"]), []).append(item)
        page = list(groups.values())[offset:offset + limit + 1]
    else:
        page = [[item] for item in items]
    more = limit > 0 and len(page) > limit
    items = _complete_page(store, page[:limit], view, digest_rows=digest_rows, grouped=grouped)
    if grouped:
        items = _group_cards(items)
    return dict(items=[_project(item, view) for item in items], hasMore=more,
                nextOffset=offset + len(items) if more else None)


def read_project_memory(directory, pid, action, req, *, sync=False):
    if action not in ("overview", "module", "day", "search", "detail"):
        return dict(ok=False, error=dict(code="invalid_action", message="Expected overview, module, day, search or detail"))
    if (action == "module" and not req.get("moduleId")) or (action == "detail" and not req.get("cycleId")):
        field = "module_id" if action == "module" else "cycle_id"
        return dict(ok=False, error=dict(code="missing_argument", message=f"{action} requires {field}"))
    try:
        scope, _ = resolve_scope(directory, pid)
        if sync:
            sync_project_memory_facts(directory, pid)
        path = directory / "project_memory" / scope / "memory.sqlite3"
        store = _MemoryReader(directory, pid) if path.is_file() else None
        if action == "day" and not req.get("day"):
            req = dict(req, day=date.today().isoformat())
        return {"ok": True, "projectId": pid, **_read(action, directory, store, req)}
    except (KeyError, TypeError, ValueError, OSError, sqlite3.Error, OverflowError) as exc:
        return {"ok": False, "error": {"code": "memory_error", "message": str(exc)}}


def _ensure_user_module(store, name, parent_id=None, *, status="active", reuse_live=False):
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Expected a module name")
    clean = name.strip()
    if parent_id is not None:
        root = store.get_module(parent_id)
        if root["status"] == "removed" or root["parent_id"]:
            raise ValueError("Select a live root module")
        parent_id = root["module_id"]
    with store.connection() as db:
        row = db.execute(
            "SELECT module_id,status FROM modules WHERE parent_id IS ? AND merged_into IS NULL AND name=? COLLATE NOCASE",
            (parent_id, clean),
        ).fetchone()
    if row:
        if row["status"] == "removed":
            store.restore_module(row["module_id"])
            return row["module_id"]
        if reuse_live:
            if row["status"] != "active":
                store.restore_module(row["module_id"])
            return row["module_id"]
    return store.create_module(clean, parent_id, status=status)


def _named_target(store, name, parent=None):
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Expected a module name")
    name = name.strip()
    if parent:
        root = store.get_module(parent)
        if root["status"] == "removed" or root["parent_id"]:
            raise ValueError("Select a live root module")
        parent = root["module_id"]
    elif " / " in name:
        domain, name = (part.strip() for part in name.split(" / ", 1))
        if not domain or not name:
            raise ValueError("Expected a module name")
        parent = _ensure_user_module(store, domain, reuse_live=True)
    mid = _ensure_user_module(store, name, parent or None, reuse_live=True)
    return store.get_module(mid)


def _confirm_module(store, req):
    keys = (req.get("cardId"), req.get("cardKey"), req.get("turnId"))
    chat, action = req.get("chatId") or None, req["action"]
    with store.connection() as db:
        rows = project_memory_distiller._rows(db, keys, chat)
        if not rows:
            raise ValueError("Missing or ambiguous card")
        key, chat = rows[0]["card_key"], rows[0]["chat_id"]
    targets = []
    aliases = []
    if action in ("match", "set"):
        ids = [req["moduleId"]] if action == "match" else req.get("moduleIds", [])
        aliases = req.get("aliases", [])
        if not isinstance(aliases, list) or not all(isinstance(a, str) for a in aliases):
            raise ValueError("Expected aliases array of strings")
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise ValueError("Expected moduleIds array of strings")
        for module_id in dict.fromkeys(ids):
            module = store.get_module(module_id)
            parent = module["parent_id"]
            if module["status"] == "removed" or (parent and store.get_module(parent)["status"] == "removed"):
                raise ValueError("Select a live module")
            targets.append(module)
        if action == "set":
            names = req.get("names", [req.get("name", "")])
            if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
                raise ValueError("Expected names array of strings")
            targets.extend(_named_target(store, n) for n in names if n.strip())
    elif action == "doc":
        targets.append(_named_target(store, project_memory_distiller.DOC_MODULE))
    elif action == "create":
        targets.append(_named_target(store, req["name"], req.get("parentId")))
    else:
        raise ValueError("Expected match, create, doc or set")
    if not targets:
        raise ValueError("Select or enter at least one module")
    mod = targets[0]
    mid, parent = mod["module_id"], mod["parent_id"]
    name = f"{store.get_module(parent)['name']} / {mod['name']}" if parent else mod["name"]
    all_ids = dict.fromkeys(i for m in targets for i in (m["parent_id"], m["module_id"]) if i)
    store.assign_card(key, list(all_ids), chat_id=chat, locked=True)
    if aliases:
        with store.connection(write=True) as db:
            taken = {value.casefold() for row in db.execute("""SELECT name,alias FROM modules
                LEFT JOIN module_aliases USING(module_id) WHERE merged_into IS NULL AND status!='removed'""")
                     for value in row if value}
            db.executemany("INSERT OR IGNORE INTO module_aliases(module_id,alias) VALUES(?,?)",
                           [(mid, a) for a in map(str.strip, aliases) if a and a.casefold() not in taken])
    with store.connection() as db:
        details = project_memory_distiller._assigned_module_details(db, rows)
    return {"moduleId": mid, "moduleName": name, "needsModuleConfirm": False,
            "assignedModules": details["assignedModules"]}


def _edit(op, store, req):
    if op == "card.confirm_module":
        return _confirm_module(store, req)
    if op == "card.assign":
        if not isinstance(req["moduleIds"], list):
            raise ValueError("Expected moduleIds array")
        store.assign_card(req["cardKey"], req["moduleIds"], chat_id=req.get("chatId"),
                          locked=req.get("locked", True))
        return {}
    if op == "module.create":
        mid = _ensure_user_module(store, req["name"], req.get("parentId"),
                                  status=req.get("status", "candidate"), reuse_live=False)
    elif op == "module.merge":
        try:
            mid = store.merge_modules(req["sourceId"], req["targetId"])
        except sqlite3.IntegrityError:
            return {"ok": False, "error": {"code": "merge_conflict",
                                           "message": "目标域下存在同名二级功能，请先重命名后再合并。"}}
    else:
        mid = req["moduleId"]
        if op == "module.rename":
            store.rename_module(mid, req["name"])
        elif op == "module.remove":
            store.remove_module(mid)
        else:
            store.restore_module(mid)
    return {"moduleId": mid}


def _handle(op, request, directory):
    pid = request.get("projectId")
    try:
        resolve_scope(directory, pid)
        if op in _MAINTENANCE:
            options = {"max_cards": request.get("maxCards", 12)} if op == "bootstrap" else {}
            result = _MAINTENANCE[op](directory, pid, **options)
        elif op == "sync":
            result = sync_project_memory_facts(directory, pid)
        elif op == "card.distill":
            result = project_memory_distiller.distill_card_memory(
                directory, pid, request["cardKey"], request.get("chatId"), card_id=request.get("cardId"),
                turn_id=request.get("turnId"), mode=request.get("mode", "generate"), force=bool(request.get("force")))
        elif op in ("overview", "timeline", "day", "detail"):
            if op == "overview":
                request = {"summarizedOnly": True, **request}
            result = read_project_memory(directory, pid, "search" if op == "timeline" else op, request,
                                         sync=op == "overview" and request.get("sync"))
            if op == "overview":
                projects = read_json(directory / "projects.json", {}).get("projects", {})
                result["projects"] = [p for p in projects if p != UNASSIGNED] + [UNASSIGNED]
        else:
            if pid == UNASSIGNED:
                raise ValueError("未归属区不支持模块操作。")
            result = _edit(op, ProjectMemoryStore(directory, pid), request)
        return {"ok": True, "projectId": pid, **result}
    except (KeyError, TypeError, ValueError, OSError, sqlite3.Error, OverflowError) as exc:
        return {"ok": False, "error": {"code": "memory_error", "message": str(exc)}}


MEMORY_OP_HANDLERS = {
    "memory." + op: partial(_handle, op) for op in (
        *_MAINTENANCE,
        "overview", "timeline", "day", "detail", "sync", "card.distill", "card.assign", "card.confirm_module",
        "module.create", "module.rename", "module.merge", "module.remove", "module.restore",
    )
}
