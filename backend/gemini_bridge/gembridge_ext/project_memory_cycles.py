"""Deterministic fact synchronization. No model calls and no HUD pagination."""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing
import hashlib
import json
import re
import sqlite3
from urllib.parse import urlsplit

from . import hud_card_marks
from .ops_groups import _looks_like_file_path, _parse_iso_ts
from .project_memory_store import ProjectMemoryStore, UNASSIGNED, merge_file_kind
from .redactor import redact_text

SPAN = 12 * 3600
_RUNNING = {"pending", "running", "queued", "streaming", "in_progress", "started"}
_FILE_ACTIONS = {
    "apply_patch", "patch_project_files", "write_file", "write_project_files",
    "delete_file", "move_file",
}
_WRITE_ACTIONS = _FILE_ACTIONS | {"git_ship", "checkpoints_restore"}
_FAILED = {"error", "failed", "denied", "rejected", "cancelled", "timeout"}
_MEDIA_TAG = re.compile(r"!\[[^\]]*\]\([^)]*\)|\[(?:image|img|file|attachment|图片|附件)[^\]]*\]", re.IGNORECASE)
_REVIEW_ACTION_RE = re.compile(r"(?:^|[_.-])review(?:$|[_.-])", re.IGNORECASE)
_GIT_COMMIT_RE = re.compile(
    r"^[ \t]*(?:(?:run_command|git_exec|command|cmd|命令)[ \t:：]+)?(?:[$>][ \t]*)?"
    r"git(?:\.exe)?[ \t]+commit(?=[ \t]|$)", re.IGNORECASE | re.MULTILINE,
)
_COMMIT_ACTION_RE = re.compile(r"^(?:git_exec[\s:：]+)?commit(?:\s+-|$)", re.IGNORECASE)
_DIFF_ADDED_RE = re.compile(r"\[A(?:\b|\s|[+\-\d])")
_DIFF_DELETED_RE = re.compile(r"\[D(?:\b|\s|[+\-\d])")


def _snapshot(path, tables):
    result = {name: [] for name in tables}
    if not path.is_file():
        return result
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        for name, fields in tables.items():
            columns = {r[1] for r in db.execute("SELECT * FROM pragma_table_info(?)", (name,))}
            if columns:
                select = ",".join(f'"{field}"' for field in fields.split() if field in columns)
                result[name] = [dict(r) for r in db.execute(f"SELECT {select} FROM {name}")]  # noqa: S608
    return result


def _text(row, key):
    return str(row.get(key) or "").strip()


def _clean(state, text):
    return redact_text(str(text or ""), state_dir=state)


def _key(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def _session_chat(row):
    path = urlsplit(_text(row, "chat_path")).path.rstrip("/")
    return path.rsplit("/", 1)[-1] if "/app/" in path else path if "/" not in path else ""


def _checkpoint_rank(cp, row, ts):
    project = _text(cp, "project")
    if project and project != _text(row, "project"):
        return None
    chat = _text(cp, "chatId") or _text(cp, "chat_id")
    if chat and row.get("chat_id") and chat != _text(row, "chat_id"):
        return None
    delta = ts - float(row.get("created") or 0)
    for priority, field, alias in ((3, "aid", "aid"), (3, "call_id", "callId"), (2, "turn_id", "turnId")):
        value = _text(cp, field) or _text(cp, alias)
        if value and _text(row, field):
            if value != _text(row, field):
                return None
            return priority, -abs(delta)
    if project and ts and -5 <= delta <= 15:
        return 1, -abs(delta)
    return None


def _activity_paths(row, root):
    for field in ("summary", "log"):
        text = _text(row, field).replace("\\", "/")
        if root:
            text = re.sub(re.escape(root + "/"), "", text, flags=re.IGNORECASE)
        for segment in re.split(r"""[\r\n,，;；·"'<>|{}\[\]()\x60]+""", text):
            segment = segment.strip(" \t:：")
            tokens = [token for token in segment.split() if _looks_like_file_path(token)]
            if len(tokens) > 1:
                yield from tokens
            elif _looks_like_file_path(segment) or re.fullmatch(r"[\w.-]+/[\w./ -]+\.\w+", segment):
                yield segment
            else:
                yield from tokens


_CHECKPOINT_META_CACHE: dict[str, tuple[int, int, dict | None]] = {}


def _checkpoint_meta(path):
    try:
        st = path.stat()
    except OSError:
        return None
    key = str(path)
    cached = _CHECKPOINT_META_CACHE.get(key)
    if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2]
    meta = None
    try:
        cp = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(cp, dict) and cp.get("action") not in ("pre-restore", "agent_delegate"):
            cp_action = _text(cp, "action")
            ts = float(cp.get("ts") or _parse_iso_ts(cp.get("createdAt")))
            files, file_kinds = [], {}
            if isinstance(cp.get("files"), list):
                for item in cp["files"]:
                    value = item.get("path") if isinstance(item, dict) else item
                    if isinstance(value, str) and value.strip():
                        files.append(value)
                        if isinstance(item, dict) and (item.get("deleted") or cp_action == "delete_file"):
                            kind = "deleted"
                        elif isinstance(item, dict) and item.get("existed") is False:
                            kind = "added"
                        elif not isinstance(item, dict) and cp_action == "delete_file":
                            kind = "deleted"
                        else:
                            kind = "modified"
                        file_kinds[value] = merge_file_kind(file_kinds.get(value, ""), kind)
            meta = {
                "project": _text(cp, "project"),
                "chatId": _text(cp, "chatId") or _text(cp, "chat_id"),
                "aid": _text(cp, "aid"),
                "call_id": _text(cp, "call_id") or _text(cp, "callId"),
                "turn_id": _text(cp, "turn_id") or _text(cp, "turnId"),
                "ts": ts,
                "files": files,
                "file_kinds": file_kinds,
            }
    except (OSError, ValueError, TypeError, OverflowError):
        meta = None
    if len(_CHECKPOINT_META_CACHE) > 4096:
        _CHECKPOINT_META_CACHE.clear()
    _CHECKPOINT_META_CACHE[key] = (st.st_mtime_ns, st.st_size, meta)
    return meta


