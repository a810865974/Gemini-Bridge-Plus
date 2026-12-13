import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from mcp.server.fastmcp.exceptions import ToolError

from gemini_bridge import project_edit
from gemini_bridge.control_store import KEYS
from gemini_bridge.permission_engine import Permissions, ProtectedMCP
from gemini_bridge.permission_scope import file_stamp, preview, tree_stamp
from gemini_bridge.plugins import PluginContext
from gemini_bridge.project_registry import Projects


class Owner:
    issuer = "https://batch.example.invalid"

    def connections(self):
        return {"batch-test": "Batch tests"}


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def edit(path, before, after, *, expected=None):
    return {"path": path, "expected_sha256": expected or sha(before),
            "edits": [{"old_text": before, "new_text": after}]}


class BatchProjectFileTests(unittest.IsolatedAsyncioTestCase):
    cid = "batch-test"

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        if os.name == "nt":
            self.enterContext(patch.object(Path, "home", return_value=root / "_fake_home"))
            self.enterContext(patch.dict(os.environ, {
                "LOCALAPPDATA": str(root / "_local"),
                "APPDATA": str(root / "_roaming"),
            }))
        self.checkout = root / "demo"
        self.checkout.mkdir()
        state = root / "state"
        state.mkdir()
        config = state / "projects.json"
        config.write_text(json.dumps({"default": "demo", "projects": {
            "demo": {"root": str(self.checkout), "tasks": {}, "instructions": []},
        }}), encoding="utf-8")
        self.projects = Projects(config, root, state)
        mcp = ProtectedMCP("Batch fixture")
        project_edit.add_edit_tools(mcp, self.projects)
        auth = Owner()
        self.engine = Permissions(mcp, self.projects, auth, state / "control.sqlite3",
                                  PluginContext(mcp, self.projects, state, auth))
        self.revision = 0
        self.a, self.b = self.checkout / "a.txt", self.checkout / "b.txt"
        self.a.write_bytes(b"old a\n")
        self.b.write_bytes(b"old b\n")
        self.edits = [edit("a.txt", "old a", "new a", expected=sha("old a\n")),
                      edit("b.txt", "old b", "new b", expected=sha("old b\n"))]

    def policy(self, *, read="allow", write="allow"):
        policy = dict.fromkeys(KEYS, "deny")
        policy.update(connectionId=self.cid, read=read, write=write, tasks={}, plugins={})
        self.engine.store.save("demo", policy, self.revision, self.projects.config["projects"], set())
        self.revision += 1

    async def call(self, tool, **args):
        result = await self.engine.call(self.cid, tool, args)
        if isinstance(result, dict):
            return result
        return result.structuredContent or json.loads(result.content[0].text)

    async def approve(self, aid):
        self.engine.store.decide(aid, "allow_once", instance=Owner.issuer)
        with self.engine.store.tx() as db:
            row = db.execute("SELECT * FROM approvals WHERE id=?", (aid,)).fetchone()
        await self.engine.run_approved(row)
        return await self.call("approval_status", id=aid)

    async def test_edit_checkpoints_stay_with_project_registry(self):
        self.policy()
        state = self.checkout.parent / "state"
        self.assertEqual(self.projects.state_dir, state)
        with patch("gemini_bridge.gembridge_ext.checkpoints.state_dir",
                   side_effect=AssertionError("unexpected global checkpoint directory")) as default:
            await self.call("apply_patch", **self.edits[0])
            await self.call("patch_project_files", files=[self.edits[1]])
            await self.call("write_project_files", files=[{"path": "new.txt", "content": "新"}])
            default.assert_not_called()
        records = [json.loads(p.read_text(encoding="utf-8")) for p in (state / "checkpoints").glob("cp_*.json")]
        self.assertCountEqual([r["action"] for r in records],
                              ["apply_patch", "patch_project_files", "write_project_files"])
        self.assertTrue(all(r["project"] == "demo" for r in records))

    async def test_patch_previews_read_only_and_applies_without_approval(self):
        self.policy(write="deny")
        result = await self.call("patch_project_files", files=self.edits, dry_run=True)
        self.assertFalse(result["written"])
        self.assertFalse(result["diff_truncated"])
        self.assertIn("+new a\n", result["diff"])
        self.assertIn("+new b\n", result["diff"])
        self.assertEqual((self.a.read_bytes(), self.b.read_bytes()), (b"old a\n", b"old b\n"))
        with self.assertRaises(PermissionError):
            await self.call("patch_project_files", files=self.edits)
        self.policy()
        result = await self.call("patch_project_files", files=self.edits)
        self.assertTrue(result["written"])
        self.assertEqual(result["checkout"], str(self.checkout))
        self.assertEqual([item["after_sha256"] for item in result["files"]], [sha("new a\n"), sha("new b\n")])
        self.assertEqual((self.a.read_bytes(), self.b.read_bytes()), (b"new a\n", b"new b\n"))
        self.assertEqual(self.engine.store.approvals()["items"], [])

    async def test_patch_reports_all_bad_files_without_writing_any(self):
        self.policy()
        bad = self.checkout / "bad-match.txt"
        bad.write_bytes(b"existing")
        files = [self.edits[0], dict(self.edits[1], expected_sha256=sha("outdated")),
                 edit(bad.name, "missing", "new", expected=sha("existing"))]
        with self.assertRaisesRegex(ToolError, r"(?s)b\.txt.*bad-match\.txt"):
            await self.call("patch_project_files", files=files)
        self.assertEqual((self.a.read_bytes(), self.b.read_bytes(), bad.read_bytes()),
                         (b"old a\n", b"old b\n", b"existing"))

    async def test_patch_publish_failure_restores_prior_file_and_cleans_staged_files(self):
        self.policy()
        commit = project_edit.commit_temp_file

        def fail_second(temp, target, *args, **kwargs):
            if target == self.b:
                self.assertEqual(self.a.read_bytes(), b"new a\n")
                raise OSError("fixture publish failure")
            return commit(temp, target, *args, **kwargs)

        with patch.object(project_edit, "commit_temp_file", side_effect=fail_second):
            with self.assertRaisesRegex(ToolError, "fixture publish failure"):
                await self.call("patch_project_files", files=self.edits)
        self.assertEqual((self.a.read_bytes(), self.b.read_bytes()), (b"old a\n", b"old b\n"))
        self.assertCountEqual(self.checkout.iterdir(), [self.a, self.b])

    async def test_patch_rollback_does_not_overwrite_a_subsequent_edit(self):
        self.policy()
        commit = project_edit.commit_temp_file

        def fail_second(temp, target, *args, **kwargs):
            if target == self.b:
                self.a.write_bytes(b"external edit\n")
                raise OSError("fixture publish failure")
            return commit(temp, target, *args, **kwargs)

        with patch.object(project_edit, "commit_temp_file", side_effect=fail_second):
            with self.assertRaisesRegex(ToolError, r"(?s)Could not restore:.*a\.txt"):
                await self.call("patch_project_files", files=self.edits)
        self.assertEqual(self.a.read_bytes(), b"external edit\n")
        self.assertEqual(self.b.read_bytes(), b"old b\n")
        self.assertCountEqual(self.checkout.iterdir(), [self.a, self.b])

    async def test_write_approval_reports_partial_success_without_read_permission(self):
        self.policy(read="deny", write="ask")
        receipt = await self.call("write_project_files", files=[
            {"path": "first.txt", "content": "先"},
            {"path": "a.txt", "content": "blocked"},
            {"path": "missing/child.txt", "content": "blocked"},
            {"path": "too-large.txt", "content": "中" * 33_000},
            {"path": "b.txt", "content": "replaced", "overwrite": True},
        ])
        approval, = self.engine.store.approvals()["items"]
        self.assertEqual(receipt["id"], approval["id"])
        self.assertIn("+先", approval["diff"])
        self.assertIn("+replaced", approval["diff"])
        self.assertFalse((self.checkout / "first.txt").exists())
        status = await self.approve(receipt["id"])
        self.assertEqual(status["status"], "succeeded")
        first, existing, missing_parent, too_large, replaced = status["result"]["results"]
        self.assertEqual([item["ok"] for item in (first, existing, missing_parent, too_large, replaced)],
                         [True, False, False, False, True])
        self.assertTrue(first["created"])
        self.assertEqual(first["bytes"], 3)
        self.assertTrue(replaced["overwritten"])
        self.assertIn("error", existing)
        self.assertIn("error", missing_parent)
        self.assertIn("96 KiB", too_large["error"])
        self.assertEqual((self.checkout / "first.txt").read_text(encoding="utf-8"), "先")
        self.assertEqual((self.a.read_bytes(), self.b.read_bytes()), (b"old a\n", b"replaced"))

    async def test_write_rejects_entire_batch_for_outside_duplicate_or_total_size(self):
        self.policy()
        first = {"path": "first.txt", "content": "first"}
        cases = [
            [first, {"path": str(self.checkout.parent / "outside.txt"), "content": ""}],
            [first, {"path": str(self.checkout / "first.txt"), "content": ""}],
            [{"path": f"large-{i}.txt", "content": "中" * 30_000} for i in range(3)],
        ]
        for files in cases:
            with self.subTest(paths=[item["path"] for item in files]):
                with self.assertRaises((PermissionError, ValueError)):
                    await self.call("write_project_files", files=files)
                self.assertCountEqual(self.checkout.iterdir(), [self.a, self.b])

    async def test_patch_approval_scopes_all_targets_and_goes_stale_on_second_file_change(self):
        self.policy(write="ask")
        args = {"files": self.edits, "dry_run": False}
        scope = self.engine.resolver.resolve(self.cid, "patch_project_files", args)
        self.assertEqual(scope.permissions, ("read", "write"))
        self.assertEqual(scope.targets, [str(self.a), str(self.b)])
        signature, diff = preview("patch_project_files", args, scope)
        self.assertEqual([entry[0] for entry in signature], scope.targets)
        self.assertIn("a.txt", diff.splitlines()[0])
        self.assertIn("b.txt", diff.splitlines()[0])
        self.assertIn("+new a\n", diff)
        self.assertIn("+new b\n", diff)
        receipt = await self.call("patch_project_files", **args)
        approval, = self.engine.store.approvals()["items"]
        self.assertEqual(approval["diff"], diff)
        # Write has no expected_sha256 to mask a missing stamp for the second target.
        write = await self.call("write_project_files", files=[
            {"path": "a.txt", "content": "write a", "overwrite": True},
            {"path": "b.txt", "content": "write b", "overwrite": True},
        ])
        self.b.write_bytes(b"changed after approval was queued\n")
        self.assertEqual((await self.approve(receipt["id"]))["status"], "stale")
        self.assertEqual((await self.approve(write["id"]))["status"], "stale")
        self.assertEqual((self.a.read_bytes(), self.b.read_bytes()),
                         (b"old a\n", b"changed after approval was queued\n"))

    async def test_patch_trailing_whitespace_fallback_and_safety(self):
        self.policy()
        target = self.checkout / "ws.py"
        original = "def demo():   \n    \n    return 1\t\n"
        target.write_bytes(original.encode("utf-8"))
        # Tolerates trailing spaces/tabs on lines and blank lines when unique
        res = await self.call(
            "apply_patch",
            path="ws.py",
            expected_sha256=sha(original),
            edits=[{"old_text": "def demo():\n\n    return 1", "new_text": "def demo():\n    return 2"}],
        )
        self.assertTrue(res["written"])
        self.assertEqual(target.read_text(encoding="utf-8"), "def demo():\n    return 2\n")

        # Ambiguous trailing-whitespace match is rejected with matching line numbers
        dup = self.checkout / "dup.txt"
        dup_text = "alpha   \nbeta\nalpha\t\nbeta\n"
        dup.write_bytes(dup_text.encode("utf-8"))
        with self.assertRaisesRegex(ToolError, r"ambiguous \(matches lines 1, 3\)"):
            await self.call(
                "apply_patch",
                path="dup.txt",
                expected_sha256=sha(dup_text),
                edits=[{"old_text": "alpha\nbeta", "new_text": "ALPHA\nBETA"}],
            )

        # Mid-line extra spaces do NOT falsely trigger trailing-whitespace fallback
        mid = self.checkout / "mid.txt"
        mid_text = "foo bar\n"
        mid.write_bytes(mid_text.encode("utf-8"))
        with self.assertRaisesRegex(ToolError, r"old_text does not match"):
            await self.call(
                "apply_patch",
                path="mid.txt",
                expected_sha256=sha(mid_text),
                edits=[{"old_text": "foo  ", "new_text": "baz "}],
            )

    async def test_patch_error_hints_respect_read_permission_boundary(self):
        src = self.checkout / "code.py"
        content = "line1 = 1\ndef compute(value):\n    return value + 1\nline4 = 4\n"
        src.write_bytes(content.encode("utf-8"))
        current_sha = sha(content)

        # With read="allow", write="ask": stale sha256 and mismatch diagnostics are returned
        self.policy(read="allow", write="ask")
        with self.assertRaisesRegex(ValueError, current_sha):
            await self.call(
                "apply_patch",
                path="code.py",
                expected_sha256=sha("stale"),
                edits=[{"old_text": "line1 = 1", "new_text": "line1 = 2"}],
            )
        with self.assertRaisesRegex(ValueError, r"Closest lines \(L2-L3\):"):
            await self.call(
                "apply_patch",
                path="code.py",
                expected_sha256=current_sha,
                edits=[{"old_text": "def compute(value):\n    return value + 99", "new_text": "pass"}],
            )
        with self.assertRaisesRegex(ValueError, r"Found match at line\(s\) 2 instead of start_line 4"):
            await self.call(
                "apply_patch",
                path="code.py",
                expected_sha256=current_sha,
                edits=[{"old_text": "def compute(value):", "new_text": "def compute(x):", "start_line": 4}],
            )

        # With read="ask", write="ask": preview must NOT leak current sha256 or file snippets
        self.policy(read="ask", write="ask")
        with self.assertRaises(ValueError) as stale_err:
            await self.call(
                "apply_patch",
                path="code.py",
                expected_sha256=sha("stale"),
                edits=[{"old_text": "line1 = 1", "new_text": "line1 = 2"}],
            )
        self.assertNotIn(current_sha, str(stale_err.exception))

        with self.assertRaises(ValueError) as mismatch_err:
            await self.call(
                "apply_patch",
                path="code.py",
                expected_sha256=current_sha,
                edits=[{"old_text": "def compute(value):\n    return value + 99", "new_text": "pass"}],
            )
        self.assertNotIn("Closest lines", str(mismatch_err.exception))
        self.assertNotIn("return value + 1", str(mismatch_err.exception))

        with self.assertRaises(ValueError) as batch_err:
            await self.call(
                "patch_project_files",
                files=[edit("code.py", "def compute(value):\n    return value + 99", "pass", expected=sha("stale"))],
            )
        self.assertNotIn(current_sha, str(batch_err.exception))

    async def test_patch_indented_replacement_mismatch_hint_and_nul_guard(self):
        self.policy(read="allow", write="allow")
        mixed = self.checkout / "mixed.py"
        content = "header = 1\n    if ok:\n        run()\n"
        mixed.write_bytes(content.encode("utf-8"))
        # Tab-indented old_text matches spaces-indented block at line 2, while space-only new_text cannot be reindented.
        edits = [project_edit.Edit(old_text="\tif ok:\n\t    run()", new_text="  if ok:\n      stop()")]
        with self.assertRaisesRegex(ValueError, r"Matched block at line 2.*incompatible indentation"):
            project_edit.make_edit(content, edits, include_hints=True)
        with self.assertRaises(ValueError) as hidden:
            project_edit.make_edit(content, edits, include_hints=False)
        self.assertNotIn("line 2", str(hidden.exception))
        self.assertNotIn("incompatible indentation", str(hidden.exception))

        # patch_at rejects NUL bytes just like plan_patches
        with self.assertRaisesRegex(ValueError, "NUL bytes"):
            project_edit.patch_at(
                mixed,
                "mixed.py",
                sha(content),
                [project_edit.Edit(old_text="header = 1", new_text="header = \x00")],
                False,
            )
        with self.assertRaisesRegex(ToolError, "NUL bytes"):
            await self.call(
                "apply_patch",
                path="mixed.py",
                expected_sha256=sha(content),
                edits=[{"old_text": "header = 1", "new_text": "header = \x00"}],
            )
        self.assertEqual(mixed.read_bytes(), content.encode("utf-8"))

    def test_windows_file_and_tree_stamps_exclude_ctime(self):
        class FakeStat:
            def __init__(self, ctime_ns):
                self.st_dev = 1
                self.st_ino = 2
                self.st_mode = 0o100644
                self.st_size = 10
                self.st_mtime_ns = 123456
                self.st_ctime_ns = ctime_ns
                self.st_file_attributes = 0

        target = self.checkout / "stamp.txt"
        target.write_text("hello", encoding="utf-8")
        with patch("gemini_bridge.permission_scope.os.name", "nt"):
            with patch.object(Path, "stat", return_value=FakeStat(100)):
                first_file = file_stamp(target)
            with patch.object(Path, "stat", return_value=FakeStat(999)):
                second_file = file_stamp(target)
            self.assertEqual(len(first_file), 5)
            self.assertEqual(first_file, second_file)

            with patch.object(Path, "lstat", return_value=FakeStat(100)):
                first_tree = tree_stamp(self.checkout)
            with patch.object(Path, "lstat", return_value=FakeStat(999)):
                second_tree = tree_stamp(self.checkout)
            self.assertEqual(first_tree, second_tree)
