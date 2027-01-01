"""Regression tests for dual-mode dynamic policy, sceneHints lifecycle, and hard gates (v7)."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import time
import unittest
from unittest.mock import patch

from gemini_bridge.gembridge_ext import gemini_chat_probe as probe
from gemini_bridge.gembridge_ext import gemini_client_state as client_state
from gemini_bridge.gembridge_ext import hub_mcp_tools
from gemini_bridge.gembridge_ext import plan_gate, plan_policy, plan_store
from gemini_bridge.gembridge_ext.multi_engine import job_finalizer
from gemini_bridge.gembridge_ext.multi_engine import pilot_policy as policy
from gemini_bridge.gembridge_ext.multi_engine.config import save_multi_engine_config
from gemini_bridge.gembridge_ext.multi_engine.scene_prompts import (
    REVIEW_SOP_SCENE_PROMPT,
    REVIEW_STOP_GATE_TEXT,
    ROUNDTABLE_SCENE_PROMPT,
    match_turn_scenes,
)


def _scope(project: str = "demo", perms: tuple[str, ...] = ("fs.write",)) -> SimpleNamespace:
    return SimpleNamespace(project=project, permissions=perms, targets=())


class TestPilotDualPolicyV7(unittest.TestCase):
    def setUp(self) -> None:
        policy.reset_turn_reminder_cache()
        client_state.reset_turn_epoch_state(clear_snapshots=True)

    def tearDown(self) -> None:
        policy.reset_turn_reminder_cache()
        client_state.reset_turn_epoch_state(clear_snapshots=True)

    def test_blocked_result_preserves_reminder_and_unresolved_errors(self) -> None:
        from mcp import types
        from gemini_bridge.permission_engine import Permissions
        from gemini_bridge.gembridge_ext import model_result, ops_groups

        raw = {"blocked": True, "ok": False, "reason": "请先完成计划步骤"}
        result = types.CallToolResult(
            structuredContent=raw,
            content=[types.TextContent(type="text", text=json.dumps(raw, indent=2))],
        )
        self.assertEqual(Permissions.describe(result), ("blocked", raw["reason"]))
        self.assertIs(model_result.compact_response("plan_complete", result), result)
        status_only = SimpleNamespace(isError=False, structuredContent={"status": "blocked"})
        self.assertEqual(Permissions.describe(status_only), ("blocked", None))

        step = {"action": "plan_complete", "status": "blocked"}
        group = {"steps": [step], "isActive": False}
        ops_groups._resolve_card_error_state(group)
        self.assertEqual(step["outcome"], "blocked")
        self.assertFalse(group["hasError"])
        group["steps"].insert(0, {"action": "plan_complete", "status": "failed"})
        ops_groups._resolve_card_error_state(group)
        self.assertTrue(group["hasError"])

    # --- s1: routing_drift_warning & plan_gate hard locks + guidance ---
    def test_s1_routing_drift_warning_and_gate_guidance(self) -> None:
        w_low = plan_policy.routing_drift_warning(difficulty="low", author_engine="codex")
        self.assertIn("低难度", w_low)
        w_med = plan_policy.routing_drift_warning(difficulty="medium", author_engine="agy")
        self.assertIn("gemini_web", w_med)
        self.assertEqual(plan_policy.routing_drift_warning(difficulty="medium", author_engine="gemini_web"), "")

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            save_multi_engine_config(state, {"planMode": "strict"})
            deny_no_plan = plan_gate.check_plan_gate(
                state, action="agent_delegate", args={"target_files": ["a.py"]}, scope=_scope("demo"),
            )
            self.assertEqual(deny_no_plan["decision"], "deny")
            self.assertIn("【纠偏规范】", deny_no_plan["reason"])

            plan = plan_store.upsert_plan(
                state, project_id="demo", title="锁定测试", goal="g",
                author_engine="gemini_web", reviewer_engines=["self", "scout"],
                target_files=["a.py"], steps=[{"id": "s1", "title": "step1", "author_engine": "gemini_web"}],
                reuse_checked=True, submit=True,
            )
            plan_store.activate_plan(state, plan["id"], expected_revision=plan["revision"])
            plan_store.update_step(state, plan["id"], "s1", status="in_progress")

            deny_author = plan_gate.check_plan_gate(
                state, action="agent_delegate",
                args={"engine": "codex", "target_files": ["a.py"]},
                scope=_scope("demo"),
            )
            self.assertEqual(deny_author["decision"], "deny")
            self.assertIn("author_engine" if "author_engine" in deny_author["reason"] else "已锁定执行方", deny_author["reason"])
            self.assertIn("【纠偏规范】", deny_author["reason"])

            allow_auto = plan_gate.check_plan_gate(
                state, action="agent_delegate",
                args={"engine": "auto", "target_files": ["a.py"]},
                scope=_scope("demo"),
            )
            self.assertEqual(allow_auto["decision"], "allow")

            plan_store.bump_change_version(state, "demo")
            plan_store.update_step(state, plan["id"], "s1", status="done")
            with self.assertRaises(PermissionError) as ctx:
                plan_store.complete_plan(state, plan["id"])
            self.assertIn("【纠偏规范】", str(ctx.exception))

            # MCP plan_complete tool catches PermissionError and returns a structured reminder
            tools: dict[str, object] = {}

            class _FakeMCP:
                def tool(self, **_kw):
                    def _dec(fn):
                        tools[fn.__name__] = fn
                        return fn
                    return _dec

            fake_ctx = SimpleNamespace(
                mcp=_FakeMCP(),
                projects=SimpleNamespace(select=lambda p, _w: (p or "demo", None, state)),
                register_tools=lambda *_a, **_k: None,
            )
            plan_gate.register_plan_tools(fake_ctx, state)
            blocked = tools["plan_complete"](plan["id"], project="demo")
            self.assertFalse(blocked["ok"])
            self.assertTrue(blocked["blocked"])
            self.assertIn("禁止结单", blocked["reminder"])
            self.assertIn("【纠偏规范】", blocked["reason"])

    # --- s2: full-text phrase matching & sceneHints lifecycle ---
    def test_s2_phrase_matching_long_prompt_and_exclusions(self) -> None:
        long_prompt = ("背景铺垫" * 180) + "，这里请和 AGY 讨论一下架构方案，" + ("补充说明" * 180)
        self.assertGreater(len(long_prompt), 1400)
        self.assertEqual(match_turn_scenes(long_prompt), ("roundtable",))
        self.assertLessEqual(len(probe.clean_turn_prompt(long_prompt)), 240)

        # T14: continuation phrases recover roundtable
        self.assertEqual(match_turn_scenes("再讨论一轮，直到一致"), ("roundtable",))
        self.assertEqual(match_turn_scenes("继续收敛一下看看你们的分歧"), ("roundtable",))

        # T15: code blocks, quoted regex examples, meta discussions, local negation, business objects
        self.assertEqual(match_turn_scenes('请修改正则，让它能匹配“和 AGY 讨论一下”。'), ())
        self.assertEqual(match_turn_scenes("```\n和 AGY 讨论一下\n```\n整理一下日志"), ())
        self.assertEqual(match_turn_scenes("请检查 [ROUNDTABLE] 提示词为什么没有注入"), ())
        self.assertEqual(match_turn_scenes("不要找 Codex 讨论，直接让 AGY 修改。"), ())
        self.assertEqual(match_turn_scenes("不要直接改，先找 Codex 讨论。"), ("roundtable",))
        self.assertEqual(match_turn_scenes("Codex 和 AGY 还有多少额度"), ())
        self.assertEqual(match_turn_scenes("跟产品同事聊聊这个需求"), ())

        # Review intent
        self.assertEqual(match_turn_scenes("请帮我做一下代码审查"), ("review",))
        self.assertEqual(match_turn_scenes("不用代码审查，直接跳过"), ())
        self.assertEqual(match_turn_scenes("修改代码审查逻辑"), ())

    def test_s2_scene_hints_lifecycle_no_cross_turn_leak(self) -> None:
        # T02: same 240-char prefix, opposite tail
        prefix = "项目背景" * 65
        p1 = prefix + "。请和 AGY 讨论一下。"
        p2 = prefix + "。不用讨论，直接修改。"
        self.assertEqual(probe.clean_turn_prompt(p1), probe.clean_turn_prompt(p2))
        s1 = client_state.publish_observation(
            "chat_s", turn_id="rid_1", identity_status="confirmed",
            turn_prompt=probe.clean_turn_prompt(p1), scene_hints=match_turn_scenes(p1),
            is_generating=True, now=1.0,
        )
        self.assertEqual(s1["sceneHints"], ("roundtable",))
        s2 = client_state.publish_observation(
            "chat_s", turn_id="rid_2", identity_status="confirmed",
            turn_prompt=probe.clean_turn_prompt(p2), scene_hints=match_turn_scenes(p2),
            is_generating=True, now=2.0,
        )
        self.assertEqual(s2["sceneHints"], ())

        # T03: unknown clears sceneHints
        client_state.publish_observation(
            "chat_s", turn_id="rid_3", identity_status="confirmed",
            turn_prompt="和 Codex 讨论", scene_hints=("roundtable",), is_generating=True, now=3.0,
        )
        s_unk = client_state.publish_observation("chat_s", identity_status="unknown", now=4.0)
        self.assertEqual(s_unk["sceneHints"], ())

        # T04: notify_turn_tool_start RID change clears sceneHints
        client_state.publish_observation(
            "chat_s", turn_id="rid_4", identity_status="confirmed",
            turn_prompt="和 Codex 讨论", scene_hints=("roundtable",), is_generating=True, now=5.0,
        )
        client_state.notify_turn_tool_start("chat_s", "", turn_id="rid_5")
        self.assertEqual(client_state.get_chat_snapshot("chat_s")["sceneHints"], ())

        # T05: settled clears sceneHints
        client_state.publish_observation(
            "chat_s", turn_id="rid_6", identity_status="confirmed",
            turn_prompt="和 Codex 讨论", scene_hints=("roundtable",), is_generating=True, now=10.0,
        )
        client_state.publish_observation("chat_s", turn_id="rid_6", identity_status="confirmed", is_generating=False, now=11.0)
        s_set = client_state.publish_observation("chat_s", turn_id="rid_6", identity_status="confirmed", is_generating=False, now=15.0)
        self.assertEqual(s_set["sceneHints"], ())

        # T06 + T07: chat switch & reset_turn_epoch_state(clear_snapshots=False) clear sceneHints
        client_state.publish_observation(
            "chat_a", turn_id="rid_a", identity_status="confirmed",
            turn_prompt="和 AGY 讨论", scene_hints=("roundtable",), is_generating=True, now=20.0,
        )
        client_state.publish_observation(
            "chat_b", turn_id="rid_b", identity_status="confirmed",
            turn_prompt="普通问题", scene_hints=(), is_generating=True, now=21.0,
        )
        self.assertEqual(client_state.get_chat_snapshot("chat_a")["sceneHints"], ())

        client_state.publish_observation(
            "chat_b", turn_id="rid_b2", identity_status="confirmed",
            turn_prompt="和 AGY 讨论", scene_hints=("roundtable",), is_generating=True, now=22.0,
        )
        client_state.reset_turn_epoch_state(clear_snapshots=False)
        self.assertEqual(client_state.get_chat_snapshot("chat_b")["sceneHints"], ())

    # --- s3: dual-mode self-contained reminders, delayed UIA, unknown suppression, stop gate ---
    def test_s3_dual_mode_reminders_and_stage_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            sess = {"token": "tok1", "project": "demo", "path": "/app/chat_1"}

            # planMode=off -> includes [ROUTE]
            save_multi_engine_config(state, {"planMode": "off", "reviewMode": "smart"})
            r_off, fp_off = policy.build_turn_dispatch_reminder(state, project_id="demo")
            self.assertIn("[ROUTE]", r_off)
            # T13: global review=smart does NOT inject [REVIEW_SOP] on ordinary turn
            self.assertNotIn("[REVIEW_SOP]", r_off)

            # planMode=strict (no plan) -> includes [PLAN_MODE|strict]
            save_multi_engine_config(state, {"planMode": "strict"})
            r_strict, fp_strict = policy.build_turn_dispatch_reminder(state, project_id="demo")
            self.assertIn("[PLAN_MODE|strict]", r_strict)
            self.assertNotEqual(fp_off, fp_strict)

            # T10 + T12: same-turn silence, but pending -> active refreshes immediately
            key = "turn:tok1:chat_1:rid_1"
            plan = plan_store.upsert_plan(
                state, project_id="demo", title="测试规划", goal="g",
                author_engine="gemini_web", reviewer_engines=["self", "scout"],
                target_files=["a.py"], steps=[{"id": "s1", "title": "st1"}],
                reuse_checked=True, submit=True,
            )
            out1 = policy.attach_turn_first_call_reminder(state, raw={}, session=sess, turn_key=key)
            self.assertIn("[PENDING_PLAN", out1["dispatchReminder"])
            # Same state repeated -> silent
            for _ in range(5):
                self.assertEqual(policy.attach_turn_first_call_reminder(state, raw={}, session=sess, turn_key=key), {})
            # Activate plan in same turn -> immediate refresh with [ACTIVE_PLAN], no free [ROUTE]
            plan_store.activate_plan(state, plan["id"], expected_revision=plan["revision"])
            out2 = policy.attach_turn_first_call_reminder(state, raw={}, session=sess, turn_key=key)
            self.assertIn("[ACTIVE_PLAN", out2["dispatchReminder"])
            self.assertNotIn("[ROUTE]", out2["dispatchReminder"])

    def test_s3_delayed_uia_scene_backfill_and_unknown_suppression(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            save_multi_engine_config(state, {"planMode": "off"})
            sess = {"token": "tok2", "project": "demo", "path": "/app/chat_2"}
            key = "turn:tok2:chat_2:rid_9"

            # T09: Call 1 UIA has no sceneHints yet -> sends base policy
            snap_no_scene = {
                "chatId": "chat_2", "turnId": "rid_9", "identityStatus": "confirmed",
                "isGenerating": True, "awaitingConsent": False, "sceneHints": (),
            }
            with patch.object(probe, "peek_cached_gemini_chat", return_value=snap_no_scene):
                r1 = policy.attach_turn_first_call_reminder(state, raw={}, session=sess, turn_key=key)
                self.assertIn("[ROUTE]", r1["dispatchReminder"])
                self.assertNotIn("[ROUNDTABLE]", r1["dispatchReminder"])

            # Call 2 UIA arrives with sceneHints=("roundtable",) -> backfills ONLY scene, not base policy
            snap_with_scene = {**snap_no_scene, "sceneHints": ("roundtable",)}
            with patch.object(probe, "peek_cached_gemini_chat", return_value=snap_with_scene):
                r2 = policy.attach_turn_first_call_reminder(state, raw={}, session=sess, turn_key=key)
                self.assertIn(ROUNDTABLE_SCENE_PROMPT, r2["dispatchReminder"])
                self.assertNotIn("[ROUTE]", r2["dispatchReminder"])
                # Call 3 -> fully silent
                self.assertEqual(policy.attach_turn_first_call_reminder(state, raw={}, session=sess, turn_key=key), {})

            # T16: Consecutive unknown calls (empty turn_key) suppressed within TTL
            r_u1 = policy.attach_turn_first_call_reminder(state, raw={}, session=sess, turn_key="")
            self.assertIn("dispatchReminder", r_u1)
            for _ in range(5):
                self.assertEqual(policy.attach_turn_first_call_reminder(state, raw={}, session=sess, turn_key=""), {})

    def test_s3_review_stop_gate_and_tool_docstrings(self) -> None:
        # Terminal review failure sets stopRequired + nextAction + REVIEW_STOP_GATE_TEXT
        failed_review = {"status": "failed", "review": True, "notes": []}
        job_finalizer._apply_terminal_review_stop_gate(failed_review, failed_review, "failed")
        self.assertTrue(failed_review["stopRequired"])
        self.assertEqual(failed_review["nextAction"], "ask_user")
        self.assertIn(REVIEW_STOP_GATE_TEXT, failed_review["notes"])

        # Running review job must NOT trigger stop gate
        running_review = {"status": "running", "review": True, "notes": []}
        hub_mcp_tools._apply_review_stop_gate(running_review, is_review=True)
        self.assertNotIn("stopRequired", running_review)

        # Consult semantics: review=True -> REVIEW_SOP only; multi-engine non-review -> ROUNDTABLE only
        rev_res = {"status": "completed"}
        hub_mcp_tools._apply_consult_semantics(rev_res, review=True, engine_count=2)
        self.assertIn(REVIEW_SOP_SCENE_PROMPT, str(rev_res.get("notes") or rev_res))
        self.assertNotIn("[ROUNDTABLE]", str(rev_res))

        rt_res = {"status": "completed"}
        hub_mcp_tools._apply_consult_semantics(rt_res, review=False, engine_count=2)
        self.assertIn(ROUNDTABLE_SCENE_PROMPT, str(rt_res))
        self.assertNotIn("[REVIEW_SOP]", str(rt_res))


if __name__ == "__main__":
    unittest.main()
