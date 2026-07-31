from __future__ import annotations

import unittest

from coc7_kp_bot.dice import evaluate_coc7_check


class DiceTests(unittest.TestCase):
    def test_regular_success(self) -> None:
        result = evaluate_coc7_check(skill_value=60, roll=42)
        self.assertTrue(result.success)
        self.assertEqual(result.level, "regular_success")

    def test_hard_success(self) -> None:
        result = evaluate_coc7_check(skill_value=60, roll=20)
        self.assertTrue(result.success)
        self.assertEqual(result.level, "hard_success")

    def test_fumble(self) -> None:
        result = evaluate_coc7_check(skill_value=40, roll=99)
        self.assertFalse(result.success)
        self.assertTrue(result.fumble)
        self.assertEqual(result.level, "fumble")

    def test_zero_value_skill_can_roll_and_only_critical_succeeds(self) -> None:
        ordinary = evaluate_coc7_check(skill_value=0, roll=50)
        critical = evaluate_coc7_check(skill_value=0, roll=1)

        self.assertFalse(ordinary.success)
        self.assertEqual(ordinary.level, "failure")
        self.assertTrue(critical.success)
        self.assertEqual(critical.level, "critical_success")


if __name__ == "__main__":
    unittest.main()
