"""Unit tests for native Gemini 16-hex RID parsing and strict reverse UIA turn boundaries."""
from __future__ import annotations

import ctypes
import unittest
from unittest.mock import patch

from gemini_bridge.gembridge_ext import gemini_chat_probe as probe
from gemini_bridge.gembridge_ext import gemini_uia as uia


def _make_mock_uia_args(properties: dict[int, dict[int, str]], *, max_id: int, walker_ok: bool = True):
    """Build pure-ctypes mock arguments for a flat document (1) with children 2..max_id."""
    released: list[int] = []

    def vtable(_ptr, index, *_types):
        def read(_owner, *args):
            if index == 14:
                if not walker_ok:
                    ctypes.cast(args[-1], ctypes.POINTER(ctypes.c_void_p))[0] = None
                    return -1
                result = 9999
            elif index == 5:
                result = max_id if args[0].value == 1 else None
            else:
                result = args[0].value - 1 if args[0].value > 2 else None
            ctypes.cast(args[-1], ctypes.POINTER(ctypes.c_void_p))[0] = result
            return 0

        return read

    args = (
        ctypes,
        None,
        ctypes.c_void_p(1),
        vtable,
        lambda p: released.append(p.value),
        lambda node, prop: properties.get(node.value, {}).get(prop, ""),
    )
    return args, released


