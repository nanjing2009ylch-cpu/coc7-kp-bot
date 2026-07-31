from __future__ import annotations

import json
import unittest
from pathlib import Path

from coc7_kp_bot.webui_server import WebUIBackend


class WebUIBackendTests(unittest.TestCase):
    def _backend(self) -> WebUIBackend:
        root = Path(__file__).resolve().parents[1]
        return WebUIBackend(root_dir=root)

    def test_import_module_and_card_then_action(self) -> None:
        backend = self._backend()
        root = Path(__file__).resolve().parents[1]

        module_raw = (root / "samples" / "haunted_manor_module.json").read_text(encoding="utf-8-sig")
        card_raw = (root / "samples" / "investigator_linzhou.json").read_text(encoding="utf-8-sig")

        module_result = backend.import_module_json(filename="haunted.json", content=module_raw)
        self.assertTrue(module_result["ok"])
        self.assertTrue(module_result["state"]["ready"])

        card_result = backend.import_character_json(player_id="p1", filename="card.json", content=card_raw)
        self.assertTrue(card_result["ok"])
        self.assertIn("p1", card_result["state"]["players"])

        action_result = backend.execute_command("/action p1 调查大宅并前往图书馆")
        self.assertTrue(action_result["ok"])
        self.assertTrue(action_result["response"].strip())
        self.assertEqual(len(backend.bot.engine.session.history), 1)

    def test_import_rule_kb(self) -> None:
        backend = self._backend()
        root = Path(__file__).resolve().parents[1]
        kb_raw = (root / "data" / "coc7_rulebook_kb.json").read_text(encoding="utf-8")

        result = backend.import_rule_kb_json(filename="kb.json", content=kb_raw)
        self.assertTrue(result["ok"])
        self.assertIn("规则知识库已加载", result["response"])

    def test_import_plot_preserves_running_session(self) -> None:
        backend = self._backend()
        root = Path(__file__).resolve().parents[1]
        module_raw = (root / "samples" / "mad_art_1922_module.json").read_text(encoding="utf-8")
        card_raw = (root / "samples" / "investigator_linzhou.json").read_text(encoding="utf-8-sig")

        self.assertTrue(backend.import_module_json(filename="mad_art.json", content=module_raw)["ok"])
        self.assertTrue(backend.import_character_json(player_id="p1", filename="card.json", content=card_raw)["ok"])
        before = backend.get_state_payload()["state"]

        plot = {
            "clues": [
                {
                    "clue_id": "test_plot_clue",
                    "title": "新增测试线索",
                    "description": "用于验证情节导入保留当前会话。",
                    "keywords": ["调查", "测试"],
                    "node_id": "london_commission",
                    "location_id": "london_contact",
                    "require_skill": "侦查",
                    "require_success": False,
                    "san_impact": 0,
                }
            ],
            "global_rules": ["测试导入规则：新增情节不得重置正在运行的会话。"],
        }
        result = backend.import_plot_json(filename="plot.json", content=json.dumps(plot, ensure_ascii=False))

        self.assertTrue(result["ok"])
        self.assertIn("p1", result["state"]["players"])
        self.assertEqual(result["state"]["current_node_id"], before["current_node_id"])
        self.assertEqual(result["state"]["current_location_id"], before["current_location_id"])
        self.assertEqual(result["changes"]["clues"], 1)


    def test_debug_config_and_diagnostics(self) -> None:
        backend = self._backend()
        root = Path(__file__).resolve().parents[1]
        module_raw = (root / "samples" / "haunted_manor_module.json").read_text(encoding="utf-8-sig")
        backend.import_module_json(filename="haunted.json", content=module_raw)

        update = backend.update_runtime_config({"hint_enabled": False, "fail_forward_enabled": False, "ai_enabled": False})
        self.assertTrue(update["ok"])
        self.assertFalse(update["runtime"]["hint_enabled"])
        self.assertFalse(update["runtime"]["fail_forward_enabled"])

        diagnostic = backend.run_diagnostics()
        self.assertTrue(diagnostic["ok"])
        self.assertTrue(any(item["name"] == "当前模组质量" for item in diagnostic["checks"]))


if __name__ == "__main__":
    unittest.main()
