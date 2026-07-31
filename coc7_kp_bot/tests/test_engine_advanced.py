from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from coc7_kp_bot.dice import DiceRoller
from coc7_kp_bot.engine import CoC7GameEngine, EngineError
from coc7_kp_bot.module_loader import load_character_card
from coc7_kp_bot.rulebook_ingest import ingest_rulebook_text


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


class EngineAdvancedTests(unittest.TestCase):
    def _build_engine(self, d100=None, d10=None) -> CoC7GameEngine:
        root = Path(__file__).resolve().parents[1]
        module_path = root / "samples" / "haunted_manor_module.json"
        card_path = root / "samples" / "investigator_linzhou.json"

        engine = CoC7GameEngine(dice=SeqDice(d100_values=d100, d10_values=d10))
        engine.load_module_from_file(str(module_path))
        engine.add_player(load_character_card(card_path, player_id="p1"))
        return engine

    def test_clue_discovery(self) -> None:
        engine = self._build_engine(d100=[30])
        msg = engine.process_action("p1", "我调查铁门血迹并记录 [技能:侦查]")
        self.assertIn("线索发现", msg)
        self.assertIn("gate_blood_trace", engine.session.discovered_clues)

    def test_san_flow_and_temporary_madness(self) -> None:
        # d100: first for skill check, second for SAN check
        # d10: first for SAN loss calc (2 -> loss 3), second for madness rounds
        engine = self._build_engine(d100=[30, 95], d10=[2, 7])
        msg = engine.process_action("p1", "我目睹恐怖祭仪并强行调查 [技能:侦查]")
        self.assertIn("SAN检定", msg)
        player = engine.session.players["p1"]
        self.assertTrue(any("临时疯狂" in c for c in player.status.temporary_conditions))

    def test_save_and_load_session(self) -> None:
        engine = self._build_engine(d100=[30])
        engine.process_action("p1", "我调查铁门血迹 [技能:侦查]")
        engine.gm_set_flag("boss_seen", enabled=True)
        engine.gm_note("第一章收束")
        engine.gm_set_doom(4)

        with tempfile.TemporaryDirectory() as tmp:
            save_path = Path(tmp) / "session.json"
            engine.save_session(str(save_path))

            restored = CoC7GameEngine(dice=SeqDice())
            restored.load_session(str(save_path))

        self.assertEqual(restored.session.current_node_id, engine.session.current_node_id)
        self.assertIn("gate_blood_trace", restored.session.discovered_clues)
        self.assertIn("boss_seen", restored.session.flags)
        self.assertIn("第一章收束", restored.session.gm_notes)
        self.assertEqual(restored.session.doom_clock, 4)

    def test_rule_reference_is_telemetry_only(self) -> None:
        root = Path(__file__).resolve().parents[1]
        rule_path = root / "samples" / "coc7_rules_excerpt.txt"
        kb = ingest_rulebook_text(rule_path)

        engine = self._build_engine(d100=[20, 99], d10=[2, 7])
        engine.set_rule_kb(kb)
        msg = engine.process_action("p1", "我遭遇恐怖并进行侦查 [技能:侦查]")
        self.assertNotIn("规则依据", msg)
        self.assertIn("规则依据", engine.get_last_action_telemetry()["rules"])

    def test_doom_clock_progress(self) -> None:
        engine = self._build_engine(d100=[98, 98, 98], d10=[1, 1, 1])
        self.assertEqual(engine.session.doom_clock, 0)
        engine.process_action("p1", "我拖延并犹豫调查 [技能:侦查]")
        self.assertGreaterEqual(engine.session.doom_clock, 1)

    def test_module_without_doom_clock_never_advances_it(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=SeqDice(d100_values=[98, 98]))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))

        engine.process_action("p1", "我拖延并犹豫调查 [技能:侦查][孤注一掷]")

        self.assertFalse(engine.is_doom_clock_enabled())
        self.assertEqual(engine.session.doom_clock, 0)
        self.assertEqual(engine.session.doom_max, 0)
        self.assertFalse(any(flag.startswith("doom_") for flag in engine.session.flags))
        with self.assertRaisesRegex(EngineError, "未启用灾厄时钟"):
            engine.gm_set_doom(4)

    def test_custom_doom_threshold_does_not_rewrite_npc_statuses(self) -> None:
        engine = self._build_engine(d100=[98])
        statuses_before = {npc_id: npc.status for npc_id, npc in engine.session.npcs.items()}
        engine.gm_set_doom(5)

        engine.process_action("p1", "我拖延调查 [技能:侦查]")

        self.assertEqual(engine.session.doom_clock, 6)
        self.assertIn("doom_critical", engine.session.flags)
        self.assertEqual(statuses_before, {npc_id: npc.status for npc_id, npc in engine.session.npcs.items()})

    def test_luck_spend_for_success(self) -> None:
        engine = self._build_engine(d100=[80], d10=[1])
        before = engine.session.players["p1"].status.luck
        msg = engine.process_action("p1", "我侦查铁门细节 [技能:侦查][幸运:20]")
        after = engine.session.players["p1"].status.luck
        self.assertIn("花费幸运", msg)
        self.assertLess(after, before)


    def test_bonus_dice_improves_roll(self) -> None:
        engine = self._build_engine(d10=[8, 7, 3])
        msg = engine.process_action("p1", "我侦查铁门细节 [技能:侦查][奖励骰:1]")
        self.assertIn("奖励骰x1", msg)
        self.assertTrue(engine.session.history[-1].check_success)

    def test_penalty_dice_can_cause_failure(self) -> None:
        engine = self._build_engine(d10=[8, 2, 9])
        msg = engine.process_action("p1", "我侦查铁门细节 [技能:侦查][惩罚骰:1]")
        self.assertIn("惩罚骰x1", msg)
        self.assertFalse(engine.session.history[-1].check_success)

    def test_opposed_check(self) -> None:
        engine = self._build_engine(d100=[20, 70])
        msg = engine.process_action("p1", "我交谈并说服管家 [技能:说服][对抗:管家话术=60]")
        self.assertIn("对抗检定", msg)
        self.assertTrue(engine.session.history[-1].check_success)

    def test_pushed_check(self) -> None:
        engine = self._build_engine(d100=[90, 30])
        msg = engine.process_action("p1", "我侦查铁门 [技能:侦查][孤注一掷]")
        self.assertIn("孤注一掷后成功", msg)
        self.assertTrue(engine.session.history[-1].check_success)

    def test_skill_growth_phase(self) -> None:
        engine = self._build_engine(d100=[30, 90], d10=[4])
        before = engine.session.players["p1"].skills["侦查"]
        engine.process_action("p1", "我侦查铁门细节 [技能:侦查]")
        self.assertIn("侦查", engine.get_growth_marks("p1"))

        result = engine.run_skill_improvement("p1")
        after = engine.session.players["p1"].skills["侦查"]

        self.assertIn("成长成功", result)
        self.assertGreater(after, before)
        self.assertEqual(engine.get_growth_marks("p1"), [])


if __name__ == "__main__":
    unittest.main()
