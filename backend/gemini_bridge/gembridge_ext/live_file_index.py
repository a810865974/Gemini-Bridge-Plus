"""Task-scoped working-tree observations shared by the HUD and write tools."""
from __future__ import annotations

import base64
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import stat
from threading import RLock, Timer
import time

from .multi_engine import live_file_diff as diff
from .multi_engine.git_baseline import _git_bytes

_lock = RLock()
_revision = 0
_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="live-files")
_jobs = {}
_groups = OrderedDict()
_host = OrderedDict()
_HOST_ACTIONS = {"apply_patch", "patch_project_files", "write_file", "write_project_files", "delete_file"}


def files_rev():
    with _lock:
        return _revision


def _bump():
    global _revision
    with _lock:
        _revision += 1
        return _revision


@dataclass
class _File:
    stamp: tuple | None = None
    editing: bool = False
    digest: bytes | None = None
    rev: int = 0
    stats: tuple | None = None
    file_status: str = ""
    saved_rev: int = 0


def _stamp(path):
    try:
        info = path.stat()
    except FileNotFoundError:
        return (False, 0, 0)
    if not stat.S_ISREG(info.st_mode):
        raise OSError("Not a regular file")
    return True, info.st_mtime_ns, info.st_size


def _dirty(root, baselines):
    paths = set()
    for repo in baselines:
        rc, output, _ = _git_bytes(repo, [
            "status", "--porcelain=v1", "-z",
            "--untracked-files=all", "--no-renames", "--", ".",
        ], timeout=8.0)
        if rc:
            continue
        # Porcelain v1 reports paths relative to the repository top level.
        rc, prefix, _ = _git_bytes(repo, ["rev-parse", "--show-prefix"], timeout=3.0)
        if rc:
            continue
        prefix = prefix.rstrip(b"\r\n")
        for record in output.split(b"\0"):
            if len(record) <= 3 or not record[3:].startswith(prefix):
                continue
            candidate = repo / os.fsdecode(record[3 + len(prefix):])
            if candidate.is_relative_to(root):
                paths.add(candidate)
    return paths