def _host_changes(state, activities):
    writes = [r for r in activities if r.get("action") in _FILE_ACTIONS
              and _text(r, "status").lower() not in _FAILED | _RUNNING]
    if not writes:
        return
    try:
        projects = json.loads((state / "projects.json").read_text(encoding="utf-8-sig"))["projects"]
    except (OSError, ValueError, KeyError, TypeError):
        projects = {}
    paths = defaultdict(list)
    cp_kinds = defaultdict(dict)
    for path in (state / "checkpoints").glob("*.json"):
        meta = _checkpoint_meta(path)
        if not meta or not meta["files"]:
            continue
        candidates = [(rank, r["seq"]) for r in writes if (rank := _checkpoint_rank(meta, r, meta["ts"]))]
        if candidates:
            seq = max(candidates)[1]
            paths[seq].extend(meta["files"])
            for value, kind in (meta.get("file_kinds") or {}).items():
                cp_kinds[seq][value] = merge_file_kind(cp_kinds[seq].get(value, ""), kind)
    for row in writes:
        project = projects.get(row.get("project")) if isinstance(projects, dict) else None
        root = (_text(project, "root") or _text(project, "path")).replace("\\", "/").rstrip("/") if isinstance(project, dict) else ""
        seq_kinds = cp_kinds[row["seq"]]
        files = paths[row["seq"]] or _activity_paths(row, root)
        row_action = _text(row, "action")
        unique, kinds = {}, {}
        for value in files:
            name = value.strip().replace("\\", "/").removeprefix("./")
            if root and name.casefold().startswith(root.casefold() + "/"):
                name = name[len(root) + 1:]
            cleaned = _clean(state, name)
            unique.setdefault(name.casefold(), cleaned)
            kind = "deleted" if row_action == "delete_file" else seq_kinds.get(value, "modified")
            key = unique[name.casefold()]
            kinds[key] = merge_file_kind(kinds.get(key, ""), kind)
        row["host_files"] = sorted(unique.values())
        row["host_file_kinds"] = kinds


def _changed(state, job):
    if not job or job.get("readonly") != 0:
        return []
    try:
        entries = json.loads(job.get("changed_files_json") or "[]")
    except (ValueError, TypeError):
        return []
    if not isinstance(entries, list):
        return []
    paths = set()
    for entry in entries:
        value = entry.get("path") if isinstance(entry, dict) else entry
        if isinstance(value, str) and value.strip():
            paths.add(_clean(state, value.strip().replace("\\", "/").removeprefix("./")))
    return sorted(paths)


def _has_valid_ui_review(raw):
    text = str(raw or "").strip()
    if not text or text in ("{}", "[]", "null"):
        return False
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return False
    if isinstance(parsed, dict):
        if not parsed or str(parsed.get("status") or "").strip().lower() in _FAILED | _RUNNING:
            return False
        return not (parsed.get("error") and len(parsed) <= 2)
    return isinstance(parsed, list) and bool(parsed)


