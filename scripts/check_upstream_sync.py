"""Read-only upstream & reference sync checker based on docs/upstream_manifest.json.

Strictly compares each entry's `synced_commit..origin/<default_branch>` instead of the
local reference clone's HEAD, preventing silent version skips when reference clones are
pulled ahead of what Gemini-Bridge-Plus actually audited or merged.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = REPO_ROOT / "docs" / "upstream_manifest.json"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _run_git(repo_dir: Path, args: list[str], *, timeout: int = 30) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_dir), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=_NO_WINDOW,
    )


def _resolve_known_commits(repo_dir: Path, items: list[dict[str, Any]]) -> set[str]:
    resolved: set[str] = set()
    for item in items:
        sha = str(item.get("commit") or "").strip()
        if not sha:
            continue
        proc = _run_git(repo_dir, ["rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}"])
        if proc.returncode == 0 and proc.stdout.strip():
            resolved.add(proc.stdout.strip().lower())
    return resolved


def inspect_entry(entry: dict[str, Any], *, fetch: bool = True) -> dict[str, Any]:
    name = str(entry.get("name") or "")
    role = str(entry.get("role") or "reference")
    local_path = Path(str(entry.get("local_path") or ""))
    synced_commit = str(entry.get("synced_commit") or "").strip()
    default_branch = str(entry.get("default_branch") or "main").strip()
    result: dict[str, Any] = {
        "name": name,
        "role": role,
        "synced_version": str(entry.get("synced_version") or ""),
        "synced_commit": synced_commit,
        "local_path": str(local_path),
        "status": "ok",
        "error": "",
        "remote_head": "",
        "total_new": 0,
        "unaudited_count": 0,
        "known_adopted": 0,
        "known_rejected": 0,
        "unaudited_commits": [],
    }
    if not local_path.is_dir() or not (local_path / ".git").exists():
        result["status"] = "missing_clone"
        result["error"] = f"Local git clone not found: {local_path}"
        return result

    if fetch:
        fetched = _run_git(local_path, ["fetch", "--all", "--prune", "--quiet"])
        if fetched.returncode != 0:
            result["status"] = "fetch_error"
            result["error"] = (fetched.stderr or fetched.stdout).strip()[:240]
            return result

    target = f"origin/{default_branch}"
    if _run_git(local_path, ["rev-parse", "--verify", target]).returncode != 0:
        target = "origin/HEAD"
        if _run_git(local_path, ["rev-parse", "--verify", target]).returncode != 0:
            result["status"] = "missing_remote_ref"
            result["error"] = f"Cannot resolve origin/{default_branch} or origin/HEAD"
            return result

    remote_head = _run_git(local_path, ["log", "-1", "--format=%h %cs %s", target]).stdout.strip()
    result["remote_head"] = remote_head

    if not synced_commit or _run_git(local_path, ["cat-file", "-e", f"{synced_commit}^{{commit}}"]).returncode != 0:
        result["status"] = "invalid_synced_commit"
        result["error"] = f"synced_commit not found in repo: {synced_commit!r}"
        return result

    anc = _run_git(local_path, ["merge-base", "--is-ancestor", synced_commit, target])
    if anc.returncode != 0:
        result["status"] = "diverged_history"
        result["error"] = f"synced_commit {synced_commit} is not an ancestor of {target} (upstream force-pushed/rebased)"
        return result

    log_proc = _run_git(local_path, ["log", "--format=%H\t%cs\t%s", f"{synced_commit}..{target}"])
    if log_proc.returncode != 0:
        result["status"] = "git_log_error"
        result["error"] = log_proc.stderr.strip()[:240]
        return result

    adopted_shas = _resolve_known_commits(local_path, entry.get("adopted") or [])
    rejected_shas = _resolve_known_commits(local_path, entry.get("rejected") or [])

    lines = [ln for ln in log_proc.stdout.splitlines() if ln.strip()]
    result["total_new"] = len(lines)
    unaudited: list[dict[str, str]] = []
    for ln in lines:
        parts = ln.split("\t", 2)
        full_sha = parts[0].strip().lower()
        date_str = parts[1].strip() if len(parts) > 1 else ""
        subject = parts[2].strip() if len(parts) > 2 else ""
        if full_sha in adopted_shas:
            result["known_adopted"] += 1
            continue
        if full_sha in rejected_shas:
            result["known_rejected"] += 1
            continue
        unaudited.append({"sha": full_sha[:7], "full_sha": full_sha, "date": date_str, "subject": subject})

    result["unaudited_commits"] = unaudited
    result["unaudited_count"] = len(unaudited)
    return result


def load_manifest(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def run_check(
    manifest_path: Path,
    *,
    fetch: bool = True,
    role: str | None = None,
    repo: str | None = None,
) -> list[dict[str, Any]]:
    data = load_manifest(manifest_path)
    entries = data.get("repos") or []
    results: list[dict[str, Any]] = []
    for entry in entries:
        if role and entry.get("role") != role:
            continue
        if repo and entry.get("name") != repo:
            continue
        results.append(inspect_entry(entry, fetch=fetch))
    return results


def _print_human(results: list[dict[str, Any]], *, show_all: bool, max_commits: int) -> None:
    pending = [r for r in results if r["status"] != "ok" or r["unaudited_count"] > 0]
    print(f"Checked {len(results)} repos ({len(pending)} with unaudited commits or warnings).")
    for r in results:
        if not show_all and r["status"] == "ok" and r["unaudited_count"] == 0:
            continue
        header = (
            f"\n[{r['name']}] role={r['role']} synced={r['synced_version']} ({r['synced_commit']}) "
            f"status={r['status']}"
        )
        print(header)
        if r["remote_head"]:
            print(f"  remote   : {r['remote_head']}")
        if r["error"]:
            print(f"  error    : {r['error']}")
            continue
        print(
            f"  commits  : total_new={r['total_new']} | unaudited={r['unaudited_count']} "
            f"| adopted={r['known_adopted']} | rejected={r['known_rejected']}"
        )
        for c in r["unaudited_commits"][:max_commits]:
            print(f"    {c['sha']}  {c['date']}  {c['subject']}")
        extra = r["unaudited_count"] - max_commits
        if extra > 0:
            print(f"    ... +{extra} more")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check upstream/reference repos against synced_commit watermarks.")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST, help="Path to upstream_manifest.json")
    parser.add_argument("--no-fetch", action="store_true", help="Skip git fetch (inspect cached remote refs)")
    parser.add_argument("--role", default="", help="Filter by role (core_upstream / ext_upstream / reference)")
    parser.add_argument("--repo", default="", help="Filter by exact repo name")
    parser.add_argument("--all", action="store_true", help="Print up-to-date repos as well")
    parser.add_argument("--max-commits", type=int, default=20, help="Max unaudited commits printed per repo")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args(argv)

    results = run_check(
        args.manifest,
        fetch=not args.no_fetch,
        role=args.role or None,
        repo=args.repo or None,
    )
    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        _print_human(results, show_all=args.all, max_commits=max(1, args.max_commits))
    has_error = any(r["status"] != "ok" for r in results)
    return 2 if has_error else 0


if __name__ == "__main__":
    sys.exit(main())
