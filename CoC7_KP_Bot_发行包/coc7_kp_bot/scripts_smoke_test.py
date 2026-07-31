from __future__ import annotations

import sys
from pathlib import Path

try:
    from coc7_kp_bot.chatbot import GroupChatCoC7Bot
    from coc7_kp_bot.dice import DiceRoller
    from coc7_kp_bot.engine import CoC7GameEngine
except ModuleNotFoundError:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from coc7_kp_bot.chatbot import GroupChatCoC7Bot
    from coc7_kp_bot.dice import DiceRoller
    from coc7_kp_bot.engine import CoC7GameEngine


def assert_contains(text: str, token: str) -> None:
    if token not in text:
        raise AssertionError(f"expected token={token!r} in output={text!r}")


def assert_not_contains(text: str, token: str) -> None:
    if token in text:
        raise AssertionError(f"unexpected token={token!r} in output={text!r}")


def main() -> None:
    root = Path(__file__).resolve().parent
    module_path = root / "samples" / "haunted_manor_module.json"
    card_path = root / "samples" / "investigator_linzhou.json"
    kb_path = root / "data" / "coc7_rulebook_kb.json"

    bot = GroupChatCoC7Bot(engine=CoC7GameEngine(dice=DiceRoller(seed=42)))

    msg = bot.handle_message(f"/module load {module_path}")
    assert_contains(msg, "已加载模组")

    msg = bot.handle_message("/doctor")
    assert_contains(msg, "Doctor")

    msg = bot.handle_message(f"/player import p1 {card_path}")
    assert_contains(msg, "已导入角色卡")

    if kb_path.exists():
        msg = bot.handle_message(f"/rule load {kb_path}")
        assert_contains(msg, "规则知识库已加载")

    msg = bot.handle_message("/action p1 调查大宅并前往图书馆")
    assert_contains(msg, "KP")

    msg = bot.handle_message("/action p1 我侦查书架并打开地板暗门 [技能:侦查][奖励骰:1]")
    assert_not_contains(msg, "结构化状态")
    assert_not_contains(msg, "规则依据")
    telemetry = bot.engine.get_last_action_telemetry()
    assert_contains(telemetry["state"], "结构化状态")

    msg = bot.handle_message("/risk p1")
    assert_contains(msg, "风险诊断")

    msg = bot.handle_message("/hint")
    assert_contains(msg, "提示系统")

    msg = bot.handle_message("/hint off")
    assert_contains(msg, "关闭")

    msg = bot.handle_message("/hint on")
    assert_contains(msg, "开启")

    msg = bot.handle_message("/growth marks p1")
    assert_contains(msg, "成长标记")

    msg = bot.handle_message("/nextday")
    assert_contains(msg, "第 2 天")

    print("smoke test passed")


if __name__ == "__main__":
    main()