def _is_commit_activity(action, status, summary, log=""):
    if status.lower() in _FAILED | _RUNNING:
        return False
    if action == "git_ship":
        return True
    if action == "git_exec" and _COMMIT_ACTION_RE.match(summary.strip()):
        return True
    if action in ("git_exec", "run_command"):
        return bool(_GIT_COMMIT_RE.search(f"{summary}\n{log}"))
    return False


def _job_file_kinds(job, files):
    if not files:
        return {}
    text = f"{_text(job, 'summary_preview')}\n{_text(job, 'ui_summary')}"
    lines = text.replace("\\", "/").splitlines()
    kinds = {}
    for path in files:
        low = path.casefold()
        base = low.rsplit("/", 1)[-1]
        kinds[path] = "modified"
        for candidate in dict.fromkeys((low, base)):
            pattern = re.compile(r"(?<![\w./-])" + re.escape(candidate) + r"(?![\w./-])", re.IGNORECASE)
            matches = [line for line in lines if pattern.search(line)]
            if matches:
                if any(_DIFF_DELETED_RE.search(line) for line in matches):
                    kinds[path] = "deleted"
                elif any(_DIFF_ADDED_RE.search(line) for line in matches):
                    kinds[path] = "added"
                break
    return kinds


def _evidence(state, activity, job, conflict, *, extra_activities=()):
    jid = _text(job, "job_id")
    status = _text(job, "status") or _text(activity, "status")
    status_low = status.lower()
    if status_low in _RUNNING:
        return None
    finished = job.get("finished_ts")
    at = float(finished or activity.get("created") or job.get("started_ts") or 0)
    if not at:
        return None
    files = _changed(state, job)
    action = _text(activity, "action")
    direct_write = not conflict and action in _WRITE_ACTIONS and status_low not in _FAILED
    file_kinds = {}
    if direct_write and not files:
        files = activity.get("host_files", [])
        raw_kinds = activity.get("host_file_kinds") or {}
        default_kind = "deleted" if action == "delete_file" else "modified"
        file_kinds = {p: raw_kinds.get(p, default_kind) for p in files}
    elif files:
        file_kinds = _job_file_kinds(job, files)
    flags = ["change"] if (files or direct_write) else []
    merged_acts = [] if conflict else [r for r in (activity, *extra_activities) if r]
    if not conflict and status_low not in _FAILED:
        has_act_review = any(
            _REVIEW_ACTION_RE.search(_text(r, "action")) and _text(r, "status").lower() not in _FAILED | _RUNNING
            for r in merged_acts
        )
        if bool(job.get("is_review")) or _has_valid_ui_review(job.get("ui_review_json")) or has_act_review:
            flags.append("review")
    if not conflict and any(
        _is_commit_activity(_text(r, "action"), _text(r, "status") or status, _text(r, "summary"), _text(r, "log"))
        for r in merged_acts
    ):
        flags.append("commit")
    excerpt = _text(job, "ui_summary") or _text(job, "summary_preview")
    prompt = ""
    if not conflict:
        excerpt = excerpt or _text(activity, "summary")
        if job.get("prompt_preview"):
            prompt = _clean(state, _text(job, "prompt_preview"))
    engine = _text(job, "engine")
    return {"type": "job" if jid else "activity", "id": jid or str(activity["seq"]), "at": at,
            "time_source": "finished_ts" if finished else "activity.created" if activity.get("created") else "started_ts",
            "status": status, "readonly": bool(job.get("readonly", 1)), "action": "" if conflict else action,
            "changed_files": files, "kind_flags": flags or ["discussion"], "excerpt": _clean(state, excerpt),
            "steps": _clean(state, job.get("sub_steps_json")),
            **({"file_kinds": file_kinds} if file_kinds else {}),
            **({"engine": engine} if engine else {}),
            **({"prompt": prompt} if prompt else {})}


