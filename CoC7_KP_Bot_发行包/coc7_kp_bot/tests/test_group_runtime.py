from __future__ import annotations

import unittest
from pathlib import Path

from coc7_kp_bot.chatbot import GroupChatCoC7Bot
from coc7_kp_bot.dice import DiceRoller
from coc7_kp_bot.engine import CoC7GameEngine
from coc7_kp_bot.group_runtime import MultiGroupRuntime


class FixedDice(DiceRoller):
    def __init__(self, values=None):
        self.values = list(values or [])

    def d100(self) -> int:
        if self.values:
            return self.values.pop(0)
        return 30


class GroupRuntimeTests(unittest.TestCase):
    def _runtime(self) -> MultiGroupRuntime:
        return MultiGroupRuntime(
            bot_factory=lambda: GroupChatCoC7Bot(engine=CoC7GameEngine(dice=FixedDice([20, 30, 40])))
        )

    def test_group_auto_action_and_isolation(self) -> None:
        runtime = self._runtime()
        root = Path(__file__).resolve().parents[1]
        module_path = root / "samples" / "haunted_manor_module.json"

        msg = runtime.handle_group_message("g1", "u1", "你好")
        self.assertIn("尚未加载模组", msg)

        runtime.handle_group_message("g1", "u1", f"/module load {module_path}")
        runtime.handle_group_message("g1", "u1", "/player create u1 测试玩家")

        msg = runtime.handle_group_message("g1", "u1", "调查大宅并前往图书馆")
        self.assertIn("KP", msg)

        msg = runtime.handle_group_message("g2", "u1", "/day")
        self.assertIn("引擎错误", msg)

        runtime.handle_group_message("g2", "u1", f"/module load {module_path}")
        msg = runtime.handle_group_message("g2", "u1", "/day")
        self.assertIn("第1天", msg)

        self.assertEqual(runtime.group_count(), 2)


if __name__ == "__main__":
    unittest.main()
