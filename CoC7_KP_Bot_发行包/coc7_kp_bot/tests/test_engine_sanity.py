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


class EngineSanityTests(unittest.TestCase):
    def _build_engine(self, d100=None, d10=None) -> CoC7GameEngine:
        root = Path(__file__).resolve().parents[1]
        module_path = root / "samples" / "haunted_manor_module.json"
        card_path = root / "samples" / "investigator_linzhou.json"

        engine = CoC7GameEngine(dice=SeqDice(d100_values=d100, d10_values=d10))
        engine.load_module_from_file(str(module_path))
        engine.add_player(load_character_card(card_path, player_id="p1"))
        return engine

    def test_daily_san_loss_triggers_indefinite_madness(self) -> None:
        engine = self._build_engine(d100=[99, 99], d10=[2, 1, 2, 1])
        engine.process_action("p1", "我交谈时直视恐怖怪物")
        engine.process_action("p1", "我交谈时再次接触神话异象")

        player = engine.session.players["p1"]
        self.assertGreaterEqual(engine.session.san_loss_today["p1"], 6)
        self.assertIn("不定性疯狂", player.status.temporary_conditions)

    def test_next_day_resets_daily_san_loss(self) -> None:
        engine = self._build_engine(d100=[99], d10=[2, 1])
        engine.process_action("p1", "我交谈时直视恐怖怪物")
        self.assertGreater(engine.session.san_loss_today["p1"], 0)

        text = engine.next_day()
        self.assertIn("第 2 天", text)
        self.assertEqual(engine.session.day_count, 2)
        self.assertEqual(engine.session.san_loss_today["p1"], 0)

    def test_pushed_failure_has_extra_consequence(self) -> None:
        engine = self._build_engine(d100=[90, 92])
        player = engine.session.players["p1"]
        san_before = player.status.san

        engine.process_action("p1", "我侦查铁门 [技能:侦查][孤注一掷]")

        self.assertEqual(player.status.san, san_before - 1)
        self.assertIn("孤注一掷反噬", player.status.temporary_conditions)
        self.assertGreaterEqual(engine.session.doom_clock, 2)

    def test_day_and_daily_san_persist_after_save_load(self) -> None:
        engine = self._build_engine(d100=[99], d10=[2, 1])
        engine.process_action("p1", "我交谈时直视恐怖怪物")
        engine.next_day()

        with tempfile.TemporaryDirectory() as tmp:
            save_path = Path(tmp) / "session_day.json"
            engine.save_session(str(save_path))

            restored = self._build_engine()
            restored.load_session(str(save_path))

        self.assertEqual(restored.session.day_count, 2)
        self.assertEqual(restored.session.san_loss_today["p1"], 0)


if __name__ == "__main__":
    unittest.main()
