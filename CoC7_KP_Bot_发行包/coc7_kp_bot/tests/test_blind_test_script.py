from __future__ import annotations

import unittest
import tempfile
from pathlib import Path
from urllib.error import HTTPError
from unittest.mock import patch

from coc7_kp_bot.ai_kp import RuleBasedNarrator
from coc7_kp_bot.engine import CoC7GameEngine
from coc7_kp_bot.module_loader import load_character_card
from coc7_kp_bot.scripts_iterative_blind_test import (
    BlindPlayerAgent,
    _acquire_run_lock,
    _release_run_lock,
    _resume_from_checkpoint,
    _write_checkpoint,
)


class BlindTestScriptTests(unittest.TestCase):
    def test_run_lock_allows_only_one_checkpoint_writer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / ".same_run.lock"
            first = _acquire_run_lock(lock_path)
            try:
                with self.assertRaisesRegex(RuntimeError, "already active"):
                    _acquire_run_lock(lock_path)
            finally:
                _release_run_lock(first)

            second = _acquire_run_lock(lock_path)
            _release_run_lock(second)

    def test_checkpoint_resume_restores_session_and_public_turns(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(narrator=RuleBasedNarrator())
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        response = engine.process_action("p1", "我前往赫特公馆")
        turns = [{"turn": 1, "action": "我前往赫特公馆", "response": response}]

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            _write_checkpoint(out_dir, "resume_case", "公开开场", turns, engine)
            restored = CoC7GameEngine(narrator=RuleBasedNarrator())
            restored.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
            briefing, restored_turns = _resume_from_checkpoint(
                out_dir / "resume_case.partial.json",
                restored,
            )

        self.assertEqual(briefing, "公开开场")
        self.assertEqual(restored_turns, turns)
        self.assertEqual(restored.session.current_location_id, "barnes_apartment")
        self.assertIn("p1", restored.session.players)

    def test_resume_resets_stale_guidance_after_entering_unfinished_lead(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(narrator=RuleBasedNarrator())
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "investigation_continues"
        engine.session.current_location_id = "london_archive"
        engine.session.players["p1"].status.location_id = "london_archive"
        engine.session.stall_rounds["p1"] = 25
        engine.session.hint_trigger_count["p1"] = 4
        turns = [
            {
                "turn": 1,
                "action": "前往伦敦档案馆",
                "response": "你抵达档案馆。",
                "telemetry": {
                    "player_id": "p1",
                    "transition": {
                        "from_location": "barnes_apartment",
                        "to_location": "london_archive",
                    },
                },
            }
        ]

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            _write_checkpoint(out_dir, "guidance_resume", "公开开场", turns, engine)
            restored = CoC7GameEngine(narrator=RuleBasedNarrator())
            restored.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
            _resume_from_checkpoint(out_dir / "guidance_resume.partial.json", restored)

        self.assertEqual(restored.session.stall_rounds["p1"], 0)
        self.assertEqual(restored.session.hint_trigger_count["p1"], 0)

    def test_parser_accepts_first_json_object_before_trailing_noise(self) -> None:
        raw = '{"action":"前往公寓","reason":"跟进地址"}\n重复残片。"}'

        parsed = BlindPlayerAgent._parse_json(raw)

        self.assertEqual(parsed["action"], "前往公寓")
        self.assertEqual(parsed["reason"], "跟进地址")

    def test_parser_recovers_complete_action_from_truncated_reason(self) -> None:
        raw = (
            '{"action":"检查门锁和门缝 [技能:侦查]",'
            '"reason":"现场公开信息显示房门紧锁，应先确认入口'
        )

        parsed = BlindPlayerAgent._parse_json(raw)

        self.assertEqual(parsed["action"], "检查门锁和门缝 [技能:侦查]")
        self.assertIn("已完整恢复", parsed["reason"])

    def test_response_parser_accepts_two_line_protocol(self) -> None:
        raw = "ACTION: 前往公开地址调查\nREASON: 开场线索给出了这个地址"

        parsed = BlindPlayerAgent._parse_response(raw)

        self.assertEqual(parsed["action"], "前往公开地址调查")
        self.assertEqual(parsed["reason"], "开场线索给出了这个地址")

    def test_choose_action_normalizes_valid_skill_shorthand(self) -> None:
        agent = BlindPlayerAgent("https://example.test/v1", "test", "")
        agent._request = lambda messages: "ACTION: 搜索书桌 [侦查]\nREASON: 检查公开场景"

        choice = agent.choose_action(
            {"skills": {"侦查": 60, "图书馆使用": 50}},
            [{"role": "kp", "content": "【当前场景】书房"}],
        )

        self.assertEqual(choice["action"], "搜索书桌 [技能:侦查]")

    def test_choose_action_normalizes_explicit_natural_language_check(self) -> None:
        agent = BlindPlayerAgent("https://example.test/v1", "test", "")
        agent._request = lambda messages: (
            "ACTION: 查看档案并进行图书馆使用技能检定\n"
            "REASON: 现场明确提供公开档案"
        )

        choice = agent.choose_action(
            {"skills": {"侦查": 60, "图书馆使用": 50}},
            [{"role": "kp", "content": "这里可以调取公开记录。"}],
        )

        self.assertEqual(
            choice["action"],
            "查看档案并进行图书馆使用技能检定 [技能:图书馆使用]",
        )

        agent._request = lambda messages: "ACTION: 触发侦查技能检查页面\nREASON: 明确检查"
        second_choice = agent.choose_action(
            {"skills": {"侦查": 60}},
            [{"role": "kp", "content": "你拿到了一本日记。"}],
        )
        self.assertEqual(second_choice["action"], "触发侦查技能检查页面 [技能:侦查]")

    def test_choose_action_reselects_after_public_same_location_feedback(self) -> None:
        agent = BlindPlayerAgent("https://example.test/v1", "test", "")
        responses = iter(
            [
                "ACTION: 继续搜索巴恩斯公寓\nREASON: 再找一次",
                "ACTION: 前往温斯罗的伦敦住所\nREASON: 已知剪报给出了这个不同地址",
            ]
        )
        agent._request = lambda messages: next(responses)

        choice = agent.choose_action(
            {"skills": {"侦查": 60}},
            [
                {"role": "kp", "content": "【线索发现】\n- 艺术剪报: 给出温斯罗的伦敦住所。"},
                {"role": "player", "content": "前往赫特公馆"},
                {
                    "role": "kp",
                    "content": "赫特公馆对应的就是当前所在的巴恩斯公寓。不要继续等待或重复同一调查。",
                },
            ],
        )

        self.assertEqual(choice["action"], "前往温斯罗的伦敦住所")
        self.assertIn("不同地址", choice["reason"])

    def test_429_retry_then_success_clears_stale_error(self) -> None:
        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def read(self):
                return b'{"choices":[{"message":{"content":"ACTION: inspect room\\nREASON: public clue"}}]}'

        agent = BlindPlayerAgent("https://example.test/v1", "test-model", "test-key")
        agent.last_error = "stale failure"
        throttled = HTTPError(agent.endpoint, 429, "rate limited", {}, None)

        with patch(
            "coc7_kp_bot.scripts_iterative_blind_test.request.urlopen",
            side_effect=[throttled, FakeResponse()],
        ) as urlopen, patch("coc7_kp_bot.scripts_iterative_blind_test.time.sleep") as sleep:
            content = agent._request([{"role": "user", "content": "test"}])

        self.assertIn("ACTION: inspect room", content)
        self.assertEqual(agent.last_error, "")
        self.assertEqual(agent.last_attempts, 2)
        self.assertGreaterEqual(agent.last_latency_ms, 0)
        self.assertEqual(urlopen.call_count, 2)
        sleep.assert_called_once_with(2.0)

    def test_visible_clue_ledger_survives_recent_transcript_window(self) -> None:
        transcript = [
            {
                "role": "kp",
                "content": "【开场简报】\n【已知线索】\n- 招聘剪报: 上面印有一个公开地址。\n【当前场景】伦敦",
            },
        ]
        transcript.extend(
            {"role": "player" if index % 2 else "kp", "content": f"普通对话 {index}"}
            for index in range(12)
        )
        transcript.append(
            {"role": "kp", "content": "【线索发现】\n- 火车时刻表: 方向指向诺福克。\n【KP】你收起纸张。"}
        )

        ledger = BlindPlayerAgent.extract_player_visible_clue_ledger(transcript)

        self.assertEqual(
            ledger,
            ["- 招聘剪报: 上面印有一个公开地址。", "- 火车时刻表: 方向指向诺福克。"],
        )

    def test_visible_location_ledger_uses_only_player_facing_messages(self) -> None:
        transcript = [
            {"role": "kp", "content": "【当前场景】伦敦委托会面：雨正在下。"},
            {"role": "player", "content": "我前往公寓"},
            {"role": "kp", "content": "【KP】队伍移动到：巴恩斯公寓。"},
            {"role": "kp", "content": "【KP】队伍移动到：巴恩斯公寓。"},
        ]

        self.assertEqual(
            BlindPlayerAgent.extract_player_visible_location_ledger(transcript),
            ["伦敦委托会面", "巴恩斯公寓"],
        )

    def test_visible_fact_ledger_keeps_records_outside_recent_window(self) -> None:
        transcript = [
            {
                "role": "kp",
                "content": "【现场记录】你记下了货车牌照，之后可以据此查询车辆来源。",
            },
        ]
        transcript.extend(
            {"role": "player" if index % 2 else "kp", "content": f"普通对话 {index}"}
            for index in range(14)
        )
        transcript.append(
            {
                "role": "kp",
                "content": "档案馆就在车站旁，你可以在这里调取公开记录。",
            }
        )

        ledger = BlindPlayerAgent.extract_player_visible_fact_ledger(transcript)

        self.assertIn("【现场记录】你记下了货车牌照，之后可以据此查询车辆来源。", ledger)
        self.assertIn("档案馆就在车站旁，你可以在这里调取公开记录。", ledger)

    def test_new_visible_destination_wins_after_repeated_public_dead_ends(self) -> None:
        agent = BlindPlayerAgent("https://example.test/v1", "test", "")
        agent._request = lambda messages: "ACTION: 返回艾伦琼斯办公室\nREASON: 再问一次"
        transcript = [
            {"role": "kp", "content": "【KP】队伍移动到：艾伦琼斯办公室。"},
            {
                "role": "kp",
                "content": "【线索发现】\n- 交通记录: 档案确认柯南比是地图标记所指的车站。",
            },
            {"role": "player", "content": "询问伊丽莎白"},
            {"role": "kp", "content": "她表示自己真的一点都不知道。"},
        ]

        choice = agent.choose_action({"skills": {"侦查": 60}}, transcript)

        self.assertIn("前往柯南比", choice["action"])
        self.assertIn("最新公开线索", choice["reason"])

    def test_public_blocked_entrance_strategy_returns_then_attempts_entry(self) -> None:
        agent = BlindPlayerAgent("https://example.test/v1", "test", "")
        agent._request = lambda messages: "ACTION: 再问警长旧线索\nREASON: 重复询问"
        base = [
            {"role": "kp", "content": "【KP】队伍移动到：林间小屋外。"},
            {"role": "kp", "content": "【门内动静】屋内确实有人，但没有开门。"},
            {"role": "player", "content": "返回警亭"},
            {"role": "kp", "content": "【KP】队伍移动到：柯南比警亭。警长表示其他细节并不知情。"},
        ]

        return_choice = agent.choose_action({"skills": {"潜行": 50}}, base)
        self.assertEqual(return_choice["action"], "返回林间小屋外，重新处理尚未解决的入口")

        at_door = base + [
            {"role": "player", "content": return_choice["action"]},
            {"role": "kp", "content": "【KP】队伍移动到：林间小屋外。"},
        ]
        entry_choice = agent.choose_action({"skills": {"潜行": 50}}, at_door)
        self.assertEqual(entry_choice["action"], "检查侧窗并尝试从侧窗潜入 [技能:潜行]")

    def test_resolved_entrance_fact_does_not_pull_player_back_outside(self) -> None:
        agent = BlindPlayerAgent("https://example.test/v1", "test", "")
        captured = []

        def choose(messages):
            captured.extend(messages)
            return "ACTION: 沿楼梯探索二层\nREASON: 最新位置显示已经进入一层"

        agent._request = choose
        transcript = [
            {"role": "kp", "content": "【KP】队伍移动到：林间小屋外。"},
            {"role": "kp", "content": "【门内动静】屋内确实有人，但没有开门。"},
            {"role": "kp", "content": "这里没有得到新的结果。"},
            {"role": "player", "content": "检查侧窗并尝试从侧窗潜入 [技能:潜行]"},
            {"role": "kp", "content": "【KP】队伍移动到：林间小屋一层。"},
        ]

        choice = agent.choose_action({"skills": {"潜行": 50}}, transcript)

        self.assertEqual(choice["action"], "沿楼梯探索二层")
        self.assertIn('"current_visible_location": "林间小屋一层"', captured[1]["content"])

    def test_pending_multi_hop_journey_wins_over_stale_entrance_fact(self) -> None:
        agent = BlindPlayerAgent("https://example.test/v1", "test", "")
        agent._request = lambda messages: "ACTION: 检查侧窗\nREASON: 旧入口记录"
        transcript = [
            {"role": "kp", "content": "【KP】队伍移动到：林间小屋外。"},
            {"role": "kp", "content": "【门内动静】屋内确实有人，但没有开门。"},
            {"role": "kp", "content": "这里没有得到新的结果。"},
            {"role": "player", "content": "离开林间小屋，前往柯南比镇"},
            {
                "role": "kp",
                "content": "【KP】你启程前往柯南比镇，本回合先抵达：林间小屋外。",
            },
        ]

        choice = agent.choose_action({"skills": {"潜行": 50}}, transcript)

        self.assertEqual(choice["action"], "继续前往柯南比镇")
        self.assertIn("旅程尚未完成", choice["reason"])

    def test_visited_interior_keeps_old_entrance_resolved_after_leaving(self) -> None:
        agent = BlindPlayerAgent("https://example.test/v1", "test", "")
        agent._request = lambda messages: "ACTION: 询问旅馆经营者住宿登记\nREASON: 跟进公开旅馆线索"
        transcript = [
            {"role": "kp", "content": "【KP】队伍移动到：林间小屋外。"},
            {"role": "kp", "content": "【门内动静】屋内确实有人，但没有开门。"},
            {"role": "kp", "content": "【KP】队伍移动到：林间小屋一层。"},
            {"role": "kp", "content": "这里没有得到新的结果。"},
            {"role": "kp", "content": "【KP】队伍移动到：柯南比镇。"},
        ]

        choice = agent.choose_action({"skills": {"潜行": 50}}, transcript)

        self.assertEqual(choice["action"], "询问旅馆经营者住宿登记")


if __name__ == "__main__":
    unittest.main()