def _work(state, control):
    history = defaultdict(set)
    for row in control["chat_sessions"]:
        chat, pid = _session_chat(row), _text(row, "project")
        if chat and pid:
            history[chat].add(pid)
    jobs = {_text(r, "job_id"): r for r in control["engine_usage_records"] if r.get("job_id")}
    activities = sorted(control["activity"], key=lambda a: a["seq"])
    _host_changes(state, activities)
    linked = defaultdict(list)
    for row in activities:
        pid, chat = _text(row, "project"), _text(row, "chat_id")
        if pid and chat:
            history[chat].add(pid)
        jid = _text(row, "job_id")
        if jid in jobs:
            linked[jid].append(row)
            if chat and jobs[jid].get("project_id"):
                history[chat].add(_text(jobs[jid], "project_id"))
    pairs = [(r, {}, ()) for r in activities if _text(r, "job_id") not in jobs]
    for jid, job in jobs.items():
        records = linked[jid]
        # Avoid attaching ambiguous jobs to an arbitrary chat or turn.
        anchors = {(_text(r, "chat_id"), _text(r, "turn_id")) for r in records if r.get("chat_id")}
        if len(anchors) > 1:
            pairs.extend((r, {}, ()) for r in records)
            pairs.append(({}, job, ()))
        else:
            best = next((r for r in reversed(records) if r.get("chat_id")), records[-1] if records else {})
            extras = tuple(r for r in records if r is not best)
            pairs.append((best, job, extras))
    work = defaultdict(list)
    for row, job, extras in pairs:
        chat, tid = _text(row, "chat_id"), _text(row, "turn_id")
        card_id = _text(row, "card_id")
        jp, ap = _text(job, "project_id"), _text(row, "project")
        conflict = bool(jp and ap and jp != ap)
        pid = jp or ap or UNASSIGNED
        source = _evidence(state, row, job, conflict, extra_activities=extras)
        anchor = tid or card_id or ("job:" + _text(job, "job_id") if job else f"activity:{row['seq']}")
        if conflict:
            work[chat, anchor].append((ap, None))
        work[chat, anchor].append((pid, source))
    return history, work


def _turn(state, row):
    return {"type": "turn", "id": row["id"], "rid": _text(row, "rid"), "at": float(row["created_ts"]),
            "time_source": "chat_turns.created_ts", "kind_flags": ["discussion"],
            "excerpt": _clean(state, "\n".join(_text(row, key) for key in ("user_text", "assistant_text"))),
            "version": _key(row.get("user_text"), row.get("assistant_text"), row.get("response_id"))}


def _dialogue_turn_count(sources):
    return sum(
        1 for s in sources
        if s["type"] == "turn" and _MEDIA_TAG.sub("", str(s.get("excerpt") or "")).strip()
    )


def _fact(pid, chat, card, sources, boundary, shared=False, cid=None):
    sources = sorted(sources, key=lambda s: s["at"])
    last = sources[-1]
    anchor = next((s for s in sources if s["type"] != "turn"), sources[0])
    flags = {k for s in sources for k in s["kind_flags"]}
    if "change" in flags and _dialogue_turn_count(sources) > 1:
        flags.add("pre_discussion")
    return {"cycle_id": cid or _key(pid, chat, card, anchor["type"], anchor["id"]),
            "project_id": pid, "card_key": card, "chat_id": chat, "sources": sources,
            "started_at": sources[0]["at"], "occurred_at": last["at"], "time_source": last["time_source"],
            "kind_flags": sorted(flags),
            "excerpt": "\n".join(s["excerpt"] for s in sources if s["excerpt"]),
            "boundary": boundary, "shared": shared}


def _blocks(sources):
    group = []
    for source in sorted(sources, key=lambda s: s["at"]):
        if group and source["at"] - group[0]["at"] > SPAN:
            yield group
            group = []
        group.append(source)
    if group:
        yield group


def _pack(pid, chat, pending, card=None, work=(), boundary="discussion", shared=False):
    preceding = {id(s) for k, is_pure, s in pending if k != card or is_pure}
    for block in _blocks([s for _, _, s in pending] + list(work)):
        has_work = any("change" in s["kind_flags"] for s in block)
        for source in block:
            source["origin"] = "pre_discussion" if has_work and id(source) in preceding else "card"
        key = card if has_work or boundary == "anchor" else next(
            (k for k, _, source in pending if source is block[-1]), card)
        yield _fact(pid, chat, key, block, boundary if has_work or boundary == "anchor" else "discussion", shared)
    pending.clear()


