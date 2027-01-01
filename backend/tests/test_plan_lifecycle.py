"""Regression tests for Plan Policy SSOT, idempotent waiting, optimistic locking, snapshots, and completion gates."""
from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gemini_bridge.control_store import Store, clear_store_cache
from gemini_bridge.gembridge_ext import hub_native_ops, multi_engine, plan_gate, plan_policy, plan_store
from gemini_bridge.gembridge_ext.effective_policy import EffectivePolicy
from gemini_bridge.gembridge_ext.multi_engine.job_finalizer import finalize_terminal_job


def _make_policy(*, scout: bool = True, gemini: bool = True, copilot: bool = True) -> EffectivePolicy:
    return EffectivePolicy(
        collab_mode="auto",
        collab_plugin_enabled=True,
        codex_enabled=True,
        codex_auto_call=True,
        agy_enabled=True,
        agy_auto_call=True,
        gemini_web_enabled=gemini,
        copilot_web_enabled=copilot,
        review_mode="smart" if gemini else "off",
        cw_review_mode="smart" if copilot else "off",
        git_auto_commit=False,
        scout_plugin_enabled=scout,
        scout_read_mode="smart" if scout else "off",
        scout_audit_mode="smart" if scout else "off",
    )


class TestPlanLifecycle(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.proj_root = self.root / "repo"
        self.proj_root.mkdir(parents=True, exist_ok=True)
        self.store = Store(self.root / "control.sqlite3", persistent_pool=False)

    def tearDown(self) -> None:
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

    def test_idempotent_wait_preserves_active_and_omitted_fields(self) -> None:
        tools = self._plan_tools("p1")
        created = tools["plan_upsert"](
            title="High Auto Plan",
            reuse_checked=True,
            difficulty="high",
            commit_mode="auto_end",
            review_timing="per_step",
            submit=True,
            wait_sec=0,
            project="p1",
        )["plan"]
        self.assertEqual(created["status"], "pending_approval")
        self.assertEqual(created["reviewer_engines"], ["self"])
        rev0, upd0 = created["revision"], created["updated_at"]

        # Repeated submit=True on pending_approval with no changes -> zero DB write (revision & updated_at unchanged)
        time.sleep(0.02)
        same_pending = tools["plan_upsert"](plan_id=created["id"], submit=True, wait_sec=0, project="p1")["plan"]
        self.assertEqual(same_pending["status"], "pending_approval")
        self.assertEqual(same_pending["revision"], rev0)
        self.assertEqual(same_pending["updated_at"], upd0)
        self.assertEqual(same_pending["difficulty"], "high")
        self.assertEqual(same_pending["commit_mode"], "auto_end")

        # wait_sec works with submit=False (pure read-wait) and wakes up upon activation
        th = threading.Thread(target=lambda: (time.sleep(0.15), plan_store.activate_plan(self.root, created["id"])), daemon=True)
        th.start()
        waited = tools["plan_upsert"](plan_id=created["id"], submit=False, wait_sec=3, project="p1")
        th.join(timeout=2)
        self.assertFalse(waited["waiting"])
        self.assertEqual(waited["plan"]["status"], "active")
        act_rev, act_upd = waited["plan"]["revision"], waited["plan"]["updated_at"]

        # Repeated submit=True on active plan with no changes (even with running jobs) -> stays active, zero DB write
        with patch.object(multi_engine, "get_multi_engine_manager") as mgr:
            mgr.return_value.list_jobs.return_value = [{"jobId": "j_run", "status": "running"}]
            again = tools["plan_upsert"](plan_id=created["id"], submit=True, wait_sec=1, project="p1")["plan"]
        self.assertEqual(again["status"], "active")
        self.assertEqual(again["revision"], act_rev)
        self.assertEqual(again["updated_at"], act_upd)
        self.assertEqual(again["difficulty"], "high")
        self.assertEqual(again["commit_mode"], "auto_end")

    def test_submit_defaults_to_wait_and_returns_poll_or_cancel_hints(self) -> None:
        tools = self._plan_tools("p1")
        with patch.object(plan_gate, "DEFAULT_SUBMIT_WAIT_SEC", 1):
            res = tools["plan_upsert"](title="Default Wait Plan", reuse_checked=True, submit=True, project="p1")
        self.assertTrue(res["waiting"])
        pid = res["plan"]["id"]
        self.assertIn(f'plan_upsert(plan_id="{pid}"', res.get("hint") or "")

        th = threading.Thread(
            target=lambda: (time.sleep(0.15), plan_gate.cancel_plan_wait(pid)),
            daemon=True,
        )
        th.start()
        cancelled = tools["plan_upsert"](plan_id=pid, wait_sec=3, project="p1")
        th.join(timeout=2)
        self.assertFalse(cancelled["waiting"])
        self.assertTrue(cancelled.get("waitingCancelled"))
        self.assertIn("停止等待审批", cancelled.get("hint") or "")

        # Concurrent wait replacement marks older waiter as superseded (NOT waitingCancelled).
        holder: dict = {}
        t_old = threading.Thread(
            target=lambda: holder.__setitem__("old", tools["plan_upsert"](plan_id=pid, wait_sec=3, project="p1")),
            daemon=True,
        )
        t_old.start()
        time.sleep(0.15)
        new_res = tools["plan_upsert"](plan_id=pid, wait_sec=1, project="p1")
        t_old.join(timeout=2)
        self.assertTrue(new_res["waiting"])
        self.assertFalse(holder["old"].get("waitingCancelled"))
        self.assertTrue(holder["old"].get("waitingSuperseded"))
        self.assertNotIn("停止等待审批", holder["old"].get("hint") or "")

    def test_approval_spec_demotes_active_on_policy_field_drift(self) -> None:
        p = plan_store.upsert_plan(
            self.root, project_id="p1", title="Policy Guard", reuse_checked=True,
            reviewer_engines=["self", "gemini"], commit_mode="manual", submit=True,
        )
        act = plan_store.activate_plan(self.root, p["id"])
        # Changing reviewer_engines or commit_mode on active plan MUST demote (no approval drift)
        demoted = plan_store.upsert_plan(
            self.root, project_id="p1", plan_id=act["id"], reviewer_engines=[], submit=False, from_user=False,
        )
        self.assertEqual(demoted["status"], "draft")
        self.assertGreater(demoted["revision"], demoted["approved_revision"])

    def test_expected_revision_conflict_and_step_overrides(self) -> None:
        p = plan_store.upsert_plan(
            self.root, project_id="p1", title="Optimistic Lock", reuse_checked=True,
            steps=[{"id": "s1", "title": "One"}, {"id": "s2", "title": "Two"}], submit=True,
        )
        rev1 = p["revision"]

        # Valid stepOverrides updates only author/reviewer without touching title/what/status
        u = hub_native_ops.handle_native_op(
            "plans.update",
            {
                "id": p["id"],
                "expectedRevision": rev1,
                "updates": {
                    "stepOverrides": {
                        "s1": {"authorEngine": "codex", "reviewerEngines": ["scout", "gemini"]},
                        "s2": {"reviewerEngines": []},
                    }
                },
            },
            self.root,
        )["plan"]
        self.assertEqual(u["revision"], rev1 + 1)
        self.assertEqual(u["steps"][0]["author_engine"], "codex")
        self.assertEqual(u["steps"][0]["reviewer_engines"], ["scout", "gemini"])
        self.assertEqual(u["steps"][1]["reviewer_engines"], [])

        # Stale expectedRevision rejected on update, activate, and complete
        with self.assertRaises(ValueError):
            plan_store.update_plan_fields(self.root, p["id"], {"title": "Stale"}, expected_revision=rev1)
        with self.assertRaises(ValueError):
            plan_store.activate_plan(self.root, p["id"], expected_revision=rev1)

        # Invalid stepOverrides (missing step_id or forbidden progress keys) rejected
        with self.assertRaises(ValueError):
            plan_store.update_plan_fields(self.root, p["id"], {"stepOverrides": {"s999": {"author_engine": "host"}}})
        with self.assertRaises(ValueError):
            plan_store.update_plan_fields(self.root, p["id"], {"stepOverrides": {"s1": {"status": "done"}}})

        act = plan_store.activate_plan(self.root, p["id"], expected_revision=u["revision"])
        with self.assertRaises(ValueError):
            plan_store.complete_plan(self.root, act["id"], expected_revision=rev1)

    def test_tri_state_inheritance_and_default_self(self) -> None:
        # New plan defaults top-level to ['self']; steps default to None (inherit)
        p = plan_store.upsert_plan(
            self.root, project_id="p1", title="Tri-State", reuse_checked=True,
            steps=[
                {"id": "s1", "title": "Inherit"},
                {"id": "s2", "title": "Explicit Off", "reviewer_engines": []},
                {"id": "s3", "title": "Override", "reviewer_engines": ["gemini"]},
                {"id": "s4", "title": "Skipped", "status": "skipped", "reviewer_engines": ["copilot"]},
            ],
            submit=True,
        )
        self.assertEqual(p["reviewer_engines"], ["self"])
        self.assertIsNone(p["steps"][0]["reviewer_engines"])
        self.assertEqual(p["steps"][1]["reviewer_engines"], [])
        self.assertEqual(p["steps"][2]["reviewer_engines"], ["gemini"])

        eff = plan_policy.resolve_effective_reviews(p)
        self.assertEqual(eff["steps"][0]["reviewer_engines"], ["self"])
        self.assertTrue(eff["steps"][0]["inherits_reviewers"])
        self.assertEqual(eff["steps"][1]["reviewer_engines"], [])
        self.assertFalse(eff["steps"][1]["inherits_reviewers"])
        self.assertEqual(eff["required_ext_engines"], ["gemini"])  # s4 skipped -> copilot excluded

        # Updating top-level reviewer_engines propagates automatically to inheriting step s1
        p2 = plan_store.update_plan_fields(self.root, p["id"], {"reviewerEngines": ["self", "scout"]})
        eff2 = plan_policy.resolve_effective_reviews(p2)
        self.assertEqual(eff2["steps"][0]["reviewer_engines"], ["self", "scout"])
        self.assertEqual(eff2["steps"][1]["reviewer_engines"], [])
        self.assertTrue(eff2["need_scout"])

        # Explicit empty top-level on new plan is respected (does NOT force ['self'])
        p_empty = plan_store.upsert_plan(self.root, project_id="p1", title="No Rev", reviewer_engines=[])
        self.assertEqual(p_empty["reviewer_engines"], [])

    def test_pre_invocation_snapshot_blocks_stale_or_switched_plan_stamps(self) -> None:
        p1 = plan_store.upsert_plan(
            self.root, project_id="p1", title="Plan 1", reuse_checked=True,
            reviewer_engines=["scout", "gemini"], submit=True,
        )
        a1 = plan_store.activate_plan(self.root, p1["id"])
        plan_store.bump_change_version(self.root, "p1")  # v1

        # Missing snapshot must NEVER stamp current version
        plan_store.record_verification(self.root, "p1", "scout_verify")
        self.assertEqual(plan_store.get_plan(self.root, a1["id"])["scout_verified_version"], 0)

        # Concurrent write bumps v1 -> v2 while scout & ext review were in flight -> stale snapshots rejected!
        plan_store.bump_change_version(self.root, "p1")  # v2
        plan_store.record_verification(
            self.root, "p1", "scout_verify",
            expected_plan_id=a1["id"], expected_approved_revision=a1["approved_revision"], expected_change_version=1,
        )
        finalize_terminal_job(
            Mock(state=self.root),
            {
                "jobId": "j_stale", "badge": "gemini_web", "engine": "gemini_web", "readonly": True,
                "isReview": True, "projectId": "p1", "changedFiles": [], "notes": [], "error": "",
                "planSnapshot": {"plan_id": a1["id"], "approved_revision": a1["approved_revision"], "change_version": 1},
            },
            final_status="completed", final_digest="ok", assistant_text="", diff_info={}, verify_summary="",
            active_watchdog=None, engine_invoked=True, save_session_fn=lambda *_a, **_kw: None,
            now_iso_fn=lambda: "2027-01-01T00:00:00Z", format_efficiency_fn=lambda **_kw: "",
            get_config_fn=lambda *_a, **_kw: {},
        )
        cur1 = plan_store.get_plan(self.root, a1["id"])
        self.assertEqual(cur1["scout_verified_version"], 0)
        self.assertEqual(cur1["ext_review_stamps"], {})

        # Valid snapshot at v2 stamps cleanly, then re-approving a modified definition clears old credentials
        plan_store.record_verification(
            self.root, "p1", "scout_verify",
            expected_plan_id=a1["id"], expected_approved_revision=a1["approved_revision"], expected_change_version=2,
        )
        self.assertEqual(plan_store.get_plan(self.root, a1["id"])["scout_verified_version"], 2)

        a1_re = plan_store.activate_plan(self.root, a1["id"], updates={"goal": "New approved goal"})
        self.assertEqual(a1_re["scout_verified_version"], 0)
        self.assertEqual(a1_re["ext_review_stamps"], {})

    def test_completion_gate_non_waivable_vs_waivable_and_force_reason(self) -> None:
        p = plan_store.upsert_plan(
            self.root, project_id="p1", title="Strict Complete", reuse_checked=True,
            reviewer_engines=["scout", "gemini"],
            steps=[{"id": "s1", "title": "Step 1"}, {"id": "s2", "title": "Step 2"}],
            submit=True,
        )
        act = plan_store.activate_plan(self.root, p["id"])
        plan_store.bump_change_version(self.root, "p1")

        # Incomplete steps are NON-waivable even with force=True + waive_reason
        with patch("gemini_bridge.gembridge_ext.effective_policy.resolve_effective_policy", return_value=_make_policy()):
            with self.assertRaises(PermissionError):
                plan_store.complete_plan(self.root, act["id"], force=True, waive_reason="try skip step")

        plan_store.update_step(self.root, act["id"], "s1", "done")
        plan_store.update_step(self.root, act["id"], "s2", "skipped")

        # Running jobs are NON-waivable even with force=True
        with (
            patch("gemini_bridge.gembridge_ext.effective_policy.resolve_effective_policy", return_value=_make_policy()),
            patch.object(multi_engine, "get_multi_engine_manager") as mgr,
        ):
            mgr.return_value.list_jobs.return_value = [{"jobId": "j_busy", "status": "running"}]
            with self.assertRaises(PermissionError):
                plan_store.complete_plan(self.root, act["id"], force=True, waive_reason="try ignore running")

        # Paused plan is NON-waivable even with force=True
        plan_store.pause_plan(self.root, act["id"])
        with self.assertRaises(PermissionError):
            plan_store.complete_plan(self.root, act["id"], force=True, waive_reason="paused")
        act = plan_store.activate_plan(self.root, act["id"])

        # Verification missing / unavailable IS waivable, but force=True requires non-blank waive_reason
        with patch(
            "gemini_bridge.gembridge_ext.effective_policy.resolve_effective_policy",
            return_value=_make_policy(scout=False, gemini=False),
        ):
            with self.assertRaises(PermissionError):
                plan_store.complete_plan(self.root, act["id"])
            with self.assertRaises(ValueError):
                plan_store.complete_plan(self.root, act["id"], force=True, waive_reason="   ")
            long_sum = "S" * 1995
            done = plan_store.complete_plan(self.root, act["id"], summary=long_sum, force=True, waive_reason="offline mode")
            self.assertEqual(done["status"], "done")
            self.assertTrue(done["summary"].endswith("[强制结单豁免] offline mode"))
            self.assertLessEqual(len(done["summary"]), 2000)

        # Done plan cannot be re-activated
        with self.assertRaises(PermissionError):
            plan_store.activate_plan(self.root, done["id"])

    def test_plan_step_status_guard_and_per_step_review_gate(self) -> None:
        p = plan_store.upsert_plan(
            self.root, project_id="p1", title="Per-Step Gate", reuse_checked=True,
            reviewer_engines=["gemini"], review_timing="per_step",
            steps=[{"id": "s1", "title": "First"}, {"id": "s2", "title": "Second", "reviewer_engines": []}],
            submit=True,
        )
        # Non-active plan cannot update_step
        with self.assertRaises(PermissionError):
            plan_store.update_step(self.root, p["id"], "s1", "in_progress")

        act = plan_store.activate_plan(self.root, p["id"])
        plan_store.update_step(self.root, act["id"], "s1", "in_progress")
        plan_store.bump_change_version(self.root, "p1")  # v1

        # s1 inherits gemini & review_timing=='per_step' -> marking done blocked until gemini stamps v1
        with patch("gemini_bridge.gembridge_ext.effective_policy.resolve_effective_policy", return_value=_make_policy()):
            with self.assertRaises(PermissionError):
                plan_store.update_step(self.root, act["id"], "s1", "done")

            # s2 explicitly has reviewer_engines=[] -> marking done allowed immediately
            p_s2 = plan_store.update_step(self.root, act["id"], "s2", "done")
            self.assertEqual(p_s2["steps"][1]["status"], "done")

            # Stamp gemini at v1 via finalizer -> s1 can now be marked done
            finalize_terminal_job(
                Mock(state=self.root),
                {
                    "jobId": "j_g1", "badge": "gemini_web", "engine": "gemini_web", "readonly": True,
                    "isReview": True, "projectId": "p1", "changedFiles": [], "notes": [], "error": "",
                    "planSnapshot": {"plan_id": act["id"], "approved_revision": act["approved_revision"], "change_version": 1},
                },
                final_status="completed", final_digest="ok", assistant_text="", diff_info={}, verify_summary="",
                active_watchdog=None, engine_invoked=True, save_session_fn=lambda *_a, **_kw: None,
                now_iso_fn=lambda: "2027-01-01T00:00:00Z", format_efficiency_fn=lambda **_kw: "",
                get_config_fn=lambda *_a, **_kw: {},
            )
            p_s1 = plan_store.update_step(self.root, act["id"], "s1", "done")
            self.assertEqual(p_s1["steps"][0]["status"], "done")


if __name__ == "__main__":
    unittest.main()
