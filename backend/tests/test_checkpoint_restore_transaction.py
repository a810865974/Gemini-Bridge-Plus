"""Atomic transaction and rollback tests for CheckpointStore single/batch restore."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from gemini_bridge.gembridge_ext import checkpoints, desktop_prefs
from gemini_bridge.gembridge_ext.checkpoints import CheckpointStore


class CheckpointRestoreTransactionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name).resolve()

    def _new_env(self, name: str) -> tuple[CheckpointStore, Path]:
        root = self.base / name
        proj = root / "proj"
        proj.mkdir(parents=True, exist_ok=True)
        store = CheckpointStore(root / "checkpoints")
        return store, proj

    def test_checkpoint_retention_and_list_cache_follow_preferences(self) -> None:
        store, _ = self._new_env("retention")
        store.root.mkdir()
        ids = [f"cp_{i:04d}" for i in range(502)]
        for cid in ids:
            (store.root / f"{cid}.json").write_text(json.dumps({"id": cid}), encoding="utf-8")
        ids.reverse()

        for count in (0, 500, 100):
            with self.subTest(count=count):
                desktop_prefs.update_desktop_pref(store.root.parent, "checkpointMaxCount", count)
                expected = ids[:count] if count else ids
                listed = store.list_checkpoints(limit=600)
                self.assertEqual([item["id"] for item in listed], expected)
                self.assertEqual(len(store.list_checkpoints(limit=17)), 17)
                store._prune_locked(store.root)
                remaining = sorted((p.stem for p in store.root.glob("cp_*.json")), reverse=True)
                self.assertEqual(remaining, expected)

        with patch.object(checkpoints, "MAX_CHECKPOINTS", 2):
            self.assertEqual(len(store.list_checkpoints()), 2)
            store._prune_locked(store.root)
        self.assertEqual([item["id"] for item in store.list_checkpoints()], ids[:2])

    @staticmethod
    def _set_checkpoint_ts(store: CheckpointStore, cp_id: str, ts: float) -> None:
        path = store.root / f"{cp_id}.json"
        rec = json.loads(path.read_text(encoding="utf-8"))
        rec["ts"] = ts
        path.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")

    def _capture_for_mode(
        self,
        store: CheckpointStore,
        mode: str,
        ordered_files: list[Path],
    ) -> str | list[str]:
        if mode == "single":
            cp_id = store.capture(ordered_files, action="edit", project="demo")
            self.assertIsNotNone(cp_id)
            return str(cp_id)
        cp_ids: list[str] = []
        for idx, file_path in enumerate(ordered_files, start=1):
            cp_id = store.capture([file_path], action="edit", project="demo")
            self.assertIsNotNone(cp_id)
            cid = str(cp_id)
            self._set_checkpoint_ts(store, cid, 1000.0 + idx)
            cp_ids.append(cid)
        return cp_ids

    @staticmethod
    def _finalize_for_mode(store: CheckpointStore, cp_ref: str | list[str]) -> None:
        if isinstance(cp_ref, str):
            store.record_after_edit(cp_ref)
            return
        for cid in cp_ref:
            store.record_after_edit(cid)

    @staticmethod
    def _restore_for_mode(
        store: CheckpointStore,
        mode: str,
        cp_ref: str | list[str],
        proj: Path,
        *,
        force: bool = False,
    ) -> dict:
        if mode == "single":
            return store.restore_checkpoint(str(cp_ref), force=force, allowed_root=proj)
        return store.restore_checkpoints_batch(list(cp_ref), force=force, allowed_root=proj)

    @staticmethod
    def _residual_tmp_files(proj: Path) -> list[Path]:
        return [
            p
            for p in proj.rglob(".*")
            if p.is_file() and (".gb_restore_" in p.name or ".gb_rb_" in p.name)
        ]

    def _run_reverse_rollback_case(self, mode: str) -> None:
        store, proj = self._new_env(f"reverse_{mode}")
        f1 = proj / "a.txt"
        f2 = proj / "b.txt"
        f3 = proj / "c.txt"
        f1.write_text("orig-1", encoding="utf-8")
        f2.write_text("orig-2", encoding="utf-8")
        f3.write_text("orig-3", encoding="utf-8")

        cp_ref = self._capture_for_mode(store, mode, [f1, f2, f3])
        f1.write_text("cur-1", encoding="utf-8")
        f2.write_text("cur-2", encoding="utf-8")
        f3.write_text("cur-3", encoding="utf-8")
        self._finalize_for_mode(store, cp_ref)

        real_replace = os.replace
        rollback_targets: list[Path] = []

        def failing_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
            src_name = Path(src).name
            dst_path = Path(dst).resolve()
            if ".gb_restore_" in src_name and dst_path == f3:
                raise OSError("simulated write failure on f3")
            if ".gb_rb_" in src_name:
                rollback_targets.append(dst_path)
            real_replace(src, dst)

        with patch.object(checkpoints.os, "replace", side_effect=failing_replace):
            res = self._restore_for_mode(store, mode, cp_ref, proj)

        self.assertFalse(res["ok"])
        self.assertEqual(res["restored"], [])
        self.assertEqual(res["removed"], [])
        self.assertEqual(len(res["errors"]), 1)
        self.assertEqual(res["errors"][0]["path"], str(f3))
        self.assertIn("simulated write failure on f3", res["errors"][0]["error"])
        self.assertNotIn("residual_files", res)
        self.assertEqual(rollback_targets, [f2, f1])
        self.assertEqual(f1.read_text(encoding="utf-8"), "cur-1")
        self.assertEqual(f2.read_text(encoding="utf-8"), "cur-2")
        self.assertEqual(f3.read_text(encoding="utf-8"), "cur-3")
        self.assertEqual(self._residual_tmp_files(proj), [])

    def test_write_failure_rolls_back_previous_files_in_reverse_order(self) -> None:
        for mode in ("single", "batch"):
            with self.subTest(mode=mode):
                self._run_reverse_rollback_case(mode)

    def _run_delete_then_fail_case(self, mode: str) -> None:
        store, proj = self._new_env(f"delete_rb_{mode}")
        f_new = proj / "created.bin"
        f_mod = proj / "mod.txt"
        f_mod.write_text("orig-mod", encoding="utf-8")

        cp_ref = self._capture_for_mode(store, mode, [f_new, f_mod])
        created_payload = b"newly created payload\n\x00\xfe\xff"
        f_new.write_bytes(created_payload)
        f_mod.write_text("cur-mod", encoding="utf-8")
        self._finalize_for_mode(store, cp_ref)

        real_replace = os.replace
        deleted_before_failure: list[bool] = []

        def failing_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
            if ".gb_restore_" in Path(src).name and Path(dst).resolve() == f_mod:
                deleted_before_failure.append(not f_new.exists())
                raise OSError("boom on f_mod")
            real_replace(src, dst)

        with patch.object(checkpoints.os, "replace", side_effect=failing_replace):
            res = self._restore_for_mode(store, mode, cp_ref, proj)

        self.assertEqual(deleted_before_failure, [True])
        self.assertFalse(res["ok"])
        self.assertEqual(res["restored"], [])
        self.assertEqual(res["removed"], [])
        self.assertNotIn("residual_files", res)
        self.assertTrue(f_new.is_file())
        self.assertEqual(f_new.read_bytes(), created_payload)
        self.assertEqual(f_mod.read_text(encoding="utf-8"), "cur-mod")
        self.assertEqual(self._residual_tmp_files(proj), [])

    def test_delete_then_later_failure_restores_deleted_file(self) -> None:
        for mode in ("single", "batch"):
            with self.subTest(mode=mode):
                self._run_delete_then_fail_case(mode)

    def _run_recreate_then_fail_case(self, mode: str) -> None:
        store, proj = self._new_env(f"recreate_rb_{mode}")
        f_removed_by_edit = proj / "gone.txt"
        f_mod = proj / "mod.txt"
        f_removed_by_edit.write_text("restored-from-snapshot", encoding="utf-8")
        f_mod.write_text("orig-mod", encoding="utf-8")

        cp_ref = self._capture_for_mode(store, mode, [f_removed_by_edit, f_mod])
        f_removed_by_edit.unlink()
        f_mod.write_text("cur-mod", encoding="utf-8")
        self._finalize_for_mode(store, cp_ref)

        real_replace = os.replace
        recreated_before_failure: list[bool] = []

        def failing_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
            if ".gb_restore_" in Path(src).name and Path(dst).resolve() == f_mod:
                recreated_before_failure.append(
                    f_removed_by_edit.is_file()
                    and f_removed_by_edit.read_text(encoding="utf-8") == "restored-from-snapshot"
                )
                raise OSError("boom on f_mod")
            real_replace(src, dst)

        with patch.object(checkpoints.os, "replace", side_effect=failing_replace):
            res = self._restore_for_mode(store, mode, cp_ref, proj)

        self.assertEqual(recreated_before_failure, [True])
        self.assertFalse(res["ok"])
        self.assertEqual(res["restored"], [])
        self.assertEqual(res["removed"], [])
        self.assertNotIn("residual_files", res)
        self.assertFalse(f_removed_by_edit.exists())
        self.assertEqual(f_mod.read_text(encoding="utf-8"), "cur-mod")
        self.assertEqual(self._residual_tmp_files(proj), [])

    def test_recreate_missing_file_then_later_failure_removes_it(self) -> None:
        for mode in ("single", "batch"):
            with self.subTest(mode=mode):
                self._run_recreate_then_fail_case(mode)

    def _run_rollback_oserror_case(self, mode: str) -> None:
        store, proj = self._new_env(f"residual_{mode}")
        f1 = proj / "a.txt"
        f2 = proj / "b.txt"
        f3 = proj / "c.txt"
        f1.write_text("orig-1", encoding="utf-8")
        f2.write_text("orig-2", encoding="utf-8")
        f3.write_text("orig-3", encoding="utf-8")

        cp_ref = self._capture_for_mode(store, mode, [f1, f2, f3])
        f1.write_text("cur-1", encoding="utf-8")
        f2.write_text("cur-2", encoding="utf-8")
        f3.write_text("cur-3", encoding="utf-8")
        self._finalize_for_mode(store, cp_ref)

        real_replace = os.replace

        def failing_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
            src_name = Path(src).name
            dst_path = Path(dst).resolve()
            if ".gb_restore_" in src_name and dst_path == f3:
                raise OSError("forward fail on f3")
            if ".gb_rb_" in src_name and dst_path == f2:
                raise OSError("rollback fail on f2")
            real_replace(src, dst)

        with patch.object(checkpoints.os, "replace", side_effect=failing_replace):
            res = self._restore_for_mode(store, mode, cp_ref, proj)

        self.assertFalse(res["ok"])
        self.assertEqual(res["restored"], [])
        self.assertEqual(res["removed"], [])
        self.assertEqual(len(res["errors"]), 1)
        self.assertEqual(res["errors"][0]["path"], str(f3))
        self.assertIn("residual_files", res)
        self.assertEqual(len(res["residual_files"]), 1)
        self.assertIn(str(f2), res["residual_files"][0])
        self.assertIn("rollback fail on f2", res["residual_files"][0])
        self.assertEqual(f1.read_text(encoding="utf-8"), "cur-1")
        self.assertEqual(f2.read_text(encoding="utf-8"), "orig-2")
        self.assertEqual(f3.read_text(encoding="utf-8"), "cur-3")
        self.assertEqual(self._residual_tmp_files(proj), [])

    def test_rollback_oserror_reports_residual_files_and_cleans_temp_files(self) -> None:
        for mode in ("single", "batch"):
            with self.subTest(mode=mode):
                self._run_rollback_oserror_case(mode)

    def test_write_bytes_failure_cleans_partial_temp_file(self) -> None:
        store, proj = self._new_env("write_bytes_cleanup")
        f1 = proj / "a.txt"
        f1.write_text("orig-1", encoding="utf-8")
        cp_id = store.capture([f1], action="edit", project="demo")
        self.assertIsNotNone(cp_id)
        f1.write_text("cur-1", encoding="utf-8")
        store.record_after_edit(cp_id)

        real_write_bytes = Path.write_bytes

        def partial_write_bytes(path_obj: Path, data: bytes) -> int:
            if ".gb_restore_" in path_obj.name:
                real_write_bytes(path_obj, b"partial")
                raise OSError("simulated disk full")
            return real_write_bytes(path_obj, data)

        with patch.object(Path, "write_bytes", partial_write_bytes):
            res = store.restore_checkpoint(str(cp_id), allowed_root=proj)

        self.assertFalse(res["ok"])
        self.assertEqual(res["restored"], [])
        self.assertEqual(f1.read_text(encoding="utf-8"), "cur-1")
        self.assertEqual(self._residual_tmp_files(proj), [])

    def _assert_failure_contract(
        self,
        store: CheckpointStore,
        proj: Path,
        cp_id: str,
        f_mod: Path,
        f_new: Path,
        raw_new: str,
        mode: str,
    ) -> None:
        f_mod.write_text("v2", encoding="utf-8")
        f_new.write_text("created", encoding="utf-8")
        real_replace = os.replace
        real_unlink = Path.unlink

        def fail_new_unlink(path_obj: Path, *args, **kwargs) -> None:
            if path_obj.resolve() == f_new:
                raise OSError("cannot delete f_new")
            real_unlink(path_obj, *args, **kwargs)

        def fail_mod_rb(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
            if ".gb_rb_" in Path(src).name and Path(dst).resolve() == f_mod:
                raise OSError("cannot rollback f_mod")
            real_replace(src, dst)

        with (
            patch.object(Path, "unlink", fail_new_unlink),
            patch.object(checkpoints.os, "replace", side_effect=fail_mod_rb),
        ):
            res = (
                store.restore_checkpoint(cp_id, allowed_root=proj)
                if mode == "single"
                else store.restore_checkpoints_batch([cp_id], allowed_root=proj)
            )

        expected_keys = {
            "ok",
            "undo_checkpoint_id",
            "restored",
            "removed",
            "errors",
            "residual_files",
        }
        if mode == "single":
            expected_keys.add("id")
            expected_err_path = str(f_new)
            self.assertEqual(res["id"], cp_id)
        else:
            expected_keys.add("restored_count")
            expected_err_path = raw_new
            self.assertEqual(res["restored_count"], 0)

        self.assertEqual(set(res.keys()), expected_keys)
        self.assertFalse(res["ok"])
        self.assertTrue(res["undo_checkpoint_id"])
        self.assertEqual(res["restored"], [])
        self.assertEqual(res["removed"], [])
        self.assertEqual(res["errors"][0]["path"], expected_err_path)
        self.assertEqual(len(res["residual_files"]), 1)
        self.assertIn(str(f_mod), res["residual_files"][0])
        self.assertEqual(self._residual_tmp_files(proj), [])

    def test_public_return_fields_compatibility_single_and_batch(self) -> None:
        store, proj = self._new_env("contract_ok")
        f_mod = proj / "mod.txt"
        f_new = proj / "new.txt"
        f_mod.write_text("v1", encoding="utf-8")

        cp_single = store.capture([f_mod, f_new], action="edit", project="demo")
        self.assertIsNotNone(cp_single)
        cid = str(cp_single)
        f_mod.write_text("v2", encoding="utf-8")
        f_new.write_text("created", encoding="utf-8")
        store.record_after_edit(cid)

        # Non-normalized raw paths verify single reports str(p) while batch preserves raw path_str.
        raw_mod = f"{proj.as_posix()}//mod.txt"
        raw_new = f"{proj.as_posix()}//new.txt"
        self.assertNotEqual(raw_mod, str(f_mod))
        cp_file = store.root / f"{cid}.json"
        rec = json.loads(cp_file.read_text(encoding="utf-8"))
        rec["files"][0]["path"] = raw_mod
        rec["files"][1]["path"] = raw_new
        cp_file.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")

        single_ok = store.restore_checkpoint(cid, allowed_root=proj)
        self.assertEqual(
            set(single_ok.keys()),
            {"id", "ok", "undo_checkpoint_id", "restored", "removed", "errors"},
        )
        self.assertEqual(single_ok["id"], cid)
        self.assertTrue(single_ok["ok"])
        self.assertTrue(single_ok["undo_checkpoint_id"])
        self.assertEqual(single_ok["restored"], [str(f_mod)])
        self.assertEqual(single_ok["removed"], [str(f_new)])
        self.assertEqual(single_ok["errors"], [])
        self.assertNotIn("restored_count", single_ok)
        self.assertNotIn("residual_files", single_ok)

        f_mod.write_text("v2", encoding="utf-8")
        f_new.write_text("created", encoding="utf-8")
        batch_ok = store.restore_checkpoints_batch([cid], allowed_root=proj)
        self.assertEqual(
            set(batch_ok.keys()),
            {"ok", "undo_checkpoint_id", "restored", "removed", "restored_count", "errors"},
        )
        self.assertNotIn("id", batch_ok)
        self.assertTrue(batch_ok["ok"])
        self.assertTrue(batch_ok["undo_checkpoint_id"])
        self.assertEqual(batch_ok["restored"], [raw_mod])
        self.assertEqual(batch_ok["removed"], [raw_new])
        self.assertEqual(batch_ok["restored_count"], 2)
        self.assertEqual(batch_ok["errors"], [])
        self.assertNotIn("residual_files", batch_ok)

        for mode in ("single", "batch"):
            with self.subTest(failure_contract=mode):
                self._assert_failure_contract(store, proj, cid, f_mod, f_new, raw_new, mode)

    def test_diff_checkpoints_batch_orders_latest_edited_first(self) -> None:
        import os

        store, proj = self._new_env("diff_order")
        fa = proj / "a.py"
        fb = proj / "b.py"
        fc = proj / "c.py"
        fa.write_text("a0\n", encoding="utf-8")
        fb.write_text("b0\n", encoding="utf-8")
        fc.write_text("c0\n", encoding="utf-8")

        cp1 = str(store.capture([fa, fb], action="edit", project="demo"))
        fa.write_text("a1\n", encoding="utf-8")
        fb.write_text("b1\n", encoding="utf-8")
        os.utime(fa, ns=(1_700_000_001_000_000_000, 1_700_000_001_000_000_000))
        os.utime(fb, ns=(1_700_000_002_000_000_000, 1_700_000_002_000_000_000))
        store.record_after_edit(cp1)

        cp2 = str(store.capture([fc, fa], action="edit", project="demo"))
        fc.write_text("c1\n", encoding="utf-8")
        fa.write_text("a2\n", encoding="utf-8")
        os.utime(fc, ns=(1_700_000_003_000_000_000, 1_700_000_003_000_000_000))
        os.utime(fa, ns=(1_700_000_004_000_000_000, 1_700_000_004_000_000_000))
        store.record_after_edit(cp2)

        res = store.diff_checkpoints_batch([cp1, cp2])
        self.assertEqual([d["name"] for d in res["diffs"]], ["a.py", "c.py", "b.py"])
        # Restore still uses earliest pre-image (a0, b0, c0).
        restored = store.restore_checkpoints_batch([cp1, cp2], allowed_root=proj)
        self.assertTrue(restored["ok"])
        self.assertEqual(fa.read_text(encoding="utf-8"), "a0\n")
        self.assertEqual(fb.read_text(encoding="utf-8"), "b0\n")
        self.assertEqual(fc.read_text(encoding="utf-8"), "c0\n")


if __name__ == "__main__":
    unittest.main()
