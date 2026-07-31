from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from coc7_kp_bot.dice import DiceRoller
from coc7_kp_bot.engine import CoC7GameEngine
from coc7_kp_bot.module_loader import load_character_card


class SeqDice(DiceRoller):
    def __init__(self, d100_values=None, d10_values=None):
        self._d100_values = list(d100_values or [])
        self._d10_values = list(d10_values or [])

    def d100(self) -> int:
        if self._d100_values:
            return self._d100_values.pop(0)
        return 50

    def d10(self) -> int:
        if self._d10_values:
            return self._d10_values.pop(0)
        return 1


class EngineGrowthTests(unittest.TestCase):
    def _build_engine(self, d100=None, d10=None) -> CoC7GameEngine:
        root = Path(__file__).resolve().parents[1]
        module_path = root / "samples" / "haunted_manor_module.json"
        card_path = root / "samples" / "investigator_linzhou.json"

        engine = CoC7GameEngine(dice=SeqDice(d100_values=d100, d10_values=d10))
        engine.load_module_from_file(str(module_path))
        engine.add_player(load_character_card(card_path, player_id="p1"))
        return engine

    def test_growth_marks_persist_after_save_load(self) -> None:
        engine = self._build_engine(d100=[20])
        engine.process_action("p1", "我侦查铁门细节 [技能:侦查]")
        self.assertIn("侦查", engine.get_growth_marks("p1"))

        with tempfile.TemporaryDirectory() as tmp:
            save_path = Path(tmp) / "session_growth.json"
            engine.save_session(str(save_path))

            restored = self._build_engine()
            restored.load_session(str(save_path))
            self.assertIn("侦查", restored.get_growth_marks("p1"))

    def test_growth_phase_without_marks(self) -> None:
        engine = self._build_engine()
        result = engine.run_skill_improvement("p1")
        self.assertIn("没有可成长技能", result)


if __name__ == "__main__":
    unittest.main()