class TaskFileIndex:
    """One write scope. An editing hint is provisional until verified on disk."""

    def __init__(self, root, *, baselines=None, cache=None, job=None, exclude=None):
        self.root = Path(root).resolve()
        self.baselines = baselines or {}
        self.cache = cache if cache is not None else {}
        self.exclude = exclude
        self.job = job
        self._lock = RLock()
        self._files = {}
        self._closed = False
        self._timer = None
        self._discovering = self._again = False
        self._last_scan = 0.0
        self._last_discovery = 0.0
        self._initial = {}
        self._hashes = {}
        self._retry = {}
        self._loading = set()
        if job and job.get("jobId") and not job.get("readonly"):
            with _lock:
                _jobs[job["jobId"]] = self

    def _path(self, raw):
        pair = diff.resolve_safe_live_path(self.root, str(raw or ""))
        if pair and not (self.exclude and pair[0].is_relative_to(self.exclude)):
            return pair
        return None

    def track(self, paths, *, capture=False):
        with self._lock:
            if self._closed:
                return
            for raw in paths:
                pair = self._path(raw)
                if not pair:
                    continue
                path, rel = pair
                if rel in self._files:
                    continue
                f = self._files[rel] = _File()
                if capture or (not self.baselines and rel not in self.cache):
                    with suppress(OSError):
                        stamp = _stamp(path)
                        if rel not in self.cache and stamp[2] <= diff.MAX_LIVE_DIFF_BYTES:
                            raw = path.read_bytes() if stamp[0] else None
                            self.cache[rel] = diff.checkpoint_baseline(raw)
                            self._hashes[rel] = self._digest(raw)
                        f.stamp = stamp

    @staticmethod
    def _digest(raw):
        return hashlib.sha256(raw).digest() if raw is not None else b""

    def seed(self, path, raw):
        pair = self._path(path)
        if pair:
            with self._lock:
                rel = pair[1]
                self.cache[rel] = diff.checkpoint_baseline(raw)
                self._hashes[rel] = self._digest(raw)
                self._files.setdefault(rel, _File()).stamp = None

    def prepare(self, targets):
        self.track(targets, capture=True)
        for rel, f in list(self._files.items()):
            if f.stamp is None and rel in self._hashes:
                with suppress(OSError):
                    f.stamp = _stamp(self.root / rel)
        if self.baselines:
            for raw in _dirty(self.root, self.baselines):
                pair = self._path(raw)
                if pair:
                    with suppress(OSError):
                        self._initial[pair[0]] = _stamp(pair[0])

    def hint(self, path, state):
        pair = self._path(path)
        if not pair:
            return
        path, rel = pair
        with self._lock:
            if self._closed:
                return
            f = self._files.setdefault(rel, _File())
            editing = state == "editing"
            changed_editing = editing != f.editing
            if changed_editing:
                f.editing = editing
                if editing:
                    f.saved_rev = f.rev
                    f.rev = _bump()
            if not editing:
                prev_digest = f.digest
                saved_rev = f.saved_rev
                f.saved_rev = 0
                f.stamp = None
                self._retry.pop(rel, None)
                self._check(path, rel, f)
                if state == "failed" and saved_rev and f.digest == prev_digest and f.rev != saved_rev:
                    f.rev = saved_rev
                    self._publish()
                    changed_editing = False
            if changed_editing:
                self._publish()

    def _check(self, path, rel, f):
        try:
            stamp = _stamp(path)
            if f.stamp == stamp:
                return
            if path.resolve() != path or time.monotonic() < self._retry.get(rel, 0):
                return
            if stamp[2] > diff.MAX_LIVE_DIFF_BYTES:
                f.stamp = stamp
                return
            if rel not in self.cache and self.baselines:
                if rel not in self._loading:
                    self._loading.add(rel)
                    _workers.submit(self._load_baseline, path, rel)
                return
            raw = path.read_bytes() if stamp[0] else None
            if stamp != _stamp(path):
                return
            before, state, binary = diff._get_cached_baseline(
                self.root, rel, baseline_cache=self.cache, baselines=self.baselines,
            )
        except (OSError, RuntimeError):
            return
        if state == "unknown":
            self._retry[rel] = time.monotonic() + 10
            return
        self._retry.pop(rel, None)
        digest = self._digest(raw)
        if rel in self._hashes:
            unchanged = digest == self._hashes[rel]
        elif binary:
            f.stamp = stamp
            return
        else:
            unchanged = (raw is None and state == "missing") or (
                raw is not None and state == "present" and raw == before.encode("utf-8"))
        f.stamp = stamp
        new_digest = None if unchanged else digest
        new_status = "" if unchanged else (
            "created" if (state == "missing" and raw is not None)
            else "deleted" if (state == "present" and raw is None)
            else "modified"
        )
        if new_digest == f.digest and new_status == f.file_status:
            return
        f.digest, f.stats, f.file_status = new_digest, None, new_status
        f.rev = _bump()
        self._publish()
        after = diff._decode_text_bytes(raw or b"")
        if not unchanged and not binary and after is not None:
            _workers.submit(self._stats, f, f.rev, before, after)

    def _load_baseline(self, path, rel):
        try:
            baseline = diff.read_baseline_text(self.root, rel, baselines=self.baselines)
        except Exception:
            baseline = ("", "unknown", False)
        with self._lock:
            self._loading.discard(rel)
            if self._closed:
                return
            if baseline[1] == "unknown":
                self._retry[rel] = time.monotonic() + 10
                self._publish()
                return
            self.cache.setdefault(rel, baseline)
            f = self._files.get(rel)
            if f is not None:
                prev_rev = f.rev
                f.stamp = None
                self._check(path, rel, f)
                if f.rev == prev_rev:
                    self._publish()

    def _stats(self, f, rev, before, after):
        if max(len(before.splitlines()), len(after.splitlines())) > diff.MAX_LIVE_DIFF_LINES:
            return
        counts = diff.compute_line_stats(before, after)
        with self._lock:
            if not self._closed and f.rev == rev:
                f.stats = counts
                self._publish()

    def _publish(self):
        if self.job is not None:
            self.job["liveChangedFiles"] = self.snapshot()
            self.job["lastEventTs"] = time.time()
        _bump()

    def refresh(self, *, interval=0.0):
        with self._lock:
            now = time.monotonic()
            if self._closed or (interval and now - self._last_scan < interval):
                return
            self._last_scan = now
            for rel, f in self._files.items():
                self._check(self.root / rel, rel, f)

    def snapshot(self):
        with self._lock:
            result = []
            for rel, f in self._files.items():
                if f.editing or f.digest is not None or rel in self._loading:
                    item = dict(path=rel, state="editing" if f.editing else "edited", rev=f.rev)
                    if f.file_status:
                        item["fileStatus"] = f.file_status
                    if f.stats is not None:
                        item.update(added=f.stats[0], removed=f.stats[1])
                    result.append(item)
            return result

    def discover(self):
        """Coalesce command completions, including a trailing scan during an in-flight status."""
        with self._lock:
            if self._closed or not self.baselines or self._timer:
                return
            if self._discovering:
                self._again = True
                return
            delay = max(.15, self._last_discovery + 1.5 - time.monotonic())
            self._timer = Timer(delay, self._discover)
            self._timer.daemon = True
            self._timer.start()

    def _discover(self):
        with self._lock:
            self._timer = None
            if self._closed:
                return
            self._discovering = True
            self._last_discovery = time.monotonic()
        try:
            candidates = _dirty(self.root, self.baselines)
            for path, stamp in self._initial.items():
                with suppress(OSError):
                    if _stamp(path) == stamp:
                        candidates.discard(path)
                    else:
                        candidates.add(path)
            for raw in candidates:
                pair = self._path(raw)
                if self._closed:
                    return
                if not pair:
                    continue
                _, rel = pair
                # Keep Git I/O off the HUD request and out of the index lock.
                if rel not in self.cache:
                    baseline = diff.read_baseline_text(self.root, rel, baselines=self.baselines)
                    if baseline[1] == "unknown":
                        continue
                    self.cache.setdefault(rel, baseline)
                self.track([raw])
            self.refresh()
        finally:
            with self._lock:
                self._discovering = False
                if self._again:
                    self._again = False
                    self.discover()

    def close(self):
        with self._lock:
            self._closed = True
            if self._timer:
                self._timer.cancel()
            if self.job:
                with _lock:
                    _jobs.pop(self.job.get("jobId"), None)
                self.job = None


