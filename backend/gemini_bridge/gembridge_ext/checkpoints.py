"""Pre-mutation file snapshot and atomic rollback store (GemBridge-inspired)."""
from __future__ import annotations

import base64
import binascii
from copy import deepcopy
import difflib
import hashlib
import json
import os
from pathlib import Path
from stat import S_ISREG
import threading
import time
from typing import Any, Iterable
import uuid

from ..settings import state_dir
from . import config

MAX_CHECKPOINTS = 80
MAX_FILE_BYTES = 4 * 1024 * 1024  # 4 MiB per file snapshot
_LOCK = threading.Lock()


class CheckpointStore:
    """Lightweight pre-mutation snapshot store under <state_dir>/checkpoints/."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = (root if root is not None else state_dir() / "checkpoints").resolve()
        self._summary_lock = threading.Lock()
        self._summary_cache: dict[Path, tuple[tuple[int, int], dict[str, Any]]] = {}
        self._list_cache_sig: tuple[int, int] | None = None
        self._list_cache_items: list[dict[str, Any]] | None = None

    def _ensure_dir(self) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        return self.root

    @staticmethod
    def active_context() -> dict[str, str]:
        """Capture once, even when the checkpoint itself will only be created later."""
        try:
            from .gemini_chat_probe import get_active_gemini_chat

            chat = get_active_gemini_chat(busy=True) or {}
        except Exception:
            chat = {}
        return {key: str(chat.get(field) or "") for key, field in (
            ("chat_id", "chatId"), ("chat_title", "chatTitle"),
            ("turn_id", "turnId"), ("turn_prompt", "turnPrompt"),
        )}

    @staticmethod
    def _file_entry(path: Path, before: bytes | None) -> dict[str, Any]:
        return {
            "path": str(path), "existed": before is not None,
            "sha256": hashlib.sha256(before).hexdigest() if before is not None else None,
            "size": len(before or b""),
            "content_b64": base64.b64encode(before or b"").decode("ascii"),
        }

    def capture(
        self,
        paths: Iterable[Path | str],
        *,
        action: str = "edit",
        project: str = "",
        chat_id: str | None = None,
        chat_title: str | None = None,
        turn_id: str | None = None,
        turn_prompt: str | None = None,
    ) -> str | None:
        """Capture current contents of target files before mutation. Returns checkpoint ID."""
        files_meta: list[dict[str, Any]] = []
        seen: set[str] = set()
        for raw in paths:
            try:
                p = Path(raw).resolve()
            except OSError:
                continue
            key = str(p)
            if key in seen:
                continue
            seen.add(key)
            if p.is_file():
                try:
                    with p.open("rb") as source:
                        data = source.read(MAX_FILE_BYTES + 1)
                except OSError:
                    continue
                if len(data) > MAX_FILE_BYTES:
                    continue
                files_meta.append(self._file_entry(p, data))
            else:
                files_meta.append(self._file_entry(p, None))
        if not files_meta:
            return None

        context = dict(chat_id=chat_id, chat_title=chat_title, turn_id=turn_id, turn_prompt=turn_prompt)
        if all(value is None for value in context.values()):
            context = self.active_context()
        with _LOCK:
            return self._create_locked(files_meta, action=action, project=project, **context)

    def _save_locked(self, record: dict[str, Any]) -> None:
        target = self._ensure_dir() / f"{record['id']}.json"
        tmp = self.root / f".{uuid.uuid4().hex}.tmp"
        try:
            tmp.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, target)
            self._discard_summary(target)
        finally:
            tmp.unlink(missing_ok=True)

    def _create_locked(self, files_meta, *, action, project, chat_id=None, chat_title=None,
                       turn_id=None, turn_prompt=None, started_ts: float | None = None) -> str:
        # HUD matches the checkpoint to the original delegate's time window.
        ts = started_ts if started_ts is not None else time.time()
        cp_id = f"cp_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
        record: dict[str, Any] = {
            "id": cp_id,
            "createdAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts)),
            "ts": ts,
            "action": action,
            "project": project,
            "files": files_meta,
        }
        if chat_id:
            record["chatId"] = str(chat_id)
        if chat_title:
            record["chatTitle"] = str(chat_title)
        if turn_id:
            record["turnId"] = str(turn_id)
        if turn_prompt:
            record["turnPrompt"] = str(turn_prompt)
        self._save_locked(record)
        self._prune_locked(self.root)
        return cp_id

    def _prune_locked(self, d: Path) -> None:
        items = sorted(d.glob("cp_*.json"), key=lambda p: p.name)
        for old in items[:-MAX_CHECKPOINTS]:
            try:
                old.unlink(missing_ok=True)
                self._discard_summary(old)
            except OSError:
                pass

    def _load(self, cp_id: str) -> dict[str, Any]:
        if not cp_id or "/" in cp_id or "\\" in cp_id or ".." in cp_id:
            raise ValueError("Invalid checkpoint ID.")
        path = self.root / f"{cp_id}.json"
        if not path.is_file():
            raise FileNotFoundError(f"Checkpoint not found: {cp_id}")
        return json.loads(path.read_text(encoding="utf-8"))

    def get_checkpoint_meta(self, cp_id: str) -> dict[str, Any] | None:
        """Return raw checkpoint metadata without mutating disk, or None if missing/invalid."""
        try:
            return self._load(cp_id)
        except Exception:
            return None

    @staticmethod
    def _is_reparse_or_symlink(p: Path) -> bool:
        try:
            if p.is_symlink():
                return True
            is_junc = getattr(p, "is_junction", None)
            if callable(is_junc) and is_junc():
                return True
            st = os.lstat(p)
            if config.is_name_surrogate_reparse_stat(st):
                return True
        except FileNotFoundError:
            return False
        except OSError:
            return True
        return False

    @classmethod
    def _path_within_root(cls, path_str: str, root: Path) -> bool:
        try:
            if not path_str:
                return False
            resolved_root = root.resolve()
            raw_root = Path(os.path.normpath(os.path.abspath(str(root))))
            raw_abs = Path(os.path.normpath(os.path.abspath(path_str)))
            if raw_abs.is_relative_to(resolved_root):
                base_root = resolved_root
            elif raw_abs.is_relative_to(raw_root):
                base_root = raw_root
            else:
                return False
            cur = base_root
            for part in raw_abs.relative_to(base_root).parts:
                cur = cur / part
                if cls._is_reparse_or_symlink(cur):
                    return False
            resolved_path = raw_abs.resolve()
            return resolved_path.is_relative_to(resolved_root)
        except Exception:
            return False

    @classmethod
    def _validate_target_paths(
        cls,
        paths: Iterable[str],
        *,
        allowed_root: Path | None = None,
        allowed_roots: Iterable[Path] | None = None,
    ) -> None:
        roots: list[Path] = []
        if allowed_root is not None:
            roots.append(allowed_root)
        if allowed_roots is not None:
            roots.extend(allowed_roots)
        if not roots:
            return
        for fpath in paths:
            if not fpath or not any(cls._path_within_root(fpath, r) for r in roots):
                raise PermissionError(
                    f"拒绝跨项目恢复快照：目标文件 {fpath!r} 超出当前项目根目录范围或包含重解析点。"
                )

    @staticmethod
    def _prepare_restore_plan(
        entries: Iterable[tuple[str, dict[str, Any]]],
    ) -> list[tuple[str, bool, bytes]]:
        plan: list[tuple[str, bool, bytes]] = []
        for path_str, f in entries:
            existed = bool(f.get("existed"))
            if existed:
                raw_b64 = f.get("content_b64")
                if raw_b64:
                    if not isinstance(raw_b64, str):
                        raise ValueError(f"快照内容格式无效（{path_str}）")
                    try:
                        data = base64.b64decode(raw_b64, validate=True)
                    except (binascii.Error, ValueError, TypeError) as exc:
                        raise ValueError(f"快照内容 Base64 解码失败（{path_str}）: {exc}") from exc
                else:
                    data = b""
                plan.append((path_str, True, data))
            else:
                plan.append((path_str, False, b""))
        return plan

    def _uncovered_undo_paths(self, undo_cp_id: str, expected_paths: Iterable[str]) -> list[str]:
        try:
            undo_rec = self._load(undo_cp_id)
        except Exception:
            return list(expected_paths)
        captured: set[str] = set()
        for f in undo_rec.get("files", []):
            p = str(f.get("path") or "")
            if p:
                try:
                    captured.add(os.path.normcase(str(Path(p).resolve())))
                except OSError:
                    captured.add(os.path.normcase(p))
        missing: list[str] = []
        for raw_p in expected_paths:
            try:
                norm_p = os.path.normcase(str(Path(raw_p).resolve()))
            except OSError:
                norm_p = os.path.normcase(raw_p)
            if norm_p not in captured:
                missing.append(raw_p)
        return missing

    def _discard_summary(self, path: Path) -> None:
        with self._summary_lock:
            self._summary_cache.pop(path, None)
            self._list_cache_sig = None
            self._list_cache_items = None

    def _checkpoint_summary(self, path: Path) -> dict[str, Any]:
        with self._summary_lock:
            stat = path.lstat()
            # A link can change its target without changing its own metadata.
            cacheable = S_ISREG(stat.st_mode) and not config.is_name_surrogate_reparse_stat(stat)
            stamp = (stat.st_mtime_ns, stat.st_size)
            cached = self._summary_cache.get(path)
            if cacheable and cached is not None and cached[0] == stamp:
                return cached[1]
            self._summary_cache.pop(path, None)
            rec = json.loads(path.read_text(encoding="utf-8"))
            files = rec.get("files", [])
            summary = {
                "id": rec["id"],
                "createdAt": rec.get("createdAt", ""),
                "action": rec.get("action", "edit"),
                "project": rec.get("project", ""),
                **{key: rec[key] for key in ("chatId", "chatTitle", "turnId", "turnPrompt") if rec.get(key)},
                "fileCount": len(files),
                "files": [
                    {"path": f["path"], "existed": bool(f.get("existed", True)), "size": int(f.get("size", 0))}
                    for f in files
                ],
            }
            if cacheable:
                self._summary_cache[path] = (stamp, summary)
            return summary

    def list_checkpoints(
        self,
        *,
        limit: int = 30,
        project: str | None = None,
        allowed_root: Path | None = None,
        copy: bool = True,
    ) -> list[dict[str, Any]]:
        """List checkpoint summaries; pass copy=False only for read-only callers that do not mutate entries."""
        cap = max(1, min(limit, MAX_CHECKPOINTS))
        try:
            dir_mtime_ns = int(self.root.stat().st_mtime_ns)
            cp_entries: list[tuple[str, int, int]] = []
            for e in os.scandir(self.root):
                if e.name.startswith("cp_") and e.name.endswith(".json"):
                    st = e.stat(follow_symlinks=False)
                    cp_entries.append((e.name, int(st.st_mtime_ns), int(st.st_size)))
            cp_entries.sort(key=lambda item: item[0], reverse=True)
        except OSError:
            with self._summary_lock:
                self._summary_cache.clear()
                self._list_cache_sig = None
                self._list_cache_items = None
            return []
        dir_sig = (dir_mtime_ns, tuple(cp_entries[:MAX_CHECKPOINTS]))
        with self._summary_lock:
            cached = self._list_cache_items if self._list_cache_sig == dir_sig else None
        if cached is None:
            files = [self.root / name for name, _, _ in cp_entries]
            with self._summary_lock:
                for stale in self._summary_cache.keys() - set(files):
                    del self._summary_cache[stale]
            built: list[dict[str, Any]] = []
            for p in files[:MAX_CHECKPOINTS]:
                try:
                    built.append(self._checkpoint_summary(p))
                except Exception:
                    continue
            with self._summary_lock:
                self._list_cache_sig = dir_sig
                self._list_cache_items = built
            cached = built
        if allowed_root is None and not project:
            sliced = cached[:cap]
            return [deepcopy(s) for s in sliced] if copy else list(sliced)
        out: list[dict[str, Any]] = []
        for summary in cached:
            if len(out) >= cap:
                break
            if allowed_root is not None:
                rec_files = summary["files"]
                if not rec_files or not all(
                    self._path_within_root(str(f.get("path") or ""), allowed_root) for f in rec_files
                ):
                    continue
            elif project and str(summary["project"] or "").strip() != project:
                continue
            out.append(deepcopy(summary) if copy else summary)
        return out

    def delete_checkpoints(self, cp_ids: Iterable[str]) -> int:
        """Delete snapshot JSON files by ID (never touches project source files)."""
        removed = 0
        with _LOCK:
            for raw_id in cp_ids:
                cid = str(raw_id or "").strip()
                if not cid or "/" in cid or "\\" in cid or ".." in cid:
                    continue
                target = self.root / f"{cid}.json"
                try:
                    if target.is_file():
                        target.unlink()
                        removed += 1
                    self._discard_summary(target)
                except OSError:
                    continue
        return removed

    def diff_checkpoint(self, cp_id: str, *, max_chars: int = 32_000) -> dict[str, Any]:
        rec = self._load(cp_id)
        chunks: list[str] = []
        for f in rec.get("files", []):
            p = Path(f["path"])
            before_bytes = base64.b64decode(f["content_b64"]) if f.get("existed") and f.get("content_b64") else b""
            after_bytes = p.read_bytes() if p.is_file() else b""
            before_text = before_bytes.decode("utf-8", "replace").splitlines(keepends=True)
            after_text = after_bytes.decode("utf-8", "replace").splitlines(keepends=True)
            diff_lines = list(difflib.unified_diff(
                before_text,
                after_text,
                fromfile=f"snapshot/{p.name}",
                tofile=f"current/{p.name}",
                n=3,
            ))
            if diff_lines:
                chunks.append("".join(diff_lines))
        diff_text = "\n".join(chunks)
        return {
            "id": rec["id"],
            "createdAt": rec.get("createdAt", ""),
            "action": rec.get("action", "edit"),
            "project": rec.get("project", ""),
            "diff": diff_text[:max_chars],
            "truncated": len(diff_text) > max_chars,
            "changed": bool(diff_text),
        }

    def record_after_edit(
        self,
        cp_id: str | None,
        *,
        extra_new_paths: Iterable[Path | str] | None = None,
        prune_unchanged: bool = False,
    ) -> None:
        """Finalize post-edit hashes and optionally keep only changed files."""
        if not cp_id:
            return
        extras = []
        for raw in extra_new_paths or ():
            try:
                p = Path(raw)
                if not self._is_reparse_or_symlink(p):
                    extras.append(self._file_entry(p.resolve(), None))
            except (OSError, RuntimeError):
                continue
        self._finalize(cp_id, extras, prune_unchanged=prune_unchanged)

    def finish_delegate(
        self, cp_id: str | None, changes: Iterable[tuple[Path, bytes | None]], *,
        project_root: Path, project: str, action: str, context: dict[str, str],
        started_ts: float | None = None,
    ) -> str | None:
        """Merge Git preimages into the original checkpoint, or publish a new one atomically."""
        extras = []
        for path, before in changes:
            if before is not None and len(before) > MAX_FILE_BYTES:
                continue
            if self.can_snapshot(path, project_root):
                extras.append(self._file_entry(path, before))
        return self._finalize(cp_id, extras, prune_unchanged=True, project_root=project_root,
                              action=action, project=project, context=context, started_ts=started_ts)

    def can_snapshot(self, path: Path, project_root: Path) -> bool:
        return (self._path_within_root(str(path), project_root)
                and not path.resolve().is_relative_to(self.root))

    def _finalize(
        self, cp_id: str | None, extras: list[dict[str, Any]], *, prune_unchanged: bool,
        project_root: Path | None = None, project: str = "", action: str = "",
        context: dict[str, str] | None = None,
        started_ts: float | None = None,
    ) -> str | None:
        with _LOCK:
            try:
                rec = self._load(cp_id) if cp_id else None
            except (ValueError, OSError):
                if project_root is not None:
                    raise
                return None
            original = rec["files"] if rec else []
            # Explicit pre-edit bytes take precedence, even when pruned as unchanged.
            entries = {Path(f["path"]): f for f in original}
            original_paths = set(entries)
            for entry in extras:
                entries.setdefault(Path(entry["path"]), entry)
            files = []
            for p, f in entries.items():
                try:
                    if project_root is not None and not self.can_snapshot(p, project_root):
                        continue
                    if p.is_file():
                        with p.open("rb") as source:
                            after_hash = hashlib.file_digest(source, "sha256").hexdigest()
                    elif p.exists() or (not f["existed"] and p not in original_paths):
                        continue
                    else:
                        after_hash = None
                except OSError:
                    if p in original_paths:
                        files.append(f)
                    continue
                if prune_unchanged and after_hash == f.get("sha256"):
                    continue
                files.append({**f, "after_sha256": after_hash})
            if rec is None:
                if not files:
                    return None
                return self._create_locked(files, action=action, project=project,
                                           started_ts=started_ts, **(context or {}))
            if files != original:
                rec["files"] = files
                self._save_locked(rec)
            return cp_id

    def restore_checkpoint(
        self,
        cp_id: str,
        *,
        force: bool = False,
        allowed_root: Path | None = None,
        allowed_roots: Iterable[Path] | None = None,
    ) -> dict[str, Any]:
        rec = self._load(cp_id)
        files = rec.get("files", [])
        all_paths = [str(f.get("path") or "") for f in files]
        self._validate_target_paths(all_paths, allowed_root=allowed_root, allowed_roots=allowed_roots)
        try:
            restore_plan = self._prepare_restore_plan(
                [(str(f.get("path") or ""), f) for f in files]
            )
        except ValueError as exc:
            return {
                "id": rec["id"],
                "ok": False,
                "error": f"{exc}，已中止恢复（未修改任何文件）。",
                "restored": [],
                "removed": [],
                "errors": [],
            }
        if not force:
            conflicted: list[str] = []
            for f in files:
                if "after_sha256" not in f:
                    continue
                expected_after = f.get("after_sha256")
                p = Path(f["path"])
                cur_hash = hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None
                if cur_hash != expected_after:
                    conflicted.append(str(p))
            if conflicted:
                return {
                    "id": rec["id"],
                    "ok": False,
                    "conflict": True,
                    "conflicted_files": conflicted,
                    "restored": [],
                    "removed": [],
                    "errors": [],
                    "message": "检测到文件在快照后被外部修改；如需强制回滚请传 force=true（回滚前会自动生成防悔快照）。",
                }

        # Always capture a pre-restore safety checkpoint before mutating disk files.
        undo_cp_id: str | None = None
        if rec.get("action") != "pre-restore" and all_paths:
            try:
                undo_cp_id = self.capture(
                    all_paths,
                    action="pre-restore",
                    project=str(rec.get("project") or ""),
                )
            except Exception as exc:
                return {
                    "id": rec["id"],
                    "ok": False,
                    "error": f"创建回滚前防悔快照失败，已中止恢复（未修改任何文件）: {exc}",
                    "restored": [],
                    "removed": [],
                    "errors": [],
                }
            if not undo_cp_id:
                return {
                    "id": rec["id"],
                    "ok": False,
                    "error": "未能持久化回滚前防悔快照，已中止恢复（未修改任何文件）。",
                    "restored": [],
                    "removed": [],
                    "errors": [],
                }
            uncovered = self._uncovered_undo_paths(undo_cp_id, all_paths)
            if uncovered:
                self.delete_checkpoints([undo_cp_id])
                return {
                    "id": rec["id"],
                    "ok": False,
                    "error": f"回滚前防悔快照未完整覆盖所有目标文件（可能超过 4 MiB 或不可读），已中止恢复: {', '.join(uncovered)}",
                    "uncovered_files": uncovered,
                    "restored": [],
                    "removed": [],
                    "errors": [],
                }

        restored: list[str] = []
        removed: list[str] = []
        errors: list[dict[str, str]] = []
        residual_files: list[str] = []
        rollback_journal: list[tuple[Path, bool, bytes]] = []
        with _LOCK:
            for path_str, existed, data in restore_plan:
                p = Path(path_str)
                try:
                    prev_existed = p.is_file()
                    prev_bytes = p.read_bytes() if prev_existed else b""
                    if existed:
                        p.parent.mkdir(parents=True, exist_ok=True)
                        tmp = p.parent / f".{p.name}.gb_restore_{uuid.uuid4().hex[:6]}.tmp"
                        tmp.write_bytes(data)
                        os.replace(tmp, p)
                        rollback_journal.append((p, prev_existed, prev_bytes))
                        restored.append(str(p))
                    else:
                        if prev_existed:
                            p.unlink()
                            rollback_journal.append((p, True, prev_bytes))
                            removed.append(str(p))
                except Exception as exc:
                    errors.append({"path": str(p), "error": str(exc)})
                    for rb_path, rb_existed, rb_bytes in reversed(rollback_journal):
                        try:
                            if rb_existed:
                                rb_path.parent.mkdir(parents=True, exist_ok=True)
                                rb_tmp = rb_path.parent / f".{rb_path.name}.gb_rb_{uuid.uuid4().hex[:6]}.tmp"
                                rb_tmp.write_bytes(rb_bytes)
                                os.replace(rb_tmp, rb_path)
                            elif rb_path.is_file():
                                rb_path.unlink()
                        except OSError as rb_exc:
                            residual_files.append(f"{rb_path}: {rb_exc}")
                    restored.clear()
                    removed.clear()
                    break
        out: dict[str, Any] = {
            "id": rec["id"],
            "ok": not errors,
            "undo_checkpoint_id": undo_cp_id,
            "restored": restored,
            "removed": removed,
            "errors": errors,
        }
        if residual_files:
            out["residual_files"] = residual_files
        return out

    def diff_checkpoints_batch(self, cp_ids: list[str], *, max_chars_per_file: int = 24_000) -> dict[str, Any]:
        """Compute per-file diffs from the earliest pre-task snapshot to current disk."""
        records: list[dict[str, Any]] = []
        for cid in cp_ids:
            try:
                records.append(self._load(cid))
            except Exception:
                continue
        records.sort(key=lambda r: str(r.get("createdAt") or ""))
        earliest_by_path: dict[str, dict[str, Any]] = {}
        for rec in records:
            for f in rec.get("files", []):
                p = str(f.get("path") or "")
                if p and p not in earliest_by_path:
                    earliest_by_path[p] = f

        diffs: list[dict[str, Any]] = []
        for path_str, f in earliest_by_path.items():
            p = Path(path_str)
            existed_before = bool(f.get("existed", True))
            exists_now = p.is_file()
            before_bytes = base64.b64decode(f["content_b64"]) if existed_before and f.get("content_b64") else b""
            after_bytes = p.read_bytes() if exists_now else b""
            if existed_before == exists_now and before_bytes == after_bytes:
                continue
            before_text = before_bytes.decode("utf-8", "replace").splitlines(keepends=True)
            after_text = after_bytes.decode("utf-8", "replace").splitlines(keepends=True)
            diff_lines = list(difflib.unified_diff(
                before_text,
                after_text,
                fromfile=f"before/{p.name}",
                tofile=f"current/{p.name}",
                n=3,
            ))
            status = "added" if (not existed_before and exists_now) else "deleted" if (existed_before and not exists_now) else "modified"
            diff_str = "".join(diff_lines)
            diffs.append({
                "path": path_str,
                "name": p.name,
                "status": status,
                "diff": diff_str[:max_chars_per_file],
                "truncated": len(diff_str) > max_chars_per_file,
            })
        return {"checkpointIds": [r["id"] for r in records], "diffs": diffs, "changed": bool(diffs)}

    def restore_checkpoints_batch(
        self,
        cp_ids: list[str],
        *,
        force: bool = False,
        allowed_root: Path | None = None,
        allowed_roots: Iterable[Path] | None = None,
    ) -> dict[str, Any]:
        """Atomically restore all files across a task's checkpoints to their pre-task state."""
        records: list[dict[str, Any]] = []
        missing: list[str] = []
        for cid in cp_ids:
            try:
                records.append(self._load(cid))
            except Exception:
                missing.append(str(cid))
        if missing:
            return {
                "ok": False,
                "error": f"批次中存在缺失或无效的快照，已中止恢复: {', '.join(missing)}",
                "missing": missing,
            }
        if not records:
            return {"ok": False, "error": "No valid checkpoints found for this task."}
        records.sort(key=lambda r: (float(r.get("ts") or 0.0), str(r.get("id") or "")))

        earliest_by_path: dict[str, dict[str, Any]] = {}
        latest_by_path: dict[str, dict[str, Any]] = {}
        for rec in records:
            for f in rec.get("files", []):
                p = str(f.get("path") or "")
                if not p:
                    continue
                if p not in earliest_by_path:
                    earliest_by_path[p] = f
                latest_by_path[p] = f

        all_paths = list(earliest_by_path.keys())
        self._validate_target_paths(all_paths, allowed_root=allowed_root, allowed_roots=allowed_roots)
        try:
            restore_plan = self._prepare_restore_plan(earliest_by_path.items())
        except ValueError as exc:
            return {
                "ok": False,
                "error": f"{exc}，已中止批量恢复（未修改任何文件）。",
                "restored": [],
                "removed": [],
                "restored_count": 0,
                "errors": [],
            }

        if not force:
            conflicts: list[dict[str, str]] = []
            for path_str, latest_f in latest_by_path.items():
                if "after_sha256" not in latest_f:
                    continue
                expected_after = latest_f.get("after_sha256")
                p = Path(path_str)
                cur_hash = hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None
                if cur_hash != expected_after:
                    conflicts.append({"path": path_str})
            if conflicts:
                return {
                    "ok": False,
                    "conflict": True,
                    "conflicts": conflicts,
                    "conflicted_files": [c["path"] for c in conflicts],
                    "restored": [],
                    "removed": [],
                    "restored_count": 0,
                    "errors": [],
                    "message": "检测到部分文件在任务后被外部修改；如需强制回滚请确认覆盖（回滚前会自动生成防悔快照）。",
                }

        project = str(records[-1].get("project") or "")
        is_undo_only = all(r.get("action") == "pre-restore" for r in records)
        undo_cp_id: str | None = None
        if not is_undo_only and all_paths:
            try:
                undo_cp_id = self.capture(all_paths, action="pre-restore", project=project)
            except Exception as exc:
                return {
                    "ok": False,
                    "error": f"创建回滚前防悔快照失败，已中止批量恢复: {exc}",
                    "restored": [],
                    "removed": [],
                    "restored_count": 0,
                    "errors": [],
                }
            if not undo_cp_id:
                return {
                    "ok": False,
                    "error": "未能持久化回滚前防悔快照，已中止批量恢复。",
                    "restored": [],
                    "removed": [],
                    "restored_count": 0,
                    "errors": [],
                }
            uncovered = self._uncovered_undo_paths(undo_cp_id, all_paths)
            if uncovered:
                self.delete_checkpoints([undo_cp_id])
                return {
                    "ok": False,
                    "error": f"回滚前防悔快照未完整覆盖所有目标文件（可能超过 4 MiB 或不可读），已中止批量恢复: {', '.join(uncovered)}",
                    "uncovered_files": uncovered,
                    "restored": [],
                    "removed": [],
                    "restored_count": 0,
                    "errors": [],
                }

        restored: list[str] = []
        removed: list[str] = []
        errors: list[dict[str, str]] = []
        residual_files: list[str] = []
        rollback_journal: list[tuple[Path, bool, bytes]] = []
        with _LOCK:
            for path_str, existed, data in restore_plan:
                p = Path(path_str)
                try:
                    prev_existed = p.is_file()
                    prev_bytes = p.read_bytes() if prev_existed else b""
                    if existed:
                        p.parent.mkdir(parents=True, exist_ok=True)
                        tmp = p.parent / f".{p.name}.gb_restore_{uuid.uuid4().hex[:6]}.tmp"
                        tmp.write_bytes(data)
                        os.replace(tmp, p)
                        rollback_journal.append((p, prev_existed, prev_bytes))
                        restored.append(path_str)
                    else:
                        if prev_existed:
                            p.unlink()
                            rollback_journal.append((p, True, prev_bytes))
                            removed.append(path_str)
                except Exception as exc:
                    errors.append({"path": path_str, "error": str(exc)})
                    # Roll back previously mutated files in this batch to preserve atomicity
                    for rb_path, rb_existed, rb_bytes in reversed(rollback_journal):
                        try:
                            if rb_existed:
                                rb_path.parent.mkdir(parents=True, exist_ok=True)
                                rb_tmp = rb_path.parent / f".{rb_path.name}.gb_rb_{uuid.uuid4().hex[:6]}.tmp"
                                rb_tmp.write_bytes(rb_bytes)
                                os.replace(rb_tmp, rb_path)
                            elif rb_path.is_file():
                                rb_path.unlink()
                        except OSError as rb_exc:
                            residual_files.append(f"{rb_path}: {rb_exc}")
                    restored.clear()
                    removed.clear()
                    break
        out_batch: dict[str, Any] = {
            "ok": not errors,
            "undo_checkpoint_id": undo_cp_id,
            "restored": restored,
            "removed": removed,
            "restored_count": len(restored) + len(removed),
            "errors": errors,
        }
        if residual_files:
            out_batch["residual_files"] = residual_files
        return out_batch


def record_before_edit(
    paths: Iterable[Path | str],
    *,
    action: str = "edit",
    project: str = "",
    directory: Path | None = None,
) -> str | None:
    """Best-effort pre-mutation hook safe to call from project_edit.py."""
    try:
        root = (directory / "checkpoints") if directory is not None else None
        return CheckpointStore(root).capture(paths, action=action, project=project)
    except Exception:
        return None
