"""Regression tests for Batch 2: inspect batch limits, truncation visibility, partial anchor inlining, digest & instructions."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from gemini_bridge.gembridge_ext import config as token_config  # noqa: E402
from gemini_bridge.gembridge_ext.multi_engine import common, digest, job_runner, project_instructions, prompt_hygiene  # noqa: E402
from gemini_bridge.gembridge_ext.power_pack import project_inspect_impl  # noqa: E402


class TestBatch2HygieneAndInspect(unittest.TestCase):
    def test_project_inspect_batch_limits_and_explicit_truncation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for i in range(28):
                (root / f"m{i:02d}.py").write_text(f"def fn_{i}():\n    return {i}\n", encoding="utf-8")

            # 24 items succeed with zero truncation flags
            res_ok = project_inspect_impl(
                root,
                read_items=[{"path": f"m{i:02d}.py", "start_line": 1, "max_lines": 5} for i in range(24)],
                outline_files=[f"m{i:02d}.py" for i in range(24)],
                read_symbols=[{"path": f"m{i:02d}.py", "symbol": f"fn_{i}"} for i in range(24)],
            )
            self.assertEqual(len(res_ok["reads"]), 24)
            self.assertEqual(len(res_ok["outlines"]), 24)
            self.assertEqual(len(res_ok["symbols"]), 24)
            self.assertNotIn("truncated", res_ok)
            self.assertNotIn("omitted_items", res_ok)

            # >24 items (and >12 grep_queries) report explicit truncation metadata
            res_trunc = project_inspect_impl(
                root,
                read_items=[{"path": f"m{i:02d}.py", "start_line": 1, "max_lines": 5} for i in range(27)],
                outline_files=[f"m{i:02d}.py" for i in range(26)],
                read_symbols=[{"path": f"m{i:02d}.py", "symbol": f"fn_{i}"} for i in range(25)],
                grep_queries=[f"fn_{i}" for i in range(15)],
            )
            self.assertEqual(len(res_trunc["reads"]), 24)
            self.assertEqual(len(res_trunc["outlines"]), 24)
            self.assertEqual(len(res_trunc["symbols"]), 24)
            self.assertEqual(len(res_trunc["grep"]), 12)
            self.assertTrue(res_trunc.get("truncated"))
            self.assertTrue(res_trunc.get("read_items_truncated"))
            self.assertEqual(res_trunc.get("omitted_read_items"), 3)
            self.assertEqual(res_trunc.get("omitted_outline_files"), 2)
            self.assertEqual(res_trunc.get("omitted_read_symbols"), 1)
            self.assertEqual(res_trunc.get("omitted_grep_queries"), 3)
            self.assertEqual(
                res_trunc.get("omitted_items"),
                {"grep_queries": 3, "outline_files": 2, "read_items": 3, "read_symbols": 1},
            )

    def test_prompt_hygiene_limits_truncation_markers_and_no_micromanagement(self) -> None:
        many_files = [f"src/f{i:02d}.py" for i in range(30)]
        many_anchors = [{"path": f"src/f{i:02d}.py", "lines": "1-10"} for i in range(35)]

        gw = prompt_hygiene.build_hygiene_prefix(
            readonly=True,
            engine="gemini_web",
            target_files=many_files,
            anchors=many_anchors,
            project_name="demo",
        )
        self.assertIn("(+6 more)", gw)
        self.assertIn("(+3 more anchors)", gw)
        # Gemini Web read_items aligned to 24
        marker = 'read_items='
        start_idx = gw.index(marker) + len(marker)
        end_idx = gw.index(")", start_idx)
        parsed_items = json.loads(gw[start_idx:end_idx])
        self.assertEqual(len(parsed_items), 24)

        ro_codex = prompt_hygiene.build_hygiene_prefix(
            readonly=True,
            engine="codex",
            target_files=many_files,
            anchors=many_anchors,
            compact_prompt=True,
        )
        self.assertIn("(+6 more)", ro_codex)
        self.assertIn("(+3 more anchors)", ro_codex)
        self.assertNotIn("within 8-10", ro_codex)

        wr_codex = prompt_hygiene.build_hygiene_prefix(
            readonly=False,
            has_verify_cmd=True,
            verify_cmds=["python -m unittest"],
            engine="codex",
        )
        wr_agy_noverify = prompt_hygiene.build_hygiene_prefix(
            readonly=False,
            has_verify_cmd=False,
            engine="agy",
        )
        wr_followup = prompt_hygiene.build_hygiene_prefix(
            readonly=False,
            has_verify_cmd=True,
            engine="codex",
            is_followup=True,
        )
        for text in (wr_codex, wr_agy_noverify, wr_followup):
            self.assertNotIn("at most ONE combined shell command", text)
            self.assertNotIn("at most 1 combined", text)
            self.assertNotIn("1-command", text)

    def test_inline_anchor_slices_partial_budget_and_write_mode_enabled(self) -> None:
        self.assertEqual(common.INLINE_ANCHOR_MAX_LINES, 300)
        self.assertFalse(hasattr(common, "IDLE_REAP_SEC"))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "big.py").write_text("\n".join(f"big_{i} = {i}" for i in range(1, 401)), encoding="utf-8")
            (root / "small.py").write_text("\n".join(f"small_{i} = {i}" for i in range(1, 31)), encoding="utf-8")
            (root / "mid.py").write_text("\n".join(f"mid_{i} = {i}" for i in range(1, 201)), encoding="utf-8")

            # Oversized anchor (350 lines > 300) is skipped without aborting valid anchors
            anchors = [
                {"path": "big.py", "lines": "1-350"},
                {"path": "small.py", "lines": "1-20"},
                {"path": "mid.py", "lines": "1-180"},
            ]
            out = prompt_hygiene._inline_anchor_slices("Task", anchors, root)
            self.assertNotIn("big.py#L1-350", out)
            self.assertIn("small.py#L1-20", out)
            self.assertIn("mid.py#L1-180", out)
            self.assertIn("20: small_20 = 20", out)
            self.assertIn("180: mid_180 = 180", out)

            # Write-mode (readonly=False) CLI prompt also auto-inlines anchors
            write_prompt = job_runner._build_job_prompt(
                readonly=False,
                norm_verify_cmds=[],
                target_files=["small.py"],
                anchors=[{"path": "small.py", "lines": "1-5"}],
                eng="codex",
                effective_conv_id="",
                project_root=root,
                compact_prompt=True,
                inject_repo_map=False,
                project_id="demo",
                visible_prompt="Edit small.py",
                session_route=SimpleNamespace(handoff_block=""),
                relay_clean="",
                auto_outline_block="",
                guard_enabled=False,
                tracked_files=[],
                prompt_max_chars=120_000,
            )
            self.assertIn("small.py#L1-5", write_prompt)
            self.assertIn("5: small_5 = 5", write_prompt)

    def test_digest_changed_files_no_silent_20_cap_and_write_cap_2400(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp).resolve()
            token_config.save_token_policy(state, {"enabled": True, "engineL0Distill": True})
            changed_25 = [f"src/file_{i:02d}.py" for i in range(25)]
            long_assistant = "X" * 1800 + "TAIL_RISK_MARKER"
            job = {
                "jobId": "j1",
                "badge": "Codex",
                "status": "completed",
                "readonly": False,
                "verifyExitCode": 0,
                "changedFiles": changed_25,
                "notes": [],
            }
            l0 = digest.build_l0_digest(
                state_dir=state,
                job=job,
                assistant_text=long_assistant,
                diff_info={"changedFiles": changed_25},
                verify_summary="OK",
            )
            self.assertIn("TAIL_RISK_MARKER", l0)
            self.assertIn("src/file_24.py", l0)
            job["digest"] = l0
            self.assertEqual(digest.expand_digest(digest.compact_digest(job)), l0)

            # >100 changed files appends explicit (+N more) and round-trips through compact/expand
            changed_105 = [f"src/f{i:03d}.py" for i in range(105)]
            job2 = {**job, "changedFiles": changed_105}
            l0_big = digest.build_l0_digest(
                state_dir=state,
                job=job2,
                assistant_text="done",
                diff_info={"changedFiles": changed_105},
                verify_summary="",
            )
            self.assertIn("(+5 more)", l0_big)
            job2["digest"] = l0_big
            self.assertEqual(digest.expand_digest(digest.compact_digest(job2)), l0_big)

    def test_project_instructions_16384_byte_cap_and_truncation_notice(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            # 6000 ASCII chars (>4000 old cap, <16384 new byte cap) must NOT be truncated
            (root / "GEMINI.md").write_text("A" * 6000 + "END_MARKER", encoding="utf-8")
            full = project_instructions.load_project_instructions(root)
            self.assertIn("END_MARKER", full)
            self.assertNotIn("[truncated: exceeded 16384 bytes]", full)

            # >16384 UTF-8 bytes must truncate cleanly with notice and stay <= 16384 bytes
            (root / "GEMINI.md").write_text("规" * 7000, encoding="utf-8")
            capped = project_instructions.load_project_instructions(root)
            self.assertLessEqual(len(capped.encode("utf-8")), 16384)
            self.assertIn("[truncated: exceeded 16384 bytes]", capped)


if __name__ == "__main__":
    unittest.main()