def _preimages(store, cid):
    for entry in (store.get_checkpoint_meta(cid) or {}).get("files", []):
        yield Path(entry["path"]), (base64.b64decode(entry["content_b64"]) if entry["existed"] else None)


def prepare_job(job, targets, store):
    index = TaskFileIndex(job["projectRoot"], baselines=job.get("_liveBaselines"),
                          cache=job.get("_liveBaselineCache"), job=job, exclude=store.root if store else None)
    try:
        if store and job.get("checkpointId"):
            with suppress(OSError, KeyError, ValueError):
                for path, raw in _preimages(store, job["checkpointId"]):
                    index.seed(path, raw)
        index.prepare(targets)
    except Exception:
        index.close()
        raise
    return index


def refresh_job(jid):
    with _lock:
        index = _jobs.get(jid)
    if index:
        index.refresh(interval=.4)
    return index


def host_begin(store, cid):
    """Publish intent only for paths actually captured by the checkpoint."""
    entries = {}
    for path, raw in _preimages(store, cid):
        index = TaskFileIndex(path.parent)
        index.seed(path, raw)
        index.hint(path, "editing")
        entries[path] = index
    with _lock:
        _host[cid] = entries
        while len(_host) > 64:
            _host.popitem(last=False)


def host_finish(cid, path=None, state="edited"):
    # Observability must never change commit/rollback semantics.
    if not cid:
        return
    with suppress(Exception):
        with _lock:
            entries = _host.get(cid, {})
        targets = entries.keys() if path is None else [Path(path).resolve()]
        for target in targets:
            if target in entries:
                entries[target].hint(target, state)
        _bump()


