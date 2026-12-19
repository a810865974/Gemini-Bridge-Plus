import unittest
from unittest.mock import Mock, call, patch

from backend.gemini_bridge.gembridge_ext.power_pack import OcrBudget


class OcrBudgetTests(unittest.TestCase):
    def test_unit_limit_blocks_first_pass(self):
        budget = OcrBudget(1, 30, units=1)
        run = Mock()
        self.assertFalse(budget.ok())
        self.assertTrue(budget.truncated)
        self.assertEqual(budget.run_with_cls_retry(None, b"img", run_fn=run), ("", None, False))
        run.assert_not_called()
        self.assertIsNone(budget.started_at)
        self.assertEqual(budget.units, 1)

    def test_time_limit_starts_with_first_call_and_blocks_retry(self):
        budget = OcrBudget(5, 2)
        run = Mock(return_value=("first", 0.2))
        with patch("time.monotonic", side_effect=[0.0, 2.0]):
            self.assertTrue(budget.ok())
            result = budget.run_with_cls_retry(None, b"img", run_fn=run)
        self.assertEqual(budget.started_at, 0.0)
        self.assertEqual(result, ("first", 0.2, True))
        self.assertTrue(budget.truncated)
        self.assertEqual(budget.units, 1)
        run.assert_called_once_with(None, b"img", use_cls=False)

    def test_failed_first_pass_costs_one_unit_per_input(self):
        budget = OcrBudget(2, 30)
        for units, data in enumerate((object(), b"embedded"), start=1):
            with self.subTest(units=units):
                run = Mock(side_effect=RuntimeError("first pass"))
                result = budget.run_with_cls_retry(None, data, run_fn=run)
                self.assertEqual(result, ("", None, False))
                self.assertEqual(budget.units, units)
                run.assert_called_once_with(None, data, use_cls=False)
        self.assertFalse(budget.ok())
        self.assertTrue(budget.truncated)

    def test_only_better_nonempty_retry_replaces_first_pass(self):
        first = ("first", 0.4)
        for retry, expected in (
            (("better", 0.9), ("better", 0.9)),
            (("lower", 0.3), first),
            (("equal", 0.4), first),
            (("", 0.9), first),
            (("unknown", None), first),
            (RuntimeError("retry"), first),
        ):
            with self.subTest(retry=retry):
                budget = OcrBudget(5, 30)
                run = Mock(side_effect=[first, retry])
                result = budget.run_with_cls_retry(None, b"img", run_fn=run)
                self.assertEqual(result, (*expected, True))
                self.assertEqual(budget.units, 2)
                self.assertEqual(run.call_args_list, [
                    call(None, b"img", use_cls=False),
                    call(None, b"img", use_cls=True),
                ])

    def test_last_unit_keeps_first_pass_without_retry(self):
        budget = OcrBudget(1, 30)
        run = Mock(return_value=("first", 0.2))
        result = budget.run_with_cls_retry(None, b"img", run_fn=run)
        self.assertEqual(result, ("first", 0.2, True))
        self.assertTrue(budget.truncated)
        self.assertEqual(budget.units, 1)
        run.assert_called_once_with(None, b"img", use_cls=False)
