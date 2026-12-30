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
        with self.assertRaisesRegex(ValueError, r"Closest lines \(L1-L4\):"):
            await self.call(
                "apply_patch",
                path="code.py",
                expected_sha256=current_sha,
                edits=[{"old_text": "def compute(value):\n    return value + 99", "new_text": "pass"}],
            )
        dup_src = self.checkout / "dup_code.py"
        dup_content = "\n".join([
            "def compute(value):",
            "    return value + 1",
            "line3 = 3",
            "line4 = 4",
            "line5 = 5",
            "line6 = 6",
            "line7 = 7",
            "line8 = 8",
            "line9 = 9",
            "def compute(value):",
            "    return value + 2",
        ]) + "\n"
        dup_src.write_bytes(dup_content.encode("utf-8"))
        with self.assertRaisesRegex(ValueError, r"Found match at line\(s\) 1, 10 instead of start_line 5"):
            await self.call(
                "apply_patch",
                path="dup_code.py",
                expected_sha256=sha(dup_content),
                edits=[{"old_text": "def compute(value):", "new_text": "def compute(x):", "start_line": 5}],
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

    def test_soft_anchor_past_eof_and_trailing_whitespace(self):
        for offset in range(1, 6):
            with self.subTest(offset=offset):
                change = project_edit.Edit(old_text="alpha\nbeta", new_text="done", start_line=1 + offset)
                self.assertEqual(project_edit.make_edit("alpha  \r\nbeta", [change]), "done")

    async def test_start_line_soft_anchor_auto_adjusts_unique_match(self):
        self.policy()
        target = self.checkout / "unique_anchor.py"
        content = "\n".join([
            "line1 = 1",
            "target_val = 2",
            "line3 = 3",
            "line4 = 4",
            "line5 = 5",
            "line6 = 6",
            "line7 = 7",
            "line8 = 8",
        ]) + "\n"
        target.write_bytes(content.encode("utf-8"))

        # Offset by 5 lines, unique in file -> auto-adjusts and records note
        res = await self.call(
            "apply_patch",
            path="unique_anchor.py",
            edits=[{"old_text": "target_val = 2", "new_text": "target_val = 20", "start_line": 7}],
        )
        self.assertTrue(res["written"])
        self.assertIn("target_val = 20\n", target.read_text(encoding="utf-8"))
        self.assertTrue(res.get("notes"))
        self.assertIn("auto-adjusted to line 2", res["notes"][0])

        # Offset by 1 line, unique in file -> auto-adjusts
        res2 = await self.call(
            "apply_patch",
            path="unique_anchor.py",
            edits=[{"old_text": "target_val = 20", "new_text": "target_val = 21", "start_line": 3}],
        )
        self.assertTrue(res2["written"])
        self.assertIn("target_val = 21\n", target.read_text(encoding="utf-8"))

        # Tier 3 indentation tolerance must NOT snap across lines when start_line is wrong
        indented_file = self.checkout / "indent_anchor.py"
        indented_file.write_bytes(b"a = 1\n    if ok:\n        run()\nb = 2\nc = 3\n")
        with self.assertRaisesRegex(ToolError, r"Found match at line\(s\) 2 instead of start_line 4"):
            await self.call(
                "apply_patch",
                path="indent_anchor.py",
                edits=[{"old_text": "if ok:\n    run()", "new_text": "if ok:\n    stop()", "start_line": 4}],
            )

    async def test_start_line_soft_anchor_disambiguates_window_and_rejects_ambiguous(self):
        self.policy()
        target = self.checkout / "dup_anchor.py"
        lines = [
            "h1 = 1",
            "item = 1",  # line 2
            "h3 = 3",
            "h4 = 4",
            "h5 = 5",
            "h6 = 6",
            "h7 = 7",
            "h8 = 8",
            "h9 = 9",
            "item = 1",  # line 10
            "h11 = 11",
            "item = 1",  # line 12
        ]
        target.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))

        # start_line=5 includes line 2 at the lower boundary.
        res = await self.call(
            "apply_patch",
            path="dup_anchor.py",
            edits=[{"old_text": "item = 1", "new_text": "item = 2", "start_line": 5}],
        )
        self.assertTrue(res["written"])
        updated = target.read_text(encoding="utf-8").splitlines()
        self.assertEqual(updated[1], "item = 2")
        self.assertEqual(updated[9], "item = 1")
        self.assertEqual(updated[11], "item = 1")
        self.assertTrue(res.get("notes"))
        self.assertIn("auto-adjusted to line 2", res["notes"][0])

        # Restore line 2 for outside-window and multi-in-window rejection tests
        target.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
        for anchor in (7, 10):
            # Line 10 is at the upper boundary for 7, and wins over nearby line 12 for 10.
            change = project_edit.Edit(old_text="item = 1", new_text="item = 9", start_line=anchor)
            result = project_edit.make_edit("\n".join(lines), [change])
            self.assertEqual(result.splitlines(), lines[:9] + ["item = 9"] + lines[10:])

        # start_line=6 -> window [3, 9] has 0 hits -> hard reject with candidate line numbers
        with self.assertRaisesRegex(ToolError, r"Found match at line\(s\) 2, 10, 12 instead of start_line 6"):
            await self.call(
                "apply_patch",
                path="dup_anchor.py",
                edits=[{"old_text": "item = 1", "new_text": "item = 9", "start_line": 6}],
            )

        # start_line=11 -> window [8, 14] has 2 hits (lines 10 and 12) -> hard reject as ambiguous
        with self.assertRaisesRegex(ToolError, r"old_text is ambiguous \(matches lines 10, 12\)"):
            await self.call(
                "apply_patch",
                path="dup_anchor.py",
                edits=[{"old_text": "item = 1", "new_text": "item = 9", "start_line": 11}],
            )

    async def test_expected_sha256_optional_and_prefix_validation(self):
        self.policy()
        self.assertTrue(project_edit.matches_expected_sha256(sha("old a\n"), ""))
        for invalid in ("   ", "a" * 65):
            with self.assertRaises(ValueError):
                project_edit.normalize_expected_sha256(invalid)
        # Omitted expected_sha256 succeeds for apply_patch and patch_project_files
        res_single = await self.call(
            "apply_patch",
            path="a.txt",
            edits=[{"old_text": "old a", "new_text": "v1 a"}],
        )
        self.assertTrue(res_single["written"])
        self.assertEqual(self.a.read_bytes(), b"v1 a\n")

        res_batch = await self.call(
            "patch_project_files",
            files=[
                {"path": "a.txt", "edits": [{"old_text": "v1 a", "new_text": "v2 a"}]},
                {"path": "b.txt", "expected_sha256": None, "edits": [{"old_text": "old b", "new_text": "v1 b"}]},
            ],
        )
        self.assertTrue(res_batch["written"])
        self.assertEqual((self.a.read_bytes(), self.b.read_bytes()), (b"v2 a\n", b"v1 b\n"))

        # 12-char uppercase/whitespace-padded prefix succeeds
        sha_a = sha("v2 a\n")
        res_p12 = await self.call(
            "apply_patch",
            path="a.txt",
            expected_sha256=f"  {sha_a[:12].upper()}  ",
            edits=[{"old_text": "v2 a", "new_text": "v3 a"}],
        )
        self.assertTrue(res_p12["written"])

        # 16-char prefix succeeds in batch
        sha_b = sha("v1 b\n")
        res_p16 = await self.call(
            "patch_project_files",
            files=[{
                "path": "b.txt",
                "expected_sha256": sha_b[:16].upper(),
                "edits": [{"old_text": "v1 b", "new_text": "v2 b"}],
            }],
        )
        self.assertTrue(res_p16["written"])

        # Wrong 12-char prefix fails with stale sha256
        wrong_prefix = ("0" if sha("v3 a\n")[0] != "0" else "1") * 12
        with self.assertRaisesRegex(ToolError, r"Stale sha256"):
            await self.call(
                "apply_patch",
                path="a.txt",
                expected_sha256=wrong_prefix,
                edits=[{"old_text": "v3 a", "new_text": "v4 a"}],
            )

        # Prefix shorter than 12 chars fails validation
        with self.assertRaises((ToolError, ValueError)):
            await self.call(
                "apply_patch",
                path="a.txt",
                expected_sha256=sha("v3 a\n")[:11],
                edits=[{"old_text": "v3 a", "new_text": "v4 a"}],
            )

        # Non-hex prefix fails validation
        with self.assertRaises((ToolError, ValueError)):
            await self.call(
                "apply_patch",
                path="a.txt",
                expected_sha256="z" * 12,
                edits=[{"old_text": "v3 a", "new_text": "v4 a"}],
            )

    async def test_preview_binds_full_sha256_in_signature_when_expected_sha256_omitted(self):
        self.policy(write="ask")
        orig_sha_a = sha("old a\n")
        orig_sha_b = sha("old b\n")

        # apply_patch without expected_sha256 still binds full sha256 into preview signature
        single_args = {"path": "a.txt", "edits": [{"old_text": "old", "new_text": "new"}], "dry_run": False}
        single_scope = self.engine.resolver.resolve(self.cid, "apply_patch", single_args)
        with patch("gemini_bridge.permission_scope.file_stamp", return_value=[1, 2, 3, 6, 100]):
            sig_before, _ = preview("apply_patch", single_args, single_scope)
            self.assertIn(orig_sha_a, sig_before[0])

            # Same-length content change with identical mocked file_stamp must still change signature
            self.a.write_bytes(b"old x\n")
            new_sha_a = sha("old x\n")
            sig_after, _ = preview("apply_patch", single_args, single_scope)
            self.assertIn(new_sha_a, sig_after[0])
            self.assertNotEqual(sig_before, sig_after)

        # Restore a.txt and test patch_project_files without expected_sha256
        self.a.write_bytes(b"old a\n")
        batch_args = {
            "files": [
                {"path": "a.txt", "edits": [{"old_text": "old a", "new_text": "new a"}]},
                {"path": "b.txt", "edits": [{"old_text": "old", "new_text": "new"}]},
            ],
            "dry_run": False,
        }
        batch_scope = self.engine.resolver.resolve(self.cid, "patch_project_files", batch_args)
        with patch("gemini_bridge.permission_scope.file_stamp", return_value=[1, 2, 3, 6, 100]):
            sig_batch, _ = preview("patch_project_files", batch_args, batch_scope)
            self.assertEqual([entry[-1] for entry in sig_batch], [orig_sha_a, orig_sha_b])
            self.b.write_bytes(b"old y\n")
            changed, _ = preview("patch_project_files", batch_args, batch_scope)
            self.assertEqual(changed[0], sig_batch[0])
            self.assertEqual(changed[1][-1], sha("old y\n"))
            self.assertNotEqual(changed, sig_batch)

        # End-to-end approval without expected_sha256 turns stale on external content change
        with patch("gemini_bridge.permission_scope.file_stamp", return_value=[1, 2, 3, 6, 100]):
            receipt = await self.call("apply_patch", **single_args)
            self.a.write_bytes(b"old z\n")
            self.assertEqual((await self.approve(receipt["id"]))["status"], "stale")
        self.assertEqual(self.a.read_bytes(), b"old z\n")

    def test_shared_file_write_lock_and_rollback_without_deadlock(self):
        from gemini_bridge import files as bridge_files

        self.assertIs(project_edit._writers, bridge_files.file_write_lock)
        lock_states: list[bool] = []
        orig_atomic = bridge_files.write_bytes_atomic

        def _spy_atomic(target, data, overwrite=False):
            lock_states.append(bridge_files.file_write_lock.locked())
            return orig_atomic(target, data, overwrite=overwrite)

        with patch.object(bridge_files, "write_bytes_atomic", side_effect=_spy_atomic):
            written = bridge_files._write_file_checked(self.a, "a.txt", b"locked\n", True, self.projects)
        self.assertEqual(written, len(b"locked\n"))
        self.assertEqual(lock_states, [True])
        self.assertFalse(bridge_files.file_write_lock.locked())

        # Rollback _restore_patch calls write_bytes_atomic while _writers is already held and must not deadlock.
        written_stat = self.a.stat()
        plan = project_edit.PlannedPatch(
            self.a, "old a\n", "locked\n", sha("old a\n"), sha("locked\n"), 0o600, [], None,
        )
        with project_edit._writers:
            project_edit._restore_patch(plan, written_stat)
        self.assertEqual(self.a.read_bytes(), b"old a\n")

    def test_upload_commit_cancel_waits_for_thread_and_skips_write(self):
        import asyncio
        from gemini_bridge import files as bridge_files

        target = self.a.parent / "uploaded_cancel.txt"
        handler = bridge_files.make_upload_handler(
            lambda ticket: {"path": str(target), "overwrite": True} if ticket == "t1" else None,
        )

        class _FakeRequest:
            method = "PUT"
            path_params = {"ticket": "t1"}
            headers = {"content-type": "application/octet-stream"}

            async def stream(self):
                yield b"payload-should-not-commit"

        async def _scenario():
            bridge_files.file_write_lock.acquire()
            try:
                req_task = asyncio.create_task(handler(_FakeRequest()))
                await asyncio.sleep(0.08)
                req_task.cancel()
                await asyncio.sleep(0.02)
                req_task.cancel()
                await asyncio.sleep(0.02)
                self.assertFalse(req_task.done())
                self.assertTrue(list(self.a.parent.glob(".gemini-upload-*")))
            finally:
                bridge_files.file_write_lock.release()
            with self.assertRaises(asyncio.CancelledError):
                await req_task

        asyncio.run(_scenario())
        self.assertFalse(target.exists())
        self.assertEqual(list(self.a.parent.glob(".gemini-upload-*")), [])
