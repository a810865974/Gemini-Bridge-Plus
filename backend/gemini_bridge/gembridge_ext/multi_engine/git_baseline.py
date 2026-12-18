"""Working-tree snapshots using isolated Git indexes, scoped to the selected project."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
from typing import Any

from .common import CREATE_NO_WINDOW, MAX_DIFF_CHARS, _utf8_env
from ..checkpoints import CheckpointStore, MAX_FILE_BYTES

_MAX_REPOS = 12
MAX_FLASH_DIFF_CHARS = 40_000
_Baselines = dict[Path, tuple[str, set[Path] | None]]


def _git_bytes(cwd: Path, args: list[str], *, env_extra=None, timeout=20.0, data=None):
    git_bin = shutil.which("git")
    if not git_bin:
        return 127, b"", "git not found"
    try:
        proc = subprocess.run(
            [git_bin, "--no-optional-locks", *args], cwd=cwd, input=data, capture_output=True,
            env=_utf8_env(env_extra), timeout=timeout,
            creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        return proc.returncode, proc.stdout, proc.stderr.decode("utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, b"", str(exc)


def _run_git(cwd: Path, args: list[str], **kwargs) -> tuple[int, str, str]:
    rc, out, err = _git_bytes(cwd, args, **kwargs)
    return rc, out.decode("utf-8", errors="replace"), err


def _repo_roots(root: Path, targets: list[Path]) -> list[Path]:
    if _run_git(root, ["rev-parse", "--show-toplevel"])[0] == 0:
        return [root]

    repos: dict[Path, None] = {}

    def consider(folder: Path) -> bool:
        marker = folder / ".git"
        if (folder.is_dir() and CheckpointStore._path_within_root(str(folder), root)
                and not CheckpointStore._is_reparse_or_symlink(marker)
                and (marker.is_dir() or marker.is_file())):
            repos[folder] = None
            return True
        return False

    for target in targets:
        if not target.is_relative_to(root) or not CheckpointStore._path_within_root(str(target), root):
            continue
        for folder in (target, *target.parents):
            if folder == root or consider(folder):
                break
        if len(repos) == _MAX_REPOS:
            return list(repos)
    try:
        children = sorted(root.iterdir())
    except OSError:
        return list(repos)
    for child in children:
        if child.name.startswith(".") or not child.is_dir():
            continue
        try:
            if getattr(child.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_HIDDEN:
                continue
        except OSError:
            continue
        consider(child)
        if len(repos) == _MAX_REPOS:
            break
    return list(repos)


def _capture_git_baseline(cwd: Path, base: str = "HEAD", exclude: Path | None = None) -> str | None:
    with tempfile.TemporaryDirectory(prefix="gbp_idx_") as tmp:
        env = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
        rc, _, _ = _run_git(cwd, ["read-tree", base], env_extra=env)
        # Only an unborn HEAD can start from an empty index.
        if rc and (base != "HEAD" or _run_git(cwd, ["rev-parse", "--verify", "HEAD"])[0] == 0):
            return None
        # Use an empty attribute source for this index only. Clean filters and
        # text/eol conversion would otherwise change the bytes used for undo.
        rc, empty, _ = _run_git(cwd, ["hash-object", "-t", "tree", "--stdin"], data=b"")
        if rc:
            return None
        env.update(GIT_ATTR_SOURCE=empty.strip(), GIT_ATTR_NOSYSTEM="1")
        args = ["-c", "core.autocrlf=false", "-c", f"core.attributesFile={os.devnull}",
                "add", "-A", "--", "."]
        if exclude and exclude.is_relative_to(cwd):
            args.append(":(exclude,literal)" + exclude.relative_to(cwd).as_posix())
        rc, _, _ = _run_git(cwd, args, env_extra=env)
        if rc:
            return None
        rc, tree, _ = _run_git(cwd, ["write-tree"], env_extra=env)
        return tree.strip() if not rc else None


def _capture_git_ignored_paths(cwd: Path) -> set[Path] | None:
    """Remember files Git may have omitted from the working-tree baseline."""
    rc, output, _ = _git_bytes(
        cwd, ["ls-files", "-z", "--cached", "--others", "--ignored", "--exclude-standard", "--", "."]
    )
    if rc != 0:
        return None
    return {Path(os.fsdecode(p)) for p in output.split(b"\0") if p}


def capture_baselines(root: Path, targets: list[Path], notes: list[str],
                      exclude: Path | None = None) -> _Baselines:
    baselines = {}
    for repo in _repo_roots(root, targets):
        if exclude and repo.is_relative_to(exclude):
            continue
        tree = _capture_git_baseline(repo, exclude=exclude)
        if tree:
            ignored = _capture_git_ignored_paths(repo)
            baselines[repo] = (tree, ignored)
            if ignored is None:
                notes.append(f"{repo.name}: 无法读取忽略清单，不自动回滚新增文件")
        else:
            notes.append(f"{repo.name}: Git 基线采集失败")
    return baselines


def _read_blob(repo: Path, tree: str, rel: str) -> bytes | None:
    # :./ resolves relative to cwd, including when the registered root is a subdirectory.
    spec = f"{tree}:./{rel}"
    rc, size, _ = _run_git(repo, ["cat-file", "-s", spec])
    if rc or not size.strip().isdigit() or int(size) > MAX_FILE_BYTES:
        return None
    rc, data, _ = _git_bytes(repo, ["cat-file", "blob", spec])
    return data if not rc and len(data) == int(size) else None


def _read_blobs_batch(repo: Path, tree: str, rels: list[str]) -> dict[str, bytes | None]:
    """Read multiple git blobs from ``tree`` via a single ``git cat-file --batch`` process."""
    if not rels:
        return {}
    if len(rels) == 1:
        rel = rels[0]
        return {rel: _read_blob(repo, tree, rel)}
    results: dict[str, bytes | None] = {rel: None for rel in rels}
    git_bin = shutil.which("git")
    if not git_bin:
        return results
    proc = None
    watchdog = None
    try:
        import threading
        kwargs: dict[str, Any] = {}
        if os.name == "nt":
            kwargs["creationflags"] = CREATE_NO_WINDOW
        proc = subprocess.Popen(
            [git_bin, "--no-optional-locks", "cat-file", "--batch"],
            cwd=str(repo),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=_utf8_env(),
            **kwargs,
        )
        assert proc.stdin is not None and proc.stdout is not None

        def _kill_on_timeout() -> None:
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass

        watchdog = threading.Timer(20.0, _kill_on_timeout)
        watchdog.daemon = True
        watchdog.start()
        payload = "".join(f"{tree}:./{rel}\n" for rel in rels).encode("utf-8")

        def _feed_stdin() -> None:
            try:
                assert proc is not None and proc.stdin is not None
                proc.stdin.write(payload)
            except OSError:
                pass
            finally:
                if proc is not None and proc.stdin is not None:
                    try:
                        proc.stdin.close()
                    except OSError:
                        pass

        feeder = threading.Thread(target=_feed_stdin, daemon=True)
        feeder.start()
        try:
            for rel in rels:
                header = proc.stdout.readline()
                if not header:
                    break
                line = header.rstrip(b"\r\n")
                parts = line.split(b" ")
                if len(parts) < 3 or not parts[2].isdigit():
                    continue
                obj_type = parts[1]
                size = int(parts[2])
                if size < 0:
                    continue
                if obj_type != b"blob" or size > MAX_FILE_BYTES:
                    rem = size + 1
                    while rem > 0:
                        chunk = proc.stdout.read(min(65536, rem))
                        if not chunk:
                            break
                        rem -= len(chunk)
                    continue
                data = proc.stdout.read(size)
                proc.stdout.read(1)  # trailing LF
                if len(data) == size:
                    results[rel] = data
        finally:
            if watchdog is not None:
                watchdog.cancel()
            try:
                proc.stdout.close()
            except OSError:
                pass
            feeder.join(timeout=5)
        proc.wait(timeout=15)
        return results
    except Exception:
        if watchdog is not None:
            watchdog.cancel()
        if proc is not None:
            try:
                proc.kill()
                proc.wait(timeout=2)
            except Exception:
                pass
        return {rel: _read_blob(repo, tree, rel) for rel in rels}


def _collect_numstat(repo: Path, args: list[str], paths: dict[str, dict[str, Any]], *,
                     renames: bool = False) -> None:
    rc, raw, _ = _git_bytes(repo, args)
    if rc:
        return
    parts = iter(raw.split(b"\0")[:-1])
    for record in parts:
        fields = record.split(b"\t", 2)
        if len(fields) != 3:
            continue
        added, deleted, name = fields
        if not name:
            # With -z, Git emits a rename as counts, then two NUL-delimited names.
            old_name = next(parts, b"")
            name = next(parts, b"")
            if os.fsdecode(old_name) not in paths or os.fsdecode(name) not in paths:
                continue
            paths[os.fsdecode(name)]["status"] = "R"
        elif renames:
            continue
        stats = paths.get(os.fsdecode(name))
        if stats is not None:
            stats.update(
                added=int(added) if added.isdigit() else None,
                deleted=int(deleted) if deleted.isdigit() else None,
            )


def collect_changes(root: Path, baselines: _Baselines, store: CheckpointStore | None,
                    notes: list[str]) -> tuple[dict[str, Any], list[tuple[Path, bytes | None]]]:
    """Compare once after verification. Use the same trees for display and rollback."""
    changed: list[str] = []
    preimages: list[tuple[Path, bytes | None]] = []
    summary = ""
    diff_for_flash = ""
    file_stats: dict[str, dict[str, Any]] = {}
    for repo, (tree, ignored) in baselines.items():
        if not CheckpointStore._path_within_root(str(repo), root):
            continue
        after = _capture_git_baseline(repo, tree, store.root if store else None)
        if not after:
            notes.append(f"{repo.name}: 无法采集任务后 Git 状态")
            continue
        if after == tree:
            continue
        args = ["diff-tree", "-r", "--relative", "--no-commit-id", "--no-renames", "--no-ext-diff"]
        scope = [tree, after, "--", "."]
        rc, raw, _ = _git_bytes(repo, [*args, "--raw", "-z", *scope])
        if rc:
            notes.append(f"{repo.name}: Git 变更清单读取失败")
            continue
        parts = iter(raw.split(b"\0")[:-1])
        excluded = []
        repo_stats: dict[str, dict[str, Any]] = {}
        pending_blobs: list[tuple[str, Path]] = []
        for meta in parts:
            name = next(parts)
            old, new, _, _, status = meta[1:].split()
            rel = os.fsdecode(name)
            path = repo / rel
            # A changed .gitignore can make a pre-existing private file appear
            # as an addition. Neither expose its bytes nor delete it on undo.
            if ((store and path.is_relative_to(store.root))
                    or (status == b"A" and ignored is not None and Path(rel) in ignored)):
                excluded.append(":(exclude,literal)" + rel)
                continue
            display_path = path.relative_to(root).as_posix()
            changed.append(display_path)
            stats = {"status": status.decode("ascii") if status in (b"A", b"D") else "M",
                     "added": None, "deleted": None}
            repo_stats[rel] = file_stats[display_path] = stats
            if not store or not store.can_snapshot(path, root):
                continue
            if status == b"A" and new.startswith(b"100"):
                if ignored is not None:
                    preimages.append((path, None))
            elif status in (b"M", b"D") and old.startswith(b"100"):
                pending_blobs.append((rel, path))
        if pending_blobs:
            blob_map = _read_blobs_batch(repo, tree, [rel for rel, _ in pending_blobs])
            for rel, path in pending_blobs:
                data = blob_map.get(rel)
                if data is not None:
                    preimages.append((path, data))
                else:
                    notes.append(f"{rel}: 原文件过大或读取失败，未自动补录")
        diff_scope = [*scope, *excluded]
        if repo_stats:
            _collect_numstat(repo, [*args, "--numstat", "-z", *diff_scope], repo_stats)
            statuses = {stats["status"] for stats in repo_stats.values()}
            if {"A", "D"} <= statuses:
                # Keep both paths for checkpoint rollback and mark the rename destination for display.
                _collect_numstat(repo, [*args, "--find-renames", "--numstat", "-z", *diff_scope],
                                 repo_stats, renames=True)
        if len(summary) <= MAX_DIFF_CHARS or len(diff_for_flash) < MAX_FLASH_DIFF_CHARS:
            prefix = "" if repo == root else repo.relative_to(root).as_posix() + "/"
            rc, patch, _ = _run_git(repo, [*args, "-p", "-U2", f"--src-prefix=a/{prefix}",
                                           f"--dst-prefix=b/{prefix}", *diff_scope])
            if not rc:
                if len(summary) <= MAX_DIFF_CHARS:
                    summary += patch[:MAX_DIFF_CHARS + 1]
                diff_for_flash += patch[:MAX_FLASH_DIFF_CHARS - len(diff_for_flash)]
            elif len(summary) <= MAX_DIFF_CHARS:
                notes.append(f"{repo.name}: Git 补丁摘要读取失败")
    truncated = len(summary) > MAX_DIFF_CHARS
    if truncated:
        summary = summary[:MAX_DIFF_CHARS] + "\n... [diff truncated]"
    return {
        "changedFiles": changed,
        "diffSummary": summary,
        "diffTruncated": truncated,
        "fileStats": file_stats,
        "diffForFlash": diff_for_flash,
    }, preimages


