"""Regression coverage for task-local file discovery and group-scoped live diffs."""
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from gemini_bridge.gembridge_ext import hub_hud_ops, live_file_index as live
from gemini_bridge.gembridge_ext.checkpoints import CheckpointStore, record_before_edit
from gemini_bridge.gembridge_ext.multi_engine.git_baseline import capture_baselines
from gemini_bridge.gembridge_ext.multi_engine.live_file_diff import read_baseline_text


class LiveFileIndexTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name).resolve()
        self.root = self.state / "project"
        self.root.mkdir()
        self.path = self.root / "a.txt"
        self.path.write_bytes(b"initial")
        self.index = live.TaskFileIndex(self.root)
        self.addCleanup(self.index.close)

    def test_known_files_are_hidden_until_content_changes(self):
        new = self.root / "new.txt"
        self.index.track([self.path, new, "../outside"])
        self.index.refresh()
        self.assertEqual(self.index.snapshot(), [])
        self.path.write_bytes(b"new contents")
        new.write_bytes(b"")
        self.index.refresh()
        items = self.index.snapshot()
        self.assertEqual([i["path"] for i in items], ["a.txt", "new.txt"])
        self.assertGreater(items[0]["rev"], 0)
        self.path.write_bytes(b"initial")
        new.unlink()
        self.index.refresh()
        self.assertEqual(self.index.snapshot(), [])
        self.path.unlink()
        self.index.refresh()
        self.assertEqual(self.index.snapshot()[0]["path"], "a.txt")

    def test_failed_second_edit_preserves_success_and_retries_read(self):
        self.index.track([self.path])
        self.index.hint(self.path, "editing")
        self.assertEqual(self.index.snapshot()[0]["state"], "editing")
        self.index.hint(self.path, "failed")
        self.assertEqual(self.index.snapshot(), [])
        self.path.write_bytes(b"first change")
        self.index.hint(self.path, "edited")
        first = self.index.snapshot()[0]
        self.index.hint(self.path, "editing")
        self.index.hint(self.path, "failed")
        self.assertEqual(self.index.snapshot()[0]["state"], "edited")
        self.assertEqual(self.index.snapshot()[0]["rev"], first["rev"])
        self.path.write_bytes(b"second change")
        with patch.object(Path, "read_bytes", side_effect=PermissionError):
            self.index.refresh()
        self.assertEqual(self.index.snapshot()[0]["rev"], first["rev"])
        self.index.refresh()
        self.assertGreater(self.index.snapshot()[0]["rev"], first["rev"])
        self.index.close()
        self.path.write_bytes(b"initial")
        self.index.refresh()
        self.assertTrue(self.index.snapshot())

    @unittest.skipUnless(shutil.which("git"), "requires Git")
    def test_command_discovers_unplanned_and_dirty_restored_to_head(self):
        def git(*args):
            rc, _, err = live._git_bytes(self.root, list(args))
            self.assertEqual(rc, 0, err)

        git("init", "-q")
        git("add", "a.txt")
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "commit", "-qm", "initial")
        self.path.write_bytes(b"prior dirty version")
        (self.root / "old.txt").write_bytes(b"old untracked")
        baseline = capture_baselines(self.root, [], [])
        self.assertTrue(baseline)
        self.assertEqual(read_baseline_text(self.root, "a.txt")[1], "unknown")
        index = live.TaskFileIndex(self.root, baselines=baseline)
        self.addCleanup(index.close)
        index.prepare([])
        self.path.write_bytes(b"initial")
        (self.root / "unplanned.txt").write_bytes(b"created")
        with patch.object(live, "Timer") as timer:
            index.discover()
            index.discover()
            timer.assert_called_once()
            timer.call_args.args[1]()
        self.assertEqual({i["path"] for i in index.snapshot()}, {"a.txt", "unplanned.txt"})
        self.assertEqual(index.cache["a.txt"][0], "prior dirty version")
        self.path.write_bytes(b"prior dirty version")
        index.refresh()
        self.assertEqual([i["path"] for i in index.snapshot()], ["unplanned.txt"])

    def test_host_direct_and_group_whitelist(self):
        store = CheckpointStore(self.state / "checkpoints")
        cid = record_before_edit([self.path], action="apply_patch", project="p", directory=self.state)
        self.assertTrue(cid)
        card = dict(id="ops_host", steps=[], isActive=True, checkpointIds=[cid],
                    checkpoints=store.list_checkpoints())
        live.register_group(store, card)
        self.assertEqual(card["liveChangedFiles"][0]["state"], "editing")
        rev = card["filesRev"]
        self.path.write_bytes(b"host changed")
        live.host_finish(cid)
        payload = hub_hud_ops.read_ops_live(
            self.state, {"groupId": "ops_host", "jobIds": []}, get_multi_engine_manager=lambda _: None)
        self.assertGreater(payload["filesRev"], rev)
        self.assertEqual(payload["liveChangedFiles"][0]["state"], "edited")
        request = {"groupId": "ops_host", "path": str(self.path)}
        result = hub_hud_ops.read_ops_live_file_diff(self.state, request)
        self.assertIn("+host changed", result["diff"])
        for other in (self.root / "not-registered.txt", self.state / "outside"):
            other.write_bytes(b"secret")
            with self.assertRaises(PermissionError):
                hub_hud_ops.read_ops_live_file_diff(self.state, dict(request, path=str(other)))
        self.path.write_bytes(b"initial")
        live.host_finish(cid, state="failed")
        self.assertEqual(live.get_group(self.state, "ops_host").payload([])["liveChangedFiles"], [])

    def test_checkpoint_fallback_without_process_local_events(self):
        store = CheckpointStore(self.state / "checkpoints")
        cid = store.capture([self.path], action="write_project_files", project="p")
        self.path.write_bytes(b"other process")
        card = dict(id="ops_other", steps=[], isActive=True, checkpointIds=[cid],
                    checkpoints=store.list_checkpoints())
        live.register_group(store, card)
        self.assertEqual(card["liveChangedFiles"][0]["state"], "edited")
        self.assertIn("-initial", live.get_group(self.state, card["id"]).file_diff(str(self.path))["diff"])

    def test_delegate_group_diff_uses_registered_paths_only(self):
        job = {"jobId": "j_live", "projectRoot": str(self.root), "_liveBaselineCache": {}}
        index = live.prepare_job(job, [self.path], None)
        self.addCleanup(index.close)
        self.path.write_bytes(b"new version")
        index.refresh()
        store = CheckpointStore(self.state / "checkpoints")
        card = dict(id="ops_delegate", steps=[{"jobId": "j_live", "jobStatus": "running"}])
        live.register_group(store, card)
        request = {"groupId": card["id"], "path": "a.txt"}
        self.assertIn("+new version", hub_hud_ops.read_ops_live_file_diff(self.state, request)["diff"])
        with self.assertRaises(PermissionError):
            hub_hud_ops.read_ops_live_file_diff(self.state, dict(request, path="../outside.txt"))
        index.close()
        with self.assertRaises(PermissionError):
            hub_hud_ops.read_ops_live_file_diff(self.state, request)

    def test_two_host_edits_use_earliest_preimage(self):
        store = CheckpointStore(self.state / "checkpoints")
        ids = []
        for text in (b"one", b"two"):
            cid = record_before_edit([self.path], action="patch_project_files", directory=self.state)
            ids.append(cid)
            self.path.write_bytes(text)
            live.host_finish(cid)
        card = dict(id="ops_twice", steps=[], isActive=True, checkpointIds=ids, checkpoints=store.list_checkpoints())
        live.register_group(store, card)
        result = live.get_group(self.state, card["id"]).file_diff(str(self.path))
        self.assertIn("-initial", result["diff"])
        self.assertIn("+two", result["diff"])

    def test_file_status_second_edit_rev_and_loading_no_blink(self):
        new_f = self.root / "created.py"
        other_f = self.root / "other.py"
        other_f.write_bytes(b"o1")
        self.index.track([self.path, new_f, other_f])
        new_f.write_bytes(b"hello\n")
        self.index.hint(new_f, "edited")
        snap = {i["path"]: i for i in self.index.snapshot()}
        self.assertEqual(snap["created.py"]["fileStatus"], "created")
        other_f.write_bytes(b"o2")
        self.index.hint(other_f, "edited")
        rev_other = {i["path"]: i for i in self.index.snapshot()}["other.py"]["rev"]
        self.index.hint(new_f, "editing")
        rev_reedit = {i["path"]: i for i in self.index.snapshot()}["created.py"]["rev"]
        self.assertGreater(rev_reedit, rev_other)
        self.index.hint(new_f, "edited")
        self.path.unlink()
        self.index.refresh()
        snap2 = {i["path"]: i for i in self.index.snapshot()}
        self.assertEqual(snap2["a.txt"]["fileStatus"], "deleted")
        new_f.unlink()
        self.index.refresh()
        self.assertNotIn("created.py", {i["path"] for i in self.index.snapshot()})
        # While async baseline is loading, file stays in snapshot without blinking away.
        self.index._files["pending.py"] = live._File(editing=False, digest=None)
        self.index._loading.add("pending.py")
        self.assertIn("pending.py", {i["path"] for i in self.index.snapshot()})

    def test_delete_file_trash_host_finish_and_after_edit(self):
        from gemini_bridge.project_trash import ProjectTrash

        class _FakeProjects:
            def __init__(self, root, state_dir):
                self._root = root
                self.state_dir = state_dir
            def select(self, project, worktree):
                return ("p", None, self._root)
            def path(self, checkout, value):
                return (checkout / value).resolve()

        self.assertIn("delete_file", live._HOST_ACTIONS)
        store = CheckpointStore(self.state / "checkpoints")
        trash_ok = ProjectTrash(_FakeProjects(self.root, self.state), trash=lambda p, _par: p.unlink())
        prev = trash_ok.run("a.txt", "preview", None, "p", None)
        res = trash_ok.run("a.txt", "trash", prev["confirmation_token"], "p", None)
        self.assertEqual(res["state"], "trashed")
        cps = store.list_checkpoints()
        self.assertEqual(cps[0]["action"], "delete_file")
        meta = store.get_checkpoint_meta(cps[0]["id"])
        self.assertIsNone(meta["files"][0]["after_sha256"])
        self.assertGreater(meta["files"][0]["edited_at_ns"], 0)
        card = dict(id="ops_del", steps=[], isActive=True, checkpointIds=[cps[0]["id"]], checkpoints=cps)
        live.register_group(store, card)
        self.assertEqual(card["liveChangedFiles"][0]["state"], "edited")
        self.assertEqual(card["liveChangedFiles"][0]["fileStatus"], "deleted")

        b_path = self.root / "b.txt"
        b_path.write_bytes(b"keep")
        def _boom(_p, _par):
            raise OSError("locked")
        trash_fail = ProjectTrash(_FakeProjects(self.root, self.state), trash=_boom)
        prev2 = trash_fail.run("b.txt", "preview", None, "p", None)
        with self.assertRaises(OSError):
            trash_fail.run("b.txt", "trash", prev2["confirmation_token"], "p", None)
        cps2 = store.list_checkpoints()
        fail_cid = next(c["id"] for c in cps2 if c["id"] != cps[0]["id"])
        self.assertEqual(live._host[fail_cid][b_path].snapshot(), [])
