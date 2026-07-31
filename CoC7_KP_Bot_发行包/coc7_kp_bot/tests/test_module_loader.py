from __future__ import annotations

import unittest
from pathlib import Path

from coc7_kp_bot.module_loader import load_character_card, load_module


class ModuleLoaderTests(unittest.TestCase):
    def test_load_sample_module(self) -> None:
        module_path = Path(__file__).resolve().parents[1] / "samples" / "haunted_manor_module.json"
        module = load_module(module_path)

        self.assertEqual(module.module_id, "coc7_haunted_manor")
        self.assertIn("intro_arrival", module.story_nodes)
        self.assertIn("main_library", module.locations)
        self.assertEqual(module.story_nodes[module.start_node_id].location_id, "manor_gate")

    def test_mad_art_starts_with_source_defined_briefing_clue(self) -> None:
        module = load_module(Path(__file__).resolve().parents[1] / "samples" / "mad_art_1922_module.json")

        self.assertIn("bush_commission", module.initial_clue_ids)
        self.assertEqual(module.source_reference["title"], "疯狂的艺术")
        self.assertIn("魂雕", module.environment_target_keywords)
        self.assertTrue(module.npcs["mrs_dickins"].conversation_facts)
        self.assertIn("图书馆使用", module.clues["barnes_files"].alternative_skills)
        self.assertEqual(
            module.narrative_constraints[0]["constraint_id"],
            "spirit_sculpture_destroyed",
        )

    def test_character_card_defaults_coc_mythos_to_zero(self) -> None:
        card = load_character_card(
            Path(__file__).resolve().parents[1] / "samples" / "investigator_linzhou.json"
        )

        self.assertEqual(card.skills["克苏鲁神话"], 0)

    def test_optional_module_behavior_fields_do_not_leak_between_modules(self) -> None:
        module = load_module(Path(__file__).resolve().parents[1] / "samples" / "haunted_manor_module.json")

        self.assertEqual(module.environment_target_keywords, [])
        self.assertEqual(module.narrative_constraints, [])

    def test_runtime_source_contains_no_mad_art_content_constants(self) -> None:
        root = Path(__file__).resolve().parents[1]
        runtime_files = [
            "engine.py",
            "models.py",
            "module_loader.py",
            "ai_kp.py",
            "chatbot.py",
            "group_runtime.py",
            "webui_server.py",
        ]
        forbidden = ["疯狂的艺术", "温斯罗", "巴恩斯", "迈克尔", "魂雕", "拜亚基", "柯南比", "mellgrove"]
        runtime_source = "\n".join((root / name).read_text(encoding="utf-8") for name in runtime_files)

        for term in forbidden:
            self.assertNotIn(term, runtime_source)


if __name__ == "__main__":
    unittest.main()
