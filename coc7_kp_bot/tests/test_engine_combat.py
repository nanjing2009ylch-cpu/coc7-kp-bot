from __future__ import annotations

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


class EngineCombatTests(unittest.TestCase):
    def _build_engine(self, d100=None, d10=None) -> CoC7GameEngine:
        root = Path(__file__).resolve().parents[1]
        module_path = root / "samples" / "haunted_manor_module.json"
        card_path = root / "samples" / "investigator_linzhou.json"

        engine = CoC7GameEngine(dice=SeqDice(d100_values=d100, d10_values=d10))
        engine.load_module_from_file(str(module_path))
        engine.add_player(load_character_card(card_path, player_id="p1"))
        engine.gm_force_node("basement_ritual")
        return engine

    def test_combat_success_damages_npc(self) -> None:
        engine = self._build_engine(d100=[20], d10=[4])
        msg = engine.process_action("p1", "我阻止仪式并斗殴攻击 [技能:斗殴]")
        self.assertIn("战斗结算", msg)

        cultist = engine.session.npcs["npc_cultist"]
        self.assertEqual(cultist.hit_points, 10)
        self.assertTrue(engine.session.history[-1].check_success)

    def test_combat_failure_triggers_retaliation(self) -> None:
        engine = self._build_engine(d100=[99], d10=[2])
        before_hp = engine.session.players["p1"].status.hp
        msg = engine.process_action("p1", "我斗殴攻击祭仪执行者 [技能:斗殴]")
        after_hp = engine.session.players["p1"].status.hp

        self.assertIn("战斗反制", msg)
        self.assertLess(after_hp, before_hp)
        self.assertFalse(engine.session.history[-1].check_success)


if __name__ == "__main__":
    unittest.main()
