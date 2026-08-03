from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from coc7_kp_bot.dice import DiceRoller
from coc7_kp_bot.ai_kp import OpenAICompatNarrator, RuleBasedNarrator
from coc7_kp_bot.engine import CoC7GameEngine
from coc7_kp_bot.models import ClueDefinition
from coc7_kp_bot.module_loader import load_character_card


class SeqDice(DiceRoller):
    def __init__(self, d100_values=None, d10_values=None):
        self._d100_values = list(d100_values or [])
        self._d10_values = list(d10_values or [])

    def d100(self) -> int:
        return self._d100_values.pop(0) if self._d100_values else 50

    def d10(self) -> int:
        return self._d10_values.pop(0) if self._d10_values else 1


class HallucinatingNarrator(RuleBasedNarrator):
    def narrate(self, ctx):
        return "你已经到达目标地点，那里有人正在等你。"


class FactViolatingNarrator(RuleBasedNarrator):
    def __init__(self, response):
        self.response = response

    def narrate(self, ctx):
        return self.response


class CreativeGroundedNarrator:
    def __init__(self, response):
        self.response = response
        self.last_request_ok = True
        self.last_error = ""
        self.last_latency_ms = 17
        self.last_attempts = 1

    def narrate(self, ctx):
        return self.response

    def select_transition(self, ctx, candidates):
        return None