def _previous(db):
    frozen, manual = {}, set()
    rows = db.execute("""SELECT c.cycle_id,c.chat_id,c.card_key,c.boundary,s.source_type,s.source_id,
        coalesce(d.manual,0),json_extract(s.payload,'$.origin'),c.shared,c.occurred_at,c.kind_flags
        FROM memory_cycles c JOIN cycle_sources s USING(cycle_id)
        LEFT JOIN cycle_digests d USING(cycle_id) WHERE visible
        AND (boundary='anchor' OR manual=1 OR (boundary='work' AND EXISTS(
            SELECT 1 FROM json_each(c.kind_flags) WHERE value='change')
            AND (d.status='ready' OR EXISTS(
                SELECT 1 FROM cycle_sources t WHERE t.cycle_id=c.cycle_id
                AND t.source_type='turn' AND coalesce(json_extract(t.payload,'$.origin'),'card')='card'))))
        ORDER BY c.cycle_id,s.position""")
    for cid, chat, card, boundary, kind, ref, is_manual, origin, shared, end, flags in rows:
        if is_manual:
            manual.add((chat, card))
        flags = json.loads(flags)
        can_prepend = not shared and "change" in flags and "pre_discussion" not in flags
        frozen[(chat, kind, ref)] = ((cid, card, "anchor" if is_manual else boundary), origin,
                                     end if can_prepend else None)
    return frozen, manual


def _link(turns, members, work):
    membership = defaultdict(set)
    for row in members:
        membership[row["chat_id"], row["turn_row_id"]].add(row["card_id"])
    # Prefer an exact activity turn over a card-wide association.
    exact = {(r["chat_id"], r.get("turn_id")) for r in turns if r.get("turn_id")}
    cards, links = {}, defaultdict(list)
    for row in turns:
        chat, rid = row["chat_id"], row["id"]
        group, tid = _text(row, "task_group_id"), _text(row, "turn_id")
        choices = membership[chat, rid]
        card = group or (next(iter(choices)) if len(choices) == 1 else "") or tid or f"chat_turn:{rid}"
        cards[rid] = card
        keys = {(chat, key) for key in choices | {group} if key and (chat, key) not in exact}
        if tid:
            keys.add((chat, tid))
        for key in keys:
            if key in work:
                links[key].append(rid)
    by_turn, blocked, work_cards = defaultdict(list), set(), {}
    for key, ids in links.items():
        # Shared membership alone cannot identify the owner of a multi-project reply.
        work_cards[key] = cards[ids[-1]]
        if len(ids) > 1 and len({pid for pid, _ in work[key]}) > 1:
            blocked.update(ids)
        for rid in ids:
            by_turn[rid].append(key)
    return cards, by_turn, blocked, work_cards, links

def _route(state, turns, members, pid, history, work):
    cards, by_turn, blocked, work_cards, links = _link(turns, members, work)
    owners = defaultdict(set)
    for key, entries in work.items():
        owners[key[0], work_cards.get(key, key[1])].update(p for p, _ in entries)
    marks = hud_card_marks.get_marks_map(state, set(cards.values()) | {k for _, k in owners})
    events = defaultdict(list)
    seen = set()
    for row in turns:
        chat, rid = row["chat_id"], row["id"]
        card = cards[rid]
        keys = sorted(by_turn[rid])
        projects = {p for key in keys for p, _ in work[key]}
        shared = len(owners[chat, card]) > 1 or len(projects) > 1
        if len(projects) == 1 and rid not in blocked:
            owner = next(iter(projects))
        elif not keys and len(owners[chat, card]) == 1 and not shared:
            owner = next(iter(owners[chat, card]))
        elif not keys and len(history[chat]) == 1 and not shared and chat:
            owner = next(iter(history[chat]))
        else:
            owner = UNASSIGNED
        at = float(row["created_ts"])
        verified = row.get("order_verified") == 1
        matched = [s for key in keys if links[key][-1] == rid for p, s in work[key] if p == pid and s]
        if not verified and owner == pid and matched:
            shared = True
        if owner != pid or not verified:
            events[chat].append((at, rid, card, "barrier", [], shared, False))
        else:
            source = _turn(state, row)
            pure = not _text(row, "task_group_id") and not keys and bool(owners[chat, card])
            role = "anchor" if marks.get(card, {}).get("starred") and not pure else "discussion"
            if keys and not matched and (shared or len(projects) > 1 or any(
                    links[k][-1] == rid for k in keys)):
                role = "anchor"
            if any("change" in s["kind_flags"] for s in matched):
                role = "work"
            events[chat].append((at, rid, card, role, [source, *matched], shared, pure))
            seen.update((s["type"], s["id"]) for s in matched)
    for key, entries in work.items():
        chat, tid = key
        card = work_cards.get(key, tid)
        for owner, src in entries:
            if not src or (src["type"], src["id"]) in seen:
                continue
            role = "work" if owner == pid else "barrier"
            events[chat].append((src["at"], -1, card, role, [src] if owner == pid else [],
                                 len(owners[chat, card]) > 1, False))
    return events


