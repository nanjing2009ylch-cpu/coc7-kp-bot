from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Optional


@dataclass
class SkillCheckResult:
    roll: int
    skill: int
    success: bool
    level: str
    critical: bool
    fumble: bool


class DiceRoller:
    def __init__(self, seed: Optional[int] = None) -> None:
        self._rng = random.Random(seed)

    def d100(self) -> int:
        return self._rng.randint(1, 100)

    def d10(self) -> int:
        return self._rng.randint(0, 9)

    def roll_with_bonus_penalty(self, bonus_penalty: int = 0) -> int:
        unit = self.d10()
        base_tens = self.d10()
        candidates = [base_tens]
        for _ in range(abs(bonus_penalty)):
            candidates.append(self.d10())

        if bonus_penalty > 0:
            tens = min(candidates)
        elif bonus_penalty < 0:
            tens = max(candidates)
        else:
            tens = base_tens

        value = tens * 10 + unit
        return 100 if value == 0 else value


def evaluate_coc7_check(skill_value: int, roll: int) -> SkillCheckResult:
    if not (0 <= skill_value <= 99):
        raise ValueError(f"skill_value must be in [0, 99], got {skill_value}")
    if not (1 <= roll <= 100):
        raise ValueError(f"roll must be in [1, 100], got {roll}")

    critical = roll == 1
    fumble_threshold = 96 if skill_value < 50 else 100
    fumble = roll >= fumble_threshold
    success = roll <= skill_value and not fumble

    if critical:
        level = "critical_success"
    elif fumble:
        level = "fumble"
    elif not success:
        level = "failure"
    elif roll <= skill_value // 5:
        level = "extreme_success"
    elif roll <= skill_value // 2:
        level = "hard_success"
    else:
        level = "regular_success"

    return SkillCheckResult(
        roll=roll,
        skill=skill_value,
        success=success or critical,
        level=level,
        critical=critical,
        fumble=fumble,
    )
