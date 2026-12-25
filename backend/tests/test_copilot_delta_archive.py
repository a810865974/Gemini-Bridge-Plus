"""Unit tests for Copilot Web incremental delta archive builder and per-tab tracker."""
from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
import zipfile

from gemini_bridge.gembridge_ext.copilot_web.driver import build_repo_archive_pdf
from gemini_bridge.gembridge_ext.copilot_web.repo_archive import (
    CHANGES_DIFF_ARCNAME,
    CopilotArchiveTracker,
    build_delta_archive_pdf,
    build_working_tree_diff,
    snapshot_repo_file_hashes,
)


def _git(cwd: Path, *args: str) -> None:
    import shutil
    git_bin = shutil.which("git") or "git"
    subprocess.run([git_bin, *args], cwd=str(cwd), check=True, capture_output=True)  # noqa: S603


class TestCopilotDeltaArchive(unittest.TestCase):
    def test_full_then_noop_then_delta_and_invalidate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            _git(repo, "init")
            _git(repo, "config", "user.email", "test@example.com")
            _git(repo, "config", "user.name", "Test")
            (repo / "a.py").write_text("print('v1')\n", encoding="utf-8")
            (repo / "b.py").write_text("print('b')\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "init")

            tracker = CopilotArchiveTracker(ttl_s=600.0, max_delta_files=10)
            full_calls = {"n": 0}

            def _fake_full(root: Path, *, output_path: Path | None = None) -> Path:
                full_calls["n"] += 1
                p = output_path or (root / f"_fake_full_{full_calls['n']}.pdf")
                p.write_bytes(b"%PDF-1.4\n")
                return p

            # 1. First turn -> full
            p1 = tracker.prepare(9222, "tab1", repo, tab_created=False, full_builder=_fake_full)
            self.assertEqual(p1.mode, "full")
            self.assertEqual(full_calls["n"], 1)
            tracker.commit(9222, "tab1", repo, p1.hashes)
            if p1.pdf_path:
                p1.pdf_path.unlink(missing_ok=True)

            # 2. Unchanged -> noop (no PDF upload)
            p2 = tracker.prepare(9222, "tab1", repo, tab_created=False, full_builder=_fake_full)
            self.assertEqual(p2.mode, "noop")
            self.assertIsNone(p2.pdf_path)
            self.assertIn("无文件变动", p2.prompt_prefix)

            # 3. Modify a.py and delete b.py -> delta PDF with DELTA_MANIFEST.json
            (repo / "a.py").write_text("print('v2')\n", encoding="utf-8")
            (repo / "b.py").unlink()
            p3 = tracker.prepare(9222, "tab1", repo, tab_created=False, full_builder=_fake_full)
            self.assertEqual(p3.mode, "delta")
            self.assertEqual(p3.changed, ["a.py"])
            self.assertEqual(p3.deleted, ["b.py"])
            self.assertIsNotNone(p3.pdf_path)
            pdf_path = p3.pdf_path
            if pdf_path is None:
                self.fail("expected delta pdf_path")
            try:
                import pymupdf
                doc = pymupdf.open(str(pdf_path))
                try:
                    zbytes = doc.embfile_get("delta.zip")
                finally:
                    doc.close()
                with zipfile.ZipFile(io.BytesIO(zbytes), "r") as zf:
                    self.assertIn("a.py", zf.namelist())
                    self.assertNotIn("b.py", zf.namelist())
                    manifest = json.loads(zf.read("DELTA_MANIFEST.json").decode("utf-8"))
                    self.assertEqual(manifest, {"changed": ["a.py"], "deleted": ["b.py"]})
            finally:
                pdf_path.unlink(missing_ok=True)
            tracker.commit(9222, "tab1", repo, p3.hashes)

            # 3b. Committing the exact same dirty changes to git must stay "noop" (no spurious delta)
            _git(repo, "add", "-A")
            _git(repo, "commit", "-m", "commit v2")
            p3b = tracker.prepare(9222, "tab1", repo, tab_created=False, full_builder=_fake_full)
            self.assertEqual(p3b.mode, "noop")
            self.assertIsNone(p3b.pdf_path)

            # 4. Invalidate -> forces full again
            tracker.invalidate(9222, "tab1", repo)
            p4 = tracker.prepare(9222, "tab1", repo, tab_created=False, full_builder=_fake_full)
            self.assertEqual(p4.mode, "full")
            self.assertEqual(full_calls["n"], 2)
            if p4.pdf_path:
                p4.pdf_path.unlink(missing_ok=True)

    def test_snapshot_and_delta_builder_handles_untracked_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            _git(repo, "init")
            (repo / "new_file.py").write_text("x = 1\n", encoding="utf-8")
            hashes = snapshot_repo_file_hashes(repo)
            self.assertIn("new_file.py", hashes)
            pdf = build_delta_archive_pdf(repo, ["new_file.py"], [])
            try:
                self.assertTrue(pdf.is_file())
            finally:
                pdf.unlink(missing_ok=True)

    def test_working_tree_diff_embedded_in_full_and_delta_archives(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            _git(repo, "init")
            _git(repo, "config", "user.email", "test@example.com")
            _git(repo, "config", "user.name", "Test")
            (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
            (repo / "b.py").write_text("y = 1\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "init")

            # Clean repo -> no diff embedded, empty prompt prefix
            self.assertEqual(build_working_tree_diff(repo), "")
            tracker = CopilotArchiveTracker(ttl_s=600.0, max_delta_files=10)
            p_clean = tracker.prepare(9222, "tab_clean", repo, tab_created=True, full_builder=build_repo_archive_pdf)
            self.assertEqual(p_clean.prompt_prefix, "")
            if p_clean.pdf_path:
                p_clean.pdf_path.unlink(missing_ok=True)

            # Dirty two files + one untracked; target_files scopes diff strictly to a.py (and ignores outside-repo paths)
            (repo / "a.py").write_text("x = 2\n", encoding="utf-8")
            (repo / "b.py").write_text("y = 2\n", encoding="utf-8")
            (repo / "c.py").write_text("z = 3\n", encoding="utf-8")
            scoped = build_working_tree_diff(repo, target_files=["a.py", "../outside.py"])
            self.assertIn("# Scoped diff", scoped)
            self.assertIn("a.py", scoped)
            self.assertNotIn("b.py", scoped)
            self.assertNotIn("c.py", scoped)
            self.assertEqual(build_working_tree_diff(repo, target_files=["../outside.py"]), "")

            # File/line-boundary truncation marks header + footer cleanly
            truncated = build_working_tree_diff(repo, max_bytes=260)
            self.assertTrue(truncated.startswith("# [TRUNCATED:"))
            self.assertIn("truncated at file/line boundary", truncated)

            # Custom full_builder without diff_text must not advertise _ARCPILOT_CHANGES.diff in prompt_prefix
            def _legacy_builder(r: Path, *, output_path: Path | None = None) -> Path:
                p = output_path or (r / "_legacy.pdf")
                p.write_bytes(b"%PDF-1.4\n")
                return p

            p_legacy = tracker.prepare(9222, "tab_legacy", repo, tab_created=True, full_builder=_legacy_builder)
            self.assertEqual(p_legacy.prompt_prefix, "")
            if p_legacy.pdf_path:
                p_legacy.pdf_path.unlink(missing_ok=True)

            full_diff = build_working_tree_diff(repo)
            self.assertIn("a.py", full_diff)
            self.assertIn("b.py", full_diff)
            self.assertIn("# - c.py", full_diff)

            p_full = tracker.prepare(
                9222, "tab_diff", repo, tab_created=True, full_builder=build_repo_archive_pdf,
                target_files=["a.py"],
            )
            self.assertEqual(p_full.mode, "full")
            self.assertIn(CHANGES_DIFF_ARCNAME, p_full.prompt_prefix)
            assert p_full.pdf_path is not None
            try:
                import pymupdf
                doc = pymupdf.open(str(p_full.pdf_path))
                try:
                    zbytes = doc.embfile_get(f"{repo.name}.zip")
                finally:
                    doc.close()
                with zipfile.ZipFile(io.BytesIO(zbytes), "r") as zf:
                    self.assertIn(CHANGES_DIFF_ARCNAME, zf.namelist())
                    embedded = zf.read(CHANGES_DIFF_ARCNAME).decode("utf-8")
                    self.assertIn("-x = 1", embedded)
                    self.assertIn("+x = 2", embedded)
                    self.assertNotIn("b.py", embedded)
            finally:
                p_full.pdf_path.unlink(missing_ok=True)
            tracker.commit(9222, "tab_diff", repo, p_full.hashes)

            # Subsequent edit -> delta mode also carries updated _ARCPILOT_CHANGES.diff
            (repo / "a.py").write_text("x = 3\n", encoding="utf-8")
            p_delta = tracker.prepare(
                9222, "tab_diff", repo, tab_created=False, full_builder=build_repo_archive_pdf,
                target_files=["a.py"],
            )
            self.assertEqual(p_delta.mode, "delta")
            self.assertIn(CHANGES_DIFF_ARCNAME, p_delta.prompt_prefix)
            assert p_delta.pdf_path is not None
            try:
                import pymupdf
                doc = pymupdf.open(str(p_delta.pdf_path))
                try:
                    zbytes = doc.embfile_get("delta.zip")
                finally:
                    doc.close()
                with zipfile.ZipFile(io.BytesIO(zbytes), "r") as zf:
                    self.assertIn(CHANGES_DIFF_ARCNAME, zf.namelist())
                    embedded = zf.read(CHANGES_DIFF_ARCNAME).decode("utf-8")
                    self.assertIn("+x = 3", embedded)
            finally:
                p_delta.pdf_path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
