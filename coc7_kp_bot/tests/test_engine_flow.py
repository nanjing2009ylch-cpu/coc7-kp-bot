from __future__ import annotations

import unittest
from pathlib import Path

from coc7_kp_bot.dice import DiceRoller
from coc7_kp_bot.engine import CoC7GameEngine
from coc7_kp_bot.module_loader import load_character_card


class FixedDice(DiceRoller):
    def __init__(self, values):
        self.values = list(values)

    def d100(self) -> int:
        if not self.values:
            return 50
        return self.values.pop(0)

    def d10(self) -> int:
        return 1


class EngineFlowTests(unittest.TestCase):
    def test_story_transition_requires_success(self) -> None:
        root = Path(__file__).resolve().parents[1]
        module_path = root / "samples" / "haunted_manor_module.json"
        card_path = root / "samples" / "investigator_linzhou.json"

        engine = CoC7GameEngine(dice=FixedDice([10, 95, 8, 8, 12]))
        engine.load_module_from_file(str(module_path))
        card = load_character_card(card_path, player_id="p1")
        engine.add_player(card)

        r1 = engine.process_action("p1", "进入主宅并前往main_library")
        self.assertIn("KP", r1)
        self.assertEqual(engine.session.current_node_id, "library_search")

        engine.process_action("p1", "我侦查书架并打开地板暗门 [技能:侦查]")
        self.assertEqual(engine.session.current_node_id, "basement_ritual")

        engine.process_action("p1", "我试图阻止仪式 [技能:斗殴]")
        self.assertEqual(engine.session.current_node_id, "basement_ritual")

        engine.process_action("p1", "我再次阻止仪式并摧毁祭坛 [技能:斗殴]")
        self.assertEqual(engine.session.current_node_id, "chapel_aftermath")

    def test_mad_art_spawn_ending_is_terminal(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=FixedDice([50]))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_location_id = "mellgrove_studio"
        engine.session.current_node_id = "mellgrove_infiltration"
        engine.session.players["p1"].status.location_id = "mellgrove_studio"
        engine.session.flags.add("mellgrove_entered")

        engine.process_action("p1", "我放任仪式，等待魂雕完成")
        self.assertEqual(engine.session.current_node_id, "finale_cthulhu_spawn")
        self.assertIn("ritual_completed", engine.session.flags)

        engine.process_action("p1", "我继续观察工作间")
        self.assertEqual(engine.session.current_node_id, "finale_cthulhu_spawn")

        engine.process_action("p1", "我前往林间小屋一层")
        self.assertEqual(engine.session.current_location_id, "mellgrove_ground_floor")
        self.assertEqual(engine.session.current_node_id, "finale_cthulhu_spawn")

    def test_module_environment_target_does_not_damage_nearby_npc(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=FixedDice([10]))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_location_id = "mellgrove_studio"
        engine.session.current_node_id = "mellgrove_infiltration"
        engine.session.players["p1"].status.location_id = "mellgrove_studio"
        engine.session.flags.add("mellgrove_entered")
        before_hp = engine.session.npcs["patrick_wenslow"].hit_points

        engine.process_action("p1", "我攻击并摧毁魂雕 [技能:斗殴]")

        self.assertEqual(engine.session.npcs["patrick_wenslow"].hit_points, before_hp)
        self.assertEqual(engine.session.current_node_id, "finale_stop_ritual")
        self.assertIn("spirit_sculpture", engine.session.continuity_facts)


if __name__ == "__main__":
    unittest.main()