class _Group:
    def __init__(self, card, store):
        self.store = store
        self.ids = {s.get("jobId") or (s.get("jobRef") or {}).get("jobId") for s in card.get("steps", [])}
        self.ids.discard(None)
        self.active = bool(card.get("isActive"))
        self.cp_ids = set(card.get("checkpointIds") or [])
        self.allowed = {}
        self.chat, self.turn = card.get("chatId"), card.get("turnId")
        self.project = card.get("projectId")
        self.host = {}
        self._direct_revs = {}
        self.first = {}
        self.lock = RLock()
        self.last = time.monotonic()
        self.dir_stamp = None
        if self.active or any((s.get("jobStatus") or (s.get("jobRef") or {}).get("status")) == "running"
                              for s in card.get("steps", [])):
            self._add(card.get("checkpoints") or [])

    def _add(self, summaries):
        for cp in sorted(summaries, key=lambda c: (c.get("createdAt", ""), c["id"])):
            if cp.get("action") not in _HOST_ACTIONS:
                for entry in cp.get("files", []):
                    if isinstance(entry, dict) and entry.get("path"):
                        self.first.setdefault(Path(entry["path"]), cp["id"])
                continue
            cid = cp["id"]
            with _lock:
                direct = _host.get(cid, {})
            entries = []
            with suppress(OSError, ValueError, KeyError):
                entries = list(_preimages(self.store, cid))
            for path, raw in entries:
                with suppress(OSError, ValueError, KeyError):
                    if path.resolve() != path:
                        continue
                    first_id = self.first.setdefault(path, cid)
                    index = self.host.get(path, (None, None))[0]
                    if index is None and first_id != cid:
                        raw = dict(_preimages(self.store, first_id)).get(path, raw)
                    elif index is None:
                        index = direct.get(path)
                    if index is None:
                        index = TaskFileIndex(path.parent)
                        index.seed(path, raw)
                    self.host[path] = (index, direct.get(path))

    def _new_checkpoints(self):
        if not self.active or not self.chat or not self.turn:
            return False
        try:
            stamp = self.store.root.stat().st_mtime_ns
        except OSError:
            return False
        if self.dir_stamp == stamp:
            return False
        self.dir_stamp = stamp
        new = [c for c in self.store.list_checkpoints(limit=100, copy=False)
               if c["id"] not in self.cp_ids and c.get("chatId") == self.chat
               and c.get("turnId") == self.turn and c.get("action") in _HOST_ACTIONS
               and (not self.project or not c.get("project") or c["project"] == self.project)]
        self.cp_ids.update(c["id"] for c in new)
        self._add(new)
        return bool(new)

    def payload(self, jobs):
        with self.lock:
            self.last = time.monotonic()
            new = self._new_checkpoints()
            files = {}
            running = False
            for job in jobs:
                jid = job.get("jobId")
                if jid not in self.ids or job.get("status") != "running":
                    continue
                running = True
                with _lock:
                    index = _jobs.get(jid)
                items = index.snapshot() if index else job.get("liveChangedFiles") or []
                for item in items:
                    item = dict(item) if isinstance(item, dict) else {"path": item}
                    path = item.get("path")
                    if path:
                        key = index.root / path if index else Path(path)
                        files[key] = dict(item, jobId=jid)
            if self.active or running:
                for path, (index, direct) in self.host.items():
                    direct_items = direct.snapshot() if (direct and direct is not index) else []
                    direct_rev = direct_items[0]["rev"] if direct_items else 0
                    force_refresh = bool(direct and direct is not index and direct_rev != self._direct_revs.get(path))
                    if force_refresh:
                        self._direct_revs[path] = direct_rev
                    index.refresh(interval=0.0 if force_refresh else .4)
                    items = index.snapshot()
                    if any(i["state"] == "editing" for i in direct_items):
                        items = [dict(items[0] if items else {}, state="editing")]
                    earlier = files.get(path)
                    if items:
                        merged = dict(items[0], path=str(path))
                        if earlier and earlier.get("state") == "editing":
                            merged["state"] = "editing"
                        files[path] = merged
            self.allowed = {item["path"]: item.get("jobId") for item in files.values()}
            return dict(filesRev=files_rev(), liveChangedFiles=list(files.values()), filesActive=self.active or running,
                        filesNeedDetail=new)

    def file_diff(self, raw):
        with self.lock:
            if raw not in self.allowed:
                raise PermissionError("Path not in group live files")
            for path, (index, _) in self.host.items():
                if Path(raw) == path and path.resolve() == path:
                    return diff.build_live_file_diff(index.root, path.name, baseline_cache=index.cache)
            for jid in self.ids:
                if self.allowed[raw] != jid:
                    continue
                index = refresh_job(jid)
                if not index:
                    continue
                pair = index._path(raw)
                if pair and any(i["path"] == pair[1] for i in index.snapshot()):
                    return diff.build_live_file_diff(index.root, pair[1], baseline_cache=index.cache,
                                                     baselines=index.baselines)
        raise PermissionError("Path not in group live files")


def register_group(store, card):
    key = (store.root, card["id"])
    jobs = [s.get("jobRef") or dict(s, status=s.get("jobStatus")) for s in card.get("steps", [])]
    group = _Group(card, store)
    with _lock:
        previous = _groups.get(key)
        if previous and previous.active and group.active:
            for path, (_index, direct) in group.host.items():
                if path in previous.host and previous.cp_ids <= group.cp_ids:
                    group.host[path] = (previous.host[path][0], direct)
        _groups[key] = group
        _groups.move_to_end(key)
        while len(_groups) > 16:
            _groups.popitem(last=False)
    card.update(group.payload(jobs))


def get_group(directory, group_id):
    key = ((Path(directory) / "checkpoints").resolve(), group_id)
    with _lock:
        group = _groups.get(key)
        if group and time.monotonic() - group.last > 300:
            _groups.pop(key)
            return None
        return group