def _assemble(pid, chat, events, frozen, manual):
    pending = []
    old_sources = defaultdict(list)
    shared_old = set()
    for _, _, card, role, sources, shared, pure in sorted(events, key=lambda e: (e[0], e[1])):
        fresh = []
        for s in sources:
            prior = frozen.get((chat, s["type"], str(s["id"])))
            if prior:
                prior, origin, end = prior
                # Only extend the leading edge of an unshared change cycle.
                if (pending and not shared and end is not None and prior not in old_sources
                        and all(0 <= end - src["at"] <= SPAN for _, _, src in pending)):
                    for key, is_pure, src in pending:
                        src["origin"] = "pre_discussion" if (key != prior[1] or is_pure) else "card"
                        old_sources[prior].append(src)
                    pending.clear()
                if origin:
                    s["origin"] = origin
                old_sources[prior].append(s)
                if shared:
                    shared_old.add(prior)
            else:
                fresh.append(s)
        if len(fresh) != len(sources) or role == "barrier":
            yield from _pack(pid, chat, pending)
        if not fresh:
            continue
        if (chat, card) in manual and role == "discussion" and not pure:
            role = "anchor"
        if shared or role == "anchor":
            yield from _pack(pid, chat, pending)
        if role == "discussion" and not shared:
            pending.extend((card, pure, s) for s in fresh)
        else:
            yield from _pack(pid, chat, pending, card, fresh, role, shared)
    yield from _pack(pid, chat, pending)
    for prior, sources in old_sources.items():
        cid, card, role = prior
        yield _fact(pid, chat, card, sources, role, prior in shared_old, cid)


def sync_project_memory_facts(state_dir, project_id):
    """Reconcile a complete read snapshot, writing only new/changed facts in one scope."""
    store = ProjectMemoryStore(state_dir, project_id)
    state = store.state
    control = _snapshot(state / "control.sqlite3", {
        "activity": "seq project action status created summary log aid call_id job_id chat_id turn_id card_id",
        "engine_usage_records": "job_id project_id engine is_review started_ts finished_ts readonly status "
                                "changed_files_json sub_steps_json ui_summary summary_preview ui_review_json prompt_preview",
        "chat_sessions": "chat_path project",
    })
    transcript = _snapshot(state / "chat_transcripts.sqlite3", {
        "chat_turns": "id chat_id task_group_id turn_id rid user_text assistant_text created_ts "
                      "order_verified response_id",
        "card_turn_members": "chat_id card_id turn_row_id seq_order",
    })
    history, work = _work(state, control)
    turns = sorted(transcript["chat_turns"], key=lambda r: (r["chat_id"], r["created_ts"], r["id"]))
    events = _route(state, turns, transcript["card_turn_members"], project_id, history, work)
    with store.connection(write=True) as db:
        frozen, manual = _previous(db)
        previous = {r[0] for r in db.execute("SELECT cycle_id FROM memory_cycles WHERE visible")}
        # Source retention or a temporarily unavailable origin is not a user deletion.
        known = {("turn", str(r["id"])) for r in turns}
        known.update(("job", str(r["job_id"])) for r in control["engine_usage_records"])
        known.update(("activity", str(r["seq"])) for r in control["activity"])
        retained = {cid for cid, kind, ref in db.execute(
            "SELECT cycle_id,source_type,source_id FROM cycle_sources") if (kind, ref) not in known}
        active = set()
        updated = 0
        for chat, rows in events.items():
            for fact in _assemble(project_id, chat, rows, frozen, manual):
                active.add(fact["cycle_id"])
                updated += int(store.write_cycle(db, fact))
        # Ownership may have become ambiguous. Never return a stale inherited excerpt.
        for cid in previous - active - retained:
            db.execute("UPDATE memory_cycles SET visible=0,excerpt='' WHERE cycle_id=?", (cid,))
            db.execute("DELETE FROM cycle_sources WHERE cycle_id=?", (cid,))
            db.execute("DELETE FROM event_files WHERE cycle_id=?", (cid,))
            db.execute("DELETE FROM cycle_digests WHERE cycle_id=?", (cid,))
            store._index(db, cid)
    return {"project_id": project_id, "count": len(active), "updated": updated, "hidden": len(previous - active - retained)}
