from __future__ import annotations

import json
import tempfile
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

    def test_zero_command_flow_loads_module_creates_player_and_acts(self) -> None:
        backend = self._backend()

        module_result = backend.load_builtin_module("mad_art")
        self.assertTrue(module_result["ok"])

        player_result = backend.create_player_from_form("qq10001", "林舟")
        self.assertTrue(player_result["ok"])
        self.assertIn("qq10001", player_result["state"]["players"])

        action_result = backend.execute_player_action("qq10001", "我询问委托人目前掌握的情况")
        self.assertTrue(action_result["ok"])
        self.assertTrue(action_result["response"].strip())

    def test_zero_command_action_skill_is_selected_by_form(self) -> None:
        backend = self._backend()
        self.assertTrue(backend.load_builtin_module("mad_art")["ok"])
        self.assertTrue(backend.create_player_from_form("qq10002", "周宁")["ok"])

        result = backend.execute_player_action("qq10002", "我仔细检查桌上的剪报", skill="侦查")

        self.assertTrue(result["ok"])
        telemetry = backend.bot.engine.get_last_action_telemetry()
        self.assertEqual(telemetry["check"]["skill"], "侦查")

    def test_remembered_ai_config_survives_restart_without_leaking_key(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            backend = WebUIBackend(root_dir=root)

            result = backend.update_runtime_config(
                {
                    "ai_enabled": True,
                    "ai_endpoint": "https://example.test/v1",
                    "ai_model": "test-model",
                    "ai_api_key": "local-test-key",
                    "remember_ai_config": True,
                }
            )

            self.assertTrue(result["ok"])
            self.assertTrue((root / "data" / "runtime_config.json").exists())
            restored = WebUIBackend(root_dir=root)
            runtime = restored.get_config_payload()["runtime"]
            self.assertTrue(runtime["ai_enabled"])
            self.assertTrue(runtime["ai_key_configured"])
            self.assertNotIn("ai_api_key", runtime)


if __name__ == "__main__":
    unittest.main()
