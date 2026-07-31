from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from coc7_kp_bot.chatbot import GroupChatCoC7Bot
from coc7_kp_bot.dice import DiceRoller
from coc7_kp_bot.engine import CoC7GameEngine


class FixedDice(DiceRoller):
    def __init__(self, values):
        self.values = list(values)

    def d100(self) -> int:
        return self.values.pop(0) if self.values else 30


class ChatbotTests(unittest.TestCase):
    def test_source_defined_opening_briefing_is_available(self) -> None:
        root = Path(__file__).resolve().parents[1]
        bot = GroupChatCoC7Bot(engine=CoC7GameEngine(dice=FixedDice([])))

        message = bot.handle_message(f"/module load {root / 'samples' / 'mad_art_1922_module.json'}")

        self.assertIn("开场简报", message)
        self.assertIn("招聘剪报与巴恩斯地址", message)
        self.assertIn("迈克尔照片", bot.handle_message("/briefing"))

    def test_command_flow(self) -> None:
        root = Path(__file__).resolve().parents[1]
        module_path = root / "samples" / "haunted_manor_module.json"
        card_path = root / "samples" / "investigator_linzhou.json"
        rule_path = root / "samples" / "coc7_rules_excerpt.txt"

        bot = GroupChatCoC7Bot(engine=CoC7GameEngine(dice=FixedDice([20, 30, 40])))

        msg = bot.handle_message(f"/module load {module_path}")
        self.assertIn("已加载模组", msg)

        msg = bot.handle_message(f"/module lint {module_path}")
        self.assertIn("模组质检", msg)

        msg = bot.handle_message("/doctor")
        self.assertIn("Doctor", msg)

        msg = bot.handle_message(f"/player import p1 {card_path}")
        self.assertIn("已导入角色卡", msg)

        msg = bot.handle_message("/action p1 调查大宅并前往图书馆")
        self.assertIn("KP", msg)

        msg = bot.handle_message(f"/rule ingest {rule_path}")
        self.assertIn("规则书已导入", msg)

        msg = bot.handle_message("/rule query 理智")
        self.assertIn("规则检索", msg)

        msg = bot.handle_message("/rule tags")
        self.assertIn("规则标签统计", msg)

        msg = bot.handle_message("/rule topic san")
        self.assertIn("规则标签检索", msg)

        msg = bot.handle_message("/gm note 这是GM批注")
        self.assertIn("GM 注记已记录", msg)

        msg = bot.handle_message("/gm flag custom_flag on")
        self.assertIn("custom_flag", msg)

        msg = bot.handle_message("/gm npc npc_butler 警惕")
        self.assertIn("npc_butler", msg)

        msg = bot.handle_message("/gm doom 5")
        self.assertIn("灾厄时钟", msg)

        msg = bot.handle_message("/hint")
        self.assertIn("提示系统", msg)

        msg = bot.handle_message("/hint off")
        self.assertIn("已关闭", msg)

        msg = bot.handle_message("/hint on")
        self.assertIn("已开启", msg)

        msg = bot.handle_message("/day")
        self.assertIn("第1天", msg)

        msg = bot.handle_message("/risk p1")
        self.assertIn("风险诊断", msg)

        msg = bot.handle_message("/nextday")
        self.assertIn("第 2 天", msg)

        msg = bot.handle_message("/doom")
        self.assertIn("5/", msg)

        msg = bot.handle_message("/growth marks p1")
        self.assertIn("成长标记", msg)

        msg = bot.handle_message("/growth p1")
        self.assertIn("成长检定", msg)

        with tempfile.TemporaryDirectory() as tmp:
            save_path = Path(tmp) / "chatbot_session.json"
            msg = bot.handle_message(f"/save {save_path}")
            self.assertIn("会话已保存", msg)

            msg = bot.handle_message(f"/load {save_path}")
            self.assertIn("会话已加载", msg)


if __name__ == "__main__":
    unittest.main()
