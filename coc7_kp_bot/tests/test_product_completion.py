from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from coc7_kp_bot.chatbot import GroupChatCoC7Bot
from coc7_kp_bot.ai_kp import KPPromptBuilder, RuleBasedNarrator, record_to_context
from coc7_kp_bot.dice import DiceRoller
from coc7_kp_bot.engine import CoC7GameEngine
from coc7_kp_bot.group_runtime import MultiGroupRuntime
from coc7_kp_bot.module_loader import module_quality_report
from coc7_kp_bot.rulebook_ingest import RuleChunk, RuleKnowledgeBase


class FixedDice(DiceRoller):
    def d100(self) -> int:
        return 20

    def d10(self) -> int:
        return 2


class DirectedNarrator(RuleBasedNarrator):
    def __init__(self) -> None:
        self.director_context = None

    def select_transition(self, ctx, candidates):
        self.director_context = ctx
        return candidates[0]["target_node_id"] if candidates else None


class ProductCompletionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(__file__).resolve().parents[1]
        self.module_path = self.root / "samples" / "haunted_manor_module.json"
        self.card_path = self.root / "samples" / "investigator_linzhou.json"

    def _engine(self) -> CoC7GameEngine:
        engine = CoC7GameEngine(dice=FixedDice())
        engine.load_module_from_file(str(self.module_path))
        from coc7_kp_bot.module_loader import load_character_card

        engine.add_player(load_character_card(self.card_path, player_id="u1"))
        return engine

    def test_natural_language_action_is_normalized_without_leaving_module(self) -> None:
        engine = self._engine()
        response = engine.process_action("u1", "我仔细看看铁门上的血迹")
        self.assertIn("KP", response)
        self.assertIsNone(engine.get_last_action_telemetry()["check"]["skill"])
        self.assertNotIn("gate_blood_trace", engine.session.discovered_clues)
        self.assertEqual(engine.session.current_node_id, "intro_arrival")

        engine.process_action("u1", "我仔细看看铁门上的血迹 [技能:侦查]")
        self.assertIn("gate_blood_trace", engine.session.discovered_clues)
        self.assertEqual(engine.session.current_node_id, "intro_arrival")

    def test_initial_briefing_anchors_scene_and_present_npcs(self) -> None:
        engine = self._engine()

        briefing = engine.build_initial_briefing()

        self.assertIn("【当前场景】庄园铁门", briefing)
        self.assertIn("【在场人物】", briefing)
        self.assertIn("【已知线索】", briefing)

    def test_kp_prompt_contains_only_npcs_in_current_scene(self) -> None:
        module_path = self.root / "samples" / "mad_art_1922_module.json"
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(module_path))
        from coc7_kp_bot.module_loader import load_character_card

        card = load_character_card(self.card_path, player_id="u1")
        engine.add_player(card)
        node = engine.module.story_nodes[engine.session.current_node_id]
        ctx = record_to_context(
            module=engine.module,
            session=engine.session,
            node=node,
            action_text="我询问委托人",
            player_name=card.investigator_name,
            player_id="u1",
            check_summary="未触发技能检定",
        )

        prompt = KPPromptBuilder().build_user_prompt(ctx)

        self.assertIn("伊丽莎白布什", prompt)
        self.assertIn("Allowed conversation facts", prompt)
        self.assertNotIn("狄更斯夫人", prompt)
        self.assertNotIn("帕特里克温斯罗", prompt)

    def test_kp_prompt_respects_npc_day_availability(self) -> None:
        module_path = self.root / "samples" / "mad_art_1922_module.json"
        engine = CoC7GameEngine()
        engine.load_module_from_file(str(module_path))
        from coc7_kp_bot.module_loader import load_character_card

        card = load_character_card(self.card_path, player_id="u1")
        engine.add_player(card)
        engine.session.current_node_id = "alan_jones_visit"
        engine.session.current_location_id = "alan_jones_office"
        card.status.location_id = "alan_jones_office"
        node = engine.module.story_nodes["alan_jones_visit"]

        def prompt_for_current_day() -> str:
            ctx = record_to_context(
                module=engine.module,
                session=engine.session,
                node=node,
                action_text="我询问办公室里的人",
                player_name=card.investigator_name,
                player_id="u1",
                check_summary="未触发技能检定",
            )
            return KPPromptBuilder().build_user_prompt(ctx)

        day_one_prompt = prompt_for_current_day()
        self.assertIn("琼斯的秘书", day_one_prompt)
        self.assertNotIn("艾伦琼斯 status=", day_one_prompt)

        engine.next_day()
        engine.next_day()
        day_three_prompt = prompt_for_current_day()
        self.assertIn("艾伦琼斯 status=", day_three_prompt)

    def test_explicit_move_does_not_get_overwritten_by_mismatched_node_location(self) -> None:
        module_path = self.root / "samples" / "mad_art_1922_module.json"
        engine = CoC7GameEngine(dice=FixedDice())
        engine.load_module_from_file(str(module_path))
        from coc7_kp_bot.module_loader import load_character_card

        engine.add_player(load_character_card(self.card_path, player_id="u1"))
        engine.process_action("u1", "我前往巴恩斯公寓")

        self.assertEqual(engine.session.current_location_id, "barnes_apartment")
        self.assertEqual(engine.session.current_node_id, "barnes_investigation")

    def test_mad_art_opening_routes_keep_scene_and_clues_aligned(self) -> None:
        module_path = self.root / "samples" / "mad_art_1922_module.json"
        engine = CoC7GameEngine(dice=FixedDice())
        engine.load_module_from_file(str(module_path))
        from coc7_kp_bot.module_loader import load_character_card

        engine.add_player(load_character_card(self.card_path, player_id="u1"))
        self.assertIn("bush_commission", engine.session.discovered_clues)

        engine.process_action("u1", "我前往巴恩斯公寓")
        self.assertEqual(engine.session.current_node_id, "barnes_investigation")

        engine.process_action("u1", "我向狄更斯夫人询问巴恩斯的近况并说明来意")
        engine.process_action("u1", "请狄更斯夫人协助打开巴恩斯的公寓房门")
        self.assertIn("access:barnes_apartment", engine.session.flags)

        engine.process_action("u1", "我调查桌上的文件 [技能:侦查]")
        self.assertIn("barnes_files", engine.session.discovered_clues)

        engine.process_action("u1", "我离开公寓，前往温斯罗住所")
        self.assertEqual(engine.session.current_location_id, "wenslow_london_house")
        self.assertEqual(engine.session.current_node_id, "wenslow_london_house")

    def test_mad_art_opening_can_route_to_alan_jones_office(self) -> None:
        module_path = self.root / "samples" / "mad_art_1922_module.json"
        engine = CoC7GameEngine(dice=FixedDice())
        engine.load_module_from_file(str(module_path))
        from coc7_kp_bot.module_loader import load_character_card

        engine.add_player(load_character_card(self.card_path, player_id="u1"))
        engine.process_action("u1", "我前往艾伦琼斯办公室")

        self.assertEqual(engine.session.current_location_id, "alan_jones_office")
        self.assertEqual(engine.session.current_node_id, "alan_jones_visit")

    def test_common_location_alias_resolves_to_module_location(self) -> None:
        module_path = self.root / "samples" / "mad_art_1922_module.json"
        engine = CoC7GameEngine(dice=FixedDice())
        engine.load_module_from_file(str(module_path))
        from coc7_kp_bot.module_loader import load_character_card

        engine.add_player(load_character_card(self.card_path, player_id="u1"))
        engine.process_action("u1", "我前往巴恩斯公寓")
        engine.process_action("u1", "我前往温斯罗在伦敦的住所")

        self.assertEqual(engine.session.current_location_id, "wenslow_london_house")
        self.assertEqual(engine._resolve_location_id("林间小屋二层"), "mellgrove_upper_floor")

    def test_scene_node_syncs_when_travel_reaches_a_mapped_location(self) -> None:
        module_path = self.root / "samples" / "mad_art_1922_module.json"
        engine = CoC7GameEngine(dice=FixedDice())
        engine.load_module_from_file(str(module_path))
        from coc7_kp_bot.module_loader import load_character_card

        engine.add_player(load_character_card(self.card_path, player_id="u1"))
        engine._sync_story_node_to_location("mellgrove_exterior")

        self.assertEqual(engine.session.current_node_id, "mellgrove_visit")

    def test_location_sync_applies_transition_side_effects(self) -> None:
        module_path = self.root / "samples" / "mad_art_1922_module.json"
        engine = CoC7GameEngine(dice=FixedDice())
        engine.load_module_from_file(str(module_path))
        from coc7_kp_bot.module_loader import load_character_card

        engine.add_player(load_character_card(self.card_path, player_id="u1"))
        engine.process_action("u1", "我先去巴恩斯公寓")
        engine.process_action("u1", "我去艾伦·琼斯的办公室")

        self.assertEqual(engine.session.current_node_id, "alan_jones_visit")
        self.assertIn("jones_route_started", engine.session.flags)
        self.assertTrue(engine.get_last_action_telemetry()["transition"]["location_sync"])

        engine.process_action("u1", "我离开办公室前往温斯罗住所")
        self.assertEqual(engine.session.current_node_id, "wenslow_london_house")
        self.assertEqual(engine.session.current_location_id, "wenslow_london_house")

    def test_move_target_allows_descriptive_words_inside_known_address(self) -> None:
        module_path = self.root / "samples" / "mad_art_1922_module.json"
        engine = CoC7GameEngine(dice=FixedDice())
        engine.load_module_from_file(str(module_path))
        from coc7_kp_bot.module_loader import load_character_card

        engine.add_player(load_character_card(self.card_path, player_id="u1"))

        target = engine._extract_move_target("我离开办公室前往温斯罗在剪报中提到的伦敦住所进行实地查访")

        self.assertEqual(target, "温斯罗在伦敦的住所")

    def test_location_mentioned_after_new_clause_is_not_a_move_target(self) -> None:
        module_path = self.root / "samples" / "mad_art_1922_module.json"
        engine = CoC7GameEngine(dice=FixedDice())
        engine.load_module_from_file(str(module_path))

        target = engine._extract_move_target("我进入办事处室内，寻找职员核实林间小屋的地理位置信息")

        self.assertIsNone(target)

    def test_move_target_recognizes_natural_departure_verbs(self) -> None:
        module_path = self.root / "samples" / "mad_art_1922_module.json"
        engine = CoC7GameEngine(dice=FixedDice())
        engine.load_module_from_file(str(module_path))

        self.assertEqual(engine._extract_move_target("沿北侧道路向林间小屋进发"), "林间小屋")
        self.assertEqual(engine._extract_move_target("动身前往柯南比森林"), "柯南比森林")

    def test_composite_route_anchor_prefers_final_destination(self) -> None:
        module_path = self.root / "samples" / "mad_art_1922_module.json"
        engine = CoC7GameEngine(dice=FixedDice())
        engine.load_module_from_file(str(module_path))

        target = engine._extract_move_target("步行前往柯南比镇北方一英里外的林间小屋")

        self.assertEqual(engine._resolve_location_id(target), "mellgrove_exterior")

    def test_passing_through_archive_does_not_grant_truck_tracking_flag(self) -> None:
        module_path = self.root / "samples" / "mad_art_1922_module.json"
        engine = CoC7GameEngine(dice=FixedDice())
        engine.load_module_from_file(str(module_path))
        from coc7_kp_bot.module_loader import load_character_card

        engine.add_player(load_character_card(self.card_path, player_id="u1"))
        engine.process_action("u1", "我去温斯罗在伦敦的住所")
        engine.process_action("u1", "我根据照片前往柯南比火车站")

        self.assertEqual(engine.session.current_location_id, "london_archive")
        self.assertEqual(engine.session.current_node_id, "investigation_continues")
        self.assertNotIn("truck_lead", engine.session.flags)
        self.assertNotIn("truck_plate", engine.session.discovered_clues)

    def test_free_form_action_is_recorded_without_allowlist_rejection(self) -> None:
        engine = self._engine()
        response = engine.process_action("u1", "我在铁门前即兴朗诵一首悼诗")
        self.assertIn("KP", response)
        self.assertNotIn("不在当前情节节点可执行范围内", response)
        self.assertEqual(len(engine.session.history), 1)

    def test_ai_director_can_advance_only_to_legal_milestone_with_rule_context(self) -> None:
        narrator = DirectedNarrator()
        engine = CoC7GameEngine(narrator=narrator, dice=FixedDice())
        engine.load_module_from_file(str(self.module_path))
        from coc7_kp_bot.module_loader import load_character_card

        engine.add_player(load_character_card(self.card_path, player_id="u1"))
        engine.set_rule_kb(
            RuleKnowledgeBase(
                source_path="test",
                chunks=[RuleChunk("rule_test", "说服检定", "说服检定以 d100 与技能值比较，成功会带来叙事后果。", ["skill_check"])],
            )
        )

        response = engine.process_action("u1", "我伪造一封紧急来信，请管家带我进屋 [技能:说服]")

        self.assertNotIn("情节推进", response)
        self.assertIn("情节推进", engine.get_last_action_telemetry()["transition"]["ai_transition"])
        self.assertEqual(engine.session.current_node_id, "library_search")
        self.assertIsNotNone(narrator.director_context)
        self.assertTrue(narrator.director_context.rule_context)

    def test_ai_directed_location_change_has_player_visible_move_marker(self) -> None:
        narrator = DirectedNarrator()
        engine = CoC7GameEngine(narrator=narrator, dice=FixedDice())
        engine.load_module_from_file(str(self.root / "samples" / "mad_art_1922_module.json"))
        from coc7_kp_bot.module_loader import load_character_card

        engine.add_player(load_character_card(self.card_path, player_id="u1"))
        engine.session.current_node_id = "mellgrove_visit"
        engine.session.current_location_id = "mellgrove_exterior"
        engine.session.players["u1"].status.location_id = "mellgrove_exterior"
        engine.session.flags.add("mellgrove_location_known")

        response = engine.process_action(
            "u1",
            "检查侧窗并尝试从侧窗潜入 [技能:潜行]",
        )

        self.assertEqual(engine.session.current_node_id, "mellgrove_infiltration")
        self.assertEqual(engine.session.current_location_id, "mellgrove_ground_floor")
        self.assertIn("【KP】队伍移动到：林间小屋一层。", response)

    def test_ai_director_skips_ordinary_non_milestone_action(self) -> None:
        narrator = DirectedNarrator()
        engine = CoC7GameEngine(narrator=narrator, dice=FixedDice())
        engine.load_module_from_file(str(self.module_path))
        from coc7_kp_bot.module_loader import load_character_card

        engine.add_player(load_character_card(self.card_path, player_id="u1"))

        engine.process_action("u1", "我在铁门前整理衣袖并向管家问好")

        self.assertIsNone(narrator.director_context)
        self.assertEqual(engine.session.current_node_id, "intro_arrival")

    def test_ai_director_cannot_teleport_player_for_non_travel_action(self) -> None:
        narrator = DirectedNarrator()
        engine = CoC7GameEngine(narrator=narrator, dice=FixedDice())
        module_path = self.root / "samples" / "mad_art_1922_module.json"
        engine.load_module_from_file(str(module_path))
        from coc7_kp_bot.module_loader import load_character_card

        engine.add_player(load_character_card(self.card_path, player_id="u1"))
        engine.session.current_node_id = "barnes_investigation"
        engine.session.current_location_id = "barnes_apartment"
        engine.session.players["u1"].status.location_id = "barnes_apartment"

        engine.process_action("u1", "我留在房间里整理桌上的剪报和时刻表 [技能:图书馆使用]")

        self.assertEqual(engine.session.current_node_id, "barnes_investigation")
        self.assertEqual(engine.session.current_location_id, "barnes_apartment")
        self.assertEqual(engine.get_last_action_telemetry()["transition"]["ai_transition"], "")

    def test_ai_director_cannot_turn_local_room_entry_into_remote_travel(self) -> None:
        narrator = DirectedNarrator()
        engine = CoC7GameEngine(narrator=narrator, dice=FixedDice())
        module_path = self.root / "samples" / "mad_art_1922_module.json"
        engine.load_module_from_file(str(module_path))
        from coc7_kp_bot.module_loader import load_character_card

        engine.add_player(load_character_card(self.card_path, player_id="u1"))
        engine.session.current_node_id = "barnes_investigation"
        engine.session.current_location_id = "barnes_apartment"
        engine.session.players["u1"].status.location_id = "barnes_apartment"

        engine.process_action("u1", "我跟着房东进入巴恩斯的房间 [技能:侦查]")

        self.assertEqual(engine.session.current_node_id, "barnes_investigation")
        self.assertEqual(engine.session.current_location_id, "barnes_apartment")
        self.assertEqual(engine.get_last_action_telemetry()["transition"]["ai_transition"], "")

    def test_leaving_barnes_apartment_honors_the_named_archive_destination(self) -> None:
        engine = CoC7GameEngine(dice=FixedDice())
        module_path = self.root / "samples" / "mad_art_1922_module.json"
        engine.load_module_from_file(str(module_path))
        from coc7_kp_bot.module_loader import load_character_card

        engine.add_player(load_character_card(self.card_path, player_id="u1"))
        engine.session.current_node_id = "barnes_investigation"
        engine.session.current_location_id = "barnes_apartment"
        engine.session.players["u1"].status.location_id = "barnes_apartment"

        engine.process_action("u1", "我离开公寓，前往公开档案馆查资料")

        self.assertEqual(engine.session.current_node_id, "investigation_continues")
        self.assertEqual(engine.session.current_location_id, "london_archive")

    def test_following_a_vehicle_is_player_authored_travel_intent(self) -> None:
        self.assertTrue(CoC7GameEngine._action_allows_remote_milestone("我坐车尾随那辆货车"))
        self.assertTrue(CoC7GameEngine._action_allows_remote_milestone("货车出发后保持距离跟上"))
        self.assertFalse(CoC7GameEngine._action_allows_remote_milestone("我留在房间整理时刻表"))
        self.assertFalse(CoC7GameEngine._action_allows_remote_milestone("我判断巴恩斯是主动外出还是突然离开"))
        self.assertFalse(CoC7GameEngine._action_allows_remote_milestone("我绕屋查看并寻找可以进入的途径"))

    def test_transition_location_change_is_narrated_as_real_movement(self) -> None:
        engine = CoC7GameEngine(dice=FixedDice())
        module_path = self.root / "samples" / "mad_art_1922_module.json"
        engine.load_module_from_file(str(module_path))
        from coc7_kp_bot.module_loader import load_character_card

        engine.add_player(load_character_card(self.card_path, player_id="u1"))
        engine.session.current_node_id = "wenslow_london_house"
        engine.session.current_location_id = "wenslow_london_house"
        engine.session.players["u1"].status.location_id = "wenslow_london_house"

        response = engine.process_action("u1", "我沿街跟随那辆货车")

        self.assertEqual(engine.session.current_node_id, "investigation_continues")
        self.assertEqual(engine.session.current_location_id, "london_archive")
        self.assertIn("抵达伦敦档案馆与车站", response)
        self.assertNotIn("现场暂时没有给出明确回应", response)

    def test_module_clue_accepts_declared_alternative_skill(self) -> None:
        engine = CoC7GameEngine(dice=FixedDice())
        module_path = self.root / "samples" / "mad_art_1922_module.json"
        engine.load_module_from_file(str(module_path))
        from coc7_kp_bot.module_loader import load_character_card

        engine.add_player(load_character_card(self.card_path, player_id="u1"))
        engine.session.current_node_id = "barnes_investigation"
        engine.session.current_location_id = "barnes_apartment"
        engine.session.players["u1"].status.location_id = "barnes_apartment"
        engine.session.flags.add("access:barnes_apartment")

        engine.process_action("u1", "我整理桌上的剪报与文件 [技能:图书馆使用]")

        self.assertIn("barnes_files", engine.session.discovered_clues)

    def test_report_exports_json_and_markdown(self) -> None:
        engine = self._engine()
        engine.process_action("u1", "调查铁门 [技能:侦查]")
        with tempfile.TemporaryDirectory() as tmp:
            json_path = Path(tmp) / "report.json"
            markdown_path = Path(tmp) / "report.md"
            engine.export_session_report(str(json_path), "json")
            engine.export_session_report(str(markdown_path), "markdown")
            payload = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["module"]["id"], "coc7_haunted_manor")
            self.assertEqual(len(payload["actions"]), 1)
            self.assertIn("跑团战报", markdown_path.read_text(encoding="utf-8"))

    def test_quality_gate_reports_duplicate_ids_as_blocking_error(self) -> None:
        source = json.loads(self.module_path.read_text(encoding="utf-8-sig"))
        source["locations"].append(dict(source["locations"][0]))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad_module.json"
            path.write_text(json.dumps(source, ensure_ascii=False), encoding="utf-8")
            report = module_quality_report(path)
        self.assertFalse(report["ok"])
        self.assertTrue(any("duplicate location_id" in item for item in report["errors"]))

    def test_group_permissions_and_card_ownership(self) -> None:
        runtime = MultiGroupRuntime(bot_factory=lambda: GroupChatCoC7Bot(engine=CoC7GameEngine(dice=FixedDice())))
        runtime.handle_group_message("g1", "owner", f"/module load {self.module_path}")
        self.assertIn("owner", runtime.get_group_admins("g1"))
        denied = runtime.handle_group_message("g1", "guest", "/gm doom 6")
        self.assertIn("权限不足", denied)
        denied = runtime.handle_group_message("g1", "guest", "/player create someone_else 冒名者")
        self.assertIn("权限不足", denied)
        allowed = runtime.handle_group_message("g1", "guest", "/player create guest 调查员")
        self.assertIn("已创建角色", allowed)

    def test_fail_forward_can_be_disabled(self) -> None:
        engine = self._engine()
        engine.set_fail_forward_enabled(False)
        response = ""
        for _ in range(7):
            response = engine.process_action("u1", "我在原地发呆")
        self.assertNotIn("【保底推进】", response)


if __name__ == "__main__":
    unittest.main()