class EngineGuidanceTests(unittest.TestCase):
    def _build_engine(self, d100=None, d10=None) -> CoC7GameEngine:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=SeqDice(d100_values=d100, d10_values=d10))
        engine.load_module_from_file(str(root / "samples" / "haunted_manor_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        return engine

    def test_hint_only_after_more_than_ten_non_progress_turns(self) -> None:
        engine = self._build_engine()
        for _ in range(10):
            message = engine.process_action("p1", "我在原地哼歌")
            self.assertNotIn("线索提醒", message)
            self.assertNotIn("停滞", message)

        message = engine.process_action("p1", "我继续原地哼歌")
        self.assertIn("线索提醒", message)
        self.assertNotIn("停滞", message)
        self.assertEqual(engine.get_last_action_telemetry()["progress"]["stall_rounds"], 11)

    def test_stall_hint_uses_world_actions_instead_of_skill_names(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "mellgrove_infiltration"
        engine.session.current_location_id = "mellgrove_studio"
        engine.session.players["p1"].status.location_id = "mellgrove_studio"

        hint = engine._build_stall_hint(
            level=1,
            player_id="p1",
            node_id="mellgrove_infiltration",
            location_id="mellgrove_studio",
            clue_exhausted=False,
        )

        self.assertIn("线索提醒", hint)
        self.assertNotIn("克苏鲁神话", hint)
        self.assertNotIn("侦查", hint)
        self.assertNotIn("技能", hint)

    def test_returning_to_an_unfinished_lead_resets_stall(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.history.extend(
            [
                SimpleNamespace(story_node_id="investigation_continues", location_id="london_archive"),
                SimpleNamespace(story_node_id="barnes_investigation", location_id="barnes_apartment"),
                SimpleNamespace(story_node_id="london_commission", location_id="london_contact"),
                SimpleNamespace(story_node_id="alan_jones_visit", location_id="alan_jones_office"),
                SimpleNamespace(story_node_id="barnes_investigation", location_id="barnes_apartment"),
            ]
        )
        engine.session.current_node_id = "investigation_continues"
        engine.session.current_location_id = "london_archive"
        engine.session.players["p1"].status.location_id = "london_archive"
        engine.session.stall_rounds["p1"] = 14

        reasons = engine._collect_progress_reasons(
            player_id="p1",
            before_node_id="barnes_investigation",
            before_location_id="barnes_apartment",
            before_flags=set(engine.session.flags),
            before_clues=set(engine.session.discovered_clues),
            before_relations=engine._snapshot_relations("p1"),
            newly_discovered_clues=[],
        )
        summary, hint, _, _, _ = engine._evaluate_progress_and_guidance(
            player_id="p1",
            check_skill=None,
            check_success=None,
            before_doom=engine.session.doom_clock,
            node_id="investigation_continues",
            location_id="london_archive",
            progress_reasons=reasons,
        )

        self.assertIn("调查方向变化", reasons)
        self.assertIn("推进", summary)
        self.assertEqual(hint, "")
        self.assertEqual(engine.session.stall_rounds["p1"], 0)

    def test_exhausted_location_hint_repeats_only_a_known_lead(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "barnes_investigation"
        engine.session.current_location_id = "barnes_apartment"
        engine.session.players["p1"].status.location_id = "barnes_apartment"
        engine.session.flags.add("access:barnes_apartment")
        engine.session.discovered_clues.add("barnes_files")

        hint = engine._build_stall_hint(
            level=2,
            player_id="p1",
            node_id="barnes_investigation",
            location_id="barnes_apartment",
            clue_exhausted=True,
        )

        self.assertIn("巴恩斯的艺术剪报", hint)
        self.assertIn("温斯罗", hint)
        self.assertNotIn("房门上锁", hint)
        self.assertNotIn("继续等待", hint)

    def test_stall_hint_does_not_leak_an_undiscovered_clue(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "barnes_investigation"
        engine.session.current_location_id = "barnes_apartment"
        engine.session.players["p1"].status.location_id = "barnes_apartment"

        hint = engine._build_stall_hint(
            level=2,
            player_id="p1",
            node_id="barnes_investigation",
            location_id="barnes_apartment",
            clue_exhausted=False,
        )

        self.assertNotIn("巴恩斯的艺术剪报", hint)
        self.assertNotIn("温斯罗", hint)

    def test_last_resort_hint_requires_an_action_instead_of_waiting(self) -> None:
        engine = self._build_engine()

        hint = engine._build_stall_hint(
            level=4,
            player_id="p1",
            node_id=engine.session.current_node_id,
            location_id=engine.session.current_location_id,
            clue_exhausted=True,
        )

        self.assertIn("不要继续等待", hint)
        self.assertIn("离开当前区域", hint)
        self.assertNotIn("局势自行向前发展", hint)

    def test_player_output_hides_internal_progress_rule_and_state(self) -> None:
        engine = self._build_engine(d100=[30])
        message = engine.process_action("p1", "我调查铁门 [技能:侦查]")

        for hidden in ("推进状态", "结构化状态", "规则依据", "停滞计数"):
            self.assertNotIn(hidden, message)
        self.assertIn("state", engine.get_last_action_telemetry())

    def test_free_form_local_action_is_not_treated_as_a_missing_location(self) -> None:
        engine = self._build_engine()
        message = engine.process_action("p1", "我检查一下书桌和书架")

        self.assertNotIn("地点不存在", message)
        self.assertNotIn("移动失败", message)
        self.assertIn("书桌和书架", engine.get_last_action_telemetry()["effective_action"])

    def test_fallback_narrator_does_not_expose_node_synopsis_or_diagnostics(self) -> None:
        engine = self._build_engine()
        message = engine.process_action("p1", "我敲门后等待屋内回应")

        for hidden in ("初始线索", "停滞计数", "规则依据", "现场的反应仍在等待你下一步行动"):
            self.assertNotIn(hidden, message)

    def test_truncated_narration_uses_diegetic_ending(self) -> None:
        engine = self._build_engine()
        message = engine._finalize_player_narration("门后的声音像是有人在低声说：")

        self.assertIn("后续内容被水渍与折痕遮住", message)
        self.assertNotIn("等待你下一步行动", message)

    def test_dangling_provider_clause_gets_a_complete_diegetic_ending(self) -> None:
        engine = self._build_engine()

        message = engine._finalize_player_narration("锁舌咬合得很紧，像是从")

        self.assertNotIn("从。", message)
        self.assertTrue(message.endswith("。"))

    def test_empty_narration_gives_a_concrete_ordinary_purchase_result(self) -> None:
        engine = self._build_engine()
        before_location = engine.session.current_location_id
        before_clues = set(engine.session.discovered_clues)

        message = engine.process_action("p1", "我去五金店买工具")

        self.assertIn("买到了", message)
        self.assertIn("工具", message)
        self.assertNotIn("现场暂时没有给出明确回应", message)
        self.assertEqual(engine.session.current_location_id, before_location)
        self.assertEqual(engine.session.discovered_clues, before_clues)

    def test_impossible_destination_has_a_period_grounded_failure_result(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        before_location = engine.session.current_location_id
        before_node = engine.session.current_node_id

        message = engine.process_action("p1", "我前往月球基地")

        self.assertIn("1922年", message)
        self.assertIn("无法把人送往月球", message)
        self.assertNotIn("地点不存在", message)
        self.assertNotIn("现场暂时没有给出明确回应", message)
        self.assertEqual(engine.session.current_location_id, before_location)
        self.assertEqual(engine.session.current_node_id, before_node)

    def test_unclosed_ascii_quote_is_closed(self) -> None:
        engine = self._build_engine()

        message = engine._finalize_player_narration('管家压低声音说："请不要靠近地下室。')

        self.assertTrue(message.endswith('。"'))

    def test_negated_travel_is_not_parsed_as_movement(self) -> None:
        engine = self._build_engine()
        engine.process_action("p1", "我不进入屋内，只检查门口和窗户")

        self.assertEqual(engine.session.current_location_id, "manor_gate")
        self.assertNotIn("没有发现能立刻通行的路", engine.get_last_action_telemetry()["player_response"])

    def test_failed_explicit_move_cannot_trigger_a_remote_node_transition(self) -> None:
        engine = self._build_engine()
        engine.process_action("p1", "我前往一个尚未标注的房间")

        self.assertEqual(engine.session.current_location_id, "manor_gate")

    def test_failed_move_cannot_make_narrator_claim_arrival(self) -> None:
        engine = self._build_engine()
        engine.narrator = HallucinatingNarrator()
        message = engine.process_action("p1", "我前往一个尚未标注的房间")

        self.assertNotIn("已经到达目标地点", message)

    def test_narrative_guard_rejects_arrival_without_movement_for_free_action(self) -> None:
        engine = self._build_engine()
        engine.narrator = FactViolatingNarrator("你已经抵达目标地点，门内有人向你招手。")

        message = engine.process_action("p1", "我在铁门前观察雾气的变化")

        self.assertNotIn("已经抵达目标地点", message)
        self.assertTrue(engine.get_last_action_telemetry()["narrative_guard"]["triggered"])
        self.assertIn("arrival_claim_without_movement", engine.get_last_action_telemetry()["narrative_guard"]["reasons"])

    def test_entering_current_location_is_not_treated_as_failed_travel(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        card = load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1")
        engine.add_player(card)
        engine.session.current_location_id = "barnes_apartment"
        engine.session.current_node_id = "barnes_investigation"
        card.status.location_id = "barnes_apartment"
        engine.session.flags.add("access:barnes_apartment")
        engine.narrator = FactViolatingNarrator("你推门进入巴恩斯的房间，开始观察室内陈设。")

        message = engine.process_action("p1", "我推开门，进入巴恩斯的房间进行初步观察")

        self.assertIn("进入巴恩斯的房间", message)
        self.assertNotIn("arrival_claim_without_movement", engine.get_last_action_telemetry()["narrative_guard"]["reasons"])
        self.assertEqual(engine.session.current_location_id, "barnes_apartment")

    def test_r34_locked_barnes_door_requires_explicit_success_before_entry(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我前往赫特公馆")

        message = engine.process_action("p1", "我推开上锁房门进入巴恩斯的房间")

        self.assertNotIn("access:barnes_apartment", engine.session.flags)
        self.assertNotIn("已经进入", message)
        self.assertIn("尚未越过", message)
        self.assertEqual(engine.session.current_location_id, "barnes_apartment")

    def test_requesting_an_occupant_to_open_does_not_move_player_inside(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "mellgrove_visit"
        engine.session.current_location_id = "mellgrove_exterior"
        engine.session.players["p1"].status.location_id = "mellgrove_exterior"

        message = engine.process_action(
            "p1",
            "走到林间小屋门前喊话，询问屋内是否是温斯罗，请求屋主开门配合调查",
        )

        self.assertEqual(engine.session.current_location_id, "mellgrove_exterior")
        self.assertEqual(engine.session.current_node_id, "mellgrove_visit")
        self.assertNotIn("队伍移动到：林间小屋一层", message)
        self.assertFalse(engine.get_last_action_telemetry()["movement_intent"]["same_location_entry"])

    def test_r34_failed_search_does_not_revoke_existing_barnes_access(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=SeqDice(d100_values=[10, 99]))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我前往赫特公馆")
        entry_message = engine.process_action("p1", "我潜入并打开巴恩斯的房门 [技能:潜行]")

        search_message = engine.process_action("p1", "我搜索房间里的暗格 [技能:侦查]")

        self.assertIn("已经进入", entry_message)
        self.assertIn("access:barnes_apartment", engine.session.flags)
        self.assertNotIn("没能进入", search_message)
        self.assertNotIn("尚未越过", search_message)
        self.assertEqual(engine.session.current_location_id, "barnes_apartment")

    def test_r34_hurt_manor_alias_is_the_barnes_apartment_building(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))

        message = engine.process_action("p1", "我直接前往赫特公馆")

        self.assertEqual(engine._resolve_location_id("赫特公馆"), "barnes_apartment")
        self.assertEqual(engine.session.current_location_id, "barnes_apartment")
        self.assertEqual(engine.session.current_node_id, "barnes_investigation")
        self.assertIn("房门紧锁", message)

    def test_same_location_alias_explains_that_no_travel_occurred(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我前往赫特公馆")

        message = engine.process_action("p1", "我离开巴恩斯公寓，前往赫特公馆")

        self.assertEqual(engine.session.current_location_id, "barnes_apartment")
        self.assertIn("对应的就是当前所在的巴恩斯公寓", message)
        self.assertIn("没有前往新的地点", message)

    def test_authorized_entry_does_not_claim_that_entry_failed(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我前往赫特公馆")
        engine.process_action(
            "p1",
            "我向狄更斯夫人说明来意并询问巴恩斯的情况",
        )

        message = engine.process_action(
            "p1",
            "接受狄更斯夫人的备用钥匙，请她协助打开房门并进入巴恩斯公寓",
        )

        self.assertIn("巴恩斯公寓现在可以进入", message)
        self.assertNotIn("没有前往新的地点", message)
        self.assertNotIn("只能留在原地", message)

    def test_named_local_subarea_is_not_reported_as_an_alias_mistake(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=SeqDice(d100_values=[80]))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "mellgrove_visit"
        engine.session.current_location_id = "mellgrove_exterior"
        engine.session.players["p1"].status.location_id = "mellgrove_exterior"

        message = engine.process_action("p1", "走到林间小屋的侧面窗户旁观察 [技能:侦查]")

        self.assertIn("地点内部移动", message)
        self.assertNotIn("对应的就是当前所在", message)

        perimeter_message = engine.process_action("p1", "绕着林间小屋步行一周观察外墙 [技能:侦查]")
        self.assertIn("地点内部移动", perimeter_message)
        self.assertNotIn("对应的就是当前所在", perimeter_message)

        engine.session.current_node_id = "mellgrove_infiltration"
        engine.session.current_location_id = "mellgrove_studio"
        engine.session.players["p1"].status.location_id = "mellgrove_studio"
        workbench_message = engine.process_action(
            "p1",
            "走到工作间的工作台旁，仔细查看上面的物品 [技能:侦查]",
        )
        self.assertEqual(engine.session.current_location_id, "mellgrove_studio")
        self.assertIn("地点内部移动", workbench_message)
        self.assertNotIn("对应的就是当前所在", workbench_message)

    def test_barnes_files_cannot_be_found_before_room_access(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=SeqDice(d100_values=[10]))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我前往赫特公馆")

        message = engine.process_action("p1", "我搜查巴恩斯公寓里的文件 [技能:侦查]")

        self.assertNotIn("barnes_files", engine.session.discovered_clues)
        self.assertNotIn("巴恩斯的艺术剪报", message)

    def test_locked_barnes_scene_does_not_expose_interior_documents(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(narrator=RuleBasedNarrator())
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我前往赫特公馆")
        engine.narrator = CreativeGroundedNarrator(
            "狄更斯夫人站在锁住的房门旁回答你。门内桌上堆着温斯罗的剪报和火车时刻表。"
        )

        message = engine.process_action("p1", "我询问狄更斯夫人巴恩斯的近况")

        self.assertNotIn("桌上堆着温斯罗的剪报", message)
        self.assertNotIn("火车时刻表", message)
        self.assertNotIn("火车时刻表", engine.module.locations["barnes_apartment"].description)
        self.assertTrue(engine.get_last_action_telemetry()["narrative_guard"]["triggered"])

    def test_mrs_dickins_can_open_barnes_door_after_verifying_intent(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我前往赫特公馆")
        engine.process_action("p1", "我向狄更斯夫人询问巴恩斯的近况并说明来意")

        message = engine.process_action("p1", "请狄更斯夫人协助打开巴恩斯的公寓房门")

        self.assertIn("mrs_dickins_trust", engine.session.flags)
        self.assertIn("access:barnes_apartment", engine.session.flags)
        self.assertIn("备用钥匙打开房门", message)

    def test_r36_spaced_spare_key_request_opens_without_auto_entry(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我前往赫特公馆")
        engine.process_action("p1", "我向狄更斯夫人询问巴恩斯的近况并说明来意")

        message = engine.process_action(
            "p1",
            "礼貌地请狄更斯夫人使用备用钥匙打开巴恩斯公寓的房门，以便进入房间搜查线索",
        )

        self.assertIn("access:barnes_apartment", engine.session.flags)
        self.assertIn("巴恩斯公寓现在可以进入", message)
        self.assertNotIn("跨过门槛", message)
        self.assertNotIn("已经进入", message)

    def test_r37_reporter_background_does_not_trigger_truck_pursuit(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=SeqDice(d100_values=[10]))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "wenslow_london_house"
        engine.session.current_location_id = "wenslow_london_house"
        engine.session.players["p1"].status.location_id = "wenslow_london_house"

        engine.process_action(
            "p1",
            "上前与搬货工人搭话，表明自己是追踪艺术圈相关新闻的记者，询问雇主身份 [技能:话术]",
        )

        self.assertEqual(engine.session.current_node_id, "wenslow_london_house")
        self.assertEqual(engine.session.current_location_id, "wenslow_london_house")
        self.assertNotIn("truck_lead", engine.session.flags)

    def test_mad_art_vehicle_registry_alias_routes_to_public_archive(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "alan_jones_visit"
        engine.session.current_location_id = "alan_jones_office"
        engine.session.players["p1"].status.location_id = "alan_jones_office"

        message = engine.process_action("p1", "前往车辆登记机构查询货车牌照")

        self.assertEqual(engine.session.current_location_id, "london_archive")
        self.assertEqual(engine.session.current_node_id, "investigation_continues")
        self.assertIn("伦敦档案馆与车站", message)

    def test_mad_art_signpost_police_box_alias_routes_to_conby_police(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "norfolk_arrival"
        engine.session.current_location_id = "conby_station"
        engine.session.players["p1"].status.location_id = "conby_station"

        engine.process_action("p1", "沿路牌前往警亭")

        self.assertEqual(engine.session.current_location_id, "conby_police")
        self.assertEqual(engine.session.current_node_id, "norfolk_arrival")
        self.assertIn("警长保存在柯南比警亭", engine.session.npcs["mrs_scott"].conversation_facts[0])

    def test_scott_diary_question_points_to_police_and_blocks_false_drawer(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(
            narrator=CreativeGroundedNarrator(
                "斯科特夫人拉开学校办公室的抽屉，取出巴恩斯的速记日记递给你。"
            )
        )
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "norfolk_arrival"
        engine.session.current_location_id = "conby_village"
        engine.session.players["p1"].status.location_id = "conby_village"

        message = engine.process_action("p1", "询问斯科特夫人日记存放在哪里，想要查阅日记")

        self.assertIn("保存在柯南比警亭", message)
        self.assertNotIn("学校办公室的抽屉", message)
        self.assertIn(
            "artifact_relocated_against_continuity",
            engine.get_last_action_telemetry()["narrative_guard"]["reasons"],
        )

    def test_stable_action_rule_id_does_not_collide_with_legacy_index_flag(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "norfolk_arrival"
        engine.session.current_location_id = "conby_village"
        engine.session.players["p1"].status.location_id = "conby_village"
        engine.session.flags.add("module_action_rule:3")

        message = engine.process_action("p1", "询问斯科特夫人日记存放在哪里")

        self.assertIn("scott_directed_to_police", engine.session.flags)
        self.assertIn("module_action_rule:scott_diary_direction", engine.session.flags)
        self.assertIn("保存在柯南比警亭", message)

    def test_legacy_once_rule_migration_only_runs_at_its_own_location(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "norfolk_arrival"
        engine.session.current_location_id = "conby_village"
        engine.session.players["p1"].status.location_id = "conby_village"
        engine.session.flags.add("cottage_occupied")

        engine.process_action("p1", "我在镇上整理笔记")

        self.assertNotIn("module_action_rule:cottage_occupied_knock", engine.session.flags)
        self.assertNotIn("关键标记更新", engine.get_last_action_telemetry()["progress"]["reasons"])

    def test_police_diary_handoff_allows_later_transfer_to_scott(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "norfolk_arrival"
        engine.session.current_location_id = "conby_police"
        engine.session.players["p1"].status.location_id = "conby_police"

        handoff = engine.process_action("p1", "请求警长交给我巴恩斯的速记日记以便查阅")
        engine.process_action("p1", "前往柯南比镇")
        transfer = engine.process_action("p1", "取出随身携带的巴恩斯的速记日记递给斯科特夫人")

        self.assertIn("player_has_barnes_diary", engine.session.flags)
        self.assertIn("物件交接", handoff)
        self.assertNotIn("artifact_relocated_against_continuity", engine.get_last_action_telemetry()["narrative_guard"]["reasons"])
        self.assertNotIn("现场暂时没有给出明确回应", transfer)

    def test_guard_rejects_unsupported_npc_night_count(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(
            narrator=CreativeGroundedNarrator("斯科特夫人说：巴恩斯住了两晚，第三天去了森林。")
        )
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "norfolk_arrival"
        engine.session.current_location_id = "conby_village"
        engine.session.players["p1"].status.location_id = "conby_village"

        message = engine.process_action("p1", "询问斯科特夫人巴恩斯住了几晚")

        self.assertNotIn("住了两晚", message)
        self.assertIn(
            "unsupported_npc_exact_quantity",
            engine.get_last_action_telemetry()["narrative_guard"]["reasons"],
        )

    def test_rule_narrator_treats_reporter_as_player_identity(self) -> None:
        self.assertTrue(
            RuleBasedNarrator._role_is_player_identity(
                "记者",
                "我表明自己是追踪艺术圈相关新闻的记者，并询问搬货工人的雇主身份",
            )
        )

    def test_return_to_previously_opened_location_does_not_relock_door(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我前往赫特公馆")
        engine.process_action("p1", "我向狄更斯夫人询问巴恩斯的近况并说明来意")
        engine.process_action("p1", "请狄更斯夫人协助打开巴恩斯的公寓房门")
        engine.process_action("p1", "我前往伦敦委托会面")

        message = engine.process_action("p1", "我返回赫特公馆")

        self.assertNotIn("房门紧锁", message)
        self.assertIn("入口仍保持可通行", message)
        self.assertIn("access:barnes_apartment", engine.session.flags)

    def test_npc_fact_question_uses_grounded_module_facts(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.narrator = FactViolatingNarrator("迈克尔是切尔西木工作坊的手工艺人，签过保密合同。")

        message = engine.process_action("p1", "我询问伊丽莎白迈克尔的职业、合同和失踪前异常")

        self.assertNotIn("切尔西", message)
        self.assertNotIn("保密合同", message)
        self.assertIn("自己并不知情", message)
        self.assertEqual(engine.get_last_action_telemetry()["ai"]["source"], "grounded_npc_dialogue")

    def test_configured_ai_can_render_grounded_dialogue_with_character_voice(self) -> None:
        root = Path(__file__).resolve().parents[1]
        narrator = CreativeGroundedNarrator(
            "伊丽莎白把照片压在桌角，指尖迟迟没有松开。"
            "“迈克尔失踪后，我请巴恩斯去找他，可现在巴恩斯也失联了。地址在赫特公馆。”"
        )
        engine = CoC7GameEngine(narrator=narrator)
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))

        message = engine.process_action("p1", "我询问伊丽莎白迈克尔和巴恩斯失踪的情况")

        self.assertIn("指尖迟迟没有松开", message)
        self.assertIn("“迈克尔失踪后", message)
        self.assertEqual(engine.get_last_action_telemetry()["ai"]["source"], "ai_grounded_dialogue")
        self.assertEqual(engine.get_last_action_telemetry()["ai"]["latency_ms"], 17)
        self.assertFalse(engine.get_last_action_telemetry()["narrative_guard"]["triggered"])

    def test_ai_movement_cannot_add_unsolicited_npc_testimony(self) -> None:
        root = Path(__file__).resolve().parents[1]
        narrator = CreativeGroundedNarrator(
            "狄更斯夫人把钥匙塞进口袋，皱眉看向你：“巴恩斯还欠着上个月的房租。”"
        )
        engine = CoC7GameEngine(narrator=narrator)
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))

        message = engine.process_action("p1", "我动身前往赫特公馆")

        self.assertNotIn("欠着上个月的房租", message)
        self.assertIn("unsolicited_npc_testimony", engine.get_last_action_telemetry()["narrative_guard"]["reasons"])
        self.assertIn(
            engine.get_last_action_telemetry()["narrative_guard"]["resolution"],
            ("paragraph_cleanup", "full_fallback"),
        )

    def test_grounded_present_npc_paraphrase_is_not_rejected_as_witness_testimony(self) -> None:
        root = Path(__file__).resolve().parents[1]
        narrator = CreativeGroundedNarrator(
            "搬运者停下手里的活，皱着眉说：\"温斯罗先生最近没在这里住，我们只是替人搬走屋内艺术品。\""
        )
        engine = CoC7GameEngine(narrator=narrator)
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "wenslow_london_house"
        engine.session.current_location_id = "wenslow_london_house"
        engine.session.players["p1"].status.location_id = "wenslow_london_house"

        message = engine.process_action("p1", "我询问三名陌生男子温斯罗是否在这里以及他们在搬什么")

        self.assertIn("温斯罗先生最近没在这里住", message)
        self.assertNotIn(
            "unsupported_witness_testimony",
            engine.get_last_action_telemetry()["narrative_guard"]["reasons"],
        )

    def test_visible_arrival_fact_is_not_rejected_as_unregistered_evidence(self) -> None:
        root = Path(__file__).resolve().parents[1]
        narrator = CreativeGroundedNarrator("车尾牌照清晰可见，半开的东门后是一段昏暗走廊。")
        engine = CoC7GameEngine(narrator=narrator)
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))

        engine.process_action("p1", "我去温斯罗伦敦住所")
        telemetry = engine.get_last_action_telemetry()

        self.assertNotIn("plot_evidence_claim_without_record", telemetry["narrative_guard"]["reasons"])

    def test_background_lamp_anomaly_is_not_treated_as_witness_testimony(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(narrator=FactViolatingNarrator("煤气灯忽明忽暗，楼梯口的老妇人只是安静地看着你。"))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))

        engine.process_action("p1", "我安静地等待片刻")

        self.assertNotIn(
            "unsupported_witness_anomaly",
            engine.get_last_action_telemetry()["narrative_guard"]["reasons"],
        )

    def test_ai_dialogue_allows_authorized_year_and_known_artifact(self) -> None:
        root = Path(__file__).resolve().parents[1]
        narrator = CreativeGroundedNarrator(
            "1922年10月的冷风掠过窗缝。伊丽莎白指着已经交给你的招聘剪报说："
            "“这是我能确认的材料，其他细节我确实不知道。”"
        )
        engine = CoC7GameEngine(narrator=narrator)
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))

        message = engine.process_action("p1", "我询问伊丽莎白现有材料是否已经齐全")

        self.assertIn("1922年10月", message)
        self.assertIn("招聘剪报", message)
        self.assertNotIn(
            "unsupported_npc_exact_quantity",
            engine.get_last_action_telemetry()["narrative_guard"]["reasons"],
        )
        self.assertNotIn(
            "plot_evidence_claim_without_record",
            engine.get_last_action_telemetry()["narrative_guard"]["reasons"],
        )

    def test_ai_dialogue_cannot_invent_exact_duration_from_vague_fact(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(narrator=RuleBasedNarrator())
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我前往赫特公馆")
        engine.narrator = CreativeGroundedNarrator(
            "狄更斯夫人攥紧围裙边角，低声说：“巴恩斯已经八天没回来了。”"
        )

        message = engine.process_action("p1", "我询问狄更斯夫人巴恩斯多久没有回来了")

        self.assertNotIn("八天", message)
        self.assertIn("一段时间", message)
        self.assertIn("攥紧围裙边角", message)
        self.assertIn(
            "unsupported_npc_exact_quantity",
            engine.get_last_action_telemetry()["narrative_guard"]["reasons"],
        )
        self.assertEqual(
            engine.get_last_action_telemetry()["narrative_guard"]["resolution"],
            "paragraph_cleanup",
        )

    def test_opening_door_does_not_authorize_ai_to_move_player_inside(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(narrator=RuleBasedNarrator())
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我前往赫特公馆")
        engine.process_action("p1", "我向狄更斯夫人询问巴恩斯的近况并说明来意")
        engine.narrator = CreativeGroundedNarrator(
            "狄更斯夫人打开房门。你跨过门槛走进屋内，开始查看桌上的文件。"
        )

        message = engine.process_action("p1", "请狄更斯夫人协助打开巴恩斯的公寓房门")

        self.assertIn("access:barnes_apartment", engine.session.flags)
        self.assertIn("入口变化", message)
        self.assertNotIn("跨过门槛", message)
        self.assertNotIn("开始查看桌上的文件", message)
        self.assertIn("arrival_claim_without_movement", engine.get_last_action_telemetry()["narrative_guard"]["reasons"])

    def test_arrival_narration_cannot_add_unsolicited_npc_testimony(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.narrator = FactViolatingNarrator("一位老妇人说：“巴恩斯上周三带着公文包离开了。”")

        message = engine.process_action("p1", "我安静地等待片刻")

        self.assertNotIn("上周三", message)
        self.assertIn("unsolicited_npc_testimony", engine.get_last_action_telemetry()["narrative_guard"]["reasons"])

    def test_arrival_removes_only_unsolicited_testimony_when_scene_text_is_safe(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.narrator = FactViolatingNarrator(
            "楼道里有潮湿木料和煤烟的气味。\n\n一位老妇人说：“巴恩斯上周三带着公文包离开了。”"
        )

        message = engine.process_action("p1", "我安静地等待片刻")

        self.assertIn("潮湿木料", message)
        self.assertNotIn("上周三", message)
        self.assertEqual(
            engine.get_last_action_telemetry()["narrative_guard"]["resolution"],
            "paragraph_cleanup",
        )

    def test_investigation_without_registered_clue_uses_grounded_result(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.narrator = OpenAICompatNarrator("https://example.test/v1", "test-model")

        message = engine.process_action("p1", "我仔细查看迈克尔的照片")

        self.assertNotIn("秘密邮政信箱", message)
        self.assertIn("没有得到新的可确认事实", message)
        self.assertEqual(engine.get_last_action_telemetry()["ai"]["source"], "grounded_investigation")

    def test_narrative_guard_rejects_success_claim_after_failed_check(self) -> None:
        engine = self._build_engine(d100=[95])
        engine.narrator = FactViolatingNarrator("你调查成功，找到了关键证据并打开了铁门。")

        message = engine.process_action("p1", "我调查铁门上的血迹 [技能:侦查]")

        self.assertNotIn("调查成功", message)
        self.assertTrue(engine.get_last_action_telemetry()["narrative_guard"]["triggered"])
        self.assertIn("success_claim_after_failed_check", engine.get_last_action_telemetry()["narrative_guard"]["reasons"])

    def test_narrative_guard_rejects_new_evidence_after_failed_check(self) -> None:
        engine = self._build_engine(d100=[95])
        engine.session.discovered_clues.add("gate_blood_trace")
        engine.session.flags.add("clue:gate_blood_trace")
        engine.narrator = FactViolatingNarrator("桌上的剪报标题写着诺福克庄园失踪案，照片中还有一座陌生小屋。")

        message = engine.process_action("p1", "我观察房间布置 [技能:侦查]")

        self.assertNotIn("诺福克庄园失踪案", message)
        self.assertIn(
            "plot_evidence_claim_without_record",
            engine.get_last_action_telemetry()["narrative_guard"]["reasons"],
        )

    def test_narrative_guard_rejects_plot_evidence_after_success_without_clue(self) -> None:
        engine = self._build_engine(d100=[30])
        engine.session.discovered_clues.add("gate_blood_trace")
        engine.session.flags.add("clue:gate_blood_trace")
        engine.narrator = FactViolatingNarrator("你看出桌上信件写着一个被反复圈画的诺福克地址。")

        message = engine.process_action("p1", "我观察房间布置 [技能:侦查]")

        self.assertNotIn("诺福克地址", message)
        self.assertIn(
            "plot_evidence_claim_without_record",
            engine.get_last_action_telemetry()["narrative_guard"]["reasons"],
        )

    def test_narrative_guard_rejects_undiscovered_clue_claim(self) -> None:
        engine = self._build_engine()
        engine.narrator = FactViolatingNarrator("你发现了铁门后藏着祭仪日记残页。")

        message = engine.process_action("p1", "我在铁门前吹口哨")

        self.assertNotIn("祭仪日记残页", message)
        self.assertTrue(engine.get_last_action_telemetry()["narrative_guard"]["triggered"])
        self.assertIn(
            "undiscovered_clue_claim:ritual_diary",
            engine.get_last_action_telemetry()["narrative_guard"]["reasons"],
        )

    def test_player_channel_scrubs_internal_ids_and_flags(self) -> None:
        engine = self._build_engine()
        engine.narrator = FactViolatingNarrator(
            "当前节点 intro_arrival 位于 manor_gate，已设置 clue:gate_blood_trace 和 doom_mid。"
        )

        message = engine.process_action("p1", "我在铁门前等待")

        self.assertNotIn("intro_arrival", message)
        self.assertNotIn("manor_gate", message)
        self.assertNotIn("clue:gate_blood_trace", message)
        self.assertNotIn("doom_mid", message)

    def test_narrative_guard_rejects_unintroduced_npc_fact(self) -> None:
        engine = self._build_engine()
        engine.narrator = FactViolatingNarrator("委托人突然告诉你，祭仪执行者已经在地下室找到祭仪日记。")

        message = engine.process_action("p1", "我观察委托人的神情")

        self.assertNotIn("祭仪执行者已经", message)
        self.assertTrue(engine.get_last_action_telemetry()["narrative_guard"]["triggered"])
        self.assertIn(
            "unintroduced_npc_reference:npc_cultist",
            engine.get_last_action_telemetry()["narrative_guard"]["reasons"],
        )

    def test_narrative_guard_rejects_unsupported_artifact_specifics(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.narrator = FactViolatingNarrator(
            "剪报来自《伦敦晚报》，上面印着联系电话和电子邮箱。"
        )

        message = engine.process_action("p1", "我查看招聘剪报")

        self.assertNotIn("伦敦晚报", message)
        telemetry = engine.get_last_action_telemetry()
        self.assertIn("unsupported_specific_detail", telemetry["narrative_guard"]["reasons"])
        self.assertIn("伦敦晚报", telemetry["narrative_guard"]["raw_narration"])

    def test_mundane_register_prop_is_allowed_with_registered_inn_testimony(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(
            narrator=CreativeGroundedNarrator(
                "旅馆老板从柜台下面翻出一本泛黄的登记簿，用手指敲了敲其中一行，"
                "随后确认巴恩斯十天前住过一晚，行李后来交给警长保管。"
            )
        )
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "norfolk_arrival"
        engine.session.current_location_id = "conby_village"
        engine.session.players["p1"].status.location_id = "conby_village"

        message = engine.process_action("p1", "向旅馆老板询问巴恩斯是否在这里住过")

        self.assertIn("登记簿", message)
        self.assertIn("conby_inn_testimony", engine.session.discovered_clues)
        self.assertNotIn(
            "unsupported_specific_detail",
            engine.get_last_action_telemetry()["narrative_guard"]["reasons"],
        )

    def test_narrative_guard_rejects_invented_evidence_and_bystanders(self) -> None:
        engine = self._build_engine()
        engine.narrator = FactViolatingNarrator(
            "地板上出现新鲜鞋印和拖拽痕迹，管家说园丁刚从这里离开。"
        )

        message = engine.process_action("p1", "我继续观察现场")

        self.assertNotIn("园丁", message)
        self.assertIn(
            "unsupported_specific_detail",
            engine.get_last_action_telemetry()["narrative_guard"]["reasons"],
        )

    def test_narrative_guard_rejects_unregistered_witness_testimony(self) -> None:
        engine = self._build_engine()
        engine.narrator = FactViolatingNarrator(
            "一名邻居低声说：‘最近几周总有人深夜搬运木箱，我还看见一辆货车。’"
        )

        message = engine.process_action("p1", "我安静地听着周围的动静")

        self.assertNotIn("最近几周总有人", message)
        self.assertIn(
            "unsupported_witness_testimony",
            engine.get_last_action_telemetry()["narrative_guard"]["reasons"],
        )

    def test_narrative_guard_rejects_unregistered_witness_anomaly(self) -> None:
        engine = self._build_engine()
        engine.narrator = FactViolatingNarrator(
            "本地人确认了公开地址，又声称夜里看见大鸟和忽明忽暗的异光。"
        )

        message = engine.process_action("p1", "我安静地听着周围的动静")

        self.assertNotIn("忽明忽暗的异光", message)
        self.assertIn(
            "unsupported_witness_anomaly",
            engine.get_last_action_telemetry()["narrative_guard"]["reasons"],
        )

    def test_source_known_npc_prefix_is_not_treated_as_hidden(self) -> None:
        self.assertTrue(CoC7GameEngine._fact_entity_mentioned("迈克尔布什", "开场收到迈克尔照片"))

    def test_natural_move_verbs_are_recognized(self) -> None:
        engine = self._build_engine()

        self.assertIsNone(engine._extract_move_target("我改走月亮背面的密室"))
        self.assertEqual(engine._extract_move_target("我抵达主宅"), "主宅")

        root = Path(__file__).resolve().parents[1]
        mad_art_engine = CoC7GameEngine()
        mad_art_engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        self.assertEqual(
            mad_art_engine._extract_move_target("前往温斯罗在伦敦的住所，调查是否有人近期进入"),
            "温斯罗在伦敦的住所",
        )
        self.assertEqual(mad_art_engine._extract_move_target("我直接前往赫特公馆"), "赫特公馆")
        self.assertEqual(mad_art_engine._extract_move_target("我进入巴恩斯的房间"), "巴恩斯的房间")
        self.assertEqual(mad_art_engine._extract_move_target("我前往公共图书馆查资料"), "公共图书馆")
        self.assertEqual(
            mad_art_engine._extract_move_target("我前往艾伦·琼斯的办公室询问"),
            "艾伦·琼斯的办公室",
        )
        self.assertEqual(mad_art_engine._extract_move_target("我先返回镇上查资料"), "镇上")
        self.assertEqual(mad_art_engine._extract_move_target("我上到林间小屋二层"), "林间小屋二层")
        self.assertEqual(
            mad_art_engine._extract_move_target("我去艾伦·琼斯的艺术经纪办公室，询问"),
            "艾伦·琼斯的艺术经纪办公室",
        )
        self.assertEqual(mad_art_engine._extract_move_target("我回到伦敦委托会面"), "伦敦委托会面")

    def test_departure_location_does_not_override_fuzzy_destination(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "alan_jones_visit"
        engine.session.current_location_id = "alan_jones_office"
        engine.session.players["p1"].status.location_id = "alan_jones_office"
        action = "离开艾伦琼斯办公室，前往巴恩斯剪报中记录的温斯罗伦敦住址实地查看"

        target = engine._extract_move_target(action)
        self.assertIsNotNone(target)
        self.assertEqual(engine._resolve_location_id(target), "wenslow_london_house")
        engine.process_action("p1", action)

        self.assertEqual(engine.session.current_location_id, "wenslow_london_house")
        self.assertEqual(
            engine.get_last_action_telemetry()["movement_intent"]["resolved_target"],
            "wenslow_london_house",
        )

    def test_departure_action_stops_destination_before_investigation_purpose(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "barnes_investigation"
        engine.session.current_location_id = "barnes_apartment"
        engine.session.players["p1"].status.location_id = "barnes_apartment"
        action = (
            "向房东道谢告别，离开巴恩斯公寓，"
            "前往诺福克追踪巴恩斯十天前的行程线索"
        )

        target = engine._extract_move_target(action)
        self.assertEqual(target, "诺福克")
        self.assertEqual(engine._resolve_location_id(target), "conby_station")

        message = engine.process_action("p1", action)

        self.assertEqual(engine.session.current_location_id, "london_archive")
        self.assertIn("本回合先抵达：伦敦档案馆与车站", message)
        self.assertEqual(
            engine.get_last_action_telemetry()["movement_intent"]["resolved_target"],
            "conby_station",
        )

    def test_multihop_arrival_cannot_be_narrated_as_final_destination(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(
            narrator=CreativeGroundedNarrator(
                "你已经抵达巴恩斯住所，门边的人向你说明他刚从诺福克回来。"
            )
        )
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "alan_jones_visit"
        engine.session.current_location_id = "alan_jones_office"
        engine.session.players["p1"].status.location_id = "alan_jones_office"

        message = engine.process_action("p1", "离开艾伦琼斯办公室，前往彼得·巴恩斯的住所")

        self.assertEqual(engine.session.current_location_id, "london_contact")
        self.assertIn("本回合先抵达：伦敦委托会面", message)
        self.assertNotIn("已经抵达巴恩斯住所", message)
        self.assertIn(
            "premature_final_destination_claim",
            engine.get_last_action_telemetry()["narrative_guard"]["reasons"],
        )

    def test_natural_go_action_updates_location_and_story_context(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我去巴恩斯公寓调查")

        self.assertEqual(engine.session.current_location_id, "barnes_apartment")
        self.assertEqual(engine.session.players["p1"].status.location_id, "barnes_apartment")
        self.assertIn("bush_commission", engine.session.discovered_clues)
        self.assertIn("clue:bush_commission", engine.session.flags)

    def test_clue_is_recorded_after_natural_move_into_scene(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=SeqDice(d100_values=[30]))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        self.assertEqual(engine._resolve_location_id("北方林间小屋"), "mellgrove_exterior")
        engine.process_action("p1", "我去温斯罗在伦敦的住所，寻找卧室照片 [技能:侦查]")

        self.assertIn("cottage_photo", engine.session.discovered_clues)
        self.assertIn("clue:cottage_photo", engine.session.flags)

    def test_player_clue_text_hides_gm_rule_resolution_details(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=SeqDice(d100_values=[19]))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "wenslow_london_house"
        engine.session.current_location_id = "wenslow_london_house"
        engine.session.players["p1"].status.location_id = "wenslow_london_house"

        message = engine.process_action(
            "p1",
            "观察被搬出的画作和雕塑上的标签、签名或不寻常细节 [技能:侦查]",
        )

        self.assertIn("克苏鲁草图", message)
        self.assertNotIn("克苏鲁神话检定", message)
        self.assertNotIn("SAN", message)
        self.assertNotIn("损失 1 点", message)

    def test_failed_check_cannot_be_narrated_as_a_confirmed_clue(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(
            dice=SeqDice(d100_values=[99]),
            narrator=CreativeGroundedNarrator("你成功确认血迹证明了巴恩斯在这里遭到谋杀。"),
        )
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "mellgrove_infiltration"
        engine.session.current_location_id = "mellgrove_ground_floor"
        engine.session.players["p1"].status.location_id = "mellgrove_ground_floor"

        message = engine.process_action("p1", "调查起居室扶手椅上的血迹 [技能:侦查]")

        self.assertNotIn("成功确认", message)
        self.assertNotIn("证明了", message)
        self.assertIn("未能确认", message)
        self.assertEqual(engine.get_last_action_telemetry()["check"]["success"], False)

    def test_archive_research_requires_explicit_skill_and_observed_plate(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=SeqDice(d100_values=[30]))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我去温斯罗在伦敦的住所")
        engine.process_action("p1", "我观察货车并记录牌照 [技能:侦查]")
        self.assertIn("truck_lead", engine.session.flags)

        engine.process_action("p1", "我去伦敦档案馆与车站")
        engine.process_action("p1", "我查找货车牌照和运输记录 [技能:图书馆使用]")

        telemetry = engine.get_last_action_telemetry()
        self.assertEqual(telemetry["check"]["skill"], "图书馆使用")
        self.assertIn("truck_plate", engine.session.discovered_clues)

    def test_wenslow_arrival_hides_gm_skill_and_escape_instructions(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(narrator=RuleBasedNarrator())
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))

        message = engine.process_action("p1", "我前往温斯罗伦敦住所")

        self.assertIn("三名陌生男子", message)
        self.assertIn("车尾牌照清晰可见", message)
        self.assertNotIn("需要潜行与侦查", message)
        self.assertNotIn("被发现后", message)
        self.assertNotIn("向东南方向逃走", message)
        self.assertNotIn("STR 14", message)

    def test_recording_truck_plate_does_not_reveal_hidden_house_layout(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=SeqDice(d100_values=[30]), narrator=RuleBasedNarrator())
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我前往温斯罗伦敦住所")

        message = engine.process_action("p1", "我观察货车并记录车尾牌照 [技能:侦查]")

        self.assertIn("truck_lead", engine.session.flags)
        self.assertNotIn("london_house_layout", engine.session.discovered_clues)
        self.assertNotIn("温斯罗伦敦住宅结构", message)
        self.assertNotIn("地下室", message)
        self.assertNotIn("阁楼", message)

    def test_indoor_layout_clue_uses_player_facing_description(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=SeqDice(d100_values=[30]), narrator=RuleBasedNarrator())
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "wenslow_london_house"
        engine.session.current_location_id = "wenslow_london_house"
        engine.session.players["p1"].status.location_id = "wenslow_london_house"

        message = engine.process_action("p1", "我沿走廊逐间查看住宅房间布局 [技能:侦查]")

        self.assertIn("london_house_layout", engine.session.discovered_clues)
        self.assertIn("入口附近连着接待室", message)
        self.assertNotIn("地下室", message)
        self.assertNotIn("阁楼", message)
        self.assertNotIn("窃贼搬空后", message)

    def test_skill_tag_is_not_parsed_as_a_movement_destination(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=SeqDice(d100_values=[30]))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "investigation_continues"
        engine.session.current_location_id = "london_archive"
        engine.session.players["p1"].status.location_id = "london_archive"

        message = engine.process_action("p1", "走到柜台查询地图 [技能:图书馆使用]")

        self.assertEqual(engine.get_last_action_telemetry()["movement_intent"]["requested_target"], "")
        self.assertNotIn("对应的就是当前所在", message)

    def test_natural_town_inquiry_maps_to_conversation_clue(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=SeqDice(d100_values=[30]))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我去伦敦档案馆与车站")
        engine.process_action("p1", "我乘火车前往柯南比车站")
        engine.process_action("p1", "我去柯南比镇")
        engine.process_action("p1", "我询问镇民，打听林间小屋和巴恩斯")

        telemetry = engine.get_last_action_telemetry()
        self.assertIsNone(telemetry["check"]["skill"])
        self.assertIn("village_rumor", engine.session.discovered_clues)

    def test_returning_to_visited_scene_does_not_count_as_plot_progress(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我去巴恩斯公寓")
        engine.process_action("p1", "我回到伦敦委托会面")
        engine.process_action("p1", "我再次去巴恩斯公寓")

        telemetry = engine.get_last_action_telemetry()
        self.assertNotIn("节点推进", telemetry["progress"]["reasons"])
        self.assertNotIn("地点变化", telemetry["progress"]["reasons"])
        self.assertGreater(telemetry["progress"]["stall_rounds"], 0)

    def test_short_cycle_back_to_unfinished_scene_does_not_reset_stall(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "investigation_continues"
        engine.session.current_location_id = "london_archive"
        engine.session.players["p1"].status.location_id = "london_archive"
        engine.session.history.extend(
            [
                SimpleNamespace(story_node_id="investigation_continues", location_id="london_archive"),
                SimpleNamespace(story_node_id="barnes_investigation", location_id="barnes_apartment"),
            ]
        )

        reasons = engine._collect_progress_reasons(
            player_id="p1",
            before_node_id="barnes_investigation",
            before_location_id="barnes_apartment",
            before_flags=set(engine.session.flags),
            before_clues=set(engine.session.discovered_clues),
            before_relations=engine._snapshot_relations("p1"),
            newly_discovered_clues=[],
        )

        self.assertNotIn("调查方向变化", reasons)

    def test_conversation_intent_takes_priority_over_investigation_word(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我去艾伦琼斯事务所")

        message = engine.process_action("p1", "我询问秘书是否愿意为专题寻找资料")

        self.assertIn("秘书只确认艾伦琼斯星期五返回", message)
        self.assertEqual(engine.get_last_action_telemetry()["ai"]["source"], "grounded_npc_dialogue")

    def test_unknown_profession_conversation_never_uses_creative_narrator(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(narrator=FactViolatingNarrator("接线员说巴恩斯欠租并养了一只猫。"))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))

        message = engine.process_action("p1", "我打电话询问编辑部接线员是否认识巴恩斯")

        self.assertNotIn("欠租", message)
        self.assertEqual(engine.get_last_action_telemetry()["ai"]["source"], "grounded_npc_dialogue")

    def test_successful_movement_uses_grounded_arrival_narration(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(narrator=FactViolatingNarrator("办公室墙上挂着一幅带 W 签名的油画。"))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))

        message = engine.process_action("p1", "我去艾伦琼斯事务所")

        self.assertNotIn("W 签名", message)
        self.assertIn("抵达艾伦琼斯办公室", message)
        self.assertEqual(engine.get_last_action_telemetry()["ai"]["source"], "grounded_movement")

    def test_investigation_synonym_uses_grounded_narrator(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(narrator=OpenAICompatNarrator("https://example.test/v1", "test-model"))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))

        message = engine.process_action("p1", "我搜寻桌上的信件")

        self.assertIn("没有得到新的可确认事实", message)
        self.assertEqual(engine.get_last_action_telemetry()["ai"]["source"], "grounded_investigation")

    def test_registered_clue_inscription_is_not_mistaken_for_npc_testimony(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=SeqDice(d100_values=[10]))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我去温斯罗在伦敦的住所")

        message = engine.process_action("p1", "我进入卧室寻找照片 [技能:侦查]")

        self.assertIn("林间小屋照片", message)
        self.assertNotIn(
            "unsolicited_npc_testimony",
            engine.get_last_action_telemetry()["narrative_guard"]["reasons"],
        )

    def test_composite_npc_name_can_be_addressed_by_one_member_name(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我去温斯罗在伦敦的住所")

        message = engine.process_action("p1", "我询问费尔班克斯兄弟这些艺术品要送往哪里")

        self.assertIn("只声称正在替人搬走屋内艺术品", message)

    def test_unrevealed_npc_identity_is_removed_from_player_narration(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(
            narrator=CreativeGroundedNarrator(
                "费尔班克斯兄弟把最后一件画框装上车，杰弗里·劳森坐进驾驶室。\n\n"
                "货车转过街角，半开的东门和昏暗走廊留在你面前。"
            )
        )
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "wenslow_london_house"
        engine.session.current_location_id = "wenslow_london_house"
        engine.session.players["p1"].status.location_id = "wenslow_london_house"

        message = engine.process_action("p1", "等三人离开后，从半开的东门进入温斯罗住所走廊")

        self.assertNotIn("费尔班克斯", message)
        self.assertNotIn("杰弗里", message)
        self.assertIn("货车转过街角", message)
        telemetry = engine.get_last_action_telemetry()["narrative_guard"]
        self.assertIn("unrevealed_npc_identity:wenslow_thieves", telemetry["reasons"])
        self.assertEqual(telemetry["resolution"], "paragraph_cleanup")

    def test_player_can_explicitly_ask_an_unrevealed_npc_for_a_name(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(
            narrator=CreativeGroundedNarrator(
                "其中一人回答，他们是费尔班克斯兄弟，驾驶货车的人叫杰弗里·劳森。"
            )
        )
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "wenslow_london_house"
        engine.session.current_location_id = "wenslow_london_house"
        engine.session.players["p1"].status.location_id = "wenslow_london_house"

        message = engine.process_action("p1", "我询问三名陌生男子叫什么名字")

        self.assertIn("费尔班克斯兄弟", message)
        self.assertNotIn(
            "unrevealed_npc_identity:wenslow_thieves",
            engine.get_last_action_telemetry()["narrative_guard"]["reasons"],
        )

    def test_profession_target_is_preferred_over_person_mentioned_as_topic(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "norfolk_arrival"
        engine.session.current_location_id = "conby_police"
        engine.session.players["p1"].status.location_id = "conby_police"

        message = engine.process_action("p1", "我询问当值警员关于彼得巴恩斯的失踪记录")

        self.assertIn("科莱布斯警长直接回应", message)
        self.assertNotIn("彼得巴恩斯直接回应", message)

    def test_cottage_photo_requires_bedroom_or_photo_context(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=SeqDice(d100_values=[10]))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))

        engine.process_action("p1", "我抵达温斯罗住所后观察外墙 [技能:侦查]")

        self.assertNotIn("cottage_photo", engine.session.discovered_clues)

    def test_successful_access_check_confirms_entry_without_inventing_evidence(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=SeqDice(d100_values=[10]))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我去温斯罗住所")

        message = engine.process_action("p1", "我绕开搬运工潜入屋内 [技能:潜行]")

        self.assertIn("已经进入", message)
        self.assertIn("尚未搜索室内证据", message)
        self.assertIn("wenslow_house_entered", engine.session.flags)
        self.assertEqual(engine.get_last_action_telemetry()["ai"]["source"], "grounded_access")

    def test_opened_room_stays_accessible_when_followup_search_fails(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=SeqDice(d100_values=[30, 90]))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我去巴恩斯公寓")

        opened = engine.process_action("p1", "我说服狄更斯夫人替我打开房门 [技能:说服]")
        searched = engine.process_action("p1", "我走进房间翻找书桌和废纸篓 [技能:侦查]")

        self.assertIn("愿意协助打开巴恩斯的房门", opened)
        self.assertIn("access:barnes_apartment", engine.session.flags)
        self.assertNotIn("没能进入", searched)
        self.assertIn("没有确认新的可靠证据", searched)

    def test_failed_social_check_does_not_grant_cooperative_npc_fact(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=SeqDice(d100_values=[90]))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我去巴恩斯公寓")

        message = engine.process_action("p1", "我说服狄更斯夫人替我打开房门 [技能:说服]")

        self.assertNotIn("愿意协助打开", message)
        self.assertNotIn("access:barnes_apartment", engine.session.flags)

    def test_negated_required_location_keyword_does_not_reveal_clue(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=SeqDice(d100_values=[10]))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我去温斯罗住所")

        engine.process_action("p1", "我放弃卧室搜索，转而搜查客厅 [技能:侦查]")

        self.assertNotIn("cottage_photo", engine.session.discovered_clues)

    def test_recording_visible_plate_returns_module_grounded_result_without_check(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我去温斯罗住所")

        message = engine.process_action("p1", "我走近货车，记下车牌")

        self.assertIn("truck_lead", engine.session.flags)
        self.assertIn("看清并记下了货车牌照", message)
        self.assertIn("看清并记下了货车牌照", engine.get_last_action_telemetry()["module_action_results"][0])

    def test_natural_library_alias_moves_to_archive_and_can_reveal_conby_route(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=SeqDice(d100_values=[20]))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "alan_jones_visit"
        engine.session.current_location_id = "alan_jones_office"
        engine.session.players["p1"].status.location_id = "alan_jones_office"

        message = engine.process_action(
            "p1",
            "我前往伦敦当地的报社或图书馆，查阅诺福克地方志 [技能:图书馆使用]",
        )

        self.assertEqual(engine.session.current_location_id, "london_archive")
        self.assertIn("conby_route_record", engine.session.discovered_clues)
        self.assertIn("柯南比交通与地名记录", message)

    def test_public_staff_inquiry_does_not_claim_the_scene_has_no_one(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我去火车站")

        message = engine.process_action("p1", "我询问车站工作人员最近的诺福克班次")

        self.assertIn("被你问到的工作人员直接表示", message)
        self.assertNotIn("没有能够回答", message)

    def test_unregistered_business_target_does_not_make_unrelated_npc_answer(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "norfolk_arrival"
        engine.session.current_location_id = "conby_village"
        engine.session.players["p1"].status.location_id = "conby_village"

        message = engine.process_action("p1", "我去五金店询问店员最近谁买过锁链")

        self.assertIn("被你问到的五金店", message)
        self.assertNotIn("斯科特夫人直接回应", message)

    def test_explicitly_excluded_npc_does_not_answer_for_other_bystanders(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我去巴恩斯公寓")

        message = engine.process_action("p1", "我询问狄更斯夫人以外的其他邻居是否听见争吵")

        self.assertIn("被你问到的邻居直接表示", message)
        self.assertNotIn("狄更斯夫人直接回应", message)

    def test_skillless_forced_window_entry_uses_module_transition(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "mellgrove_visit"
        engine.session.current_location_id = "mellgrove_exterior"
        engine.session.players["p1"].status.location_id = "mellgrove_exterior"
        engine.session.flags.add("mellgrove_location_known")

        message = engine.process_action("p1", "我敲碎窗户并翻身入内")

        self.assertEqual(engine.session.current_node_id, "mellgrove_infiltration")
        self.assertEqual(engine.session.current_location_id, "mellgrove_ground_floor")
        self.assertIn("mellgrove_entered", engine.session.flags)
        self.assertIn("林间小屋一层", message)

    def test_successful_side_window_entry_is_a_deterministic_module_transition(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=SeqDice(d100_values=[19]))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "mellgrove_visit"
        engine.session.current_location_id = "mellgrove_exterior"
        engine.session.players["p1"].status.location_id = "mellgrove_exterior"
        engine.session.flags.add("mellgrove_location_known")

        message = engine.process_action("p1", "检查侧窗并尝试从侧窗潜入 [技能:潜行]")

        self.assertEqual(engine.session.current_node_id, "mellgrove_infiltration")
        self.assertEqual(engine.session.current_location_id, "mellgrove_ground_floor")
        self.assertIn("mellgrove_entered", engine.session.flags)
        self.assertIn("【KP】队伍移动到：林间小屋一层。", message)

    def test_searching_for_an_entry_route_does_not_cross_the_entry(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=SeqDice(d100_values=[31]))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "mellgrove_visit"
        engine.session.current_location_id = "mellgrove_exterior"
        engine.session.players["p1"].status.location_id = "mellgrove_exterior"
        engine.session.flags.update(
            {"mellgrove_location_known", "mellgrove_entered", "access:mellgrove_ground_floor"}
        )

        message = engine.process_action(
            "p1",
            "绕着林间小屋的外围步行一周，仔细查看各个门窗，寻找可以进入的途径 [技能:侦查]",
        )

        self.assertEqual(engine.session.current_node_id, "mellgrove_visit")
        self.assertEqual(engine.session.current_location_id, "mellgrove_exterior")
        self.assertNotIn("队伍移动到：林间小屋一层", message)
        self.assertNotIn("入口施加了有效影响", message)
        self.assertNotIn("锁具、窗框或遮挡已经出现可见变化", message)

    def test_failed_forced_window_entry_does_not_use_skillless_exception(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=SeqDice(d100_values=[95]))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "mellgrove_visit"
        engine.session.current_location_id = "mellgrove_exterior"
        engine.session.players["p1"].status.location_id = "mellgrove_exterior"
        engine.session.flags.add("mellgrove_location_known")

        message = engine.process_action("p1", "我敲碎窗户并翻身入内 [技能:侦查]")

        self.assertEqual(engine.session.current_location_id, "mellgrove_exterior")
        self.assertNotIn("mellgrove_entered", engine.session.flags)
        self.assertNotIn("已经进入", message)

    def test_non_social_check_cannot_reuse_social_word_to_improve_relation(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=SeqDice(d100_values=[10]))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我去温斯罗住所")
        npc = engine.session.npcs["wenslow_thieves"]
        before = npc.relation_to_players.get("p1", 0)

        engine.process_action("p1", "我检查货车并回想刚才的话术 [技能:侦查]")

        self.assertEqual(npc.relation_to_players.get("p1", 0), before)

    def test_player_profession_identity_is_not_treated_as_addressed_role(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我去温斯罗住所")

        message = engine.process_action(
            "p1",
            "我利用记者的身份询问正在装车的搬运工这些艺术品要运往哪里",
        )

        self.assertIn("三名陌生男子直接回应", message)
        self.assertNotIn("费尔班克斯兄弟与杰弗里劳森直接回应", message)
        self.assertNotIn("被你问到的记者", message)

    def test_player_profession_sentence_is_not_treated_as_addressed_role(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "mellgrove_visit"
        engine.session.current_location_id = "mellgrove_exterior"
        engine.session.players["p1"].status.location_id = "mellgrove_exterior"

        message = engine.process_action("p1", "温斯罗先生在里面吗？我是受人委托前来的记者")

        self.assertNotIn("被你问到的记者", message)
        self.assertIn("门内动静", message)

    def test_self_reported_profession_is_not_treated_as_addressed_role(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我去温斯罗住所")

        message = engine.process_action(
            "p1",
            "我自报记者身份，询问正在装车的搬运工这些艺术品要运往哪里",
        )

        self.assertIn("三名陌生男子直接回应", message)
        self.assertNotIn("费尔班克斯兄弟与杰弗里劳森直接回应", message)
        self.assertNotIn("被你问到的记者", message)

    def test_mundane_scene_improvisation_uses_creative_narrator(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(
            narrator=FactViolatingNarrator(
                "街角的煤烟贴着湿石路散开，卖报童把被风掀起的报角重新压平。"
            )
        )
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))

        message = engine.process_action("p1", "我观察街角的行人与天气")

        self.assertIn("卖报童", message)
        self.assertFalse(engine.get_last_action_telemetry()["narrative_guard"]["triggered"])
        self.assertEqual(engine.get_last_action_telemetry()["ai"]["source"], "local")

    def test_cottage_node_uses_module_specific_stall_hint(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "mellgrove_visit"
        engine.session.current_location_id = "mellgrove_exterior"
        engine.session.players["p1"].status.location_id = "mellgrove_exterior"

        for _ in range(11):
            message = engine.process_action("p1", "我继续观察远处的树影")

        self.assertIn("继续检查外围不会改变入口现状", message)

    def test_stall_hint_recovers_a_public_cross_scene_unfinished_lead(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "norfolk_arrival"
        engine.session.current_location_id = "conby_police"
        engine.session.players["p1"].status.location_id = "conby_police"
        engine.session.discovered_clues.update(
            {"barnes_bloodstain", "wenslow_notebook", "byakhee_guard"}
        )
        engine.session.flags.update(
            {"clue:barnes_bloodstain", "clue:wenslow_notebook", "clue:byakhee_guard"}
        )

        hint = engine._build_stall_hint(
            level=1,
            player_id="p1",
            node_id="norfolk_arrival",
            location_id="conby_police",
            clue_exhausted=True,
        )

        self.assertIn("起居室扶手椅上的血迹", hint)
        self.assertIn("工作间", hint)
        self.assertNotIn("未完成的魂雕", hint)
        self.assertNotIn("十三具尸体", hint)

    def test_stall_hint_uses_world_actions_without_leaking_skill_or_pending_clue(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "mellgrove_infiltration"
        engine.session.current_location_id = "mellgrove_studio"
        engine.session.players["p1"].status.location_id = "mellgrove_studio"

        hint = engine._build_stall_hint(
            level=1,
            player_id="p1",
            node_id="mellgrove_infiltration",
            location_id="mellgrove_studio",
            clue_exhausted=False,
        )

        self.assertIn("说出", hint)
        self.assertIn("重新观察", hint)
        self.assertNotIn("克苏鲁神话", hint)
        self.assertNotIn("未完成的魂雕", hint)
        self.assertNotIn("灵魂的新身体", hint)

    def test_zero_mythos_check_can_reveal_non_success_gated_core_clue(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=SeqDice(d100_values=[50]))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "mellgrove_infiltration"
        engine.session.current_location_id = "mellgrove_studio"
        engine.session.players["p1"].status.location_id = "mellgrove_studio"

        message = engine.process_action(
            "p1",
            "从神秘学角度判断未完成雕塑上的血与黏土 [技能:克苏鲁神话]",
        )

        self.assertFalse(engine.get_last_action_telemetry()["check"]["success"])
        self.assertIn("spirit_sculpture", engine.session.discovered_clues)
        self.assertIn("未完成的魂雕", message)

    def test_failed_entry_check_rolls_back_physical_location(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=SeqDice(d100_values=[95]))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_location_id = "mellgrove_exterior"
        engine.session.current_node_id = "mellgrove_visit"
        engine.session.players["p1"].status.location_id = "mellgrove_exterior"

        message = engine.process_action("p1", "我破门进入林间小屋一层 [技能:侦查]")

        self.assertEqual(engine.session.current_location_id, "mellgrove_exterior")
        self.assertEqual(engine.session.players["p1"].status.location_id, "mellgrove_exterior")
        self.assertNotIn("mellgrove_entered", engine.session.flags)
        self.assertIn("只能留在原地", message)

    def test_northern_cottage_phrase_sets_location_known_flag(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_location_id = "conby_village"
        engine.session.current_node_id = "norfolk_arrival"
        engine.session.players["p1"].status.location_id = "conby_village"

        engine.process_action("p1", "我请求警长带路前往北方林间小屋")

        self.assertEqual(engine.session.current_location_id, "mellgrove_exterior")
        self.assertIn("mellgrove_location_known", engine.session.flags)
        self.assertEqual(engine.session.current_node_id, "mellgrove_visit")

    def test_escorting_npc_moves_with_explicit_player_travel(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_location_id = "conby_police"
        engine.session.current_node_id = "norfolk_arrival"
        engine.session.players["p1"].status.location_id = "conby_police"

        engine.process_action("p1", "我请求科莱布斯警长带路前往北方林间小屋")

        self.assertEqual(engine.session.current_location_id, "mellgrove_exterior")
        self.assertEqual(engine.session.npcs["calebs"].location_id, "mellgrove_exterior")
        self.assertIn("calebs", engine.get_last_action_telemetry()["movement_intent"]["escorted_npcs"])

    def test_cross_location_npc_presence_is_rejected_but_historical_reference_is_allowed(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(
            narrator=FactViolatingNarrator("科莱布斯警长站在你身旁，拍了拍你的肩膀。")
        )
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "mellgrove_visit"
        engine.session.current_location_id = "mellgrove_exterior"
        engine.session.players["p1"].status.location_id = "mellgrove_exterior"

        message = engine.process_action("p1", "我观察小屋外墙")

        self.assertNotIn("科莱布斯警长站在你身旁", message)
        self.assertIn(
            "unavailable_npc_present:calebs",
            engine.get_last_action_telemetry()["narrative_guard"]["reasons"],
        )

    def test_location_sync_to_cottage_applies_arrival_flags(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_location_id = "conby_village"
        engine.session.current_node_id = "norfolk_arrival"
        engine.session.players["p1"].status.location_id = "conby_village"

        engine.process_action("p1", "我去柯南比镇北方的林间小屋")

        self.assertEqual(engine.session.current_location_id, "mellgrove_exterior")
        self.assertEqual(engine.session.current_node_id, "mellgrove_visit")
        self.assertIn("mellgrove_location_known", engine.session.flags)

    def test_cottage_second_floor_natural_alias_moves_to_connected_location(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_location_id = "mellgrove_ground_floor"
        engine.session.current_node_id = "mellgrove_infiltration"
        engine.session.players["p1"].status.location_id = "mellgrove_ground_floor"
        engine.session.flags.add("mellgrove_entered")

        message = engine.process_action("p1", "走上走廊尽头的楼梯，进入二层区域展开调查")

        self.assertEqual(engine.session.current_location_id, "mellgrove_upper_floor")
        self.assertEqual(engine.session.current_node_id, "mellgrove_infiltration")
        self.assertIn("【KP】队伍移动到：林间小屋二层。", message)

    def test_blind_player_short_second_floor_phrase_moves_upstairs(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_location_id = "mellgrove_ground_floor"
        engine.session.current_node_id = "mellgrove_infiltration"
        engine.session.players["p1"].status.location_id = "mellgrove_ground_floor"
        engine.session.flags.add("mellgrove_entered")

        message = engine.process_action(
            "p1",
            "沿楼梯谨慎上到二层，手电筒低角度照明，观察二层走廊与工作间入口的状况",
        )

        self.assertEqual(engine.session.current_location_id, "mellgrove_upper_floor")
        self.assertIn("【KP】队伍移动到：林间小屋二层。", message)

    def test_r29_window_entry_phrase_reaches_cottage_interior(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=SeqDice(d100_values=[10]))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_location_id = "mellgrove_exterior"
        engine.session.current_node_id = "mellgrove_visit"
        engine.session.players["p1"].status.location_id = "mellgrove_exterior"
        engine.session.flags.add("mellgrove_location_known")

        message = engine.process_action(
            "p1",
            "我尝试推开或撞开小屋的一扇窗户，强行进入室内 [技能:斗殴]",
        )

        self.assertEqual(engine.session.current_location_id, "mellgrove_ground_floor")
        self.assertEqual(engine.session.current_node_id, "mellgrove_infiltration")
        self.assertIn("mellgrove_entered", engine.session.flags)
        self.assertIn("已经进入", message)

    def test_successful_entry_check_without_state_authority_stays_outside(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine(dice=SeqDice(d100_values=[10]))
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_location_id = "mellgrove_exterior"
        engine.session.current_node_id = "mellgrove_visit"
        engine.session.players["p1"].status.location_id = "mellgrove_exterior"

        message = engine.process_action("p1", "我撞开窗户并翻进屋内 [技能:斗殴]")

        self.assertEqual(engine.session.current_location_id, "mellgrove_exterior")
        self.assertNotIn("mellgrove_entered", engine.session.flags)
        self.assertNotIn("已经进入", message)
        self.assertIn("尚未确认你越过入口", message)

    def test_module_action_rule_once_suppresses_repeated_scene_message(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_location_id = "mellgrove_exterior"
        engine.session.current_node_id = "mellgrove_visit"
        engine.session.players["p1"].status.location_id = "mellgrove_exterior"

        first = engine.process_action("p1", "我敲门并等待屋内回应")
        second = engine.process_action("p1", "我再次敲门并等待屋内回应")

        self.assertIn("【门内动静】", first)
        self.assertNotIn("【门内动静】", second)

    def test_unknown_explicit_destination_gets_diegetic_result(self) -> None:
        engine = self._build_engine()
        message = engine.process_action("p1", "[前往:月亮背面的密室]")

        self.assertNotIn("地点不存在", message)
        self.assertNotIn("移动失败", message)
        self.assertIn("当前记录不足以定位具体入口", message)
        self.assertEqual(engine.session.current_location_id, "manor_gate")

    def test_returning_to_current_location_is_local_repositioning(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.process_action("p1", "我前往赫特公馆")

        message = engine.process_action("p1", "我再次回到巴恩斯公寓门外聆听")

        self.assertIn("你仍在巴恩斯公寓", message)
        self.assertNotIn("没有可执行的通路", message)
        self.assertEqual(engine.session.current_node_id, "barnes_investigation")

    def test_player_check_uses_chinese_result_label(self) -> None:
        engine = self._build_engine(d100=[50])

        message = engine.process_action("p1", "我调查铁门 [技能:侦查]")

        self.assertIn("结果=普通成功", message)
        self.assertNotIn("regular_success", message)

    def test_delegated_action_does_not_move_player(self) -> None:
        engine = self._build_engine()
        before_location = engine.session.current_location_id

        engine.process_action("p1", "请邻居代为前往主宅报警，随后我调查铁门")

        self.assertEqual(engine.session.current_location_id, before_location)

    def test_asking_about_another_characters_travel_does_not_move_player(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_node_id = "investigation_continues"
        engine.session.current_location_id = "london_archive"
        engine.session.players["p1"].status.location_id = "london_archive"

        engine.process_action("p1", "我询问巴恩斯失踪前是否准备前往诺福克")

        self.assertEqual(engine.session.current_node_id, "investigation_continues")
        self.assertEqual(engine.session.current_location_id, "london_archive")

    def test_referential_destination_uses_previously_named_address(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))

        engine.process_action("p1", "我确认赫特公馆的位置，随后前往该地址")

        self.assertEqual(engine.session.current_location_id, "barnes_apartment")

    def test_omitted_destination_reuses_recent_named_address(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))

        engine.process_action("p1", "我询问赫特公馆的具体地址，并准备动身前往调查")

        self.assertEqual(engine.session.current_location_id, "barnes_apartment")

    def test_local_walk_to_door_does_not_cross_map(self) -> None:
        engine = self._build_engine()

        engine.process_action("p1", "我走到门边，贴近门缝听里面的声音")

        self.assertEqual(engine.session.current_location_id, "manor_gate")
        self.assertIsNone(engine.get_last_action_telemetry()["check"]["skill"])

    def test_module_constraint_activates_only_from_module_continuity_key(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))

        before = engine._continuity_guard_reasons("未完成的魂雕仍然矗立在房间中央。", "p1")
        engine.session.continuity_facts["spirit_sculpture"] = "魂雕已经被摧毁。"
        after = engine._continuity_guard_reasons("未完成的魂雕仍然矗立在房间中央。", "p1")

        self.assertNotIn("module_constraint:spirit_sculpture_destroyed", before)
        self.assertIn("module_constraint:spirit_sculpture_destroyed", after)

    def test_module_canonical_facts_and_character_gender_are_guarded(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))

        reasons = engine._continuity_guard_reasons(
            "当前日期是1922年11月，阁楼里有四具尸体。林舟说她会继续调查。",
            "p1",
        )

        self.assertIn("canonical_month_conflict:11", reasons)
        self.assertIn("canonical_count_conflict:4", reasons)
        self.assertIn("player_gender_conflict", reasons)

    def test_gender_guard_does_not_confuse_female_npc_with_male_player(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))

        reasons = engine._continuity_guard_reasons(
            "斯科特夫人放下账册。她听完林舟的问题后，明确表示自己不知道更多细节。",
            "p1",
        )

        self.assertNotIn("player_gender_conflict", reasons)

    def test_historical_month_reference_is_not_current_date_conflict(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))

        reasons = engine._continuity_guard_reasons("招聘剪报发布于三个月前的七月。", "p1")

        self.assertNotIn("canonical_month_conflict:7", reasons)

    def test_continuity_facts_persist_after_save_load(self) -> None:
        engine = self._build_engine()
        engine.session.continuity_facts["test_event"] = "一项已经发生且不可撤销的事件。"
        with tempfile.TemporaryDirectory() as tmp:
            save_path = Path(tmp) / "continuity_session.json"
            engine.save_session(str(save_path))
            restored = self._build_engine()
            restored.load_session(str(save_path))

        self.assertEqual(
            restored.session.continuity_facts["test_event"],
            "一项已经发生且不可撤销的事件。",
        )

    def test_hint_can_be_disabled(self) -> None:
        engine = self._build_engine()
        engine.set_hint_enabled(False)
        for _ in range(12):
            message = engine.process_action("p1", "我在原地跳舞")
        self.assertNotIn("线索提醒", message)
        self.assertEqual(engine.session.stall_rounds.get("p1"), 12)

    def test_fail_forward_after_twelve_stalled_turns(self) -> None:
        engine = self._build_engine()
        engine.module.clues["ambient_opportunity"] = ClueDefinition(
            clue_id="ambient_opportunity",
            title="风中显露的痕迹",
            description="风吹开遮挡后，入口附近显出一道原本被落叶盖住的痕迹。",
            keywords=["痕迹"],
            node_id="intro_arrival",
            location_id="manor_gate",
        )
        for _ in range(12):
            message = engine.process_action("p1", "我在原地发呆")
        self.assertIn("意外发现", message)
        self.assertIn("ambient_opportunity", engine.session.discovered_clues)

    def test_fail_forward_does_not_bypass_skill_or_success_gate(self) -> None:
        root = Path(__file__).resolve().parents[1]
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(root / "samples" / "mad_art_1922_module.json"))
        engine.add_player(load_character_card(root / "samples" / "investigator_linzhou.json", player_id="p1"))
        engine.session.current_location_id = "mellgrove_exterior"
        engine.session.current_node_id = "mellgrove_visit"
        engine.session.players["p1"].status.location_id = "mellgrove_exterior"

        for _ in range(12):
            message = engine.process_action("p1", "我在门外等待")

        self.assertNotIn("意外发现", message)
        self.assertNotIn("wenslow_lie", engine.session.discovered_clues)

    def test_hint_state_persists_after_save_load(self) -> None:
        engine = self._build_engine()
        engine.set_hint_enabled(False)
        engine.process_action("p1", "我在原地看天花板")
        with tempfile.TemporaryDirectory() as tmp:
            save_path = Path(tmp) / "guidance_session.json"
            engine.save_session(str(save_path))
            restored = self._build_engine()
            restored.load_session(str(save_path))

        self.assertFalse(restored.get_hint_enabled())
        self.assertEqual(restored.session.stall_rounds.get("p1"), 1)


if __name__ == "__main__":
    unittest.main()
