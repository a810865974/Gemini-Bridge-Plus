"""Project instructions, review receipts, readonly hygiene and incremental architecture checks."""
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from gemini_bridge.gembridge_ext.hub_mcp_tools import _project_agent_job_for_model
from gemini_bridge.gembridge_ext.multi_engine.delegate_guard import (
    build_review_policy,
    classify_closed_loop_review,
    evaluate_delegate_guard,
)
from gemini_bridge.gembridge_ext.multi_engine.delegate_review import is_high_risk_task
from gemini_bridge.gembridge_ext.multi_engine.job_finalizer import finalize_terminal_job
from gemini_bridge.gembridge_ext.multi_engine.job_registry import JobRegistry
from gemini_bridge.gembridge_ext.multi_engine.job_runner import _JobRunState, _build_job_prompt
from gemini_bridge.gembridge_ext.multi_engine.manager import MultiEngineManager
from gemini_bridge.gembridge_ext.multi_engine.project_instructions import load_project_instructions


class GovernanceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.file = self.root / "GEMINI.md"

    def test_instructions(self):
        self.assertEqual(load_project_instructions(self.root), "")
        self.file.write_text("约定", encoding="utf-8")
        block = load_project_instructions(self.root)
        self.assertIn(sha256(self.file.read_bytes()).hexdigest(), block)
        self.assertIn("约定", block)
        self.assertIn("系统安全边界", block)
        with patch(
            "gemini_bridge.gembridge_ext.multi_engine.project_instructions.read_safe_instructions_bytes",
            side_effect=AssertionError("cache miss"),
        ):
            self.assertEqual(load_project_instructions(self.root), block)
        self.file.write_text("新" * 6000, encoding="utf-8")
        changed = load_project_instructions(self.root)
        self.assertIn("新", changed)
        self.assertLessEqual(len(changed.encode("utf-8")), 16384)
        self.assertIn("[truncated: exceeded 16384 bytes]", changed)
        self.assertEqual(load_project_instructions(self.root / "child" / ".."), "")
        with patch.object(Path, "is_symlink", return_value=True):
            self.assertEqual(load_project_instructions(self.root), "")

    def test_prompt_engines(self):
        self.file.write_text("项目标记\n## 验证\n本地命令", encoding="utf-8")
        for engine in ("codex", "agy", "gemini_web", "copilot_web"):
            with self.subTest(engine=engine):
                args = dict(
                    readonly=True, norm_verify_cmds=[], target_files=[], anchors=[], eng=engine,
                    project_root=self.root, compact_prompt=False,
                    inject_repo_map=False, project_id="demo", visible_prompt="请审查",
                    session_route=SimpleNamespace(handoff_block=""), relay_clean="",
                    auto_outline_block="outline", guard_enabled=True, tracked_files=[],
                    prompt_max_chars=120000,
                )
                prompt = _build_job_prompt(**args, effective_conv_id="")
                self.assertIn("项目标记", prompt)
                followup = _build_job_prompt(**args, effective_conv_id="continued")
                self.assertNotIn("项目标记", followup)
                self.assertIn("请审查", followup)
                self.assertIn("outline", prompt)
                if engine == "copilot_web":
                    self.assertNotIn("本地命令", prompt)
                    self.assertNotIn("@Gemini Bridge", prompt)
                    self.assertNotIn("[Bridge Execution Constraints]", prompt)

    def test_policy_watermark_compatibility(self):
        for mode, reason, expected_tag in (
            ("off", "disabled_by_config", "off"),
            ("smart", "review_engine_unavailable", "off(unavailable)"),
        ):
            self.assertEqual(classify_closed_loop_review(mode, gemini_web_enabled=False), (expected_tag, "off"))
            policy = build_review_policy(mode, gemini_web_enabled=False, changed_files=["a.py"])
            self.assertEqual(policy["mode"], mode)
            self.assertEqual(policy["decision"], "off")
            self.assertEqual(policy["reason"], reason)

    def test_terminal_policy_projection(self):
        for code, state in ((None, "not_run"), (0, "passed"), (1, "failed")):
            job = dict(jobId="j", badge="b", engine="codex", readonly=False, notes=[],
                       changedFiles=["a.py"], verifyExitCode=code)
            result = finalize_terminal_job(
                Mock(state=self.root), job, final_status="completed", final_digest="", assistant_text="",
                diff_info={}, verify_summary="", active_watchdog=None, engine_invoked=True,
                save_session_fn=Mock(), now_iso_fn=lambda: "", format_efficiency_fn=Mock(),
                get_config_fn=Mock(return_value={"geminiWebEnabled": False}),
            )
            policy = _project_agent_job_for_model(result)["reviewPolicy"]
            self.assertEqual(policy["verification"], state)
            self.assertEqual(policy["jobId"], "j")
            self.assertEqual(policy["reason"], "verification_failed" if code else "review_engine_unavailable")

    def test_review_all_terminal_gates_and_listing(self):
        for readonly, status, files, code, reason in (
            (True, "completed", ["a.py"], 0, "readonly"),
            (False, "failed", ["a.py"], 0, "not_completed"),
            (False, "completed", [], 0, "no_changes"),
            (False, "completed", ["a.py"], 1, "verification_failed"),
            (False, "completed", ["a.py"], 0, "all"),
        ):
            with self.subTest(reason=reason):
                job = dict(jobId="j", badge="b", engine="codex", readonly=readonly, notes=[],
                           changedFiles=files, verifyExitCode=code, reviewPolicy={"decision": "needed"})
                mgr = Mock(state=self.root)
                mgr._build_l0_digest.return_value = "ok"
                result = finalize_terminal_job(
                    mgr, job, final_status=status, final_digest="ok", assistant_text="",
                    diff_info={}, verify_summary="", active_watchdog=None, engine_invoked=True,
                    save_session_fn=Mock(), now_iso_fn=lambda: "", format_efficiency_fn=Mock(),
                    get_config_fn=Mock(return_value={"geminiWebClosedLoopReview": "all"}),
                )
                reg = JobRegistry()
                reg.jobs["j"] = result
                listed = MultiEngineManager.list_jobs(SimpleNamespace(_job_registry=reg))[0]
                self.assertEqual(any("[闭环审查" in note for note in result["notes"]), reason == "all")
                if readonly:
                    self.assertNotIn("reviewPolicy", result)
                    self.assertNotIn("reviewPolicy", listed)
                    continue
                policy = result["reviewPolicy"]
                self.assertEqual(listed["reviewPolicy"], policy)
                self.assertEqual(policy["decision"], "needed" if reason == "all" else "skip")
                self.assertEqual(policy["reason"], reason)

    def test_high_risk_file_facts(self):
        self.assertTrue(is_high_risk_task("", {"all_files": ["manager.py"], "effective_files": ["a.py"]}))
        self.assertTrue(is_high_risk_task("", {"all_files": [], "effective_files": ["auth.py"]}))
        self.assertFalse(is_high_risk_task("", {"all_files": ["a.py"]}))

    def test_readonly_outline_and_limits(self):
        (self.root / "big.py").write_text("def important():\n    pass\n" + "# line\n" * 500, encoding="utf-8")
        targets = ["big.py"] + [f"file{i}.py" for i in range(24)]
        args = dict(engine="codex", prompt="", project_root=self.root, anchors=[],
                    effort="medium", prev_sess=None, effective_conv_id="")
        decision = evaluate_delegate_guard(**args, target_files=targets, readonly=True)
        self.assertIn("important", decision.auto_outline_block)
        self.assertEqual(len(decision.file_facts["all_files"]), 25)
        small = evaluate_delegate_guard(**args, target_files=targets[:5], readonly=True)
        self.assertNotIn("5–8", " ".join(small.notes))
        self.assertEqual(len(evaluate_delegate_guard(**args, target_files=targets).file_facts["all_files"]), 25)
        with self.assertRaises(ValueError):
            evaluate_delegate_guard(**{**args, "prompt": "x" * 120_001}, target_files=targets)

    def test_action_zh_aligned_with_shared_labels(self):
        import re
        from gemini_bridge.gembridge_ext.ops_groups import ACTION_ZH

        labels_js = (Path(__file__).resolve().parents[2] / "desktop_ui_v2" / "shared_labels.js").read_text(encoding="utf-8")
        match = re.search(r"const ACTION_ZH = Object\.freeze\(\{(.*?)\}\);", labels_js, re.S)
        self.assertIsNotNone(match)
        js_map = dict(re.findall(r'([a-z0-9_]+)\s*:\s*"([^"]+)"', match.group(1)))
        self.assertEqual(ACTION_ZH.get("run_checks"), "并发验证")
        self.assertEqual(ACTION_ZH, js_map)

    def test_reuse_task_detail_window_stale_and_fallback(self):
        from gemini_bridge.desktop_ui import _reuse_task_detail_window

        assets = Mock()
        assets.task_detail_url.return_value = "http://local/task_detail.html?taskId=t1"

        dw_stale = Mock()
        dw_stale.evaluate_js.return_value = "stale"
        res_stale = _reuse_task_detail_window(dw_stale, assets, "t1", 5)
        self.assertEqual(res_stale, {"ok": True, "created": False, "stale": True})
        dw_stale.load_url.assert_not_called()
        dw_stale.show.assert_not_called()
        dw_stale.restore.assert_not_called()

        dw_loaded = Mock()
        dw_loaded.evaluate_js.return_value = "loaded"
        res_loaded = _reuse_task_detail_window(dw_loaded, assets, "t1", 6)
        self.assertEqual(res_loaded, {"ok": True, "created": False})
        dw_loaded.load_url.assert_not_called()
        dw_loaded.show.assert_called_once_with()
        dw_loaded.restore.assert_called_once_with()

        dw_unavail = Mock()
        dw_unavail.evaluate_js.return_value = "unavailable"
        res_unavail = _reuse_task_detail_window(dw_unavail, assets, "t1", 7)
        self.assertEqual(res_unavail, {"ok": True, "created": False})
        dw_unavail.load_url.assert_called_once_with("http://local/task_detail.html?taskId=t1")
        dw_unavail.show.assert_called_once_with()
        dw_unavail.restore.assert_called_once_with()

    def test_timeline_checkpoints_respect_project_boundary(self):
        from gemini_bridge.gembridge_ext.task_progress import TaskProgressStore, build_unified_timeline

        store = TaskProgressStore(self.root)
        store.update_todos(
            [{"content": "Alpha work", "status": "completed"}],
            project="proj_a",
            title="Task A",
        )
        ts = store.get_state()["tasks"][0]["createdAt"]
        cps = [
            {"id": "cp_b", "createdAt": ts, "project": "proj_b", "action": "edit", "files": [{"path": "b.py"}]},
            {"id": "cp_empty", "createdAt": ts, "project": "", "action": "edit", "files": [{"path": "c.py"}]},
            {"id": "cp_a", "createdAt": ts, "project": "proj_a", "action": "edit", "files": [{"path": "a.py"}]},
        ]
        timeline = build_unified_timeline(self.root, None, limit=20, checkpoints=cps)["items"]
        task_a = next(item for item in timeline if item["kind"] == "task" and item["project"] == "proj_a")
        self.assertEqual(task_a["checkpointIds"], ["cp_a"])
        synth_b = next(item for item in timeline if item["kind"] == "edit_group" and item["project"] == "proj_b")
        self.assertEqual(synth_b["checkpointIds"], ["cp_b"])
        synth_empty = next(item for item in timeline if item["kind"] == "edit_group" and item["project"] == "")
        self.assertEqual(synth_empty["checkpointIds"], ["cp_empty"])


