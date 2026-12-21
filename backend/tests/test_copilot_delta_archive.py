"""Unit tests for Copilot Web incremental delta archive builder and per-tab tracker."""
from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
import zipfile

from gemini_bridge.gembridge_ext.copilot_web.repo_archive import (
    CopilotArchiveTracker,
    build_delta_archive_pdf,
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


if __name__ == "__main__":
    unittest.main()
