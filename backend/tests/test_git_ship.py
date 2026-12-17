from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from gemini_bridge.gembridge_ext import ai_reviewer, hub_mcp_tools, ops_groups
from gemini_bridge.git_tools import git_ship_sync, require_git


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        [require_git(), "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return res.stdout.strip()


def _init_repo(tmp: Path, *, with_remote: bool = False) -> tuple[Path, Path | None]:
    repo = tmp / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    (repo / "README.md").write_text("init\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "initial commit")

    bare = None
    if with_remote:
        bare = tmp / "remote.git"
        bare.mkdir()
        _git(bare, "init", "--bare", "-b", "main")
        _git(repo, "remote", "add", "origin", str(bare))
        _git(repo, "push", "-u", "origin", "main")
    return repo, bare


class TestGitShipSync(unittest.TestCase):
    def test_commit_only_stages_explicit_paths(self):
        with tempfile.TemporaryDirectory() as td:
            repo, _ = _init_repo(Path(td))
            (repo / "a.txt").write_text("hello\n", encoding="utf-8")
            (repo / "b.txt").write_text("untouched\n", encoding="utf-8")

            res = git_ship_sync(
                require_git(),
                repo,
                ["a.txt"],
                "add a.txt",
                push=False,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["status"], "completed")
            self.assertEqual(res["add"], "completed")
            self.assertEqual(res["commit"], "completed")
            self.assertEqual(res["push"], "skipped")
            self.assertTrue(res["commitId"])
            self.assertEqual(_git(repo, "log", "-1", "--pretty=%s"), "add a.txt")
            # b.txt must remain untracked
            status = _git(repo, "status", "--porcelain")
            self.assertIn("?? b.txt", status)
            self.assertNotIn("a.txt", status)

    def test_commit_and_push_to_bare_remote(self):
        with tempfile.TemporaryDirectory() as td:
            repo, bare = _init_repo(Path(td), with_remote=True)
            (repo / "feature.py").write_text("x = 1\n", encoding="utf-8")
            head_before = _git(repo, "rev-parse", "HEAD")

            res = git_ship_sync(
                require_git(),
                repo,
                ["feature.py"],
                "feat: add feature",
                remote="origin",
                branch="main",
                expected_head=head_before[:8],
                push=True,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["status"], "completed")
            self.assertEqual(res["push"], "completed")
            self.assertEqual(res["remote"], "origin")
            self.assertEqual(res["branch"], "main")
            local_head = _git(repo, "rev-parse", "HEAD")
            remote_head = _git(bare, "rev-parse", "refs/heads/main")
            self.assertEqual(local_head, remote_head)

    def test_preflight_validation_rejects_bad_inputs(self):
        with tempfile.TemporaryDirectory() as td:
            repo, _ = _init_repo(Path(td), with_remote=True)
            git_bin = require_git()

            for bad_paths in [[], [""], ["-A"], ["*.py"], [":/*.py"], ["../x"], [".git/config"], ["."]]:
                with self.subTest(bad_paths=bad_paths):
                    with self.assertRaises(ValueError):
                        git_ship_sync(git_bin, repo, bad_paths, "msg")

            with self.assertRaises(ValueError):
                git_ship_sync(git_bin, repo, ["README.md"], "   ")
            with self.assertRaises(ValueError):
                git_ship_sync(git_bin, repo, ["README.md"], "bad\x00msg")

            # HEAD mismatch
            res_head = git_ship_sync(git_bin, repo, ["README.md"], "msg", expected_head="deadbeef")
            self.assertFalse(res_head["ok"])
            self.assertEqual(res_head["step"], "preflight")
            self.assertIn("HEAD mismatch", res_head["error"])

            # Branch mismatch
            res_br = git_ship_sync(git_bin, repo, ["README.md"], "msg", branch="develop")
            self.assertFalse(res_br["ok"])
            self.assertEqual(res_br["step"], "preflight")
            self.assertIn("Branch mismatch", res_br["error"])

            # Unconfigured remote
            res_rem = git_ship_sync(git_bin, repo, ["README.md"], "msg", remote="upstream", push=True)
            self.assertFalse(res_rem["ok"])
            self.assertEqual(res_rem["step"], "preflight")
            self.assertIn("not configured", res_rem["error"])

    def test_preflight_rejects_detached_head_when_pushing(self):
        with tempfile.TemporaryDirectory() as td:
            repo, _ = _init_repo(Path(td), with_remote=True)
            head = _git(repo, "rev-parse", "HEAD")
            _git(repo, "checkout", "--detach", head)
            (repo / "README.md").write_text("detached\n", encoding="utf-8")

            res = git_ship_sync(require_git(), repo, ["README.md"], "detached commit", push=True)
            self.assertFalse(res["ok"])
            self.assertEqual(res["step"], "preflight")
            self.assertIn("detached HEAD", res["error"])

    def test_unrelated_existing_staged_files_guard(self):
        with tempfile.TemporaryDirectory() as td:
            repo, _ = _init_repo(Path(td))
            (repo / "a.txt").write_text("a\n", encoding="utf-8")
            (repo / "b.txt").write_text("b\n", encoding="utf-8")
            _git(repo, "add", "b.txt")

            res = git_ship_sync(require_git(), repo, ["a.txt"], "commit a", allow_existing_staged=False)
            self.assertFalse(res["ok"])
            self.assertEqual(res["step"], "preflight")
            self.assertIn("b.txt", res.get("existing_staged_files", []))

            res_ok = git_ship_sync(require_git(), repo, ["a.txt"], "commit both", allow_existing_staged=True)
            self.assertTrue(res_ok["ok"])
            self.assertEqual(res_ok["status"], "completed")

    def test_non_atomic_partial_when_push_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            repo, bare = _init_repo(tmp, with_remote=True)
            # Advance remote from a second clone so push from repo is non-fast-forward rejected
            clone2 = tmp / "clone2"
            subprocess.run([require_git(), "clone", str(bare), str(clone2)], check=True, capture_output=True)
            _git(clone2, "config", "user.email", "other@example.com")
            _git(clone2, "config", "user.name", "Other")
            (clone2 / "other.txt").write_text("remote ahead\n", encoding="utf-8")
            _git(clone2, "add", "other.txt")
            _git(clone2, "commit", "-m", "remote ahead")
            _git(clone2, "push", "origin", "main")

            (repo / "local.txt").write_text("local change\n", encoding="utf-8")
            res = git_ship_sync(
                require_git(),
                repo,
                ["local.txt"],
                "local commit",
                remote="origin",
                branch="main",
                push=True,
            )
            self.assertFalse(res["ok"])
            self.assertEqual(res["status"], "partial")
            self.assertEqual(res["step"], "push")
            self.assertEqual(res["resumeFrom"], "push")
            self.assertEqual(res["add"], "completed")
            self.assertEqual(res["commit"], "completed")
            self.assertEqual(res["push"], "failed")
            self.assertEqual(res["commitId"], _git(repo, "rev-parse", "--short", "HEAD"))
            self.assertIn("Local commit succeeded", res["note"])
            self.assertIn("Local commit succeeded", res["error"])
            self.assertTrue(isinstance(res.get("stderr"), str))

    def test_unicode_subdir_unborn_and_invalid_branch_edge_cases(self):
        git_bin = require_git()
        # 1. Chinese filename already staged should match cleanly and not false-positive
        with tempfile.TemporaryDirectory() as td:
            repo, _ = _init_repo(Path(td))
            cn = repo / "文档说明.md"
            cn.write_text("中文内容\n", encoding="utf-8")
            _git(repo, "add", "文档说明.md")
            res = git_ship_sync(git_bin, repo, ["文档说明.md"], "docs: add chinese file")
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["status"], "completed")

        # 2. Subdirectory repo_path with sibling staged file must be rejected (no --relative bypass)
        with tempfile.TemporaryDirectory() as td:
            repo, _ = _init_repo(Path(td))
            sub = repo / "sub"
            sub.mkdir()
            (sub / "ok.py").write_text("x = 1\n", encoding="utf-8")
            (repo / "sibling.txt").write_text("unrelated\n", encoding="utf-8")
            _git(repo, "add", "sibling.txt")
            res = git_ship_sync(git_bin, sub, ["ok.py"], "feat: sub only", allow_existing_staged=False)
            self.assertFalse(res["ok"])
            self.assertEqual(res["step"], "preflight")
            self.assertIn("sibling.txt", res.get("existing_staged_files", []))

        # 3. Unborn repo (no commits yet) still enforces allow_existing_staged=False
        with tempfile.TemporaryDirectory() as td:
            unborn = Path(td) / "unborn"
            unborn.mkdir()
            _git(unborn, "init", "-b", "main")
            _git(unborn, "config", "user.email", "test@example.com")
            _git(unborn, "config", "user.name", "Test")
            (unborn / "a.txt").write_text("a\n", encoding="utf-8")
            (unborn / "b.txt").write_text("b\n", encoding="utf-8")
            _git(unborn, "add", "b.txt")
            res_block = git_ship_sync(git_bin, unborn, ["a.txt"], "init a", allow_existing_staged=False)
            self.assertFalse(res_block["ok"])
            self.assertEqual(res_block["step"], "preflight")
            self.assertIn("b.txt", res_block.get("existing_staged_files", []))

        # 4. Invalid branch names with ~, ^, .lock, or literal HEAD on push are rejected
        with tempfile.TemporaryDirectory() as td:
            repo, _ = _init_repo(Path(td), with_remote=True)
            for bad_br in ["main~1", "main^0", "feat.lock", "feat/"]:
                with self.subTest(bad_br=bad_br):
                    with self.assertRaises(ValueError):
                        git_ship_sync(git_bin, repo, ["README.md"], "msg", branch=bad_br)
            with self.assertRaises(ValueError):
                git_ship_sync(git_bin, repo, ["README.md"], "msg", branch="HEAD", push=True)

        # 5. Parent directory containing a protected subdirectory is rejected
        with tempfile.TemporaryDirectory() as td:
            repo, _ = _init_repo(Path(td))
            parent_dir = repo / "parent"
            protected_sub = parent_dir / "secret"
            protected_sub.mkdir(parents=True)
            (protected_sub / "key.txt").write_text("secret\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                git_ship_sync(git_bin, repo, ["parent"], "oops", blocked=(protected_sub,))


class TestGitShipScopeAndIntegration(unittest.TestCase):
    def _build_resolver_fn(self, repo: Path):
        registered = {}

        class _FakeProjects:
            def __init__(self, root: Path):
                self._root = root.resolve()
                self.protected = ()

            def checkouts(self, root):
                return []

            def file_path(self, raw):
                p = Path(raw)
                return (p if p.is_absolute() else self._root / p).resolve()

            def path(self, base, rel):
                cand = (Path(base) / rel).resolve()
                if not cand.is_relative_to(Path(base).resolve()):
                    raise PermissionError("escapes checkout")
                return cand

            def select(self, project, worktree=None, checkouts=None):
                return ("proj-1", None, self._root)

        class _FakeResolver:
            def __init__(self, projects):
                self.projects = projects

            def project_roots(self, checkouts):
                return {"proj-1": {self.projects._root}}

            def owner(self, checkout, project_roots):
                return "proj-1"

        ctx = SimpleNamespace(
            register_tools=lambda actions, fn: [registered.__setitem__(a, fn) for a in actions],
        )
        hub_mcp_tools._register_scope_resolvers(ctx, SimpleNamespace(), SimpleNamespace())
        return registered["git_ship"], _FakeResolver(_FakeProjects(repo))

    def test_scope_resolver_rights_and_guards(self):
        with tempfile.TemporaryDirectory() as td:
            repo, _ = _init_repo(Path(td), with_remote=True)
            resolve_fn, resolver = self._build_resolver_fn(repo)

            scope_commit = resolve_fn(
                resolver,
                "cid-1",
                "git_ship",
                {"repo_path": str(repo), "paths": ["README.md"], "message": "update readme", "push": False},
            )
            self.assertEqual(scope_commit.project, "proj-1")
            self.assertEqual(scope_commit.permissions, ("write",))
            self.assertIn("commit", scope_commit.impact)

            scope_push = resolve_fn(
                resolver,
                "cid-1",
                "git_ship",
                {
                    "repo_path": str(repo),
                    "paths": ["README.md"],
                    "message": "ship readme",
                    "remote": "origin",
                    "branch": "main",
                    "push": True,
                },
            )
            self.assertEqual(scope_push.permissions, ("write", "push"))
            self.assertIn("commit+push", scope_push.impact)

            # More than 16 paths must not be truncated in Scope.targets
            many_paths = [f"f_{i}.txt" for i in range(20)]
            scope_many = resolve_fn(
                resolver,
                "cid-1",
                "git_ship",
                {"repo_path": str(repo), "paths": many_paths, "message": "many files", "push": False},
            )
            self.assertEqual(len(scope_many.targets), 21)

            # Unconfigured remote rejected at scope time
            with self.assertRaises(PermissionError):
                resolve_fn(
                    resolver,
                    "cid-1",
                    "git_ship",
                    {"repo_path": str(repo), "paths": ["README.md"], "message": "ship", "remote": "bad", "push": True},
                )

            # Literal HEAD branch rejected when pushing
            with self.assertRaises(PermissionError):
                resolve_fn(
                    resolver,
                    "cid-1",
                    "git_ship",
                    {"repo_path": str(repo), "paths": ["README.md"], "message": "ship", "branch": "HEAD", "push": True},
                )

            # Root '.' rejected at scope time
            with self.assertRaises(ValueError):
                resolve_fn(
                    resolver,
                    "cid-1",
                    "git_ship",
                    {"repo_path": str(repo), "paths": ["."], "message": "ship all"},
                )

    def test_ops_groups_and_ai_reviewer_wiring(self):
        self.assertIn("git_ship", ops_groups.MUTATING_OR_EXEC_ACTIONS)
        self.assertTrue(ops_groups._is_soft_seal_step({"action": "git_ship", "status": "succeeded"}))
        self.assertFalse(ops_groups._is_soft_seal_step({"action": "git_ship", "status": "failed"}))
        rev_push = ai_reviewer.rule_review_action(
            action="git_ship",
            project="proj-1",
            targets=["README.md"],
            impact="git_ship (commit+push)",
            args={"push": True},
        )
        self.assertEqual(rev_push["risk"], "high")
        rev_local = ai_reviewer.rule_review_action(
            action="git_ship",
            project="proj-1",
            targets=["README.md"],
            impact="git_ship (commit)",
            args={"push": False},
        )
        self.assertNotEqual(rev_local["risk"], "high")


if __name__ == "__main__":
    unittest.main()