class TestUiaTurnIdentity(unittest.TestCase):
    def test_parse_model_response_rid_strict_matching(self) -> None:
        self.assertEqual(
            uia.parse_model_response_rid("model-response-message-contentr_A1B2c3d4e5f60789"),
            "a1b2c3d4e5f60789",
        )
        self.assertEqual(
            uia.parse_model_response_rid("  message-content-id-r_0123456789ABCDEF  "),
            "0123456789abcdef",
        )
        for invalid in (
            "",
            "c_0123456789abcdef",
            "r_0123456789abcdef",
            "user-query-content-12",
            "model-response-message-contentr_0123456789abcde",     # 15 chars
            "model-response-message-contentr_0123456789abcdef0",   # 17 chars
            "model-response-message-contentr_0123456789abcdeg",    # non-hex
            "prefix-model-response-message-contentr_0123456789abcdef",
            "model-response-message-contentr_0123456789abcdef-extra",
        ):
            self.assertEqual(uia.parse_model_response_rid(invalid), "", f"Should reject {invalid!r}")

    def test_confirmed_rid_before_user_boundary_deduplicates_both_id_formats(self) -> None:
        rid = "0123456789abcdef"
        old_rid = "fedcba9876543210"
        props = {
            2: {uia.UIA_NAME_PROP: "你说 上一轮问题"},
            3: {uia.UIA_AUTOMATION_ID_PROP: "user-query-content-10"},
            4: {uia.UIA_AUTOMATION_ID_PROP: f"model-response-message-contentr_{old_rid}"},
            5: {uia.UIA_NAME_PROP: "你说 当前问题"},
            6: {uia.UIA_AUTOMATION_ID_PROP: "user-query-content-11"},
            7: {uia.UIA_AUTOMATION_ID_PROP: f"model-response-message-contentr_{rid.upper()}"},
            8: {uia.UIA_AUTOMATION_ID_PROP: f"message-content-id-r_{rid}"},
            9: {uia.UIA_CLASS_NAME_PROP: "thinking-header"},
        }
        args, _ = _make_mock_uia_args(props, max_id=9)
        sample = uia.uia_extract_latest_turn_sample(*args, is_permission_choice=probe.permission_choice)
        self.assertEqual(sample["identity_status"], "confirmed")
        self.assertEqual(sample["rid"], rid)
        self.assertEqual(sample["dom_turn_seq"], 11)
        self.assertEqual(sample["raw_prompt"], "你说 当前问题")
        self.assertTrue(sample["is_generating"])
        self.assertFalse(sample["awaiting_consent"])

        # Legacy 4-tuple wrapper stays compatible.
        self.assertEqual(
            uia.uia_extract_latest_turn_info(*args, is_permission_choice=probe.permission_choice),
            ("你说 当前问题", True, False, 11),
        )

    def test_new_user_node_without_response_returns_pending_and_never_borrows_previous_rid(self) -> None:
        prev_rid = "1111222233334444"
        # Even if raw_prompt sits behind an earlier RID or after seq, closing boundary blocks old RID.
        props = {
            2: {uia.UIA_NAME_PROP: "你说 上一轮"},
            3: {uia.UIA_AUTOMATION_ID_PROP: "user-query-content-20"},
            4: {uia.UIA_AUTOMATION_ID_PROP: f"model-response-message-contentr_{prev_rid}"},
            5: {uia.UIA_NAME_PROP: "你说 刚发送的新问题"},
            6: {uia.UIA_AUTOMATION_ID_PROP: "user-query-content-21"},
            7: {uia.UIA_CLASS_NAME_PROP: "thinking-header"},
        }
        args, _ = _make_mock_uia_args(props, max_id=7)
        sample = uia.uia_extract_latest_turn_sample(*args, is_permission_choice=probe.permission_choice)
        self.assertEqual(sample["identity_status"], "pending")
        self.assertEqual(sample["rid"], "")
        self.assertEqual(sample["dom_turn_seq"], 21)
        self.assertEqual(sample["raw_prompt"], "你说 刚发送的新问题")
        self.assertTrue(sample["is_generating"])

        # Even if an earlier RID somehow sits between user-query-content-21 and raw_prompt,
        # boundary_closed=True still prevents borrowing prev_rid.
        props_interleaved = {
            2: {uia.UIA_NAME_PROP: "你说 刚发送的新问题"},
            3: {uia.UIA_AUTOMATION_ID_PROP: f"model-response-message-contentr_{prev_rid}"},
            4: {uia.UIA_AUTOMATION_ID_PROP: "user-query-content-21"},
        }
        args2, _ = _make_mock_uia_args(props_interleaved, max_id=4)
        sample2 = uia.uia_extract_latest_turn_sample(*args2, is_permission_choice=probe.permission_choice)
        self.assertEqual(sample2["identity_status"], "pending")
        self.assertEqual(sample2["rid"], "")
        self.assertEqual(sample2["dom_turn_seq"], 21)

    def test_multiple_distinct_rids_in_closed_region_return_unknown(self) -> None:
        props = {
            2: {uia.UIA_NAME_PROP: "你说 问题"},
            3: {uia.UIA_AUTOMATION_ID_PROP: "user-query-content-30"},
            4: {uia.UIA_AUTOMATION_ID_PROP: "model-response-message-contentr_aaaa1111bbbb2222"},
            5: {uia.UIA_AUTOMATION_ID_PROP: "model-response-message-contentr_cccc3333dddd4444"},
        }
        args, _ = _make_mock_uia_args(props, max_id=5)
        sample = uia.uia_extract_latest_turn_sample(*args, is_permission_choice=probe.permission_choice)
        self.assertEqual(sample["identity_status"], "unknown")
        self.assertEqual(sample["rid"], "")
        self.assertEqual(sample["dom_turn_seq"], 30)

    def test_permission_choice_is_skipped_without_mixing_responses(self) -> None:
        rid_before = "aaaa000011112222"
        rid_after = "bbbb333344445555"

        # 1. Distinct RIDs straddling approval bubble cannot be uniquely paired -> unknown.
        props_straddle = {
            2: {uia.UIA_NAME_PROP: "你说 继续执行"},
            3: {uia.UIA_AUTOMATION_ID_PROP: "user-query-content-42"},
            4: {uia.UIA_AUTOMATION_ID_PROP: f"model-response-message-contentr_{rid_before}"},
            5: {uia.UIA_NAME_PROP: "你说 允许一次"},
            6: {uia.UIA_AUTOMATION_ID_PROP: "user-query-content-43"},
            7: {uia.UIA_AUTOMATION_ID_PROP: f"model-response-message-contentr_{rid_after}"},
        }
        args, _ = _make_mock_uia_args(props_straddle, max_id=7)
        sample = uia.uia_extract_latest_turn_sample(*args, is_permission_choice=probe.permission_choice)
        self.assertEqual(sample["identity_status"], "unknown")
        self.assertEqual(sample["rid"], "")
        self.assertEqual(sample["dom_turn_seq"], 42)
        self.assertEqual(sample["raw_prompt"], "你说 继续执行")

        # 2. RID only inside approval region must NEVER be retained as real user turn's RID -> unknown.
        props_approval_only = {
            2: {uia.UIA_NAME_PROP: "你说 继续执行", uia.UIA_AUTOMATION_ID_PROP: "user-query-content-42"},
            3: {uia.UIA_NAME_PROP: "你说 允许一次", uia.UIA_AUTOMATION_ID_PROP: "user-query-content-43"},
            4: {uia.UIA_AUTOMATION_ID_PROP: f"model-response-message-contentr_{rid_after}"},
        }
        args_ao, _ = _make_mock_uia_args(props_approval_only, max_id=4)
        sample_ao = uia.uia_extract_latest_turn_sample(*args_ao, is_permission_choice=probe.permission_choice)
        self.assertEqual(sample_ao["identity_status"], "unknown")
        self.assertEqual(sample_ao["rid"], "")
        self.assertEqual(sample_ao["dom_turn_seq"], 42)

        # 3. Unique RID in real user turn region with no approval-region RID -> confirmed with turn RID.
        props_turn_only = {
            2: {uia.UIA_NAME_PROP: "你说 继续执行"},
            3: {uia.UIA_AUTOMATION_ID_PROP: "user-query-content-42"},
            4: {uia.UIA_AUTOMATION_ID_PROP: f"model-response-message-contentr_{rid_before}"},
            5: {uia.UIA_NAME_PROP: "你说 允许一次"},
            6: {uia.UIA_AUTOMATION_ID_PROP: "user-query-content-43"},
            7: {uia.UIA_CLASS_NAME_PROP: "thinking-header"},
        }
        args_to, _ = _make_mock_uia_args(props_turn_only, max_id=7)
        sample_to = uia.uia_extract_latest_turn_sample(*args_to, is_permission_choice=probe.permission_choice)
        self.assertEqual(sample_to["identity_status"], "confirmed")
        self.assertEqual(sample_to["rid"], rid_before)
        self.assertEqual(sample_to["dom_turn_seq"], 42)

        # 4. Approval bubble with no RIDs in either region returns pending (never borrows earlier turn's RID).
        props_pending = {
            2: {uia.UIA_AUTOMATION_ID_PROP: "model-response-message-contentr_9999888877776666"},
            3: {uia.UIA_NAME_PROP: "你说 新任务"},
            4: {uia.UIA_AUTOMATION_ID_PROP: "user-query-content-44"},
            5: {uia.UIA_NAME_PROP: "你说 允许一次"},
            6: {uia.UIA_AUTOMATION_ID_PROP: "user-query-content-45"},
            7: {uia.UIA_NAME_PROP: "正在等待你输入"},
        }
        args_p, _ = _make_mock_uia_args(props_pending, max_id=7)
        sample_p = uia.uia_extract_latest_turn_sample(*args_p, is_permission_choice=probe.permission_choice)
        self.assertEqual(sample_p["identity_status"], "pending")
        self.assertEqual(sample_p["rid"], "")
        self.assertEqual(sample_p["dom_turn_seq"], 44)
        self.assertTrue(sample_p["awaiting_consent"])

        # 5. Once a real user boundary is closed, an earlier approval bubble can NEVER reopen it.
        props_no_reopen = {
            2: {uia.UIA_AUTOMATION_ID_PROP: "model-response-message-contentr_9999888877776666"},
            3: {uia.UIA_NAME_PROP: "你说 允许一次"},
            4: {uia.UIA_AUTOMATION_ID_PROP: "user-query-content-44"},
            5: {uia.UIA_NAME_PROP: "你说 新任务"},
        }
        args_nr, _ = _make_mock_uia_args(props_no_reopen, max_id=5)
        sample_nr = uia.uia_extract_latest_turn_sample(*args_nr, is_permission_choice=probe.permission_choice)
        self.assertEqual(sample_nr["identity_status"], "pending")
        self.assertEqual(sample_nr["rid"], "")
        self.assertEqual(sample_nr["dom_turn_seq"], 44)

    def test_timeout_walker_failure_or_missing_boundary_returns_unknown(self) -> None:
        rid = "0123456789abcdef"
        props = {
            2: {uia.UIA_NAME_PROP: "你说 问题"},
            3: {uia.UIA_AUTOMATION_ID_PROP: "user-query-content-50"},
            4: {uia.UIA_AUTOMATION_ID_PROP: f"model-response-message-contentr_{rid}"},
        }
        # 1. Timeout before reaching boundary -> unknown
        args, _ = _make_mock_uia_args(props, max_id=4)
        with patch.object(uia.time, "monotonic", side_effect=[100.0, 102.0]):
            sample_to = uia.uia_extract_latest_turn_sample(*args, timeout=0.5)
        self.assertEqual(sample_to["identity_status"], "unknown")
        self.assertEqual(sample_to["rid"], "")

        # 2. max_visited cap exceeded -> unknown
        args_cap, _ = _make_mock_uia_args(props, max_id=4)
        sample_cap = uia.uia_extract_latest_turn_sample(*args_cap, max_visited=2)
        self.assertEqual(sample_cap["identity_status"], "unknown")
        self.assertEqual(sample_cap["rid"], "")

        # 3. Walker init failure -> unknown
        args_fail, _ = _make_mock_uia_args(props, max_id=4, walker_ok=False)
        sample_fail = uia.uia_extract_latest_turn_sample(*args_fail)
        self.assertEqual(sample_fail["identity_status"], "unknown")
        self.assertEqual(sample_fail["rid"], "")

        # 4. RID present but no user-query-content-<N> boundary -> unknown
        props_no_boundary = {
            2: {uia.UIA_NAME_PROP: "你说 无序号"},
            3: {uia.UIA_AUTOMATION_ID_PROP: f"model-response-message-contentr_{rid}"},
        }
        args_nb, _ = _make_mock_uia_args(props_no_boundary, max_id=3)
        sample_nb = uia.uia_extract_latest_turn_sample(*args_nb)
        self.assertEqual(sample_nb["identity_status"], "unknown")
        self.assertEqual(sample_nb["rid"], "")


if __name__ == "__main__":
    unittest.main()
