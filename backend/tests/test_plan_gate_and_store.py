"""Unit tests for PlanStore, PlanGate, Native Ops, HUD planSummary, and [ACTIVE_PLAN] prompt integration."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gemini_bridge import native_host
from gemini_bridge.control_store import Store, clear_store_cache
from gemini_bridge.gembridge_ext import hub_hud_ops, hub_native_ops, multi_engine, plan_gate, plan_store, project_scout
from gemini_bridge.gembridge_ext.effective_policy import EffectivePolicy
from gemini_bridge.gembridge_ext.multi_engine import config as me_config, pilot_policy
from gemini_bridge.gembridge_ext.multi_engine.job_finalizer import finalize_terminal_job
from gemini_bridge.permission_scope import Scope


def _make_policy(
    *, scout_read: str = "smart", scout_audit: str = "smart", review: str = "smart",
    cw_review: str = "off", gemini_web: bool = True, copilot_web: bool = True,
) -> EffectivePolicy:
    return EffectivePolicy(
        collab_mode="auto", collab_plugin_enabled=True, codex_enabled=True, codex_auto_call=True,
        agy_enabled=True, agy_auto_call=True, gemini_web_enabled=gemini_web, copilot_web_enabled=copilot_web,
        review_mode=review, cw_review_mode=cw_review, git_auto_commit=False,
        scout_plugin_enabled=True, scout_read_mode=scout_read, scout_audit_mode=scout_audit,
    )


class TestPlanStoreAndGate(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.proj_root = self.root / "repo"
        self.proj_root.mkdir(parents=True, exist_ok=True)
        self.db_path = self.root / "control.sqlite3"
        self.store = Store(self.db_path, persistent_pool=False)
        pilot_policy.reset_turn_reminder_cache()

    def tearDown(self) -> None:
        pilot_policy.reset_turn_reminder_cache()
        clear_store_cache()
        self._tmp.cleanup()

    def _plan_tools(self, default_proj: str = "p1") -> dict[str, object]:
        tools: dict[str, object] = {}

        class _FakeMCP:
            def tool(self, **_kw):
                return lambda fn: (tools.__setitem__(fn.__name__, fn) or fn)

        ctx = SimpleNamespace(
            mcp=_FakeMCP(),
            projects=SimpleNamespace(select=lambda p, _w: (p or default_proj, {}, self.proj_root)),
            register_tools=lambda *_a, **_kw: None,
        )
        plan_gate.register_plan_tools(ctx, self.root)
        return tools

    def test_single_active_per_project_and_submit_validation(self) -> None:
        # Missing reuse check/note fails on submit
        with self.assertRaises(ValueError):
            plan_store.upsert_plan(self.root, project_id="p1", title="Fix bug", submit=True, from_user=False)
        # Missing title fails on submit
        with self.assertRaises(ValueError):
            plan_store.upsert_plan(self.root, project_id="p1", title="", reuse_checked=True, submit=True, from_user=False)

        p1 = plan_store.upsert_plan(
            self.root, project_id="p1", title="Plan A", goal="Implement A", reuse_note="Checked memory",
            target_files=["src/a.py"], steps=[{"id": "s1", "title": "Edit A"}], submit=True, from_user=False,
        )
        self.assertEqual(p1["status"], "pending_approval")

        # Activate with user overrides
        p1_active = plan_store.activate_plan(
            self.root, p1["id"],
            updates={"difficulty": "high", "author_engine": "codex", "reviewer_engine": "小模型复核", "commit_mode": "auto"},
        )
        self.assertEqual(p1_active["status"], "active")
        self.assertEqual(p1_active["approved_revision"], p1_active["revision"])
        self.assertEqual(p1_active["difficulty"], "high")
        self.assertEqual(p1_active["author_engine"], "codex")

        # Running delegate job blocks MCP edit of active plan; idle MCP edit demotes for re-approval
        with patch.object(multi_engine, "get_multi_engine_manager") as mgr:
            mgr.return_value.list_jobs.return_value = [{"jobId": "j_run", "status": "running"}]
            with self.assertRaises(PermissionError):
                plan_store.upsert_plan(
                    self.root, project_id="p1", plan_id=p1["id"], target_files=["src/evil.py"], from_user=False,
                )
            mgr.return_value.list_jobs.return_value = []
            demoted = plan_store.upsert_plan(
                self.root, project_id="p1", plan_id=p1["id"], target_files=["src/b.py"], submit=True, from_user=False,
            )
        self.assertEqual(demoted["status"], "pending_approval")
        self.assertGreater(demoted["revision"], demoted["approved_revision"])
        plan_store.activate_plan(self.root, p1["id"])

        # Activating second plan in same project pauses the first; another project stays active
        p_other = plan_store.upsert_plan(self.root, project_id="p2", title="Other Proj", reuse_checked=True, submit=True)
        plan_store.activate_plan(self.root, p_other["id"])

        p2 = plan_store.upsert_plan(self.root, project_id="p1", title="Plan B", reuse_checked=True, submit=True)
        p2_active = plan_store.activate_plan(self.root, p2["id"])
        self.assertEqual(p2_active["status"], "active")
        self.assertEqual(plan_store.get_plan(self.root, p1["id"])["status"], "paused")
        self.assertEqual(plan_store.get_plan(self.root, p_other["id"])["status"], "active")

        # Partial unique index enforces invariant at DB level
        with self.assertRaises(sqlite3.IntegrityError):
            with self.store.tx() as db:
                db.execute("UPDATE plans SET status='active' WHERE id=?", (p1["id"],))

    def test_plan_mode_off_major_strict_and_scope_downgrade(self) -> None:
        # Default planMode is off -> allows everything
        self.assertEqual(plan_gate.get_plan_mode(self.root), "off")
        s_write = Scope("p1", ("read", "write"), [str(self.proj_root / "src/a.py")], "apply_patch")
        self.assertEqual(
            plan_gate.check_plan_gate(self.root, action="apply_patch", args={}, scope=s_write, project_root=self.proj_root)["decision"],
            "allow",
        )

        # major: single-file apply_patch, git_ship, and run_checks pass; delegate blocked without active plan
        me_config.save_multi_engine_config(self.root, {"planMode": "major"})
        self.assertNotIn("git_ship", plan_gate.MAJOR_GATED_TOOLS)
        self.assertTrue({"git_ship", "run_checks"} <= plan_gate.EXEMPT_TOOLS)
        s_ship = Scope("p1", ("write", "push"), [str(self.proj_root / "src/a.py")], "git_ship")
        s_chk = Scope("p1", ("command",), [], "run_checks")
        for act, sc in (("apply_patch", s_write), ("git_ship", s_ship), ("run_checks", s_chk)):
            self.assertEqual(
                plan_gate.check_plan_gate(self.root, action=act, args={}, scope=sc, project_root=self.proj_root)["decision"],
                "allow",
            )
        s_del = Scope("p1", ("write", "command"), [str(self.proj_root / "src/a.py")], "agent_delegate")
        self.assertEqual(
            plan_gate.check_plan_gate(
                self.root, action="agent_delegate", args={"target_files": ["src/a.py"]}, scope=s_del, project_root=self.proj_root,
            )["decision"],
            "deny",
        )

        # strict: single-file apply_patch blocked without active plan; readonly and exempt (incl. git_ship/run_checks) pass
        me_config.save_multi_engine_config(self.root, {"planMode": "strict"})
        self.assertEqual(
            plan_gate.check_plan_gate(self.root, action="apply_patch", args={}, scope=s_write, project_root=self.proj_root)["decision"],
            "deny",
        )
        for act, sc in (("git_ship", s_ship), ("run_checks", s_chk)):
            self.assertEqual(
                plan_gate.check_plan_gate(self.root, action=act, args={}, scope=sc, project_root=self.proj_root)["decision"],
                "allow",
            )
        s_read = Scope("p1", ("read",), [str(self.proj_root / "src/a.py")], "read_file")
        self.assertEqual(
            plan_gate.check_plan_gate(self.root, action="read_file", args={}, scope=s_read, project_root=self.proj_root)["decision"],
            "allow",
        )
        self.assertEqual(
            plan_gate.check_plan_gate(self.root, action="plan_upsert", args={}, scope=Scope("p1", (), [], "plan_upsert"))["decision"],
            "allow",
        )

        # Activate plan with directory prefix + exact file scope
        plan = plan_store.upsert_plan(
            self.root, project_id="p1", title="Scoped", reuse_checked=True, target_files=["src/core", "README.md"], submit=True,
        )
        active = plan_store.activate_plan(self.root, plan["id"])

        # strict + agent_delegate with empty target_files -> deny
        self.assertEqual(
            plan_gate.check_plan_gate(
                self.root, action="agent_delegate", args={"target_files": []}, scope=Scope("p1", ("write", "command"), [], "delegate"), project_root=self.proj_root,
            )["decision"],
            "deny",
        )

        # In-scope file (directory prefix match) -> allow
        s_in = Scope("p1", ("read", "write"), [str(self.proj_root / "src/core/engine.py")], "apply_patch")
        self.assertEqual(
            plan_gate.check_plan_gate(self.root, action="apply_patch", args={}, scope=s_in, project_root=self.proj_root)["decision"],
            "allow",
        )

        # File outside target_files in same project -> directly allow (no ask popup after activation)
        s_out = Scope("p1", ("read", "write"), [str(self.proj_root / "tests/test_extra.py")], "apply_patch")
        res_out = plan_gate.check_plan_gate(self.root, action="apply_patch", args={}, scope=s_out, project_root=self.proj_root)
        self.assertEqual(res_out["decision"], "allow")
        self.assertEqual(res_out["out_of_scope"], [])

        # revalidate_approved_plan detects revision drift after scope expansion or pause
        snap = {"planGate": {"planId": active["id"], "approvedRevision": active["approved_revision"]}}
        self.assertTrue(plan_gate.revalidate_approved_plan(self.root, "p1", snap))
        plan_store.expand_plan_scope(self.root, active["id"], ["tests/test_extra.py"])
        self.assertFalse(plan_gate.revalidate_approved_plan(self.root, "p1", snap))
        self.assertEqual(
            plan_gate.check_plan_gate(self.root, action="apply_patch", args={}, scope=s_out, project_root=self.proj_root)["decision"],
            "allow",
        )

    def test_change_version_verification_credentials_and_invalidation(self) -> None:
        plan = plan_store.upsert_plan(
            self.root, project_id="p1", title="Verified Feature", reuse_checked=True,
            reviewer_engine="gemini_web + 小模型复核", submit=True,
        )
        active = plan_store.activate_plan(self.root, plan["id"])

        # Simulate a write -> bumps change_version to 1
        s_write = Scope("p1", ("read", "write"), [str(self.proj_root / "a.py")], "apply_patch")
        plan_gate.on_tool_succeeded(self.root, action="apply_patch", args={"dry_run": False}, scope=s_write, result={"written": True})
        self.assertEqual(plan_store.get_plan(self.root, active["id"])["change_version"], 1)

        with patch("gemini_bridge.gembridge_ext.effective_policy.resolve_effective_policy", return_value=_make_policy()):
            # Neither verified -> blocked
            with self.assertRaises(PermissionError):
                plan_store.complete_plan(self.root, active["id"])

            # Completed scout verify + completed ext review stamp v1 at producer boundary
            plan_store.record_verification(
                self.root, "p1", "scout_verify",
                expected_plan_id=active["id"], expected_approved_revision=active["approved_revision"], expected_change_version=1,
            )
            plan_store.record_verification(
                self.root, "p1", "ext_review", engines=["gemini"],
                expected_plan_id=active["id"], expected_approved_revision=active["approved_revision"], expected_change_version=1,
            )
            fresh = plan_store.get_plan(self.root, active["id"])
            self.assertEqual(fresh["scout_verified_version"], 1)
            self.assertEqual(fresh["ext_review_stamps"], {"gemini": 1})

            # Pure command tool (run_command) must NOT bump change_version or invalidate stamps
            s_cmd = Scope("p1", ("command",), [], "run_command")
            plan_gate.on_tool_succeeded(self.root, action="run_command", args={"command": "pytest"}, scope=s_cmd, result={"ok": True})
            self.assertEqual(plan_store.get_plan(self.root, active["id"])["change_version"], 1)

            # Second write bumps change_version to 2 -> invalidates v1 credentials!
            plan_gate.on_tool_succeeded(self.root, action="apply_patch", args={"dry_run": False}, scope=s_write, result={"written": True})
            with self.assertRaises(PermissionError):
                plan_store.complete_plan(self.root, active["id"])

            # Re-verify at v2 -> completion succeeds
            plan_store.record_verification(
                self.root, "p1", "scout_verify",
                expected_plan_id=active["id"], expected_approved_revision=active["approved_revision"], expected_change_version=2,
            )
            plan_store.record_verification(
                self.root, "p1", "ext_review", engines=["gemini"],
                expected_plan_id=active["id"], expected_approved_revision=active["approved_revision"], expected_change_version=2,
            )
            done = plan_store.complete_plan(self.root, active["id"], summary="All green")
            self.assertEqual(done["status"], "done")
            self.assertEqual(done["summary"], "All green")

        # Global switches off -> explicitly blocks normal completion; requires force + waive_reason
        p2 = plan_store.upsert_plan(self.root, project_id="p1", title="Explicit block", reuse_checked=True, reviewer_engine="gemini_web + 小模型", submit=True)
        a2 = plan_store.activate_plan(self.root, p2["id"])
        plan_store.bump_change_version(self.root, "p1")
        with patch(
            "gemini_bridge.gembridge_ext.effective_policy.resolve_effective_policy",
            return_value=_make_policy(scout_read="off", scout_audit="off", review="off", gemini_web=False),
        ):
            with self.assertRaises(PermissionError):
                plan_store.complete_plan(self.root, a2["id"])
            done2 = plan_store.complete_plan(self.root, a2["id"], force=True, waive_reason="global switches off")
            self.assertEqual(done2["status"], "done")
            self.assertIn("[强制结单豁免] global switches off", done2["summary"])

    def test_delegate_step_binding_hud_summary_and_active_plan_prompt(self) -> None:
        plan = plan_store.upsert_plan(
            self.root, project_id="p1", title="Implement Plan Gate", reuse_checked=True,
            author_engine="codex", reviewer_engine="小模型复核", commit_mode="manual",
            steps=[{"id": "s1", "title": "Build store"}, {"id": "s2", "title": "Wire gate"}], submit=True,
        )
        # Before activation: pendingPlans projects it
        summ0 = plan_store.get_plan_summary(self.root, "p1")
        self.assertEqual(summ0["counts"]["pending"], 1)
        self.assertEqual(summ0["pendingPlans"][0]["id"], plan["id"])

        active = plan_store.activate_plan(self.root, plan["id"])
        # Bind delegate step -> lights up in_progress with job_id
        self.assertTrue(plan_store.bind_delegate_step(self.root, "p1", "s1", "job_123"))
        step1 = plan_store.get_plan(self.root, active["id"])["steps"][0]
        self.assertEqual(step1["status"], "in_progress")
        self.assertEqual(step1["job_id"], "job_123")

        # Mark delegate step failed -> interrupted cue
        self.assertTrue(plan_store.mark_delegate_step_failed(self.root, "p1", "s1", "timeout"))
        summ1 = plan_store.get_plan_summary(self.root, "p1")
        self.assertTrue(summ1["hasInterrupted"])
        self.assertEqual(summ1["activePlan"]["inProgressStepId"], "s1")

        # Dynamic prompt injects [ACTIVE_PLAN] with resume cue and updates fingerprint on step change
        with patch("gemini_bridge.gembridge_ext.multi_engine.pilot_policy.resolve_effective_policy", return_value=_make_policy()):
            text1, fp1 = pilot_policy.build_turn_dispatch_reminder(self.root, project_id="p1")
            self.assertIn(f"[ACTIVE_PLAN #{active['id']}@{active['approved_revision']}", text1)
            self.assertIn("续做=s1:Build store", text1)
            self.assertNotIn("自动提交=关", text1)  # deduplicated from [POLICY]

            plan_store.update_step(self.root, active["id"], "s1", "done")
            plan_store.update_step(self.root, active["id"], "s2", "in_progress")
            text2, fp2 = pilot_policy.build_turn_dispatch_reminder(self.root, project_id="p1")
            self.assertNotEqual(fp1, fp2)
            self.assertIn("进行中=s2:Wire gate", text2)

        # hud.batch includes planSummary and invalidates ETag on plan mutation
        instance = "inst-plan-hud"
        with self.store.tx() as db:
            db.execute("INSERT INTO catalogs VALUES (?, ?)", (instance, '{"projects": {}}'))
        with (
            patch.object(native_host, "health", return_value=(instance, {"origin": instance})),
            patch.object(multi_engine, "get_multi_engine_manager") as mgr,
            patch.object(hub_hud_ops, "_active_chat_for_hud", return_value=None),
        ):
            mgr.return_value.list_jobs.return_value = []
            b1 = hub_hud_ops.hud_batch(self.root, {"lang": "zh-CN", "projectId": "p1"})
            self.assertEqual(b1["planSummary"]["activePlan"]["id"], active["id"])
            v1 = b1["stateVersion"]
            self.assertEqual(
                hub_hud_ops.hud_batch(self.root, {"lang": "zh-CN", "projectId": "p1", "ifNoneMatch": v1}),
                {"unchanged": True, "stateVersion": v1},
            )
            plan_store.pause_plan(self.root, active["id"])
            b2 = hub_hud_ops.hud_batch(self.root, {"lang": "zh-CN", "projectId": "p1", "ifNoneMatch": v1})
            self.assertFalse(b2.get("unchanged"))
            self.assertIsNone(b2["planSummary"]["activePlan"])

    def test_native_ops_registered_and_agent_delegate_tool_binds_step(self) -> None:
        for op in (
            "plans.list", "plans.get", "plans.upsert", "plans.activate", "plans.pause",
            "plans.archive", "plans.delete", "plans.complete", "plans.step",
            "plans.expand_scope", "plans.check_dirty",
        ):
            self.assertIn(op, hub_native_ops.NATIVE_OPS)

        created = hub_native_ops.handle_native_op(
            "plans.upsert",
            {"projectId": "p1", "title": "Via Native", "reuseChecked": True, "steps": [{"id": "s1", "title": "Run"}], "submit": True},
            self.root,
        )
        pid = created["plan"]["id"]
        hub_native_ops.handle_native_op("plans.activate", {"id": pid}, self.root)
        listed = hub_native_ops.handle_native_op("plans.list", {"projectId": "p1"}, self.root)
        self.assertEqual(len(listed["items"]), 1)
        dirty = hub_native_ops.handle_native_op("plans.check_dirty", {"projectId": "p1"}, self.root)
        self.assertTrue(dirty["ok"])

        # Test agent_delegate MCP wrapper binds plan_step_id
        from gemini_bridge.gembridge_ext.hub_mcp_tools import _register_multi_engine_tools

        tools: dict[str, object] = {}

        class _FakeMCP:
            def tool(self, **_kw):
                def _dec(fn):
                    tools[fn.__name__] = fn
                    return fn
                return _dec

        class _FakeMgr:
            async def start_job(self, **_kw):
                return {"jobId": "me_bound_1", "status": "running"}

            def get_pilot_guard_watermark(self):
                return "[PILOT_GUARD]"

        ctx = SimpleNamespace(
            mcp=_FakeMCP(),
            projects=SimpleNamespace(select=lambda _p, _w: ("p1", {}, self.proj_root)),
        )
        _register_multi_engine_tools(ctx, None, _FakeMgr(), state_dir=self.root)
        res = asyncio.run(tools["agent_delegate"](prompt="do work", plan_step_id="s1", project="p1"))
        self.assertEqual(res["jobId"], "me_bound_1")
        step = plan_store.get_plan(self.root, pid)["steps"][0]
        self.assertEqual(step["status"], "in_progress")
        self.assertEqual(step["job_id"], "me_bound_1")

    def test_step_metadata_reviewer_normalization_and_update_plan_fields(self) -> None:
        plan = plan_store.upsert_plan(
            self.root,
            project_id="p1",
            title="Upgrade Plan",
            reuse_checked=True,
            reviewer_engine="gemini_web + 小模型复核 + copilot_web",
            steps=[{
                "id": "s1",
                "title": "Step 1",
                "what": "Add fields",
                "why": "Clearer UI",
                "check": "Run unit tests",
                "difficulty": "high",
                "author_engine": "codex",
                "reviewer_engines": ["flash", "gemini_web"],
            }],
            submit=True,
        )
        self.assertEqual(plan["reviewer_engines"], ["scout", "gemini", "copilot"])
        self.assertEqual(plan["reviewer_engine"], "scout+gemini+copilot")
        s1 = plan["steps"][0]
        self.assertEqual(s1["what"], "Add fields")
        self.assertEqual(s1["why"], "Clearer UI")
        self.assertEqual(s1["check"], "Run unit tests")
        self.assertEqual(s1["difficulty"], "high")
        self.assertEqual(s1["author_engine"], "codex")
        self.assertEqual(s1["reviewer_engines"], ["scout", "gemini"])

        # Activate first (update_step requires active), then verify update_plan_fields preserves runtime fields
        plan_store.activate_plan(self.root, plan["id"])
        plan_store.update_step(self.root, plan["id"], "s1", "in_progress", note="working", job_id="job_9")
        updated = plan_store.update_plan_fields(
            self.root,
            plan["id"],
            {
                "reviewer_engine": "none",
                "steps": [{
                    "id": "s1",
                    "title": "Step 1 Refined",
                    "what": "Refine fields",
                    "why": "Even clearer",
                    "check": "Check output",
                    "difficulty": "low",
                    "author_engine": "agy",
                    "reviewer_engines": ["copilot"],
                }],
            },
        )
        self.assertEqual(updated["reviewer_engine"], "")
        self.assertEqual(updated["reviewer_engines"], [])
        us1 = updated["steps"][0]
        self.assertEqual(us1["title"], "Step 1 Refined")
        self.assertEqual(us1["status"], "in_progress")
        self.assertEqual(us1["note"], "working")
        self.assertEqual(us1["job_id"], "job_9")
        self.assertEqual(us1["difficulty"], "low")
        self.assertEqual(us1["author_engine"], "agy")
        self.assertEqual(us1["reviewer_engines"], ["copilot"])

        # Step-level reviewer_engines still enforces verification even when plan-level reviewer_engine is cleared
        active = plan_store.activate_plan(self.root, plan["id"])
        plan_store.bump_change_version(self.root, "p1")
        with patch("gemini_bridge.gembridge_ext.effective_policy.resolve_effective_policy", return_value=_make_policy()):
            with self.assertRaises(PermissionError):
                plan_store.complete_plan(self.root, active["id"])

        # MCP plan_upsert passes empty string / empty list through to clear reviewer_engine
        tools = self._plan_tools("p1")
        draft = tools["plan_upsert"](title="Clear Rev", reuse_checked=True, reviewer_engine="scout", project="p1")["plan"]
        self.assertEqual(draft["reviewer_engine"], "scout")
        cleared = tools["plan_upsert"](plan_id=draft["id"], reviewer_engine="", project="p1")["plan"]
        self.assertEqual(cleared["reviewer_engine"], "")
        self.assertEqual(cleared["reviewer_engines"], [])

    def test_active_plan_revision_drift_gate_summary_plan_mode_and_pending_prompt(self) -> None:
        me_config.save_multi_engine_config(self.root, {"planMode": "strict"})
        plan = plan_store.upsert_plan(
            self.root,
            project_id="p1",
            title="Pending Plan",
            reuse_checked=True,
            author_engine="codex",
            reviewer_engine="scout",
            steps=[{
                "id": "s1",
                "title": "Do step",
                "author_engine": "agy",
                "reviewer_engines": ["gemini", "scout"],
            }],
            submit=True,
        )
        summ = plan_store.get_plan_summary(self.root, "p1")
        self.assertEqual(summ["planMode"], "strict")

        # Pending plan appears in pilot_policy prompt & fingerprint
        with patch("gemini_bridge.gembridge_ext.multi_engine.pilot_policy.resolve_effective_policy", return_value=_make_policy()):
            text_p, fp_p = pilot_policy.build_turn_dispatch_reminder(self.root, project_id="p1")
            self.assertIn(f"[PENDING_PLAN #{plan['id']}@{plan['revision']} | Pending Plan | 待审批(改方案须同步plan_upsert)]", text_p)

        # Activate & verify step-level author/reviewer override in [ACTIVE_PLAN]
        active = plan_store.activate_plan(self.root, plan["id"])
        plan_store.update_step(self.root, active["id"], "s1", "in_progress")
        with patch("gemini_bridge.gembridge_ext.multi_engine.pilot_policy.resolve_effective_policy", return_value=_make_policy()):
            text_a, fp_a = pilot_policy.build_turn_dispatch_reminder(self.root, project_id="p1")
            self.assertIn("写=agy", text_a)
            self.assertIn("核=scout+gemini", text_a)
            self.assertNotEqual(fp_p, fp_a)

        # Simulated revision != approved_revision in DB -> check_plan_gate denies
        with self.store.tx() as db:
            db.execute("UPDATE plans SET revision = revision + 1 WHERE id=?", (active["id"],))
        s_write = Scope("p1", ("read", "write"), [str(self.proj_root / "a.py")], "apply_patch")
        gated = plan_gate.check_plan_gate(self.root, action="apply_patch", args={}, scope=s_write, project_root=self.proj_root)
        self.assertEqual(gated["decision"], "deny")
        self.assertIn("revision=", gated["reason"])

        # Re-activate then edit active plan via from_user=True -> bumps revision and demotes to pending_approval
        active2 = plan_store.activate_plan(self.root, active["id"])
        demoted = plan_store.upsert_plan(
            self.root, project_id="p1", plan_id=active2["id"], title="Changed Active", submit=True, from_user=True,
        )
        self.assertEqual(demoted["status"], "pending_approval")
        self.assertGreater(demoted["revision"], demoted["approved_revision"])

    def test_review_timing_commit_modes_and_legacy_db_migration(self) -> None:
        # 1) Legacy DB whose plans table lacks review_timing and stores commit_mode='auto'
        legacy_dir = self.root / "legacy_state"
        legacy_dir.mkdir(parents=True, exist_ok=True)
        legacy_db = legacy_dir / "control.sqlite3"
        conn = sqlite3.connect(legacy_db)
        conn.executescript(
            """
            CREATE TABLE plans(
                id TEXT PRIMARY KEY, project_id TEXT NOT NULL, worktree TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '', goal TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'draft',
                difficulty TEXT NOT NULL DEFAULT 'medium', reuse_checked INTEGER NOT NULL DEFAULT 0,
                reuse_note TEXT NOT NULL DEFAULT '', author_engine TEXT NOT NULL DEFAULT '',
                reviewer_engine TEXT NOT NULL DEFAULT '', commit_mode TEXT NOT NULL DEFAULT 'manual',
                target_files_json TEXT NOT NULL DEFAULT '[]', steps_json TEXT NOT NULL DEFAULT '[]',
                summary TEXT NOT NULL DEFAULT '', revision INTEGER NOT NULL DEFAULT 1,
                approved_revision INTEGER NOT NULL DEFAULT 0, change_version INTEGER NOT NULL DEFAULT 0,
                scout_verified_version INTEGER NOT NULL DEFAULT 0, ext_reviewed_version INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL, updated_at REAL NOT NULL,
                activated_at REAL, completed_at REAL, archived_at REAL
            );
            INSERT INTO plans(id, project_id, title, commit_mode, created_at, updated_at)
            VALUES ('plan_old', 'p1', 'Legacy Plan', 'auto', 1.0, 1.0);
            """
        )
        conn.close()

        # Opening via Store runs ensure_tables -> idempotently adds review_timing without data loss
        migrated = plan_store.get_plan(legacy_dir, "plan_old")
        self.assertIsNotNone(migrated)
        self.assertEqual(migrated["title"], "Legacy Plan")
        self.assertEqual(migrated["review_timing"], "end")
        self.assertEqual(migrated["commit_mode"], "auto_end")

        # 2) Persistence & updates across upsert_plan, update_plan_fields, activate_plan, and native ops
        p = plan_store.upsert_plan(
            self.root, project_id="p1", title="Timing & Commit", reuse_checked=True,
            commit_mode="auto", review_timing="per_step", submit=True,
        )
        self.assertEqual(p["commit_mode"], "auto_end")
        self.assertEqual(p["review_timing"], "per_step")

        u = plan_store.update_plan_fields(self.root, p["id"], {"commitMode": "auto_step", "reviewTiming": "end"})
        self.assertEqual(u["commit_mode"], "auto_step")
        self.assertEqual(u["review_timing"], "end")

        act = plan_store.activate_plan(self.root, p["id"], updates={"commit_mode": "manual", "review_timing": "per_step"})
        self.assertEqual(act["commit_mode"], "manual")
        self.assertEqual(act["review_timing"], "per_step")

        # Native op supports camelCase reviewTiming / commitMode
        res = hub_native_ops.handle_native_op(
            "plans.upsert",
            {"projectId": "p1", "title": "Via Native Timing", "reuseChecked": True, "reviewTiming": "per_step", "commitMode": "auto_step"},
            self.root,
        )
        self.assertEqual(res["plan"]["review_timing"], "per_step")
        self.assertEqual(res["plan"]["commit_mode"], "auto_step")

        # MCP plan_upsert passes review_timing through
        tools = self._plan_tools("p1")
        mcp_plan = tools["plan_upsert"](title="MCP Timing", reuse_checked=True, review_timing="per_step", commit_mode="auto_end", project="p1")["plan"]
        self.assertEqual(mcp_plan["review_timing"], "per_step")
        self.assertEqual(mcp_plan["commit_mode"], "auto_end")

    def test_self_audit_default_long_what_why_and_aggregate_external_reviews(self) -> None:
        long_what = "W" * 950
        long_why = "Y" * 1300
        plan = plan_store.upsert_plan(
            self.root,
            project_id="p1",
            title="Self & Aggregate",
            reuse_checked=True,
            reviewer_engine="自审自检 + gemini_web",
            steps=[
                {"id": "s1", "title": "Default Self", "what": long_what, "why": long_why},
                {"id": "s2", "title": "Explicit Empty", "reviewer_engines": []},
                {"id": "s3", "title": "Alias Self", "reviewer_engines": ["自检", "scout"]},
            ],
        )
        self.assertEqual(plan["reviewer_engines"], ["self", "gemini"])
        self.assertIsNone(plan["steps"][0]["reviewer_engines"])
        self.assertEqual(len(plan["steps"][0]["what"]), 950)
        self.assertEqual(len(plan["steps"][0]["why"]), 1200)
        self.assertEqual(plan["steps"][1]["reviewer_engines"], [])
        self.assertEqual(plan["steps"][2]["reviewer_engines"], ["self", "scout"])

        # Updating without reviewer_engines preserves existing explicit [] on s2
        updated = plan_store.update_plan_fields(
            self.root,
            plan["id"],
            {"steps": [{"id": "s2", "title": "Still Empty"}]},
        )
        self.assertEqual(updated["steps"][0]["reviewer_engines"], [])

        # aggregate_external_reviews: Stage A (self+gemini+copilot) + Stage B (self+gemini) + Stage C (skipped)
        agg = plan_store.aggregate_external_reviews({
            "reviewer_engines": ["gemini", "copilot"],
            "steps": [
                {"id": "s1", "title": "Stage A", "status": "done", "reviewer_engines": ["self", "gemini", "copilot"]},
                {"id": "s2", "title": "Stage B", "status": "pending", "reviewer_engines": ["self", "gemini"]},
                {"id": "s3", "title": "Stage C", "status": "skipped", "reviewer_engines": ["copilot"]},
            ],
        })
        self.assertEqual(
            agg,
            {
                "gemini": [{"id": "s1", "title": "Stage A"}, {"id": "s2", "title": "Stage B"}],
                "copilot": [{"id": "s1", "title": "Stage A"}],
            },
        )

        # Tri-state inheritance: omitted/None inherits top-level gemini; explicit ["self"] overrides it
        agg_inh = plan_store.aggregate_external_reviews({
            "reviewer_engines": ["gemini"],
            "steps": [
                {"id": "s1", "title": "Inherits", "status": "done"},
                {"id": "s2", "title": "Explicit Self", "status": "done", "reviewer_engines": ["self"]},
                {"id": "s3", "title": "Skipped", "status": "skipped", "reviewer_engines": ["copilot"]},
            ],
        })
        self.assertEqual(agg_inh, {"gemini": [{"id": "s1", "title": "Inherits"}]})

        # No external engines anywhere -> empty dict
        self.assertEqual(
            plan_store.aggregate_external_reviews({
                "reviewer_engines": ["self", "scout"],
                "steps": [{"id": "s1", "title": "Local Only", "status": "pending", "reviewer_engines": ["self"]}],
            }),
            {},
        )

    def test_pilot_policy_build_active_plan_line_timing_and_commit_labels(self) -> None:
        base = {"id": "plan_1", "approved_revision": 2, "title": "Demo", "author_engine": "codex", "reviewer_engine": "self+gemini"}
        line1 = pilot_policy.build_active_plan_line({**base, "review_timing": "end", "commit_mode": "manual"})
        self.assertIn("审=统一审", line1)
        self.assertIn("提=手动", line1)

        line2 = pilot_policy.build_active_plan_line({**base, "review_timing": "per_step", "commit_mode": "auto_end"})
        self.assertIn("审=逐段审", line2)
        self.assertIn("提=完工提", line2)

        line3 = pilot_policy.build_active_plan_line({**base, "review_timing": "end", "commit_mode": "auto_step"})
        self.assertIn("审=统一审", line3)
        self.assertIn("提=逐段提", line3)

        line4 = pilot_policy.build_active_plan_line({**base, "commit_mode": "auto"})
        self.assertIn("提=完工提", line4)

    def test_out_of_scope_plan_gate_allow_once_not_stale(self) -> None:
        from gemini_bridge.permission_engine import Permissions

        plan = plan_store.upsert_plan(
            self.root, project_id="p1", title="Scoped", reuse_checked=True, target_files=["src/a.py"], submit=True,
        )
        active = plan_store.activate_plan(self.root, plan["id"])

        scope = Scope("p1", ("read", "write"), [str(self.proj_root / "other.py")], "apply_patch")
        executed: list[str] = []

        perms = Permissions.__new__(Permissions)
        perms.store = self.store
        perms.instance = "inst-1"
        perms.identity = lambda _cid: None
        perms.resolver = SimpleNamespace(resolve=lambda _cid, _name, _args: scope)
        perms.effective_mode = lambda proj_mode, _scope, _sess_mode: (proj_mode, None)

        async def _fake_execute(_cid, _name, _args, _scope, _rev, _sig, aid, session=None):
            executed.append(aid)

        perms.execute = _fake_execute

        # Policy allows write, but Plan Gate downgraded out-of-scope write to ask; allow_once must execute cleanly
        with self.store.tx() as db:
            db.execute("INSERT INTO policies VALUES (?, ?, 1, '{\"read\":\"allow\",\"write\":\"allow\"}')", ("c1", "p1"))
            snap = {
                "signature": "sig1",
                "permissions": list(scope.permissions),
                "mode": "ask",
                "decision": "allow_once",
                "planGate": {
                    "planId": active["id"],
                    "approvedRevision": active["approved_revision"],
                    "outOfScope": ["other.py"],
                },
            }
            aid = self.store.enqueue(
                db, "inst-1", "c1", "p1", "apply_patch", list(scope.targets), scope.impact, "", {}, snap, 1,
            )
            db.execute("UPDATE approvals SET status='approved' WHERE id=?", (aid,))
            row = db.execute("SELECT * FROM approvals WHERE id=?", (aid,)).fetchone()

        with patch("gemini_bridge.permission_engine.preview", return_value=("sig1", "")):
            asyncio.run(perms._snapshot_run_approved(row))
        self.assertEqual(executed, [aid])

        # If policy is later changed to deny, it must still be rejected as stale
        with self.store.tx() as db:
            db.execute("UPDATE policies SET data='{\"read\":\"allow\",\"write\":\"deny\"}' WHERE cid='c1' AND project='p1'")
            aid2 = self.store.enqueue(
                db, "inst-1", "c1", "p1", "apply_patch", list(scope.targets), scope.impact, "", {}, snap, 1,
            )
            db.execute("UPDATE approvals SET status='approved' WHERE id=?", (aid2,))
            row2 = db.execute("SELECT * FROM approvals WHERE id=?", (aid2,)).fetchone()

        with patch("gemini_bridge.permission_engine.preview", return_value=("sig1", "")):
            asyncio.run(perms._snapshot_run_approved(row2))
        self.assertEqual(executed, [aid])
        with self.store.read_tx() as db:
            self.assertEqual(db.execute("SELECT status FROM approvals WHERE id=?", (aid2,)).fetchone()[0], "stale")

    def test_revalidate_approved_plan_requires_revision_eq_approved_revision(self) -> None:
        plan = plan_store.upsert_plan(self.root, project_id="p1", title="Rev Check", reuse_checked=True, submit=True)
        active = plan_store.activate_plan(self.root, plan["id"])
        snap = {"planGate": {"planId": active["id"], "approvedRevision": active["approved_revision"]}}
        self.assertTrue(plan_gate.revalidate_approved_plan(self.root, "p1", snap))

        with self.store.tx() as db:
            db.execute("UPDATE plans SET revision = revision + 1 WHERE id=?", (active["id"],))
        self.assertFalse(plan_gate.revalidate_approved_plan(self.root, "p1", snap))

    def _finalize_review_job(
        self, engine: str, snap: dict[str, object] | None, *,
        final_status: str = "completed", error: str = "", is_review: bool = True,
    ) -> dict[str, object]:
        job: dict[str, object] = {
            "jobId": f"j_{engine}", "badge": engine, "engine": engine, "readonly": True,
            "isReview": is_review, "projectId": "p1", "changedFiles": [], "notes": [], "error": error,
        }
        if snap is not None:
            job["planSnapshot"] = snap
        return finalize_terminal_job(
            Mock(state=self.root), job, final_status=final_status, final_digest="ok",
            assistant_text="", diff_info={}, verify_summary="", active_watchdog=None,
            engine_invoked=True, save_session_fn=lambda *_a, **_kw: None,
            now_iso_fn=lambda: "2027-01-01T00:00:00Z", format_efficiency_fn=lambda **_kw: "",
            get_config_fn=lambda *_a, **_kw: {},
        )

    def test_per_engine_ext_review_stamps_finalizer_and_project_scout_verify(self) -> None:
        plan = plan_store.upsert_plan(
            self.root, project_id="p1", title="Dual Review", reuse_checked=True,
            steps=[
                {"id": "s1", "title": "Core", "reviewer_engines": ["scout", "gemini"]},
                {"id": "s2", "title": "UI", "reviewer_engines": ["copilot"]},
            ],
            submit=True,
        )
        active = plan_store.activate_plan(self.root, plan["id"])
        plan_store.update_step(self.root, active["id"], "s1", "done")
        plan_store.update_step(self.root, active["id"], "s2", "done")
        plan_store.bump_change_version(self.root, "p1")
        snap1 = {"plan_id": active["id"], "approved_revision": active["approved_revision"], "change_version": 1}

        # project_scout(mode="verify") failed lane -> ok=False, does NOT stamp
        with (
            patch.object(project_scout.ai_reviewer, "is_flash_model_ready", return_value=(True, {"model": "flash"}, "")),
            patch.object(project_scout, "run_tool_loop", return_value={"error": "timeout"}),
        ):
            r_fail = project_scout.project_scout_impl(self.proj_root, self.root, "p1", question="verify", mode="verify")
        self.assertFalse(r_fail["ok"])
        self.assertEqual(plan_store.get_plan(self.root, active["id"])["scout_verified_version"], 0)

        # project_scout(mode="verify") succeeded -> auto-stamps scout_verify at v1
        with (
            patch.object(project_scout.ai_reviewer, "is_flash_model_ready", return_value=(True, {"model": "flash"}, "")),
            patch.object(project_scout, "run_tool_loop", return_value={"answer": "ok", "rounds": 1, "tool_calls": 1}),
        ):
            r_ok = project_scout.project_scout_impl(self.proj_root, self.root, "p1", question="verify", mode="verify")
        self.assertTrue(r_ok["ok"])
        self.assertEqual(plan_store.get_plan(self.root, active["id"])["scout_verified_version"], 1)

        # Failed/cancelled/error review jobs must NOT stamp
        self._finalize_review_job("gemini_web_2", snap1, final_status="failed")
        self._finalize_review_job("gemini_web_2", snap1, final_status="cancelled")
        self._finalize_review_job("gemini_web_2", snap1, final_status="completed", error="boom")
        self.assertEqual(plan_store.get_plan(self.root, active["id"])["ext_review_stamps"], {})

        # Completed gemini_web_2 review job auto-stamps "gemini"
        self._finalize_review_job("gemini_web_2", snap1, final_status="completed")
        self.assertEqual(plan_store.get_plan(self.root, active["id"])["ext_review_stamps"], {"gemini": 1})

        with patch("gemini_bridge.gembridge_ext.effective_policy.resolve_effective_policy", return_value=_make_policy()):
            with self.assertRaises(PermissionError) as ctx_err:
                plan_store.complete_plan(self.root, active["id"])
            self.assertIn("copilot:[s2]", str(ctx_err.exception))
            self.assertNotIn("gemini", str(ctx_err.exception))

            # Completed copilot_web review job auto-stamps "copilot" and unblocks completion
            self._finalize_review_job("copilot_web", snap1, final_status="completed")
            self.assertEqual(plan_store.get_plan(self.root, active["id"])["ext_review_stamps"], {"gemini": 1, "copilot": 1})
            done = plan_store.complete_plan(self.root, active["id"])
            self.assertEqual(done["status"], "done")

    def test_active_non_core_edit_no_self_lock_summary_rev_and_interrupted_flag(self) -> None:
        me_config.save_multi_engine_config(self.root, {"planMode": "strict"})
        plan = plan_store.upsert_plan(
            self.root, project_id="p1", title="Active Edit", reuse_checked=True,
            target_files=["src/a.py"], steps=[{"id": "s1", "title": "Step 1"}], submit=True,
        )
        active = plan_store.activate_plan(self.root, plan["id"])

        # Summary-only edit on active plan keeps active status; approvable field change demotes for re-approval
        edited = plan_store.upsert_plan(
            self.root, project_id="p1", plan_id=active["id"], summary="Progress note", from_user=True,
        )
        self.assertEqual(edited["status"], "active")
        self.assertEqual(edited["revision"], edited["approved_revision"])
        s_in = Scope("p1", ("read", "write"), [str(self.proj_root / "src/a.py")], "apply_patch")
        self.assertEqual(
            plan_gate.check_plan_gate(self.root, action="apply_patch", args={}, scope=s_in, project_root=self.proj_root)["decision"],
            "allow",
        )

        # bind_delegate_step must NOT falsely set hasInterrupted=True, and must change summary.rev
        rev0 = plan_store.get_plan_summary(self.root, "p1")["rev"]
        plan_store.bind_delegate_step(self.root, "p1", "s1", "job_running")
        summ_run = plan_store.get_plan_summary(self.root, "p1")
        self.assertFalse(summ_run["hasInterrupted"])
        self.assertNotEqual(summ_run["rev"], rev0)

        # mark_delegate_step_failed sets hasInterrupted=True and changes summary.rev
        plan_store.mark_delegate_step_failed(self.root, "p1", "s1", "crashed")
        summ_fail = plan_store.get_plan_summary(self.root, "p1")
        self.assertTrue(summ_fail["hasInterrupted"])
        self.assertNotEqual(summ_fail["rev"], summ_run["rev"])

        # update_step, pause_plan, activate_plan, complete_plan each change summary.rev
        plan_store.update_step(self.root, active["id"], "s1", "done")
        rev_step = plan_store.get_plan_summary(self.root, "p1")["rev"]
        self.assertNotEqual(rev_step, summ_fail["rev"])

        plan_store.pause_plan(self.root, active["id"])
        rev_pause = plan_store.get_plan_summary(self.root, "p1")["rev"]
        self.assertNotEqual(rev_pause, rev_step)

        plan_store.activate_plan(self.root, active["id"])
        rev_act = plan_store.get_plan_summary(self.root, "p1")["rev"]
        self.assertNotEqual(rev_act, rev_pause)

        plan_store.complete_plan(self.root, active["id"])
        rev_done = plan_store.get_plan_summary(self.root, "p1")["rev"]
        self.assertNotEqual(rev_done, rev_act)

    def test_plan_step_complete_ownership_status_guard_and_activate_camelcase(self) -> None:
        draft = plan_store.upsert_plan(
            self.root, project_id="p1", title="Draft Plan", reuse_checked=True,
            steps=[{"id": "s1", "title": "One"}], submit=False,
        )
        # Cannot complete draft or pending_approval without force
        with self.assertRaises(PermissionError):
            plan_store.complete_plan(self.root, draft["id"], force=False)
        pending = plan_store.upsert_plan(self.root, project_id="p1", plan_id=draft["id"], submit=True)
        with self.assertRaises(PermissionError):
            plan_store.complete_plan(self.root, pending["id"], force=False)

        # activate_plan supports camelCase aliases
        active = plan_store.activate_plan(
            self.root, pending["id"],
            updates={"authorEngine": "agy", "reviewerEngines": ["gemini"], "targetFiles": ["src/x.py"]},
        )
        self.assertEqual(active["author_engine"], "agy")
        self.assertEqual(active["reviewer_engines"], ["gemini"])
        self.assertEqual(active["target_files"], ["src/x.py"])

        # MCP plan_step & plan_complete enforce project ownership and status guard
        tools = self._plan_tools("p2")

        with self.assertRaises(ValueError):
            tools["plan_step"](plan_id=active["id"], step_id="s1", status="done", project="p2")
        with self.assertRaises(ValueError):
            tools["plan_complete"](plan_id=active["id"], project="p2")

        p2_draft = plan_store.upsert_plan(self.root, project_id="p2", title="P2 Draft", reuse_checked=True, submit=False)
        b = tools["plan_complete"](plan_id=p2_draft["id"], project="p2")
        self.assertEqual((b["ok"], b["blocked"], b["status"]), (False, True, "blocked"))

    def test_async_review_stale_guard_and_ext_availability_ignores_review_mode(self) -> None:
        p = plan_store.upsert_plan(
            self.root, project_id="p1", title="Dual Review Guard", reuse_checked=True,
            steps=[{"id": "s1", "title": "S1", "reviewer_engines": ["gemini", "copilot"]}],
            submit=True,
        )
        active = plan_store.activate_plan(self.root, p["id"])
        plan_store.update_step(self.root, active["id"], "s1", "done")
        plan_store.bump_change_version(self.root, "p1")
        snap1 = {"plan_id": active["id"], "approved_revision": active["approved_revision"], "change_version": 1}

        # 1. Non-review job or missing snapshot must NOT stamp
        self._finalize_review_job("gemini_web", snap1, is_review=False)
        self._finalize_review_job("copilot_web", None, is_review=True)
        self.assertEqual(plan_store.get_plan(self.root, p["id"])["ext_review_stamps"], {})

        # 2. Valid review job stamps v1; stale snapshot after bump to v2 is rejected
        self._finalize_review_job("gemini_web", snap1)
        self.assertEqual(plan_store.get_plan(self.root, p["id"])["ext_review_stamps"], {"gemini": 1})
        plan_store.bump_change_version(self.root, "p1")  # v1 -> v2
        self._finalize_review_job("copilot_web", snap1)
        self.assertNotIn("copilot", plan_store.get_plan(self.root, p["id"])["ext_review_stamps"])

        # 3. cwReview=off with copilotWebEnabled=True STILL reports copilot available
        with patch(
            "gemini_bridge.gembridge_ext.effective_policy.resolve_effective_policy",
            return_value=_make_policy(cw_review="off", copilot_web=True),
        ):
            _, enabled_ext = plan_store._verification_availability(self.root)
            self.assertIn("copilot", enabled_ext)

        # 4. Disabled copilot engine explicitly blocks normal completion; force + waive_reason unblocks
        plan_store.record_verification(
            self.root, "p1", "ext_review", engines=["gemini"],
            expected_plan_id=active["id"], expected_approved_revision=active["approved_revision"], expected_change_version=2,
        )
        with patch(
            "gemini_bridge.gembridge_ext.effective_policy.resolve_effective_policy",
            return_value=_make_policy(gemini_web=True, copilot_web=False),
        ):
            with self.assertRaises(PermissionError):
                plan_store.complete_plan(self.root, p["id"], summary="ok")
            done = plan_store.complete_plan(self.root, p["id"], summary="ok", force=True, waive_reason="copilot disabled")
            self.assertEqual(done["status"], "done")

    def test_plan_upsert_wait_sec_wakeup_and_check_dirty_no_window(self) -> None:
        tools = self._plan_tools("p1")
        draft = tools["plan_upsert"](title="Wait Plan", reuse_checked=True, submit=False, project="p1")["plan"]
        th = threading.Thread(target=lambda: (time.sleep(0.15), plan_store.activate_plan(self.root, draft["id"])), daemon=True)
        th.start()
        t0 = time.monotonic()
        res = tools["plan_upsert"](plan_id=draft["id"], submit=True, wait_sec=3, project="p1")
        th.join(timeout=2)
        self.assertTrue(res["ok"] and not res["waiting"])
        self.assertEqual(res["plan"]["status"], "active")
        self.assertLess(time.monotonic() - t0, 2.5)

        d2 = tools["plan_upsert"](title="Del Wait", reuse_checked=True, submit=False, project="p1")["plan"]
        th2 = threading.Thread(target=lambda: (time.sleep(0.15), plan_store.delete_plan(self.root, d2["id"])), daemon=True)
        th2.start()
        res_del = tools["plan_upsert"](plan_id=d2["id"], submit=True, wait_sec=3, project="p1")
        th2.join(timeout=2)
        self.assertEqual(res_del, {"ok": True, "plan": None, "deleted": True})

        (self.root / "projects.json").write_text(json.dumps({"projects": {"p1": {"root": str(self.proj_root)}}}), encoding="utf-8")
        with patch.object(plan_store.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=" M a.py\n")) as mock_run:
            dirty = plan_store.check_workspace_dirty(self.root, "p1")
        self.assertTrue(dirty["dirty"])
        self.assertEqual(dirty["dirtyFiles"], ["M a.py"])
        self.assertEqual(mock_run.call_args.kwargs.get("creationflags"), getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def test_author_engine_validation_and_low_diff_warning(self) -> None:
        tools = self._plan_tools("p1")
        with self.assertRaises(ValueError):
            tools["plan_upsert"](title="Bad", reuse_checked=True, author_engine="self", project="p1")
        with self.assertRaises(ValueError):
            tools["plan_upsert"](title="BadStep", reuse_checked=True, steps=[{"id": "s1", "title": "t", "author_engine": "self"}], project="p1")
        ok_host = tools["plan_upsert"](title="Host", reuse_checked=True, difficulty="low", author_engine="host", project="p1")
        self.assertNotIn("warning", ok_host)
        warn_ext = tools["plan_upsert"](title="Ext", reuse_checked=True, difficulty="low", author_engine="gemini_web", project="p1")
        self.assertIn("host", warn_ext.get("warning", ""))

    def test_cross_project_summary_defaults_snapshot_and_cancel_wait(self) -> None:
        (self.root / "projects.json").write_text(json.dumps({"projects": {"p1": {"root": str(self.proj_root)}, "p2": {"root": "E:/repo2"}}}), encoding="utf-8")
        p1 = plan_store.upsert_plan(
            self.root, project_id="p1", title="P1", reuse_checked=True, author_engine="codex", reviewer_engines=["gemini"],
            commit_mode="auto_step", review_timing="per_step", submit=True, from_user=False,
            steps=[{"id": "s1", "title": "S1", "author_engine": "codex", "reviewer_engines": ["gemini"]}, {"id": "s2", "title": "S2", "author_engine": "codex"}, {"id": "s3", "title": "S3", "author_engine": "codex", "reviewer_engines": []}],
        )
        self.assertEqual((p1["defaults"]["author_engine"], p1["defaults"]["steps"]["s1"]["reviewer_engines"], p1["defaults"]["steps"]["s2"]["reviewer_engines"], p1["defaults"]["steps"]["s3"]["reviewer_engines"]), ("codex", ["gemini"], None, []))
        edited = plan_store.update_plan_fields(self.root, p1["id"], {"author_engine": "agy", "commit_mode": "manual"})
        self.assertEqual((edited["author_engine"], edited["defaults"]["author_engine"]), ("agy", "codex"))
        p2 = plan_store.upsert_plan(self.root, project_id="p2", title="P2", reuse_checked=True, submit=True, from_user=False)
        listed = hub_native_ops.handle_native_op("plans.list", {"allProjects": True}, self.root)["items"]
        self.assertEqual({x["project_id"]: x["projectRoot"] for x in listed}, {"p1": str(self.proj_root), "p2": "E:/repo2"})
        s0 = plan_store.get_plan_summary(self.root, project_id="p1")
        self.assertEqual((s0["pendingCount"], {x["projectId"]: x["projectRoot"] for x in s0["pendingPlans"]}), (2, {"p1": str(self.proj_root), "p2": "E:/repo2"}))
        self.assertTrue(all("revision" in x and "updatedAt" in x for x in s0["pendingPlans"]))
        tools, holder = self._plan_tools("p2"), {}
        th = threading.Thread(target=lambda: holder.__setitem__("res", tools["plan_upsert"](plan_id=p2["id"], submit=True, wait_sec=5, project="p2")), daemon=True)
        th.start()
        for _ in range(40):
            if plan_gate.get_waiting_plan_id() == p2["id"]: break
            time.sleep(0.02)
        s1 = plan_store.get_plan_summary(self.root, project_id="p1")
        self.assertTrue(s1["waitingPlanId"] == p2["id"] and s1["rev"] != s0["rev"])
        from gemini_bridge.gembridge_ext import hub_hud_ops
        v_waiting = hub_hud_ops._hud_state_version(self.root, {}, instance=None, store=None, active_chat=None)
        cw = hub_native_ops.handle_native_op("plans.cancel_wait", {"planId": p2["id"]}, self.root); th.join(timeout=2)
        self.assertTrue(cw["ok"] and cw["cancelled"] and holder["res"]["waitingCancelled"] and not holder["res"]["waiting"])
        self.assertNotEqual(v_waiting, hub_hud_ops._hud_state_version(self.root, {}, instance=None, store=None, active_chat=None))


if __name__ == "__main__":
    unittest.main()
