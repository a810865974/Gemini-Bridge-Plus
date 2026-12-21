"""Incremental delta-archive builder and per-tab baseline tracker for Copilot Web."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from typing import Callable
import zipfile

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_DEFAULT_DELTA_TTL_S = 1200.0
_MAX_DELTA_FILES = 30
_MAX_DELTA_ZIP_BYTES = 10 * 1024 * 1024


def _sha1_file(path: Path) -> str:
    h = hashlib.sha1(usedforsecurity=False)
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _git_blob_hashes(root: Path, rel_paths: list[str]) -> dict[str, str]:
    """Compute Git-normalized blob hashes matching `git ls-files -s` (handles CRLF/autocrlf)."""
    if not rel_paths:
        return {}
    proc = subprocess.run(
        ["git", "hash-object", "--stdin-paths"],
        cwd=str(root),
        input=("\n".join(rel_paths) + "\n").encode("utf-8"),
        capture_output=True,
        check=False,
        timeout=15,
        creationflags=_CREATE_NO_WINDOW,
    )
    out: dict[str, str] = {}
    if proc.returncode == 0:
        lines = [ln.strip() for ln in proc.stdout.decode("ascii", errors="replace").splitlines() if ln.strip()]
        if len(lines) == len(rel_paths):
            for rel, oid in zip(rel_paths, lines, strict=True):
                out[rel] = f"git:{oid}"
            return out
    for rel in rel_paths:
        full = root / rel
        if full.is_file():
            try:
                out[rel] = f"sha1:{_sha1_file(full)}"
            except OSError:
                pass
    return out


def snapshot_repo_file_hashes(repo_root: str | Path) -> dict[str, str]:
    """Return {posix_rel_path: content_sig} for tracked + untracked non-ignored files."""
    root = Path(repo_root).resolve()
    hashes: dict[str, str] = {}
    ls_proc = subprocess.run(
        ["git", "ls-files", "-s", "-z"],
        cwd=str(root),
        capture_output=True,
        check=False,
        timeout=15,
        creationflags=_CREATE_NO_WINDOW,
    )
    if ls_proc.returncode != 0:
        raise RuntimeError(f"git ls-files failed for {root}")
    for rec in ls_proc.stdout.split(b"\x00"):
        if not rec or b"\t" not in rec:
            continue
        meta, raw_path = rec.split(b"\t", 1)
        parts = meta.decode("utf-8", errors="replace").split()
        if len(parts) < 2:
            continue
        rel = raw_path.decode("utf-8", errors="replace").replace("\\", "/")
        hashes[rel] = f"git:{parts[1]}"

    st_proc = subprocess.run(
        ["git", "status", "--porcelain=v1", "-z", "-uall"],
        cwd=str(root),
        capture_output=True,
        check=False,
        timeout=15,
        creationflags=_CREATE_NO_WINDOW,
    )
    if st_proc.returncode != 0:
        raise RuntimeError(f"git status failed for {root}")
    dirty_paths: list[str] = []
    entries = st_proc.stdout.split(b"\x00")
    idx = 0
    while idx < len(entries):
        raw = entries[idx]
        idx += 1
        if len(raw) < 4:
            continue
        xy = raw[:2].decode("ascii", errors="replace")
        rel = raw[3:].decode("utf-8", errors="replace").replace("\\", "/")
        if xy[0] in ("R", "C") or xy[1] in ("R", "C"):
            # In -z porcelain output, renames/copies emit the original path as the next NUL entry.
            if idx < len(entries):
                orig = entries[idx].decode("utf-8", errors="replace").replace("\\", "/")
                idx += 1
                if xy[0] == "R" or xy[1] == "R":
                    hashes.pop(orig, None)
        full = root / rel
        if "D" in xy or not full.is_file():
            hashes.pop(rel, None)
        else:
            dirty_paths.append(rel)
    if dirty_paths:
        hashes.update(_git_blob_hashes(root, dirty_paths))
    return hashes


def diff_repo_snapshots(
    prev_hashes: dict[str, str], cur_hashes: dict[str, str],
) -> tuple[list[str], list[str]]:
    changed = sorted(p for p, h in cur_hashes.items() if prev_hashes.get(p) != h)
    deleted = sorted(p for p in prev_hashes if p not in cur_hashes)
    return changed, deleted


def build_delta_archive_pdf(
    repo_root: str | Path,
    changed_files: list[str],
    deleted_files: list[str],
    *,
    output_path: str | Path | None = None,
) -> Path:
    """Pack only changed files + DELTA_MANIFEST.json into a ZIP embedded inside a 1-page PDF."""
    root = Path(repo_root).resolve()
    buf = io.BytesIO()
    manifest = {"changed": list(changed_files), "deleted": list(deleted_files)}
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("DELTA_MANIFEST.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        for rel in changed_files:
            full = (root / rel).resolve()
            if full.is_file() and full.is_relative_to(root):
                zf.write(full, arcname=rel)
    zip_bytes = buf.getvalue()
    if len(zip_bytes) > _MAX_DELTA_ZIP_BYTES:
        raise ValueError(f"Delta archive too large ({len(zip_bytes)} bytes)")

    import pymupdf

    if output_path is not None:
        out_pdf = Path(output_path)
    else:
        fd, tmp_name = tempfile.mkstemp(prefix=f"{root.name}-delta-", suffix=".pdf")
        try:
            os.close(fd)
        except OSError:
            pass
        out_pdf = Path(tmp_name)

    doc = pymupdf.open()
    try:
        page = doc.new_page()
        page.insert_text(
            (72, 72),
            f"{root.name} Incremental Delta Archive\n\n"
            f"Embedded ZIP: 'delta.zip' ({len(changed_files)} changed, {len(deleted_files)} deleted).\n"
            "Overlay changed files onto your existing extracted repo workspace and remove deleted files.",
            fontsize=11,
        )
        doc.embfile_add("delta.zip", zip_bytes, filename="delta.zip")
        doc.save(str(out_pdf))
    except Exception:
        out_pdf.unlink(missing_ok=True)
        raise
    finally:
        doc.close()
    return out_pdf


@dataclass
class ArchivePlan:
    mode: str  # "full" | "delta" | "noop"
    pdf_path: Path | None
    prompt_prefix: str
    hashes: dict[str, str] | None
    changed: list[str]
    deleted: list[str]


class CopilotArchiveTracker:
    """Track per-tab repo archive snapshots to enable fast incremental delta uploads."""

    def __init__(self, *, ttl_s: float = _DEFAULT_DELTA_TTL_S, max_delta_files: int = _MAX_DELTA_FILES) -> None:
        self._lock = threading.Lock()
        self._bases: dict[tuple[int, str, str], tuple[dict[str, str], float]] = {}
        self.ttl_s = ttl_s
        self.max_delta_files = max_delta_files

    def _key(self, port: int, tab_id: str, root: Path) -> tuple[int, str, str]:
        return (int(port), str(tab_id or ""), str(root.resolve()).lower())

    def invalidate(self, port: int, tab_id: str, root: Path) -> None:
        with self._lock:
            self._bases.pop(self._key(port, tab_id, root), None)

    def commit(self, port: int, tab_id: str, root: Path, hashes: dict[str, str] | None) -> None:
        if hashes is None:
            return
        with self._lock:
            self._bases[self._key(port, tab_id, root)] = (dict(hashes), time.monotonic())

    def prepare(
        self,
        port: int,
        tab_id: str,
        repo_root: str | Path,
        *,
        tab_created: bool,
        full_builder: Callable[..., Path],
    ) -> ArchivePlan:
        root = Path(repo_root).resolve()
        cur_hashes: dict[str, str] | None = None
        try:
            cur_hashes = snapshot_repo_file_hashes(root)
        except Exception:
            cur_hashes = None

        prev_hashes: dict[str, str] | None = None
        if not tab_created and cur_hashes is not None:
            with self._lock:
                rec = self._bases.get(self._key(port, tab_id, root))
                if rec is not None and (time.monotonic() - rec[1]) <= self.ttl_s:
                    prev_hashes = rec[0]

        if prev_hashes is not None and cur_hashes is not None:
            changed, deleted = diff_repo_snapshots(prev_hashes, cur_hashes)
            if not changed and not deleted:
                return ArchivePlan(
                    mode="noop",
                    pdf_path=None,
                    prompt_prefix="[增量复用提示] 仓库代码较上一轮无文件变动，请直接复用上一轮已解压的工作区目录。\n\n",
                    hashes=cur_hashes,
                    changed=[],
                    deleted=[],
                )
            if len(changed) <= self.max_delta_files:
                try:
                    delta_pdf = build_delta_archive_pdf(root, changed, deleted)
                    del_note = f"，并删除 {len(deleted)} 个已删文件（见 DELTA_MANIFEST.json）" if deleted else ""
                    prefix = (
                        f"[增量复用提示] 本轮仅上传 {len(changed)} 个变更文件的增量包（内嵌 delta.zip）"
                        f"{del_note}；请直接覆盖到上一轮已解压的仓库工作区目录后核验。"
                        "若容器已重建找不到基础目录，请在回复开头注明 [DELTA_BASE_MISSING]。\n\n"
                    )
                    return ArchivePlan(
                        mode="delta",
                        pdf_path=delta_pdf,
                        prompt_prefix=prefix,
                        hashes=cur_hashes,
                        changed=changed,
                        deleted=deleted,
                    )
                except Exception:
                    pass

        repo_name = root.name or "repo"
        fd, tmp_name = tempfile.mkstemp(prefix=f"{repo_name}-archive-", suffix=".pdf")
        try:
            os.close(fd)
        except OSError:
            pass
        out_pdf = Path(tmp_name)
        try:
            full_builder(root, output_path=out_pdf)
        except Exception:
            out_pdf.unlink(missing_ok=True)
            raise
        return ArchivePlan(
            mode="full",
            pdf_path=out_pdf,
            prompt_prefix="",
            hashes=cur_hashes,
            changed=[],
            deleted=[],
        )

    def finalize_turn(
        self, port: int, pending: tuple[str, Path, dict[str, str] | None] | None, *, status: str, text: str,
    ) -> None:
        if pending is None:
            return
        tab_id, root, hashes = pending
        if status == "ok" and "[DELTA_BASE_MISSING]" not in (text or ""):
            self.commit(port, tab_id, root, hashes)
        elif "[DELTA_BASE_MISSING]" in (text or ""):
            self.invalidate(port, tab_id, root)


_ARCHIVE_TRACKER = CopilotArchiveTracker()