class TerminalWatermarkTests(unittest.IsolatedAsyncioTestCase):
    async def test_terminal_uses_live_configuration(self):
        job = dict.fromkeys("model effort threadId checkpointId verifyExitCode fullLogPath tokenUsage quotaAfter".split())
        job.update(status="completed", badge="b", changedFiles=[], error="", digest="ok")
        state = SimpleNamespace(mgr=Mock(), job=job, job_id="j", eng="codex", grace=0, done_ev=Mock(), cfg={})
        state.done_ev.is_set.return_value = True
        state.mgr.get_pilot_guard_watermark.return_value = "live"
        result = await _JobRunState._wait_for_result(state)
        state.mgr.get_pilot_guard_watermark.assert_called_once_with()
        self.assertEqual(result["pilotGuard"], "live")


class ArchitectureTests(unittest.TestCase):
    script = Path(__file__).resolve().parents[2] / "scripts" / "check_arch_guard.py"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.git("init", "-q")
        self.write("old.py", "# old\n" * 850)
        self.write("edge.js", "// edge\n" * 800)
        self.write(".gitattributes", "long.py -text\n")
        (self.root / "long.py").write_bytes(b"def old():\r\n" + b"    pass\r\n" * 150)
        self.write("backend/tests/test_gembridge_ext.py", "class Tests:\n    def test_old(self): pass\n")
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "commit", "-qm", "baseline", "--no-gpg-sign")

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.root, check=True)  # noqa: S603,S607

    def write(self, name, body):
        file = self.root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(body, encoding="utf-8")

    def guard(self, expected, *files):
        args = ["--files", *files] if files else []
        result = subprocess.run(  # noqa: S603
            [sys.executable, "-B", str(self.script), *args], cwd=self.root, capture_output=True,
            encoding="utf-8", errors="replace", check=False,
        )
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        if expected:
            self.assertIn("ERROR:", result.stdout)
        return result.stdout

    def test_limits_and_untracked(self):
        self.write("new.py", "#\n" * 801)
        self.write("tests/test_new.py", "#\n" * 1001)
        self.write("edge.js", "//\n" * 801)
        report = self.guard(1)
        for name in ("new.py", "tests/test_new.py", "edge.js"):
            self.assertIn(name, report)
        self.write("old.py", "# fix\n" * 850)
        self.guard(0, "old.py")
        self.write("old.py", "# fix\n" * 930)
        self.guard(0, "old.py")
        self.write("old.py", "# fix\n" * 931)
        self.guard(1, "old.py")

    def test_functions(self):
        old = "def old():\n" + "    pass\n" * 150
        (self.root / "long.py").write_bytes(("# unrelated\n" + old.rstrip()).encode("utf-8"))
        self.guard(0)
        self.write("long.py", old + "    return\n")
        self.guard(1)
        self.write("new.py", "async def new():\n" + "    pass\n" * 120)
        self.assertIn("WARNING", self.guard(0, "new.py"))
        self.write("new.py", "async def new():\n" + "    pass\n" * 150)
        self.guard(1, "new.py")

    def test_upstream_and_legacy_tests(self):
        for path in ("backend/gemini_bridge/gembridge_ext/mcp_hub.py",
                     "backend/gemini_bridge/gembridge_ext/mcp_discovery.py",
                     "extension/src/bridge_overlay.js"):
            self.write(path, "#\n" * 1200)
        self.guard(0)
        legacy = "backend/tests/test_gembridge_ext.py"
        edited = 'class Tests:\n    def test_old(self, value=None): pass\n"""\ndef test_fake(): pass\n"""\n'
        self.write(legacy, edited)
        self.guard(0)
        self.write(legacy, edited + "async def test_more(): pass\n")
        self.assertIn("test_more", self.guard(1))
