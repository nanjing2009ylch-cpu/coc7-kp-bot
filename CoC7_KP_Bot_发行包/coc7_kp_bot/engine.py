from __future__ import annotations

import copy
import datetime as dt
import json
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .ai_kp import BaseKPNarrator, RuleBasedNarrator, record_to_context
from .dice import DiceRoller, evaluate_coc7_check
from .models import (
    ActionRecord,
    AdventureModule,
    CharacterStatus,
    CoC7Attributes,
    InvestigatorCard,
    NPCProfile,
    SessionState,
    StoryNode,
)
from .module_loader import load_module
from .rulebook_ingest import RuleKnowledgeBase


class EngineError(RuntimeError):
    pass


class CoC7GameEngine:
    def __init__(self, narrator: Optional[BaseKPNarrator] = None, dice: Optional[DiceRoller] = None) -> None:
        self.module: Optional[AdventureModule] = None
        self.session: Optional[SessionState] = None
        self.module_path: Optional[str] = None
        self.rule_kb: Optional[RuleKnowledgeBase] = None
        self.narrator = narrator or RuleBasedNarrator()
        self.dice = dice or DiceRoller()
        # Diagnostics are intentionally kept outside player-facing narration.
        self.last_action_telemetry: Dict = {}

    # -----------------------------
    # Lifecycle and state
    # -----------------------------
    def load_module_from_file(self, path: str) -> AdventureModule:
        module = load_module(path)
        start_node = module.story_nodes[module.start_node_id]
        doom_config = self._doom_config_for_module(module)
        self.module = module
        self.module_path = str(Path(path))
        self.session = SessionState(
            module_id=module.module_id,
            current_node_id=module.start_node_id,
            current_location_id=start_node.location_id,
            npcs=copy.deepcopy(module.npcs),
            discovered_clues=set(module.initial_clue_ids),
            flags={f"clue:{clue_id}" for clue_id in module.initial_clue_ids},
            doom_max=int(doom_config.get("max", 0)) if doom_config else 0,
        )
        return module

    @staticmethod
    def _doom_config_for_module(module: AdventureModule) -> Dict[str, object]:
        raw = module.optional_mechanics.get("doom_clock")
        if not isinstance(raw, dict) or not bool(raw.get("enabled", True)):
            return {}
        return raw

    def is_doom_clock_enabled(self) -> bool:
        return self.module is not None and bool(self._doom_config_for_module(self.module))

    def add_player(self, card: InvestigatorCard) -> None:
        self._require_ready()
        card.validate()
        assert self.session is not None
        assert self.module is not None

        if card.status.location_id not in self.module.locations:
            card.status.location_id = self.session.current_location_id
        self.session.players[card.player_id] = card
        self.session.skill_growth_marks.setdefault(card.player_id, [])
        self.session.san_loss_today.setdefault(card.player_id, 0)
        self.session.san_day_start.setdefault(card.player_id, card.status.san)
        self.session.stall_rounds.setdefault(card.player_id, 0)
        self.session.same_location_rounds.setdefault(card.player_id, 1)
        self.session.last_location_by_player.setdefault(card.player_id, card.status.location_id)
        self.session.last_failed_skill.setdefault(card.player_id, "")
        self.session.same_skill_fail_streak.setdefault(card.player_id, 0)
        self.session.hint_trigger_count.setdefault(card.player_id, 0)
        self.session.doom_delta_window.setdefault(card.player_id, [])

    def get_state_snapshot(self) -> Dict:
        self._require_ready()
        assert self.session is not None
        assert self.module is not None

        node = self.module.story_nodes[self.session.current_node_id]
        payload = self.session.to_dict()
        payload["node_title"] = node.title
        payload["node_summary"] = node.summary
        payload["module_title"] = self.module.title
        payload["module_path"] = self.module_path
        payload["rule_chunks"] = len(self.rule_kb.chunks) if self.rule_kb is not None else 0
        payload["doom_enabled"] = self.is_doom_clock_enabled()
        return payload

    def get_last_action_telemetry(self) -> Dict:
        """Return a copy of the most recent GM-only action diagnostics."""
        return copy.deepcopy(self.last_action_telemetry)

    def build_initial_briefing(self) -> str:
        """Render only facts explicitly marked as known at session start."""
        self._require_ready()
        assert self.module is not None
        assert self.session is not None

        location = self.module.locations[self.session.current_location_id]
        nearby_npcs = [
            npc.public_label or npc.name
            for npc in self.session.npcs.values()
            if npc.location_id == location.location_id
            and npc.is_present(self.session.day_count, self.session.flags)
        ]
        lines = [
            "【开场简报】",
            f"【当前场景】{location.name}：{location.description}",
            f"【在场人物】{'、'.join(nearby_npcs) if nearby_npcs else '当前没有明确在场人物'}",
            "【已知线索】",
        ]
        for clue_id in self.module.initial_clue_ids:
            clue = self.module.clues.get(clue_id)
            if clue is not None:
                lines.append(f"- {clue.title}: {clue.public_description}")
        if len(lines) == 4:
            lines.append("- 当前模组没有预设的开场线索。")
        return "\n".join(lines)

    def set_rule_kb(self, kb: Optional[RuleKnowledgeBase]) -> None:
        self.rule_kb = kb

    def set_hint_enabled(self, enabled: bool) -> None:
        self._require_ready()
        assert self.session is not None
        self.session.hint_enabled = bool(enabled)

    def set_fail_forward_enabled(self, enabled: bool) -> None:
        self._require_ready()
        assert self.session is not None
        self.session.fail_forward_enabled = bool(enabled)

    def get_fail_forward_enabled(self) -> bool:
        self._require_ready()
        assert self.session is not None
        return bool(self.session.fail_forward_enabled)

    def get_hint_enabled(self) -> bool:
        self._require_ready()
        assert self.session is not None
        return bool(self.session.hint_enabled)

    def get_growth_marks(self, player_id: str) -> List[str]:
        self._require_ready()
        assert self.session is not None
        if player_id not in self.session.players:
            raise EngineError(f"unknown player_id: {player_id}")
        return list(self.session.skill_growth_marks.get(player_id, []))

    def next_day(self) -> str:
        self._require_ready()
        assert self.session is not None

        self.session.day_count += 1
        for player_id, player in self.session.players.items():
            self.session.san_loss_today[player_id] = 0
            self.session.san_day_start[player_id] = player.status.san
            self.session.stall_rounds[player_id] = 0
            self.session.same_skill_fail_streak[player_id] = 0
            self.session.last_failed_skill[player_id] = ""
            self.session.hint_trigger_count[player_id] = 0
            self.session.doom_delta_window[player_id] = []
        return f"已进入第 {self.session.day_count} 天，日理智损失已重置。"

    def build_risk_report(self, player_id: str) -> str:
        self._require_ready()
        assert self.session is not None
        if player_id not in self.session.players:
            raise EngineError(f"unknown player_id: {player_id}")

        player = self.session.players[player_id]
        san_loss_today = self.session.san_loss_today.get(player_id, 0)
        stall_rounds = self.session.stall_rounds.get(player_id, 0)

        risk_items: List[str] = []
        if player.status.hp <= 2:
            risk_items.append("HP极低，可能濒死")
        if player.status.san <= 15:
            risk_items.append("SAN危险区，建议立刻撤离刺激源")
        if san_loss_today >= 5:
            risk_items.append("今日SAN损失过高，已触发/接近不定性疯狂")
        if stall_rounds >= 3:
            risk_items.append("推进停滞，建议切换地点/技能")
        if self.is_doom_clock_enabled() and self.session.doom_clock >= max(3, self.session.doom_max - 2):
            risk_items.append("灾厄时钟接近临界")
        if not risk_items:
            risk_items.append("暂无高风险项")

        doom_line = (
            f"- Doom: {self.session.doom_clock}/{self.session.doom_max}\n"
            if self.is_doom_clock_enabled()
            else ""
        )
        return (
            f"【风险诊断】{player.investigator_name}\n"
            f"- 当前天数: 第{self.session.day_count}天\n"
            f"- HP: {player.status.hp}\n"
            f"- SAN: {player.status.san}\n"
            f"- 今日SAN损失: {san_loss_today}\n"
            f"- 停滞回合: {stall_rounds}\n"
            f"{doom_line}"
            f"- 提示系统: {'开启' if self.session.hint_enabled else '关闭'}\n"
            f"- 成长标记: {self.session.skill_growth_marks.get(player_id, [])}\n"
            f"- 风险项: {risk_items}"
        )

    def run_skill_improvement(self, player_id: str) -> str:
        self._require_ready()
        assert self.session is not None

        if player_id not in self.session.players:
            raise EngineError(f"unknown player_id: {player_id}")

        player = self.session.players[player_id]
        marks = list(self.session.skill_growth_marks.get(player_id, []))
        if not marks:
            return f"【成长检定】{player.investigator_name}当前没有可成长技能。"

        lines = [f"【成长检定】{player.investigator_name}"]
        for skill_name in sorted(set(marks)):
            if skill_name not in player.skills:
                lines.append(f"- {skill_name}: 角色卡中不存在，跳过")
                continue

            current_value = player.skills[skill_name]
            roll = self.dice.d100()
            if roll > current_value or roll == 100:
                increase = self.dice.d10() + 1
                new_value = min(99, current_value + increase)
                delta = new_value - current_value
                player.skills[skill_name] = new_value
                lines.append(
                    f"- {skill_name}: 成长成功，检定={roll}，提升+{delta} ({current_value}->{new_value})"
                )
            else:
                lines.append(f"- {skill_name}: 成长失败，检定={roll}，保持{current_value}")

        self.session.skill_growth_marks[player_id] = []
        return "\n".join(lines)

    def save_session(self, path: str) -> None:
        self._require_ready()
        if not self.module_path:
            raise EngineError("module_path is missing; cannot save")
        assert self.session is not None

        payload = {
            "version": "0.5.0",
            "module_path": self.module_path,
            "session": self.session.to_dict(),
        }
        Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def load_session(self, path: str) -> None:
        p = Path(path)
        if not p.exists():
            raise EngineError(f"save file does not exist: {p}")
        payload = json.loads(p.read_text(encoding="utf-8-sig"))

        module_path = payload.get("module_path")
        if not module_path:
            raise EngineError("invalid save: module_path missing")

        self.load_module_from_file(str(module_path))
        assert self.session is not None

        raw = payload.get("session", {})
        self.session.turn = int(raw.get("turn", 1))
        self.session.day_count = int(raw.get("day_count", 1))
        if self.is_doom_clock_enabled():
            config = self._doom_config_for_module(self.module)
            self.session.doom_max = int(config.get("max", self.session.doom_max))
            self.session.doom_clock = max(0, min(int(raw.get("doom_clock", 0)), self.session.doom_max))
        else:
            self.session.doom_clock = 0
            self.session.doom_max = 0
        self.session.hint_enabled = bool(raw.get("hint_enabled", True))
        self.session.fail_forward_enabled = bool(raw.get("fail_forward_enabled", True))
        self.session.current_node_id = str(raw.get("current_node_id") or self.session.current_node_id)
        self.session.current_location_id = str(raw.get("current_location_id") or self.session.current_location_id)
        self.session.flags = set(raw.get("flags", []))
        if not self.is_doom_clock_enabled():
            self.session.flags = {flag for flag in self.session.flags if not str(flag).startswith("doom_")}
        self.session.discovered_clues = set(raw.get("discovered_clues", []))
        self.session.gm_notes = list(raw.get("gm_notes", []))
        growth_raw = dict(raw.get("skill_growth_marks", {}))
        self.session.skill_growth_marks = {
            str(player_id): sorted([str(skill) for skill in list(skills)])
            for player_id, skills in growth_raw.items()
        }
        self.session.san_loss_today = {str(k): int(v) for k, v in dict(raw.get("san_loss_today", {})).items()}
        self.session.san_day_start = {str(k): int(v) for k, v in dict(raw.get("san_day_start", {})).items()}
        self.session.stall_rounds = {str(k): int(v) for k, v in dict(raw.get("stall_rounds", {})).items()}
        self.session.same_location_rounds = {
            str(k): int(v) for k, v in dict(raw.get("same_location_rounds", {})).items()
        }
        self.session.last_location_by_player = {
            str(k): str(v) for k, v in dict(raw.get("last_location_by_player", {})).items()
        }
        self.session.last_failed_skill = {str(k): str(v) for k, v in dict(raw.get("last_failed_skill", {})).items()}
        self.session.same_skill_fail_streak = {
            str(k): int(v) for k, v in dict(raw.get("same_skill_fail_streak", {})).items()
        }
        self.session.hint_trigger_count = {str(k): int(v) for k, v in dict(raw.get("hint_trigger_count", {})).items()}
        self.session.doom_delta_window = {
            str(k): [int(x) for x in list(v)]
            for k, v in dict(raw.get("doom_delta_window", {})).items()
        }
        self.session.continuity_facts = {
            str(k): str(v) for k, v in dict(raw.get("continuity_facts", {})).items()
        }

        self.session.players = {}
        for pid, c in dict(raw.get("players", {})).items():
            self.session.players[str(pid)] = self._investigator_from_dict(c)
            self.session.skill_growth_marks.setdefault(str(pid), [])
            self.session.san_loss_today.setdefault(str(pid), 0)
            self.session.san_day_start.setdefault(str(pid), self.session.players[str(pid)].status.san)
            self.session.stall_rounds.setdefault(str(pid), 0)
            self.session.same_location_rounds.setdefault(str(pid), 1)
            self.session.last_location_by_player.setdefault(str(pid), self.session.players[str(pid)].status.location_id)
            self.session.last_failed_skill.setdefault(str(pid), "")
            self.session.same_skill_fail_streak.setdefault(str(pid), 0)
            self.session.hint_trigger_count.setdefault(str(pid), 0)
            self.session.doom_delta_window.setdefault(str(pid), [])

        self.session.npcs = {}
        for npc_id, n in dict(raw.get("npcs", {})).items():
            restored_npc = self._npc_from_dict(n)
            if not self.is_doom_clock_enabled() and restored_npc.status.endswith("|暴走"):
                restored_npc.status = restored_npc.status.removesuffix("|暴走")
            module_npc = self.module.npcs.get(str(npc_id)) if self.module is not None else None
            if not restored_npc.conversation_facts and module_npc is not None:
                restored_npc.conversation_facts = list(module_npc.conversation_facts)
            if module_npc is not None:
                if "public_label" not in n:
                    restored_npc.public_label = module_npc.public_label
                if "available_from_day" not in n:
                    restored_npc.available_from_day = module_npc.available_from_day
                if "available_until_day" not in n:
                    restored_npc.available_until_day = module_npc.available_until_day
                if "presence_required_flags" not in n:
                    restored_npc.presence_required_flags = list(module_npc.presence_required_flags)
                if "presence_forbidden_flags" not in n:
                    restored_npc.presence_forbidden_flags = list(module_npc.presence_forbidden_flags)
            self.session.npcs[str(npc_id)] = restored_npc

        self.session.history = [self._action_record_from_dict(item) for item in list(raw.get("history", []))]

    def build_session_report(self) -> Dict:
        """Build a portable, structured after-action report for a live or completed session."""
        self._require_ready()
        assert self.module is not None
        assert self.session is not None
        actions = [
            {
                "turn": record.turn,
                "player_id": record.player_id,
                "action": record.action_text,
                "location_id": record.location_id,
                "story_node_id": record.story_node_id,
                "check": {"skill": record.check_skill, "roll": record.dice_roll, "success": record.check_success},
                "san_loss": record.san_loss,
                "discovered_clues": record.discovered_clues,
                "kp_response": record.kp_response,
            }
            for record in self.session.history
        ]
        return {
            "schema_version": "1.0",
            "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "module": {"id": self.module.module_id, "title": self.module.title},
            "session": {
                "day": self.session.day_count,
                "turn": self.session.turn,
                "current_node_id": self.session.current_node_id,
                "current_location_id": self.session.current_location_id,
                "doom": (
                    {"enabled": True, "current": self.session.doom_clock, "max": self.session.doom_max}
                    if self.is_doom_clock_enabled()
                    else {"enabled": False}
                ),
                "flags": sorted(self.session.flags),
                "discovered_clues": sorted(self.session.discovered_clues),
                "hint_enabled": self.session.hint_enabled,
                "fail_forward_enabled": self.session.fail_forward_enabled,
            },
            "players": {
                player_id: {
                    "name": player.investigator_name,
                    "hp": player.status.hp,
                    "san": player.status.san,
                    "luck": player.status.luck,
                    "conditions": list(player.status.temporary_conditions),
                    "growth_marks": list(self.session.skill_growth_marks.get(player_id, [])),
                    "san_loss_today": self.session.san_loss_today.get(player_id, 0),
                }
                for player_id, player in self.session.players.items()
            },
            "npcs": {
                npc_id: {
                    "name": npc.name,
                    "location_id": npc.location_id,
                    "hit_points": npc.hit_points,
                    "status": npc.status,
                    "relations": dict(npc.relation_to_players),
                }
                for npc_id, npc in self.session.npcs.items()
            },
            "actions": actions,
        }

    def export_session_report(self, path: str, fmt: str = "json") -> None:
        report = self.build_session_report()
        output = Path(path)
        if fmt.lower().strip() == "json":
            output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            return
        if fmt.lower().strip() != "markdown":
            raise EngineError("report format must be json or markdown")
        lines = [
            f"# {report['module']['title']} 跑团战报",
            "",
            f"- 生成时间: {report['generated_at']}",
            f"- 天数/回合: 第{report['session']['day']}天 / {report['session']['turn']}",
            f"- 当前节点: {report['session']['current_node_id']}",
            f"- 已发现线索: {', '.join(report['session']['discovered_clues']) or '无'}",
            "",
            "## 行动记录",
        ]
        if report["session"]["doom"].get("enabled"):
            lines.insert(5, f"- Doom: {report['session']['doom']['current']}/{report['session']['doom']['max']}")
        for action in report["actions"]:
            outcome = "未检定" if action["check"]["success"] is None else ("成功" if action["check"]["success"] else "失败")
            lines.extend([
                f"### 回合 {action['turn']} | {action['player_id']}",
                f"- 行动: {action['action']}",
                f"- 判定: {action['check']['skill'] or '无'} / {action['check']['roll'] or '-'} / {outcome}",
                f"- 节点: {action['story_node_id']} @ {action['location_id']}",
                f"- SAN 损失: {action['san_loss']}",
                action["kp_response"],
                "",
            ])
        output.write_text("\n".join(lines), encoding="utf-8")

    # -----------------------------
    # GM controls
    # -----------------------------
    def gm_force_node(self, node_id: str) -> None:
        self._require_ready()
        assert self.module is not None
        assert self.session is not None

        if node_id not in self.module.story_nodes:
            raise EngineError(f"unknown node_id: {node_id}")

        node = self.module.story_nodes[node_id]
        self.session.current_node_id = node_id
        self.session.current_location_id = node.location_id
        for player in self.session.players.values():
            player.status.location_id = node.location_id

    def gm_set_flag(self, flag: str, enabled: bool = True) -> None:
        self._require_ready()
        assert self.session is not None

        normalized = flag.strip()
        if not normalized:
            raise EngineError("flag cannot be empty")
        if enabled:
            self.session.flags.add(normalized)
        else:
            self.session.flags.discard(normalized)

    def gm_set_npc_status(self, npc_id: str, status: str) -> None:
        self._require_ready()
        assert self.session is not None

        if npc_id not in self.session.npcs:
            raise EngineError(f"unknown npc_id: {npc_id}")
        self.session.npcs[npc_id].status = status.strip() or self.session.npcs[npc_id].status

    def gm_set_doom(self, value: int) -> None:
        self._require_ready()
        assert self.session is not None
        if not self.is_doom_clock_enabled():
            raise EngineError("当前模组未启用灾厄时钟")
        self.session.doom_clock = max(0, min(int(value), max(1, self.session.doom_max)))

    def gm_note(self, note: str) -> None:
        self._require_ready()
        assert self.session is not None

        text = note.strip()
        if text:
            self.session.gm_notes.append(text)

    # -----------------------------
    # Action pipeline
    # -----------------------------
    def process_action(self, player_id: str, action_text: str) -> str:
        self._require_ready()
        assert self.session is not None
        assert self.module is not None

        if player_id not in self.session.players:
            raise EngineError(f"unknown player_id: {player_id}")

        player = self.session.players[player_id]
        node = self.module.story_nodes[self.session.current_node_id]
        before_node_id = self.session.current_node_id
        before_location_id = player.status.location_id
        before_flags = set(self.session.flags)
        before_clues = set(self.session.discovered_clues)
        before_relations = self._snapshot_relations(player_id)
        before_doom = self.session.doom_clock

        effective_action = self._normalize_action_intent(action_text)

        explicit_move_target = self._extract_move_target(effective_action)
        resolved_move_target = (
            self._resolve_location_id(explicit_move_target)
            if explicit_move_target is not None
            else None
        )
        same_location_entry = bool(
            resolved_move_target == before_location_id
            and self._is_failed_entry_action(effective_action)
        )
        explicit_move_attempted = explicit_move_target is not None and not same_location_entry
        move_message = self._try_move(effective_action)
        movement_succeeded = before_location_id != self.session.current_location_id
        node = self.module.story_nodes[self.session.current_node_id]
        access_was_granted = self._location_access_granted(self.session.current_location_id)

        check_skill, check_summary, check_success, dice_roll = self._run_skill_check(
            player_id=player_id,
            player=player,
            action_text=effective_action,
        )
        if check_summary == "未触发技能检定":
            check_success = None
            dice_roll = None
        same_location_entry_authorized = bool(
            same_location_entry
            and (
                access_was_granted
                or (
                    check_success is not False
                    and not self._location_requires_access(before_location_id)
                )
            )
        )
        if same_location_entry_authorized and move_message:
            # An entry action targets the current physical location but changes
            # access state. Do not present that successful entry as a failed
            # travel attempt before the module's entry result is narrated.
            move_message = ""

        # A failed explicit entry attempt must not leave the party inside the
        # target scene. Physical travel remains deterministic, but intrusion
        # actions that fail their declared check are rolled back here.
        if (
            movement_succeeded
            and check_success is False
            and self._is_failed_entry_action(effective_action)
            and not access_was_granted
        ):
            self.session.current_location_id = before_location_id
            for p in self.session.players.values():
                p.status.location_id = before_location_id
            movement_succeeded = False
            current_name = self.module.locations[before_location_id].name
            move_message = f"【KP】你在{current_name}附近尝试进入目标地点，但没能打开入口，只能留在原地。"

        escorted_npcs = self._sync_escorting_npcs(
            action_text=effective_action,
            from_location_id=before_location_id,
            to_location_id=self.session.current_location_id,
            movement_succeeded=movement_succeeded,
        )
        module_action_messages = self._apply_module_action_rules(effective_action, check_success)

        san_loss, san_summary = self._apply_san_flow(player_id=player_id, player=player, action_text=effective_action)
        transition_applied = self._apply_transition(
            node=node,
            action_text=effective_action,
            check_success=check_success,
            preserve_explicit_location=explicit_move_attempted,
        )
        movement_succeeded = before_location_id != self.session.current_location_id
        location_sync_applied = False
        if not transition_applied and movement_succeeded:
            location_sync_applied = self._sync_story_node_to_location(
                self.session.current_location_id,
                check_success=check_success,
            )
            node = self.module.story_nodes[self.session.current_node_id]

        # Resolve clues against the post-movement/post-transition scene. The
        # transition itself still uses the previous node above, preserving
        # explicit module milestones while keeping telemetry truthful.
        discovered_clues, clue_summary = self._discover_clues(
            action_text=effective_action,
            node_id=self.session.current_node_id,
            location_id=self.session.current_location_id,
            check_skill=check_skill,
            check_success=check_success,
            player_id=player_id,
        )
        clue_san_loss = sum(
            self.module.clues[clue_id].san_impact
            for clue_id in discovered_clues
            if clue_id in self.module.clues
        )
        rule_context = self._collect_rule_context(
            action_text=effective_action,
            check_skill=check_skill,
            san_loss=san_loss,
        )
        ai_progress_message = ""
        if not transition_applied:
            director_ctx = record_to_context(
                module=self.module,
                session=self.session,
                node=node,
                action_text=action_text,
                player_id=player_id,
                player_name=player.investigator_name,
                check_summary=check_summary,
                rule_context=rule_context,
                authoritative_result=self._build_authoritative_result(
                    movement_succeeded=movement_succeeded,
                    explicit_move_target=explicit_move_target,
                    check_success=check_success,
                    newly_discovered_clues=discovered_clues,
                    transition_applied=False,
                    action_text=effective_action,
                    player_id=player_id,
                    same_location_entry=same_location_entry_authorized,
                    access_previously_granted=access_was_granted,
                ),
            )
            ai_progress_message = self._apply_ai_directed_transition(
                node=node,
                ctx=director_ctx,
                check_success=check_success,
                preserve_explicit_location=explicit_move_attempted,
                movement_succeeded=movement_succeeded,
                same_location_entry=same_location_entry,
            )
            movement_succeeded = before_location_id != self.session.current_location_id
        if movement_succeeded and not move_message:
            current_location = self.module.locations[self.session.current_location_id]
            move_message = f"【KP】队伍移动到：{current_location.name}。"
        self._update_npc_relations(effective_action, player_id, check_skill, check_success)
        combat_message, combat_summary = self._apply_combat_consequence(
            action_text=effective_action,
            player_id=player_id,
            check_skill=check_skill,
            check_success=check_success,
        )
        self._update_continuity_facts(
            action_text=effective_action,
            before_location_id=before_location_id,
            movement_succeeded=movement_succeeded,
            check_success=check_success,
            discovered_clues=discovered_clues,
        )
        self._advance_doom_clock(check_success=check_success, action_text=effective_action)

        progress_reasons = self._collect_progress_reasons(
            player_id=player_id,
            before_node_id=before_node_id,
            before_location_id=before_location_id,
            before_flags=before_flags,
            before_clues=before_clues,
            before_relations=before_relations,
            newly_discovered_clues=discovered_clues,
        )
        progress_line, hint_text, ff_clues, ff_summary, ff_message = self._evaluate_progress_and_guidance(
            player_id=player_id,
            check_skill=check_skill,
            check_success=check_success,
            before_doom=before_doom,
            node_id=self.session.current_node_id,
            location_id=self.session.current_location_id,
            progress_reasons=progress_reasons,
        )
        if ff_clues:
            discovered_clues = list(discovered_clues) + ff_clues
            if clue_summary:
                clue_summary = f"{clue_summary}；保底推进追加线索 {len(ff_clues)} 条"
            else:
                clue_summary = f"保底推进追加线索 {len(ff_clues)} 条"

        updated_node = self.module.story_nodes[self.session.current_node_id]
        access_newly_granted = bool(
            not access_was_granted
            and self._location_access_granted(self.session.current_location_id)
        )
        entry_authorized = bool(
            movement_succeeded
            or same_location_entry_authorized
            or (access_newly_granted and self._is_entry_crossing_action(effective_action))
        )
        final_check_summary = check_summary
        if san_summary:
            final_check_summary = f"{final_check_summary}; {san_summary}"
        if clue_summary:
            final_check_summary = f"{final_check_summary}; {clue_summary}"
        if combat_summary:
            final_check_summary = f"{final_check_summary}; {combat_summary}"
        if ff_summary:
            final_check_summary = f"{final_check_summary}; {ff_summary}"

        ctx = record_to_context(
            module=self.module,
            session=self.session,
            node=updated_node,
            action_text=action_text,
            player_id=player_id,
            player_name=player.investigator_name,
            check_summary=final_check_summary,
            rule_context=rule_context,
            authoritative_result=self._build_authoritative_result(
                movement_succeeded=movement_succeeded,
                explicit_move_target=explicit_move_target,
                check_success=check_success,
                newly_discovered_clues=discovered_clues,
                transition_applied=bool(transition_applied or ai_progress_message),
                action_text=effective_action,
                player_id=player_id,
                same_location_entry=same_location_entry_authorized,
                access_previously_granted=access_was_granted,
            ),
        )
        # A failed travel attempt must never let a creative narrator describe
        # arrival at the requested destination while the state remains behind.
        # Keep the result diegetic, but use the controlled narrator for this
        # narrow consistency boundary.
        grounded_dialogue = self._is_grounded_npc_dialogue(effective_action)
        creative_narrator = not isinstance(self.narrator, RuleBasedNarrator)
        if explicit_move_attempted and not movement_succeeded:
            narration = RuleBasedNarrator().narrate(ctx)
            narrator_source = "controlled_travel_fallback"
            ai_request_ok = None
            ai_error = ""
        elif creative_narrator and movement_succeeded:
            narration = self.narrator.narrate(ctx)
            ai_request_ok = getattr(self.narrator, "last_request_ok", None)
            narrator_source = "ai_grounded_movement" if ai_request_ok is True else "rule_fallback" if ai_request_ok is False else "local"
            ai_error = getattr(self.narrator, "last_error", "")
        elif creative_narrator and grounded_dialogue:
            narration = self.narrator.narrate(ctx)
            ai_request_ok = getattr(self.narrator, "last_request_ok", None)
            narrator_source = "ai_grounded_dialogue" if ai_request_ok is True else "rule_fallback" if ai_request_ok is False else "local"
            ai_error = getattr(self.narrator, "last_error", "")
        elif creative_narrator and self._is_grounded_access_action(effective_action):
            narration = self.narrator.narrate(ctx)
            ai_request_ok = getattr(self.narrator, "last_request_ok", None)
            narrator_source = "ai_grounded_access" if ai_request_ok is True else "rule_fallback" if ai_request_ok is False else "local"
            ai_error = getattr(self.narrator, "last_error", "")
        elif movement_succeeded:
            narration = RuleBasedNarrator().narrate(ctx)
            narrator_source = "grounded_movement"
            ai_request_ok = None
            ai_error = ""
        elif grounded_dialogue:
            narration = RuleBasedNarrator().narrate(ctx)
            narrator_source = "grounded_npc_dialogue"
            ai_request_ok = None
            ai_error = ""
        elif self._is_grounded_access_action(effective_action):
            narration = RuleBasedNarrator().narrate(ctx)
            narrator_source = "grounded_access"
            ai_request_ok = None
            ai_error = ""
        elif self._is_grounded_investigation(effective_action) and not isinstance(self.narrator, RuleBasedNarrator):
            narration = RuleBasedNarrator().narrate(ctx)
            narrator_source = "grounded_investigation"
            ai_request_ok = None
            ai_error = ""
        else:
            narration = self.narrator.narrate(ctx)
            request_ok = getattr(self.narrator, "last_request_ok", None)
            narrator_source = "ai" if request_ok is True else "rule_fallback" if request_ok is False else "local"
            ai_request_ok = request_ok
            ai_error = getattr(self.narrator, "last_error", "")
        narrator_draft = narration

        # Only diegetic outcomes belong in the reply delivered to players.
        prefix_blocks: List[str] = []
        if move_message:
            prefix_blocks.append(move_message)
        prefix_blocks.extend(module_action_messages)
        if combat_message:
            prefix_blocks.append(combat_message)
        if discovered_clues:
            prefix_blocks.append(self._format_clue_message(discovered_clues, check_success=check_success))
        if clue_san_loss > 0:
            prefix_blocks.append(f"【理智冲击】眼前景象令你损失 {clue_san_loss} 点 SAN。")
        if hint_text:
            prefix_blocks.append(hint_text)
        if ff_message:
            prefix_blocks.append(ff_message)
        rule_reference = self._build_rule_reference(
            action_text=effective_action,
            check_skill=check_skill,
            san_loss=san_loss,
        )

        if prefix_blocks:
            narration = "\n".join(prefix_blocks + [narration])

        narrative_guard_reasons = self._narrative_guard_reasons(
            narration=narration,
            action_text=effective_action,
            explicit_move_attempted=explicit_move_attempted,
            explicit_move_target=explicit_move_target,
            resolved_move_target=resolved_move_target,
            movement_outcome=move_message,
            movement_succeeded=movement_succeeded,
            entry_authorized=entry_authorized,
            check_success=check_success,
            discovered_clues=set(self.session.discovered_clues),
            newly_discovered_clues=discovered_clues,
            player_id=player_id,
        )
        guard_resolution = "none"
        remaining_guard_reasons = list(narrative_guard_reasons)
        if narrative_guard_reasons:
            cleaned = self._clean_guarded_narration(
                narration,
                narrative_guard_reasons,
                effective_action,
            )
            if cleaned != narration:
                if not cleaned.strip():
                    # An empty cleanup is not a valid player response. Preserve
                    # the original reasons so the controlled fallback runs.
                    remaining_guard_reasons = list(narrative_guard_reasons)
                else:
                    remaining_guard_reasons = self._narrative_guard_reasons(
                        narration=cleaned,
                        action_text=effective_action,
                        explicit_move_attempted=explicit_move_attempted,
                        explicit_move_target=explicit_move_target,
                        resolved_move_target=resolved_move_target,
                        movement_outcome=move_message,
                        movement_succeeded=movement_succeeded,
                        entry_authorized=entry_authorized,
                        check_success=check_success,
                        discovered_clues=set(self.session.discovered_clues),
                        newly_discovered_clues=discovered_clues,
                        player_id=player_id,
                    )
                    if (
                        not remaining_guard_reasons
                        and "premature_final_destination_claim" not in narrative_guard_reasons
                    ):
                        narration = cleaned
                        guard_resolution = "paragraph_cleanup"
            if remaining_guard_reasons:
                narration = RuleBasedNarrator().narrate(ctx)
                if prefix_blocks:
                    narration = "\n".join(prefix_blocks + [narration])
                guard_resolution = "full_fallback"

        # Prefixes such as movement and clue messages are player-facing too;
        # sanitize the complete assembled response so no diagnostic phrase can
        # bypass the player-channel boundary.
        narration = self._finalize_player_narration(
            self._sanitize_player_narration(narration),
            action_text=effective_action,
        )

        # The console consumes this, while QQ and the WebUI action transcript do not.
        self.last_action_telemetry = {
            "turn": self.session.turn,
            "player_id": player_id,
            "player_name": player.investigator_name,
            "action": action_text,
            "effective_action": effective_action,
            "movement_outcome": move_message,
            "module_action_results": module_action_messages,
            "movement_intent": {
                "requested_target": explicit_move_target or "",
                "resolved_target": resolved_move_target or "",
                "same_location_entry": same_location_entry,
                "access_granted": self._location_access_granted(self.session.current_location_id),
                "escorted_npcs": escorted_npcs,
            },
            "transition": {
                "keyword_transition": transition_applied,
                "location_sync": location_sync_applied,
                "ai_transition": ai_progress_message,
                "from_node": before_node_id,
                "to_node": self.session.current_node_id,
                "from_location": before_location_id,
                "to_location": self.session.current_location_id,
            },
            "check": {
                "skill": check_skill,
                "summary": final_check_summary,
                "success": check_success,
                "roll": dice_roll,
                "san_loss": san_loss + clue_san_loss,
            },
            "progress": {
                "summary": progress_line,
                "reasons": progress_reasons,
                "stall_rounds": self.session.stall_rounds.get(player_id, 0),
                "hint_shown": bool(hint_text),
                "fail_forward": ff_summary,
            },
            "rules": rule_reference,
            "state": self._build_state_summary(player_id),
            "player_response": narration,
            "ai": {
                "source": narrator_source,
                "request_ok": ai_request_ok,
                "error": ai_error,
                "latency_ms": int(getattr(self.narrator, "last_latency_ms", 0) or 0),
                "attempts": int(getattr(self.narrator, "last_attempts", 0) or 0),
            },
            "narrative_guard": {
                "triggered": bool(narrative_guard_reasons),
                "reasons": narrative_guard_reasons,
                "remaining_reasons": remaining_guard_reasons,
                "resolution": guard_resolution,
                "raw_narration": narrator_draft,
            },
        }

        record = ActionRecord(
            turn=self.session.turn,
            player_id=player_id,
            action_text=action_text,
            location_id=self.session.current_location_id,
            story_node_id=self.session.current_node_id,
            dice_roll=dice_roll,
            check_skill=check_skill,
            check_success=check_success,
            san_loss=san_loss + clue_san_loss,
            discovered_clues=discovered_clues,
            kp_response=narration,
        )
        self.session.history.append(record)
        self.session.turn += 1
        return narration

    # -----------------------------
    # Core mechanics
    # -----------------------------
    def _require_ready(self) -> None:
        if self.module is None or self.session is None:
            raise EngineError("module is not loaded")

    def _action_allowed(self, node: StoryNode, action_text: str) -> bool:
        lowered = action_text.lower()
        if not node.allowed_actions:
            return True
        for keyword in node.allowed_actions:
            if keyword.lower() in lowered:
                return True
        return False

    def _normalize_action_intent(self, action_text: str) -> str:
        """Map common natural-language wording to deterministic module action tags."""
        text = action_text.strip()
        aliases = {
            "调查": ["看看", "查看", "观察", "翻找", "搜查", "寻找", "找找", "检查", "查找", "检索", "翻阅", "查阅"],
            "侦查": ["看看", "查看", "观察", "翻找", "搜查", "寻找", "找找", "检查", "查找", "检索", "翻阅", "查阅"],
            "交谈": ["问问", "询问", "问他", "追问", "请教", "盘问", "聊天", "搭话", "打听"],
            "前往": ["过去", "去往", "走向", "赶往", "进入", "走进", "回到", "返回", "回去", "走回"],
            "聆听": ["听听", "倾听"],
            "潜行": ["偷偷", "蹑手蹑脚"],
        }
        inferred = [canonical for canonical, words in aliases.items() if any(word in text for word in words)]
        return text if not inferred else f"{text} {' '.join(inferred)}"

    def _try_move(self, action_text: str) -> str:
        assert self.module is not None
        assert self.session is not None

        target = self._extract_move_target(action_text)
        if not target:
            return ""

        current_loc = self.module.locations[self.session.current_location_id]
        target_id = self._resolve_location_id(target)
        if not target_id:
            return (
                f"【KP】你依据现有信息尝试确认前往{target}的路线，但当前记录不足以定位具体入口。"
                f"你仍在{current_loc.name}，并确认这条方向需要更多可靠信息。"
            )

        if target_id == self.session.current_location_id and self._is_failed_entry_action(action_text):
            base_name = re.sub(r"[内外]$", "", current_loc.name)
            indoor = [
                lid
                for lid in current_loc.connected_locations
                if lid in self.module.locations
                and base_name
                and self.module.locations[lid].name.startswith(base_name)
                and not self.module.locations[lid].name.endswith("外")
            ]
            if len(indoor) == 1:
                target_id = indoor[0]

        if target_id == self.session.current_location_id:
            target_match = re.search(re.escape(target), action_text, flags=re.IGNORECASE)
            target_suffix = action_text[target_match.end():target_match.end() + 18] if target_match else ""
            if re.search(rf"(?:绕着|围着|环绕){re.escape(target)}", action_text) or re.match(
                r"(?:的)?(?:侧面|正面|后面|外侧|内侧|门|窗|墙|柜台|前台|工作台|桌|走廊|楼梯|角落|院子|附近|旁边|内部)",
                target_suffix,
            ):
                return f"【KP】你仍在{current_loc.name}，并在这个地点内部移动到想要查看的位置。"
            target_label = re.sub(r"\s+", "", target)
            current_label = re.sub(r"\s+", "", current_loc.name)
            if target_label and target_label != current_label:
                return (
                    f"【KP】你提到的“{target}”对应的就是当前所在的{current_loc.name}，"
                    "因此这次没有前往新的地点。你仍在原处，可以改为跟进其他已经确认的地址或方向。"
                )
            return f"【KP】你仍在{current_loc.name}，并在这个地点内部移动到想要查看的位置。"

        if target_id not in current_loc.connected_locations:
            route = self._shortest_location_route(self.session.current_location_id, target_id)
            if len(route) < 2:
                return (
                    f"【KP】你已确认{self.module.locations[target_id].name}存在，但当前现场没有可执行的通路。"
                    "这次尝试明确排除了直接抵达的可能，仍未离开当前位置。"
                )
            next_id = route[1]
            self.session.current_location_id = next_id
            for p in self.session.players.values():
                p.status.location_id = next_id
            return (
                f"【KP】你启程前往{self.module.locations[target_id].name}，"
                f"本回合先抵达：{self.module.locations[next_id].name}。"
            )

        self.session.current_location_id = target_id
        for p in self.session.players.values():
            p.status.location_id = target_id
        return f"【KP】队伍移动到：{self.module.locations[target_id].name}。"

    def _sync_escorting_npcs(
        self,
        action_text: str,
        from_location_id: str,
        to_location_id: str,
        movement_succeeded: bool,
    ) -> List[str]:
        """Keep an explicitly accompanying NPC in the same physical scene."""
        assert self.session is not None

        if not movement_succeeded or from_location_id == to_location_id:
            return []
        if not any(term in action_text for term in ("带路", "带人", "陪同", "同行", "一起", "随我", "跟我")):
            return []

        nearby = [
            npc
            for npc in self.session.npcs.values()
            if npc.location_id == from_location_id
            and npc.is_present(self.session.day_count, self.session.flags)
        ]
        if not nearby:
            return []

        named = [
            npc
            for npc in nearby
            if self._fact_entity_mentioned(npc.name, action_text)
            or (npc.public_label and self._fact_entity_mentioned(npc.public_label, action_text))
        ]
        role_terms = (
            "警长", "警察", "警员", "房东", "秘书", "经纪人", "医生", "护士",
            "司机", "搬运工", "镇民", "村民", "店主", "老板", "馆员",
        )
        mentioned_roles = [role for role in role_terms if role in action_text]
        role_targets = [
            npc
            for npc in nearby
            if any(
                role in (npc.name + npc.public_label + npc.status + npc.motivation + "".join(npc.conversation_facts))
                for role in mentioned_roles
            )
        ]
        targets: List[NPCProfile] = []
        seen_ids = set()
        for npc in named or role_targets:
            if npc.npc_id not in seen_ids:
                seen_ids.add(npc.npc_id)
                targets.append(npc)
        if len(targets) != 1:
            return []

        target = targets[0]
        target.location_id = to_location_id
        return [target.npc_id]

    def _shortest_location_route(self, start_id: str, target_id: str) -> List[str]:
        assert self.module is not None
        queue: List[List[str]] = [[start_id]]
        visited = {start_id}
        while queue:
            path = queue.pop(0)
            current = self.module.locations.get(path[-1])
            if current is None:
                continue
            for candidate in current.connected_locations:
                if candidate in visited or candidate not in self.module.locations:
                    continue
                next_path = path + [candidate]
                if candidate == target_id:
                    return next_path
                visited.add(candidate)
                queue.append(next_path)
        return []

    @classmethod
    def _is_failed_entry_action(cls, action_text: str) -> bool:
        entry_pattern = re.compile(
            r"进入|入内|进屋|破门|潜入|闯入|开门|翻窗|翻入|翻进|撞开|砸窗|砸碎|打碎|推开窗户"
        )
        for match in entry_pattern.finditer(action_text):
            if cls._is_hypothetical_entry_mention(action_text, match.start(), match.end()):
                continue
            clause_start = max(
                action_text.rfind(mark, 0, match.start())
                for mark in ("。", "！", "？", "；", ";", "，", ",", "\n")
            )
            prefix = action_text[clause_start + 1:match.start()].strip()
            if cls._is_delegated_action_prefix(prefix) or cls._is_referential_travel_prefix(prefix):
                continue
            return True
        return False

    @staticmethod
    def _is_hypothetical_entry_mention(action_text: str, start: int, end: int) -> bool:
        clause_start = max(
            action_text.rfind(mark, 0, start)
            for mark in ("。", "！", "？", "；", ";", "，", ",", "\n")
        )
        prefix = action_text[clause_start + 1:start].strip()
        suffix = action_text[end:end + 12].strip()
        investigation = r"(?:寻找|查找|查看|检查|观察|确认|摸清|调查)"
        if re.search(rf"{investigation}.{{0,16}}(?:可以|可供|能够|能否|是否)$", prefix):
            return True
        return bool(
            re.search(investigation, prefix)
            and re.match(r"(?:的)?(?:途径|入口|路线|办法|方法|可能性)", suffix)
        )

    @classmethod
    def _is_entry_crossing_action(cls, action_text: str) -> bool:
        immediate_action = re.split(
            r"(?:，|,)?(?:以便|为了|用来|准备|打算|计划|随后|然后|之后再|下一步)",
            action_text,
            maxsplit=1,
        )[0]
        entry_pattern = re.compile(
            r"进入|入内|进屋|走进|踏入|跨入|越过|潜入|闯入|翻入|翻进|钻入"
        )
        return any(
            not cls._is_hypothetical_entry_mention(immediate_action, match.start(), match.end())
            for match in entry_pattern.finditer(immediate_action)
        )

    def _location_access_granted(self, location_id: str) -> bool:
        assert self.session is not None
        return f"access:{location_id}" in self.session.flags

    def _location_requires_access(self, location_id: str) -> bool:
        assert self.module is not None
        access_flag = f"access:{location_id}"
        return any(
            access_flag in {str(flag) for flag in rule.get("set_flags", [])}
            for rule in self.module.action_rules
        )

    def _sync_story_node_to_location(
        self,
        location_id: str,
        check_success: Optional[bool] = None,
    ) -> bool:
        """Align physical travel with a legal scene transition and its effects."""
        assert self.module is not None
        assert self.session is not None

        current_node = self.module.story_nodes.get(self.session.current_node_id)
        if current_node is not None and not current_node.transitions:
            return False

        preferred_id = self.module.location_node_map.get(location_id)
        candidates = [
            story_node
            for story_node in self.module.story_nodes.values()
            if story_node.location_id == location_id and not story_node.node_id.startswith("finale_")
        ]
        candidate_ids = {node.node_id for node in candidates}
        if preferred_id and preferred_id in self.module.story_nodes:
            candidate_ids.add(preferred_id)

        matching_transitions = [
            transition
            for transition in (current_node.transitions if current_node is not None else [])
            if transition.target_node_id in candidate_ids
        ]
        arrival_transitions = [transition for transition in matching_transitions if transition.apply_on_arrival]
        if arrival_transitions:
            for transition in arrival_transitions:
                if transition.required_flags and not set(transition.required_flags).issubset(self.session.flags):
                    continue
                if transition.require_success and check_success is not True:
                    continue
                self.session.current_node_id = transition.target_node_id
                self.session.flags.update(transition.set_flags)
                self.session.continuity_facts.update(transition.continuity_updates)
                return True

        if preferred_id and preferred_id in candidate_ids:
            self.session.current_node_id = preferred_id
            return True
        if len(candidates) == 1:
            self.session.current_node_id = candidates[0].node_id
            return True
        return False

    def _extract_move_target(self, action_text: str) -> Optional[str]:
        action_text = re.sub(
            r"\[(?:技能|skill|check)\s*[:：]\s*[^\]]+\]",
            "",
            action_text,
            flags=re.IGNORECASE,
        )
        if re.search(
            r"(?:不|无需|不要|暂不|先不)(?:要)?(?:前往|前去|移动到|去|去往|去到|走向|走到|改走|赶往|赶到|来到|抵达|到达|上到|进入|回到|返回|回去|走回|移动|出发|进发|启程|动身|前进|深入|步行)",
            action_text,
        ):
            return None
        bracket_matches = list(
            re.finditer(r"\[(?:前往|move)\s*[:：]\s*([^\]]+)\]", action_text, flags=re.IGNORECASE)
        )
        if bracket_matches:
            return bracket_matches[-1].group(1).strip()

        verb_pattern = r"(?:前往|前去|移动到|去往|去到|走向|走到|改走|赶往|赶到|来到|抵达|到达|上到|进入|回到|返回|回去|走回|出发|进发|启程|动身|前进|深入|步行|去|move to)"
        verb_matches = list(re.finditer(verb_pattern, action_text, flags=re.IGNORECASE))
        if not verb_matches:
            return None

        candidates: List[Tuple[int, int, int, str]] = []
        for location_id, names in self._location_aliases().items():
            location = self.module.locations.get(location_id) if self.module is not None else None
            all_names = [location_id, location.name if location else "", *names]
            for name in {item for item in all_names if item}:
                for destination in re.finditer(re.escape(name), action_text, flags=re.IGNORECASE):
                    for verb in verb_matches:
                        if destination.start() < verb.end():
                            continue
                        clause_start = max(
                            action_text.rfind(mark, 0, verb.start())
                            for mark in ("。", "！", "？", "；", ";", "，", ",", "\n")
                        )
                        prefix = action_text[clause_start + 1:verb.start()].strip()
                        if self._is_delegated_action_prefix(prefix) or self._is_referential_travel_prefix(prefix):
                            continue
                        between = action_text[verb.end():destination.start()]
                        if len(between) > 32 or re.search(r"[。！？；;，,\n]", between):
                            continue
                        purpose_boundary = re.search(
                            r"(?:以便|为了|用来|借此|从而|追踪|调查|查找|寻找|询问|核实|搜查|搜索|"
                            r"检查|查看|了解|访问)(?!过的|的)",
                            between,
                        )
                        if purpose_boundary and purpose_boundary.start() >= 2:
                            continue
                        # Earlier locations may be route anchors in a composite
                        # phrase; the final named location is the destination.
                        candidates.append((verb.start(), destination.end(), len(name), name))

        if not candidates:
            # Resolve common wording variants inside the destination clause
            # before falling back to a location mentioned before the move verb.
            # This keeps "leave A, go to B's address" from treating A as B.
            normalized_candidates: List[Tuple[int, int, int, str]] = []
            for verb in verb_matches:
                clause_start = max(
                    action_text.rfind(mark, 0, verb.start())
                    for mark in ("。", "！", "？", "；", ";", "，", ",", "\n")
                )
                prefix = action_text[clause_start + 1:verb.start()].strip()
                if self._is_delegated_action_prefix(prefix) or self._is_referential_travel_prefix(prefix):
                    continue
                suffix = re.split(r"[。！？；;，,\n]", action_text[verb.end():], maxsplit=1)[0][:64]
                compact_suffix = self._compact_location_reference(suffix)
                for location_id, names in self._location_aliases().items():
                    location = self.module.locations.get(location_id) if self.module is not None else None
                    all_names = [location_id, location.name if location else "", *names]
                    for name in {item for item in all_names if item}:
                        compact_name = self._compact_location_reference(name)
                        if len(compact_name) < 2:
                            continue
                        index = compact_suffix.rfind(compact_name)
                        if index >= 0:
                            normalized_candidates.append(
                                (verb.start(), index + len(compact_name), len(compact_name), name)
                            )
            if normalized_candidates:
                normalized_candidates.sort(reverse=True)
                return normalized_candidates[0][3]

            # Allow harmless descriptive words inside a known destination,
            # e.g. "目标人物在剪报中提到的伦敦住所". Every meaningful alias
            # segment must still appear in order after the player's move verb.
            fuzzy_candidates: List[Tuple[int, int, str]] = []
            for verb in verb_matches:
                clause_start = max(
                    action_text.rfind(mark, 0, verb.start())
                    for mark in ("。", "！", "？", "；", ";", "，", ",", "\n")
                )
                prefix = action_text[clause_start + 1:verb.start()].strip()
                if self._is_delegated_action_prefix(prefix) or self._is_referential_travel_prefix(prefix):
                    continue
                suffix = re.split(r"[。！？；;，,\n]", action_text[verb.end():], maxsplit=1)[0][:64]
                for location_id, names in self._location_aliases().items():
                    location = self.module.locations.get(location_id) if self.module is not None else None
                    all_names = [location.name if location else "", *names]
                    for name in {item for item in all_names if item and re.search(r"[\u4e00-\u9fff]", item)}:
                        chunks = [
                            re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", chunk)
                            for chunk in re.split(r"(?:的|在|之|与|和)", name)
                        ]
                        chunks = [chunk for chunk in chunks if len(chunk) >= 2]
                        if len(chunks) < 2:
                            continue
                        cursor = 0
                        matched = True
                        for chunk in chunks:
                            index = suffix.find(chunk, cursor)
                            if index < 0:
                                matched = False
                                break
                            cursor = index + len(chunk)
                        if matched:
                            fuzzy_candidates.append((verb.start(), sum(map(len, chunks)), name))
            if fuzzy_candidates:
                fuzzy_candidates.sort(reverse=True)
                return fuzzy_candidates[0][2]

            referential_target = re.compile(r"^(?:该地址|这个地址|上述地址|那里|该地点|这个地点|目的地)")
            all_location_names: List[str] = []
            for location_id, names in self._location_aliases().items():
                location = self.module.locations.get(location_id) if self.module is not None else None
                all_location_names.extend([location_id, location.name if location else "", *names])
            for verb in reversed(verb_matches):
                clause_start = max(
                    action_text.rfind(mark, 0, verb.start())
                    for mark in ("。", "！", "？", "；", ";", "，", ",", "\n")
                )
                prefix = action_text[clause_start + 1:verb.start()].strip()
                if self._is_delegated_action_prefix(prefix) or self._is_referential_travel_prefix(prefix):
                    continue
                suffix = action_text[verb.end():verb.end() + 16].strip()
                if not referential_target.search(suffix):
                    continue
                prior_mentions = [
                    (action_text.rfind(name, 0, verb.start()), len(name), name)
                    for name in {item for item in all_location_names if item}
                    if action_text.rfind(name, 0, verb.start()) >= 0
                ]
                if prior_mentions:
                    prior_mentions.sort(reverse=True)
                    return prior_mentions[0][2]
                continue

            # Natural speech often names an address first and ends with
            # "准备动身前往" without repeating that destination.
            for verb in reversed(verb_matches):
                clause_start = max(
                    action_text.rfind(mark, 0, verb.start())
                    for mark in ("。", "！", "？", "；", ";", "，", ",", "\n")
                )
                prefix = action_text[clause_start + 1:verb.start()].strip()
                if self._is_delegated_action_prefix(prefix) or self._is_referential_travel_prefix(prefix):
                    continue
                prior_mentions = [
                    (verb.start() - action_text.rfind(name, 0, verb.start()), len(name), name)
                    for name in {item for item in all_location_names if item}
                    if action_text.rfind(name, 0, verb.start()) >= 0
                    and verb.start() - action_text.rfind(name, 0, verb.start()) <= 48
                ]
                if prior_mentions:
                    prior_mentions.sort(key=lambda item: (item[0], -item[1]))
                    return prior_mentions[0][2]
            return None
        candidates.sort(reverse=True)
        return candidates[0][3]

    @staticmethod
    def _compact_location_reference(value: str) -> str:
        normalized = value.lower().replace("住址", "住所").replace("住宅", "住所")
        return re.sub(r"[\s·・.。的在之里外内]+", "", normalized)

    def _resolve_location_id(self, location_name_or_id: str) -> Optional[str]:
        assert self.module is not None
        raw = location_name_or_id.strip()
        if raw in self.module.locations:
            return raw

        def compact(value: str) -> str:
            return self._compact_location_reference(value)

        compact_raw = compact(raw)
        aliases = self._location_aliases()
        # Prefer exact aliases so a more specific nested location is not
        # captured by a shorter parent-location prefix.
        for location_id, names in aliases.items():
            if location_id in self.module.locations and any(compact(name) == compact_raw for name in names):
                return location_id

        for location_id, names in aliases.items():
            if location_id in self.module.locations and any(compact_raw.startswith(compact(name)) for name in names):
                return location_id

        for lid, loc in self.module.locations.items():
            if compact(loc.name) == compact_raw or compact_raw.startswith(compact(loc.name)):
                return lid
        return None

    def _location_aliases(self) -> Dict[str, List[str]]:
        assert self.module is not None
        return self.module.location_aliases

    def _snapshot_relations(self, player_id: str) -> Dict[str, int]:
        assert self.session is not None
        return {npc.npc_id: int(npc.relation_to_players.get(player_id, 0)) for npc in self.session.npcs.values()}

    def _collect_progress_reasons(
        self,
        player_id: str,
        before_node_id: str,
        before_location_id: str,
        before_flags: set,
        before_clues: set,
        before_relations: Dict[str, int],
        newly_discovered_clues: List[str],
    ) -> List[str]:
        assert self.session is not None

        reasons: List[str] = []
        visited_nodes = {record.story_node_id for record in self.session.history}
        visited_locations = {record.location_id for record in self.session.history}
        recent_locations = {record.location_id for record in self.session.history[-4:]}
        if self.session.current_node_id != before_node_id and self.session.current_node_id not in visited_nodes:
            reasons.append("节点推进")
        if self.session.current_location_id != before_location_id and self.session.current_location_id not in visited_locations:
            reasons.append("地点变化")
        elif (
            self.session.current_location_id != before_location_id
            and self.session.current_location_id not in recent_locations
            and not self._location_clues_exhausted(
                node_id=self.session.current_node_id,
                location_id=self.session.current_location_id,
            )
        ):
            # Returning to an unfinished lead is a meaningful course
            # correction, while ping-ponging between exhausted scenes is not.
            reasons.append("调查方向变化")
        if newly_discovered_clues or self.session.discovered_clues != before_clues:
            reasons.append("发现线索")

        new_flags = [f for f in self.session.flags if f not in before_flags and not f.startswith("doom_")]
        if new_flags:
            reasons.append("关键标记更新")

        relation_improved = False
        for npc in self.session.npcs.values():
            before = before_relations.get(npc.npc_id, 0)
            after = int(npc.relation_to_players.get(player_id, 0))
            if after > before:
                relation_improved = True
                break
        if relation_improved:
            reasons.append("NPC关系改善")

        return reasons

    def _evaluate_progress_and_guidance(
        self,
        player_id: str,
        check_skill: Optional[str],
        check_success: Optional[bool],
        before_doom: int,
        node_id: str,
        location_id: str,
        progress_reasons: List[str],
    ) -> Tuple[str, str, List[str], str, str]:
        assert self.session is not None
        assert self.module is not None

        self._update_player_location_stall(player_id=player_id, location_id=location_id)
        self._update_skill_fail_streak(player_id=player_id, check_skill=check_skill, check_success=check_success)
        if self.is_doom_clock_enabled():
            self._update_doom_window(player_id=player_id, doom_delta=max(0, self.session.doom_clock - before_doom))

        plot_progress_reasons = {"节点推进", "地点变化", "调查方向变化", "发现线索", "关键标记更新"}
        if plot_progress_reasons.intersection(progress_reasons):
            self.session.stall_rounds[player_id] = 0
            self.session.hint_trigger_count[player_id] = 0
            reason_text = "、".join(progress_reasons[:3])
            return f"推进（{reason_text}）", "", [], "", ""

        self.session.stall_rounds[player_id] = self.session.stall_rounds.get(player_id, 0) + 1
        stall_rounds = self.session.stall_rounds[player_id]
        same_location_rounds = self.session.same_location_rounds.get(player_id, 1)
        same_skill_fail_streak = self.session.same_skill_fail_streak.get(player_id, 0)
        clue_exhausted = self._location_clues_exhausted(node_id=node_id, location_id=location_id)
        doom_pressure = (
            self.is_doom_clock_enabled()
            and sum(self.session.doom_delta_window.get(player_id, [])[-3:]) >= 2
        )

        # A player may explore freely. Do not interrupt that exploration with
        # system guidance until eleven consecutive turns fail to change state.
        trigger_hint = stall_rounds > 10
        pressure_text = f"；灾厄压力={doom_pressure}" if self.is_doom_clock_enabled() else ""
        progress_line = (
            f"停滞({stall_rounds})；同地点={same_location_rounds}；"
            f"同技能失败={same_skill_fail_streak}；线索耗尽={clue_exhausted}"
            f"{pressure_text}"
        )

        if not self.session.hint_enabled or not trigger_hint:
            return progress_line, "", [], "", ""

        self.session.hint_trigger_count[player_id] = self.session.hint_trigger_count.get(player_id, 0) + 1
        level = min(4, self.session.hint_trigger_count[player_id])
        hint_text = self._build_stall_hint(
            level=level,
            player_id=player_id,
            node_id=node_id,
            location_id=location_id,
            clue_exhausted=clue_exhausted,
        )

        if level < 2 or stall_rounds < 12 or not self.session.fail_forward_enabled:
            return progress_line, hint_text, [], "", ""

        ff_clues, ff_summary, ff_message = self._apply_fail_forward(
            player_id=player_id,
            node_id=node_id,
            location_id=location_id,
        )
        if ff_clues:
            self.session.stall_rounds[player_id] = 0
            self.session.hint_trigger_count[player_id] = 0
            return "保底推进（代价换推进）", hint_text, ff_clues, ff_summary, ff_message
        return progress_line, hint_text, [], "", ""

    def _update_player_location_stall(self, player_id: str, location_id: str) -> None:
        assert self.session is not None

        last_location = self.session.last_location_by_player.get(player_id)
        if last_location == location_id:
            self.session.same_location_rounds[player_id] = self.session.same_location_rounds.get(player_id, 0) + 1
        else:
            self.session.same_location_rounds[player_id] = 1
            self.session.last_location_by_player[player_id] = location_id

    def _update_skill_fail_streak(
        self,
        player_id: str,
        check_skill: Optional[str],
        check_success: Optional[bool],
    ) -> None:
        assert self.session is not None

        if not check_skill or check_success is not False:
            self.session.same_skill_fail_streak[player_id] = 0
            self.session.last_failed_skill[player_id] = ""
            return

        last_skill = self.session.last_failed_skill.get(player_id, "")
        if last_skill == check_skill:
            self.session.same_skill_fail_streak[player_id] = self.session.same_skill_fail_streak.get(player_id, 0) + 1
        else:
            self.session.last_failed_skill[player_id] = check_skill
            self.session.same_skill_fail_streak[player_id] = 1

    def _update_doom_window(self, player_id: str, doom_delta: int) -> None:
        assert self.session is not None

        window = list(self.session.doom_delta_window.get(player_id, []))
        window.append(max(0, int(doom_delta)))
        if len(window) > 3:
            window = window[-3:]
        self.session.doom_delta_window[player_id] = window

    def _location_clues_exhausted(self, node_id: str, location_id: str) -> bool:
        assert self.session is not None
        assert self.module is not None

        pending = [
            clue
            for clue in self.module.clues.values()
            if clue.clue_id not in self.session.discovered_clues
            and (not clue.node_id or clue.node_id == node_id)
            and (not clue.location_id or clue.location_id == location_id)
            and (not clue.required_flags or set(clue.required_flags).issubset(self.session.flags))
        ]
        return len(pending) == 0

    def _build_stall_hint(
        self,
        level: int,
        player_id: str,
        node_id: str,
        location_id: str,
        clue_exhausted: bool,
    ) -> str:
        assert self.session is not None
        assert self.module is not None

        node = self.module.story_nodes[node_id]
        location = self.module.locations[location_id]
        guidance_config = dict(self.module.optional_mechanics.get("guidance", {}))
        node_hints = dict(guidance_config.get("node_hints", {})).get(node_id, [])
        if isinstance(node_hints, list) and node_hints:
            configured_hint = str(node_hints[min(level - 1, len(node_hints) - 1)]).strip()
            if configured_hint:
                return f"【线索提醒】{configured_hint}"
        unfinished_route = self._known_unfinished_route_hint(current_location_id=location_id) if clue_exhausted else None
        if unfinished_route:
            clue_title, public_destination = unfinished_route
            return (
                f"【线索提醒】回看已经取得的「{clue_title}」：其中明确提到的"
                f"「{public_destination}」仍值得跟进。优先回到该处处理尚未完成的调查。"
            )
        known_local_clues = [
            clue
            for clue in self.module.clues.values()
            if clue.clue_id in self.session.discovered_clues
            and (not clue.node_id or clue.node_id == node_id)
            and (not clue.location_id or clue.location_id == location_id)
        ]
        known_lead = known_local_clues[-1] if known_local_clues else None
        access_state = "当前入口保持可通行。" if self._location_access_granted(location_id) else ""
        action_suggestion = node.allowed_actions[:3] if node.allowed_actions else ["调查", "交谈", "前往"]
        skill_suggestion = []
        pending_skill_suggestion = []
        player_skills = self.session.players[player_id].skills
        for pending_clue in self.module.clues.values():
            if pending_clue.clue_id in self.session.discovered_clues:
                continue
            if pending_clue.node_id and pending_clue.node_id != node_id:
                continue
            if pending_clue.location_id and pending_clue.location_id != location_id:
                continue
            if pending_clue.required_flags and not set(pending_clue.required_flags).issubset(self.session.flags):
                continue
            for skill in [pending_clue.require_skill, *pending_clue.alternative_skills]:
                if skill and skill in player_skills and skill not in pending_skill_suggestion:
                    pending_skill_suggestion.append(skill)
        skill_map = {
            "调查": "侦查",
            "侦查": "侦查",
            "图书馆": "图书馆使用",
            "聆听": "聆听",
            "说服": "说服",
            "交谈": "话术",
            "急救": "急救",
            "潜行": "潜行",
            "斗殴": "斗殴",
        }
        for token in action_suggestion:
            for key, val in skill_map.items():
                if key in token and val not in skill_suggestion:
                    skill_suggestion.append(val)
        if not skill_suggestion:
            skill_suggestion = ["侦查", "聆听", "说服"]
        skill_suggestion = pending_skill_suggestion + [
            skill for skill in skill_suggestion if skill not in pending_skill_suggestion
        ]

        if level == 1:
            if clue_exhausted and known_lead is not None:
                return (
                    "【线索提醒】这里能确认的新信息似乎已经查完。"
                    f"{access_state}回看已经取得的「{known_lead.title}」，"
                    "从其中明确提到的人物、地址或方向选择一条尚未跟进的路线。"
                )
            if pending_skill_suggestion:
                return (
                    "【线索提醒】当前地点仍有尚未确认的异常。"
                    "你已经多次沿现有方式调查无果；请明确说出要重新观察、询问或处理的具体对象，"
                    "换一种做法重新判断眼前事物。"
                )
            return (
                "【线索提醒】反复查找没有带来新的发现。"
                f"也许从{location.name}里的人、物件，或另一条可通行的路寻找突破，会更有收获。"
            )
        if level == 2:
            if clue_exhausted and known_lead is not None:
                return (
                    f"【线索提醒】你已经取得「{known_lead.title}」：{known_lead.public_description} "
                    "优先跟进其中尚未拜访的明确地址或人物，而不是重复搜索已经查过的区域。"
                )
            exhausted_text = "这里似乎暂时没有更多回应。" if clue_exhausted else "换一种接触方式也许会有回应。"
            return (
                "【线索提醒】"
                f"{exhausted_text} 可以更换调查对象，"
                "或明确说明要检视的另一项细节和做法。"
            )
        if level == 3:
            if clue_exhausted:
                known_text = f"已取得的「{known_lead.title}」仍包含可跟进方向。" if known_lead else "回顾已确认的信息，寻找尚未跟进的人物或地址。"
                return f"【线索提醒】{access_state}{known_text}继续留在同一区域重复调查不会产生新的事实。"
            return (
                "【线索提醒】当前地点仍有尚未确认的信息。"
                "把注意力转向尚未交谈的人、尚未检查的对象，或换一种明确的行动方式。"
            )
        return (
            "【线索提醒】不要继续等待或重复同一调查。"
            "离开当前区域，跟进已获线索中的明确人物、地址或交通方向；"
            "如果仍留在现场，就选择一个尚未接触的对象采取不同做法。"
        )

    def _known_unfinished_route_hint(self, current_location_id: str) -> Optional[Tuple[str, str]]:
        """Find an unfinished destination named in an already public clue."""
        assert self.session is not None
        assert self.module is not None

        for known_clue in reversed(list(self.module.clues.values())):
            if known_clue.clue_id not in self.session.discovered_clues:
                continue
            public_text = f"{known_clue.title}{known_clue.description}"
            for target_id, target in self.module.locations.items():
                if target_id == current_location_id:
                    continue
                public_names = sorted(
                    {target.name, *self._location_aliases().get(target_id, [])},
                    key=len,
                    reverse=True,
                )
                matched_name = next(
                    (
                        name
                        for name in public_names
                        if len(name) >= 2
                        and name not in {"一层", "二层", "一楼", "二楼", "楼上", "楼下"}
                        and name in public_text
                    ),
                    "",
                )
                if not matched_name:
                    continue
                target_node_id = self.module.location_node_map.get(target_id, known_clue.node_id)
                if not target_node_id or target_node_id not in self.module.story_nodes:
                    continue
                if not self._location_clues_exhausted(target_node_id, target_id):
                    return known_clue.title, matched_name
        return None

    def _apply_fail_forward(
        self,
        player_id: str,
        node_id: str,
        location_id: str,
    ) -> Tuple[List[str], str, str]:
        assert self.session is not None
        assert self.module is not None

        candidates = [
            clue
            for clue in self.module.clues.values()
            if clue.clue_id not in self.session.discovered_clues
            and (not clue.node_id or clue.node_id == node_id)
            and (not clue.location_id or clue.location_id == location_id)
            and (not clue.required_flags or set(clue.required_flags).issubset(self.session.flags))
            and not clue.require_success
            and not clue.require_skill
            and not clue.alternative_skills
            and not clue.required_keywords_any
        ]
        if not candidates:
            return [], "", ""

        clue = candidates[0]
        self.session.discovered_clues.add(clue.clue_id)
        self.session.flags.add(f"clue:{clue.clue_id}")

        player = self.session.players[player_id]
        if clue.san_impact > 0:
            player.status.san = max(0, player.status.san - clue.san_impact)
            self._track_san_loss(player_id=player_id, loss=clue.san_impact)
            self._check_indefinite_madness(player_id=player_id, player=player)

        summary = "保底推进：线索+1"
        if self.is_doom_clock_enabled():
            doom_before = self.session.doom_clock
            self.session.doom_clock = min(self.session.doom_max, self.session.doom_clock + 1)
            summary += f"，Doom {doom_before}->{self.session.doom_clock}"
        message = f"【意外发现】局势在压力下出现裂缝，你获得了线索：{clue.title}。"
        return [clue.clue_id], summary, message

    def _run_skill_check(
        self,
        player_id: str,
        player: InvestigatorCard,
        action_text: str,
    ) -> Tuple[Optional[str], str, Optional[bool], Optional[int]]:
        skill_name = self._extract_skill_name(action_text, player.skills)
        if not skill_name:
            return None, "未触发技能检定", None, None

        skill_value = player.skills[skill_name]
        bonus_penalty = self._extract_bonus_penalty(action_text)
        opposed = self._extract_opposed_target(action_text)
        pushed = self._is_pushed_check(action_text)

        roll = self._roll_d100_with_bonus_penalty(bonus_penalty)
        result = evaluate_coc7_check(skill_value, roll)
        luck_spend = self._extract_luck_spend(action_text)

        luck_note = ""
        if not result.success and luck_spend > 0:
            improved_roll = max(1, roll - luck_spend)
            if player.status.luck >= luck_spend and improved_roll <= skill_value:
                player.status.luck -= luck_spend
                result = evaluate_coc7_check(skill_value, improved_roll)
                luck_note = f"，花费幸运={luck_spend}（剩余{player.status.luck}）"
            else:
                luck_note = "，幸运修正失败"

        push_note = ""
        pushed_roll_used = False
        if pushed and not result.success:
            pushed_roll_used = True
            reroll = self._roll_d100_with_bonus_penalty(bonus_penalty)
            result = evaluate_coc7_check(skill_value, reroll)
            if result.success:
                push_note = f"，孤注一掷后成功（重掷={reroll}）"
            else:
                push_note = f"，孤注一掷失败（重掷={reroll}，后果加重）"

        opposed_note = ""
        final_success = result.success
        if opposed is not None:
            opponent_label, opponent_skill = opposed
            opponent_roll = self._roll_d100_with_bonus_penalty(0)
            opponent_result = evaluate_coc7_check(opponent_skill, opponent_roll)
            opposed_outcome = self._resolve_opposed_result(
                attacker_skill=skill_value,
                attacker_result=result,
                defender_skill=opponent_skill,
                defender_result=opponent_result,
            )
            final_success = opposed_outcome == "attacker_win"
            opposed_note = (
                f"，对抗检定[{opponent_label}]={opponent_skill}/{opponent_roll}({opponent_result.level})"
                f" => {'胜利' if final_success else '失败' if opposed_outcome == 'defender_win' else '僵持'}"
            )

        if result.fumble:
            player.status.san = max(0, player.status.san - 1)
        elif final_success:
            self._mark_growth_skill(player_id=player_id, skill_name=skill_name)

        if pushed_roll_used and not final_success:
            self._apply_pushed_failure_consequence(player)
            push_note += "，触发额外后果(SAN-1"
            if self.is_doom_clock_enabled():
                push_note += ",Doom+1"
            push_note += ")"

        bp_note = ""
        if bonus_penalty > 0:
            bp_note = f"，奖励骰x{bonus_penalty}"
        elif bonus_penalty < 0:
            bp_note = f"，惩罚骰x{abs(bonus_penalty)}"

        level_label = {
            "critical_success": "大成功",
            "extreme_success": "极难成功",
            "hard_success": "困难成功",
            "regular_success": "普通成功",
            "failure": "失败",
            "fumble": "大失败",
        }.get(result.level, result.level)
        summary = (
            f"技能检定：{skill_name}={skill_value}，掷骰={result.roll}，结果={level_label}，"
            f"{'成功' if final_success else '失败'}{bp_note}{luck_note}{push_note}{opposed_note}"
        )
        return skill_name, summary, final_success, result.roll

    def _roll_d100_with_bonus_penalty(self, bonus_penalty: int) -> int:
        if bonus_penalty == 0:
            return self.dice.d100()
        return self.dice.roll_with_bonus_penalty(bonus_penalty=bonus_penalty)

    def _extract_bonus_penalty(self, action_text: str) -> int:
        bonus = 0
        penalty = 0

        for pattern in [r"\[(?:奖励骰|bonus)\s*[:：]\s*(\d+)\]", r"\[(?:奖励骰|bonus)\]"]:
            for match in re.finditer(pattern, action_text, flags=re.IGNORECASE):
                if match.lastindex:
                    bonus += int(match.group(1))
                else:
                    bonus += 1

        for pattern in [r"\[(?:惩罚骰|penalty)\s*[:：]\s*(\d+)\]", r"\[(?:惩罚骰|penalty)\]"]:
            for match in re.finditer(pattern, action_text, flags=re.IGNORECASE):
                if match.lastindex:
                    penalty += int(match.group(1))
                else:
                    penalty += 1

        if bonus == 0 and penalty == 0:
            if "奖励骰" in action_text:
                bonus = 1
            if "惩罚骰" in action_text:
                penalty = 1

        return max(-2, min(2, bonus - penalty))

    def _extract_opposed_target(self, action_text: str) -> Optional[Tuple[str, int]]:
        patterns = [
            r"\[(?:对抗|opposed)\s*[:：]\s*([^\]=:]+)\s*[=:：]\s*(\d{1,2})\]",
            r"\[(?:对抗|opposed)\s*[:：]\s*(\d{1,2})\]",
        ]

        m = re.search(patterns[0], action_text, flags=re.IGNORECASE)
        if m:
            target_name = m.group(1).strip()
            target_skill = max(1, min(99, int(m.group(2))))
            return target_name, target_skill

        m = re.search(patterns[1], action_text, flags=re.IGNORECASE)
        if m:
            target_skill = max(1, min(99, int(m.group(1))))
            return "目标", target_skill

        return None

    def _is_pushed_check(self, action_text: str) -> bool:
        return any(
            token in action_text.lower()
            for token in ["[孤注一掷]", "[pushed]", "孤注一掷", "pushed roll"]
        )

    def _resolve_opposed_result(
        self,
        attacker_skill: int,
        attacker_result,
        defender_skill: int,
        defender_result,
    ) -> str:
        level_rank = {
            "critical_success": 5,
            "extreme_success": 4,
            "hard_success": 3,
            "regular_success": 2,
            "failure": 1,
            "fumble": 0,
        }
        attacker_rank = level_rank.get(attacker_result.level, 0)
        defender_rank = level_rank.get(defender_result.level, 0)

        if attacker_rank > defender_rank:
            return "attacker_win"
        if attacker_rank < defender_rank:
            return "defender_win"

        if attacker_result.success and defender_result.success:
            if attacker_skill > defender_skill:
                return "attacker_win"
            if attacker_skill < defender_skill:
                return "defender_win"
            if attacker_result.roll < defender_result.roll:
                return "attacker_win"
            if attacker_result.roll > defender_result.roll:
                return "defender_win"
            return "tie"

        if not attacker_result.success and defender_result.success:
            return "defender_win"
        if attacker_result.success and not defender_result.success:
            return "attacker_win"
        return "tie"

    def _mark_growth_skill(self, player_id: str, skill_name: str) -> None:
        assert self.session is not None
        marks = self.session.skill_growth_marks.setdefault(player_id, [])
        if skill_name not in marks:
            marks.append(skill_name)

    def _apply_pushed_failure_consequence(self, player: InvestigatorCard) -> None:
        assert self.session is not None
        player.status.san = max(0, player.status.san - 1)
        self._append_condition(player.status, "孤注一掷反噬")
        if self.is_doom_clock_enabled():
            self.session.doom_clock = min(self.session.doom_max, self.session.doom_clock + 1)

    def _extract_skill_name(self, action_text: str, skills: Dict[str, int]) -> Optional[str]:
        explicit = re.search(r"\[(?:技能|skill|check)\s*[:：]\s*([^\]]+)\]", action_text, flags=re.IGNORECASE)
        if not explicit:
            return None
        name = explicit.group(1).strip()
        return name if name in skills else None

    def _extract_luck_spend(self, action_text: str) -> int:
        m = re.search(r"\[(?:幸运|luck)\s*[:：]\s*(\d+)\]", action_text, flags=re.IGNORECASE)
        if not m:
            return 0
        return max(0, int(m.group(1)))

    def _apply_san_flow(self, player_id: str, player: InvestigatorCard, action_text: str) -> Tuple[int, str]:
        horror_tokens = ["恐怖", "怪物", "尸体", "血肉", "异象", "神话", "祭仪", "触手", "邪神"]
        if not any(token in action_text for token in horror_tokens):
            return 0, ""

        san_target = max(1, min(99, player.status.san))
        roll = self.dice.d100()
        result = evaluate_coc7_check(san_target, roll)

        if result.success:
            loss = 0 if "轻微" in action_text else 1
        else:
            loss = 1 + (self.dice.d10() % 3)

        old_san = player.status.san
        player.status.san = max(0, player.status.san - loss)
        self._track_san_loss(player_id=player_id, loss=loss)

        if loss >= 3:
            rounds = 1 + (self.dice.d10() % 10)
            self._append_condition(player.status, f"临时疯狂({rounds}轮)")

        extra = self._check_indefinite_madness(player_id=player_id, player=player)
        suffix = f"，{extra}" if extra else ""
        return loss, f"SAN检定：{san_target} vs {roll}，损失SAN={loss} ({old_san}->{player.status.san}){suffix}"

    def _discover_clues(
        self,
        action_text: str,
        node_id: str,
        location_id: str,
        check_skill: Optional[str],
        check_success: Optional[bool],
        player_id: str,
    ) -> Tuple[List[str], str]:
        assert self.module is not None
        assert self.session is not None

        lower_action = action_text.lower()
        found_ids: List[str] = []
        san_from_clues = 0

        for clue in self.module.clues.values():
            if clue.clue_id in self.session.discovered_clues:
                continue
            if clue.required_flags and not set(clue.required_flags).issubset(self.session.flags):
                continue
            if clue.node_id and clue.node_id != node_id:
                continue
            if clue.location_id and clue.location_id != location_id:
                continue
            if clue.required_keywords_any and not any(
                self._keyword_is_affirmed(lower_action, keyword.lower())
                for keyword in clue.required_keywords_any
            ):
                continue

            if clue.require_skill:
                primary_match = self._skill_matches_requirement(check_skill, clue.require_skill, action_text)
                alternative_match = check_skill is not None and check_skill in clue.alternative_skills
                if not primary_match and not alternative_match:
                    continue
            if clue.require_success and check_success is not True:
                continue

            if not any(keyword.lower() in lower_action for keyword in clue.keywords):
                continue

            self.session.discovered_clues.add(clue.clue_id)
            self.session.flags.add(f"clue:{clue.clue_id}")
            found_ids.append(clue.clue_id)
            if clue.san_impact > 0 and player_id in self.session.players:
                player = self.session.players[player_id]
                player.status.san = max(0, player.status.san - clue.san_impact)
                san_from_clues += clue.san_impact
                self._track_san_loss(player_id=player_id, loss=clue.san_impact)
                self._check_indefinite_madness(player_id=player_id, player=player)

        if not found_ids:
            return [], ""

        summary = f"发现线索 {len(found_ids)} 条"
        if san_from_clues > 0:
            summary += f"，额外SAN损失 {san_from_clues}"
        return found_ids, summary

    @staticmethod
    def _keyword_is_affirmed(action_text: str, keyword: str) -> bool:
        for match in re.finditer(re.escape(keyword), action_text, flags=re.IGNORECASE):
            prefix = action_text[max(0, match.start() - 12):match.start()]
            if re.search(r"(?:放弃|离开|不再|不查|停止|结束|跳过|避开).{0,4}$", prefix):
                continue
            return True
        return False

    @staticmethod
    def _skill_matches_requirement(actual: Optional[str], required: Optional[str], action_text: str = "") -> bool:
        if not required:
            return True
        if actual == required:
            return True
        conversation_skills = {"交谈", "说服", "话术"}
        if required == "交谈" and actual is None:
            return any(token in action_text for token in ("交谈", "询问", "打听", "问问", "聊天", "搭话"))
        return actual in conversation_skills and required in conversation_skills

    def _apply_transition(
        self,
        node: StoryNode,
        action_text: str,
        check_success: Optional[bool],
        preserve_explicit_location: bool = False,
    ) -> bool:
        assert self.module is not None
        assert self.session is not None

        lowered = action_text.lower()
        for tr in node.transitions:
            if tr.required_flags and not set(tr.required_flags).issubset(self.session.flags):
                continue

            keyword_hit = any(self._transition_keyword_is_player_action(lowered, k.lower()) for k in tr.trigger_keywords)
            if not keyword_hit:
                continue

            if tr.require_success and check_success is not True and not (
                tr.allow_without_check and check_success is None
            ):
                continue
            target_node = self.module.story_nodes[tr.target_node_id]
            # A travel action owns the player's physical location. Do not let a
            # milestone with a different location silently teleport the party.
            if preserve_explicit_location and target_node.location_id != self.session.current_location_id:
                continue

            self.session.current_node_id = tr.target_node_id
            new_node = target_node
            self.session.current_location_id = new_node.location_id
            for p in self.session.players.values():
                p.status.location_id = new_node.location_id
            self.session.flags.update(tr.set_flags)
            self.session.continuity_facts.update(tr.continuity_updates)
            return True
        return False

    def _apply_module_action_rules(self, action_text: str, check_success: Optional[bool]) -> List[str]:
        assert self.module is not None
        assert self.session is not None

        lowered = action_text.lower()
        messages: List[str] = []
        for rule_index, rule in enumerate(self.module.action_rules):
            rule_id = str(rule.get("rule_id", "")).strip() or str(rule_index)
            once_flag = f"module_action_rule:{rule_id}"
            set_flags = {str(flag) for flag in rule.get("set_flags", [])}
            location_id = str(rule.get("location_id", ""))
            if location_id and location_id != self.session.current_location_id:
                continue
            if bool(rule.get("require_success", False)) and check_success is not True:
                continue
            required_flags = {str(flag) for flag in rule.get("required_flags", [])}
            if required_flags and not required_flags.issubset(self.session.flags):
                continue
            if bool(rule.get("once", False)):
                if once_flag in self.session.flags:
                    continue
                if set_flags and set_flags.issubset(self.session.flags):
                    self.session.flags.add(once_flag)
                    continue
            keywords_all = [str(keyword).lower() for keyword in rule.get("keywords_all", rule.get("keywords", []))]
            keywords_any = [str(keyword).lower() for keyword in rule.get("keywords_any", [])]
            if keywords_all and not all(keyword in lowered for keyword in keywords_all):
                continue
            if keywords_any and not any(keyword in lowered for keyword in keywords_any):
                continue
            self.session.flags.update(set_flags)
            self.session.continuity_facts.update(
                {str(k): str(v) for k, v in dict(rule.get("continuity_updates", {})).items()}
            )
            if bool(rule.get("once", False)):
                self.session.flags.add(once_flag)
            player_message = str(rule.get("player_message", "")).strip()
            if player_message and player_message not in messages:
                messages.append(player_message)
        return messages

    @staticmethod
    def _is_delegated_action_prefix(prefix: str) -> bool:
        delegated = re.search(r"(?:代为|替我|替我们|帮我去|帮我们去)", prefix[-24:])
        asks_someone = re.search(r"(?:请|让|叫|拜托|委托)(?!求).{0,16}$", prefix)
        accompanies_player = re.search(r"(?:带路|陪同|同行|一起|随我)", prefix[-16:])
        return bool(delegated or (asks_someone and not accompanies_player))

    @classmethod
    def _transition_keyword_is_player_action(cls, action_text: str, keyword: str) -> bool:
        for match in re.finditer(re.escape(keyword), action_text, flags=re.IGNORECASE):
            clause_start = max(
                action_text.rfind(mark, 0, match.start())
                for mark in ("。", "！", "？", "；", ";", "，", ",", "\n")
            )
            prefix = action_text[clause_start + 1:match.start()].strip()
            if cls._is_delegated_action_prefix(prefix) or cls._is_referential_travel_prefix(prefix):
                continue
            return True
        return False

    @staticmethod
    def _is_referential_travel_prefix(prefix: str) -> bool:
        recent = prefix[-40:]
        if re.search(r"(?:带路|陪同|同行|一起|随我|随我们)", recent):
            return False
        if re.search(
            r"(?:我|我们|调查员)(?:现在|随后|立即|直接|已经)?(?:决定|准备|打算|要|将)",
            recent,
        ):
            return False
        return bool(
            re.search(
                r"(?:询问|追问|打听|确认|核实|判断|了解|调查|查看|记录|回忆|提到|提起|"
                r"请求|要求|劝说|喊话|希望|是否|有没有)",
                recent,
            )
        )

    def _apply_ai_directed_transition(
        self,
        node: StoryNode,
        ctx,
        check_success: Optional[bool],
        preserve_explicit_location: bool = False,
        movement_succeeded: bool = False,
        same_location_entry: bool = False,
    ) -> str:
        """Let an AI KP map free-form intent to an already legal module milestone."""
        assert self.module is not None
        assert self.session is not None

        milestone_intent = bool(
            self._action_allows_remote_milestone(ctx.action_text)
            or re.search(
                r"(?:进入|进去|入内|进屋|开门|开锁|破门|翻窗|潜入|闯入|跟踪|尾随|追赶|"
                r"说服|劝服|揭穿|识破|阻止|中断|摧毁|破坏|救出|释放|逮捕|制服|逃离|完成)",
                ctx.action_text,
            )
            or check_success is True
        )
        if not milestone_intent:
            return ""

        available = []
        by_target = {}
        for tr in node.transitions:
            if tr.required_flags and not set(tr.required_flags).issubset(self.session.flags):
                continue
            if tr.require_success and check_success is not True:
                continue
            target = self.module.story_nodes[tr.target_node_id]
            if preserve_explicit_location and target.location_id != self.session.current_location_id:
                continue
            if same_location_entry and target.location_id != self.session.current_location_id:
                continue
            if (
                target.location_id != self.session.current_location_id
                and not movement_succeeded
                and not self._action_allows_remote_milestone(ctx.action_text)
            ):
                continue
            available.append(
                {
                    "target_node_id": target.node_id,
                    "title": target.title,
                    "summary": target.summary,
                    "objectives": "；".join(target.objectives),
                }
            )
            by_target[target.node_id] = tr

        selected_target = self.narrator.select_transition(ctx, available)
        transition = by_target.get(selected_target or "")
        if transition is None:
            return ""

        self.session.current_node_id = transition.target_node_id
        new_node = self.module.story_nodes[transition.target_node_id]
        self.session.current_location_id = new_node.location_id
        for player in self.session.players.values():
            player.status.location_id = new_node.location_id
        self.session.flags.update(transition.set_flags)
        self.session.continuity_facts.update(transition.continuity_updates)
        return f"【情节推进】KP 将该行动裁定为达成里程碑：{new_node.title}。"

    @classmethod
    def _action_allows_remote_milestone(cls, action_text: str) -> bool:
        """Require player-authored travel or entry intent before changing scenes."""
        pattern = re.compile(
            r"(?:前往|前去|去往|赶往|赶到|抵达|到达|回到|返回|离开|进入|进去|入内|进屋|"
            r"出发|进发|启程|动身|前进|深入|步行|"
            r"闯入|潜入|带我去|带我进|陪我去|陪我进|乘坐|搭乘|乘火车|坐火车|登上|"
            r"跟踪|跟随|跟上|追踪|尾随|追赶|追逐)"
        )
        for match in pattern.finditer(action_text):
            if match.group(0) in {
                "进入", "进去", "入内", "进屋", "闯入", "潜入",
            } and cls._is_hypothetical_entry_mention(action_text, match.start(), match.end()):
                continue
            if match.group(0).startswith(("带我", "陪我")):
                return True
            clause_start = max(
                action_text.rfind(mark, 0, match.start())
                for mark in ("。", "！", "？", "；", ";", "，", ",", "\n")
            )
            prefix = action_text[clause_start + 1:match.start()].strip()
            if cls._is_delegated_action_prefix(prefix) or cls._is_referential_travel_prefix(prefix):
                continue
            return True
        return False

    def _update_npc_relations(
        self,
        action_text: str,
        player_id: str,
        check_skill: Optional[str],
        check_success: Optional[bool],
    ) -> None:
        assert self.session is not None

        if check_success is None:
            return
        social_skills = {"交谈", "说服", "话术", "快速交谈", "魅惑", "恐吓"}
        if check_skill is not None and check_skill not in social_skills:
            return

        relation_delta = 0
        if any(t in action_text for t in ["说服", "话术", "安抚", "交涉", "谈判"]):
            relation_delta = 2 if check_success else -1
        elif any(t in action_text for t in ["威胁", "攻击", "恐吓"]):
            relation_delta = -3 if check_success else -1

        if relation_delta == 0:
            return

        for npc in self.session.npcs.values():
            if (
                npc.location_id != self.session.current_location_id
                or not npc.is_present(self.session.day_count, self.session.flags)
            ):
                continue
            old = npc.relation_to_players.get(player_id, 0)
            npc.relation_to_players[player_id] = max(-100, min(100, old + relation_delta))

    def _apply_combat_consequence(
        self,
        action_text: str,
        player_id: str,
        check_skill: Optional[str],
        check_success: Optional[bool],
    ) -> Tuple[str, str]:
        assert self.session is not None

        combat_tokens = ["攻击", "斗殴", "开枪", "射击", "挥砍", "阻止仪式", "摧毁"]
        if check_skill != "斗殴" and not any(token in action_text for token in combat_tokens):
            return "", ""
        if check_success is None:
            return "", ""

        available_targets = [
            npc
            for npc in self.session.npcs.values()
            if npc.location_id == self.session.current_location_id
            and npc.is_present(self.session.day_count, self.session.flags)
        ]
        if not available_targets:
            return "", ""

        environment_tokens = tuple(self.module.environment_target_keywords) if self.module is not None else ()
        if any(token in action_text for token in environment_tokens):
            outcome = "成功" if check_success else "失败"
            return "", f"环境目标结算：{outcome}，未对NPC结算伤害"

        explicit_targets = [
            npc
            for npc in available_targets
            if npc.npc_id in action_text or self._fact_entity_mentioned(npc.name, action_text)
        ]
        target = explicit_targets[0] if explicit_targets else available_targets[0]
        player = self.session.players[player_id]
        target_label = target.public_label or target.name

        if check_success is True:
            damage = max(1, (self.dice.d10() + 1) // 2)
            before = target.hit_points
            target.hit_points = max(0, target.hit_points - damage)
            msg = f"【战斗结算】你命中{target_label}，造成{damage}点伤害（HP {before}->{target.hit_points}）。"
            if target.hit_points == 0:
                if "失去行动能力" not in target.status:
                    target.status = f"{target.status}|失去行动能力"
                self.session.flags.add(f"npc_down:{target.npc_id}")
                msg += f"{target_label}失去行动能力。"
            summary = f"战斗结算：{target_label} HP {before}->{target.hit_points}"
            return msg, summary

        retaliation = 1 + (self.dice.d10() % 3)
        before_hp = player.status.hp
        player.status.hp = max(0, player.status.hp - retaliation)
        if player.status.hp == 0:
            self._append_condition(player.status, "濒死")
        msg = (
            f"【战斗反制】{target_label}抓住你的破绽，造成{retaliation}点伤害"
            f"（HP {before_hp}->{player.status.hp}）。"
        )
        summary = f"战斗反制：{player.investigator_name} HP {before_hp}->{player.status.hp}"
        return msg, summary

    def _update_continuity_facts(
        self,
        action_text: str,
        before_location_id: str,
        movement_succeeded: bool,
        check_success: Optional[bool],
        discovered_clues: List[str],
    ) -> None:
        assert self.session is not None

        assert self.module is not None
        for clue_id in discovered_clues:
            clue = self.module.clues.get(clue_id)
            if clue is not None:
                self.session.continuity_facts[f"clue:{clue_id}"] = f"{clue.title}：{clue.description}"

        if movement_succeeded and "侧门" in action_text:
            before_name = self.module.locations[before_location_id].name
            current_name = self.module.locations[self.session.current_location_id].name
            self.session.continuity_facts[f"entry:{self.session.current_location_id}"] = (
                f"调查员经侧门从{before_name}进入{current_name}，正门和门闩没有被破坏。"
            )

        if check_success is True and any(token in action_text for token in ("点燃", "焚毁", "纵火", "煤油")):
            location_name = self.module.locations[self.session.current_location_id].name
            self.session.continuity_facts[f"fire:{self.session.current_location_id}"] = (
                f"{location_name}已经起火，火灾及烧毁后果持续存在。"
            )

    def _advance_doom_clock(self, check_success: Optional[bool], action_text: str) -> None:
        assert self.session is not None
        assert self.module is not None

        config = self._doom_config_for_module(self.module)
        if not config:
            return

        lower = action_text.lower()
        delta = 0
        if check_success is False:
            delta += int(config.get("failed_check_delta", 1))
        if any(token in lower for token in ["等待", "拖延", "休息", "发呆", "犹豫"]):
            delta += int(config.get("delay_action_delta", 1))
        if any(token in lower for token in ["迅速", "果断", "立即"]):
            delta += int(config.get("decisive_action_delta", -1))

        if delta == 0:
            return

        old = self.session.doom_clock
        self.session.doom_clock = max(0, min(self.session.doom_max, self.session.doom_clock + delta))

        for threshold, flag in dict(config.get("threshold_flags", {})).items():
            threshold_value = int(threshold)
            if old < threshold_value <= self.session.doom_clock and str(flag).strip():
                self.session.flags.add(str(flag).strip())

    # -----------------------------
    # Formatting and parsing
    # -----------------------------
    def _sanitize_player_narration(self, narration: str) -> str:
        """Defend the player channel from accidental narrator diagnostics."""
        text = (narration or "").strip()
        hidden_headers = "规则依据|结构化状态|推进状态|状态更新|系统状态|GM调试"
        text = re.sub(
            rf"(?:^|\n)【(?:{hidden_headers})】[\s\S]*?(?=\n【|\Z)",
            "",
            text,
        ).strip()
        # Models and local fallbacks may put diagnostics in an ordinary paragraph.
        # Remove only the diagnostic sentence, preserving nearby diegetic prose.
        text = re.sub(r"(?:^|\n)[^\n]*(?:节点摘要|内部节点|停滞计数|灾厄时钟|规则依据|检定公式|结构化状态)[^\n]*", "", text)
        text = re.sub(r"(?:^|\n)[^\n]*你的行动改变了现场的节奏[^\n]*", "", text)
        text = re.sub(r"(?:^|\n)[^\n]*你的行动在现场留下了明确变化[^\n]*", "", text)
        text = text.replace("现场的反应仍在等待你下一步行动。", "门内的动静暂时停了下来。")
        text = text.replace("现场仍有值得继续调查的细节。", "阴影里还有尚未确认的细节。")
        if self.module is not None:
            # Replace internal identifiers if a model echoes the state ledger.
            # Location names are diegetic; node ids and flags are not.
            for location_id, location in sorted(
                self.module.locations.items(), key=lambda item: len(item[0]), reverse=True
            ):
                if location_id:
                    text = text.replace(location_id, location.name)
            hidden_identifiers = set(self.module.story_nodes) | set(self.module.locations)
            hidden_identifiers.update(self.module.clues)
            hidden_identifiers.update(self.module.npcs)
            if self.session is not None:
                hidden_identifiers.update(str(flag) for flag in self.session.flags)
            for identifier in sorted(hidden_identifiers, key=len, reverse=True):
                if identifier:
                    text = text.replace(identifier, "")
            text = re.sub(
                r"\b[A-Za-z][A-Za-z0-9]*(?::[A-Za-z0-9_-]+|_[A-Za-z0-9_]+)\b",
                "",
                text,
            )
            for node_id in sorted(self.module.story_nodes, key=len, reverse=True):
                text = text.replace(node_id, "当前场景")
        return text

    def _narrative_guard_reasons(
        self,
        narration: str,
        action_text: str,
        explicit_move_attempted: bool,
        movement_succeeded: bool,
        entry_authorized: bool,
        check_success: Optional[bool],
        discovered_clues: set,
        newly_discovered_clues: List[str],
        explicit_move_target: Optional[str] = None,
        resolved_move_target: Optional[str] = None,
        movement_outcome: str = "",
        player_id: str = "",
    ) -> List[str]:
        """Reject only claims that contradict authoritative state for this turn."""
        assert self.module is not None
        text = narration or ""
        reasons: List[str] = []

        # A multi-hop journey may physically advance one location while the
        # requested destination remains ahead. Check the AI draft separately
        # from the authoritative movement prefix so it cannot narrate arrival
        # at the final destination prematurely.
        semantic_text = text.replace(movement_outcome, "") if movement_outcome else text
        if (
            movement_succeeded
            and explicit_move_target
            and resolved_move_target
            and self.session.current_location_id != resolved_move_target
        ):
            target_location = self.module.locations.get(resolved_move_target)
            target_terms = [explicit_move_target]
            if target_location is not None:
                target_terms.extend(
                    [target_location.name, *self._location_aliases().get(resolved_move_target, [])]
                )
            target_mentioned = any(
                len(term.strip()) >= 2 and self._fact_entity_mentioned(term, semantic_text)
                for term in target_terms
                if term
            )
            arrival_word = re.search(
                r"(?:抵达|到达|来到|进入|踏入|闯入|潜入|站在|房门已经|门已经|屋内|室内)",
                semantic_text,
            )
            if target_mentioned and arrival_word:
                reasons.append("premature_final_destination_claim")

        reasons.extend(self._continuity_guard_reasons(text, player_id))

        current_location_id = self.session.current_location_id
        grounded_item_facts = list(self.session.continuity_facts.values())
        grounded_item_facts.extend(
            fact
            for npc in self.session.npcs.values()
            if npc.location_id == current_location_id
            and npc.is_present(self.session.day_count, self.session.flags)
            for fact in npc.conversation_facts
        )
        for fact in grounded_item_facts:
            if not re.search(r"(?:保存|保管|存放)", fact):
                continue
            other_location = next(
                (
                    location
                    for location_id, location in self.module.locations.items()
                    if location_id != current_location_id and location.name in fact
                ),
                None,
            )
            if other_location is None:
                continue
            artifact = re.split(r"(?:由|在)", fact, maxsplit=1)[0].strip(" ，。；：")
            if len(artifact) < 3 or artifact not in text:
                continue
            newer_handoff = any(
                artifact in continuity
                and re.search(r"(?:交给|递给|交还|随身携带|已经取得|已经拿到)", continuity)
                for continuity in self.session.continuity_facts.values()
            )
            if newer_handoff:
                continue
            artifact_pattern = re.escape(artifact)
            storage_claim = re.search(
                rf"(?:抽屉|柜|箱|包)[^。！？\n]{{0,70}}{artifact_pattern}"
                rf"|{artifact_pattern}[^。！？\n]{{0,70}}(?:抽屉|柜|箱|包)"
                rf"|(?:取出|拿出|翻出|递出|交出)[^。！？\n]{{0,40}}{artifact_pattern}",
                text,
            )
            if storage_claim:
                reasons.append("artifact_relocated_against_continuity")
                break

        is_conversation_action = self._is_conversation_action(action_text)
        if not is_conversation_action:
            present_names = [
                npc.name
                for npc in self.session.npcs.values()
                if npc.location_id == self.session.current_location_id
                and npc.is_present(self.session.day_count, self.session.flags)
            ]
            if present_names and self._contains_spoken_quote(text):
                reasons.append("unsolicited_npc_testimony")
            for paragraph in re.split(r"\n+", text):
                has_present_npc = any(self._fact_entity_mentioned(name, paragraph) for name in present_names)
                has_quote = bool(re.search(r"[“\"][^”\"]{4,}[”\"]", paragraph))
                if has_present_npc and (self._contains_spoken_quote(paragraph) or has_quote):
                    if "unsolicited_npc_testimony" not in reasons:
                        reasons.append("unsolicited_npc_testimony")
                    break

        for npc in self.session.npcs.values():
            if (
                npc.location_id != self.session.current_location_id
                or not npc.is_present(self.session.day_count, self.session.flags)
                or self._npc_identity_is_public(npc, action_text)
            ):
                continue
            if any(self._fact_entity_mentioned(part, text) for part in self._npc_name_parts(npc.name)):
                reasons.append(f"unrevealed_npc_identity:{npc.npc_id}")

        arrival_claim = re.search(
            r"(?:已经|已|成功)?(?:抵达|到达|进入|踏入|闯入|潜入|翻入|翻进|钻入|跨入|来到|赶到)"
            r"(?:了)?[^。！？\n]{0,12}(?:目标|目的地|那里|现场|屋内|室内|房内|小屋|房间|起居室|客厅|卧室|书房|阁楼|工作间)",
            text,
        ) or re.search(
            r"(?:翻|爬|钻|闯)[^。！？\n]{0,10}(?:窗|门)[^。！？\n]{0,10}(?:进去|进入|入内)",
            text,
        ) or re.search(
            r"(?:跨过|越过)[^。！？\n]{0,10}(?:门槛|入口)",
            text,
        )
        if arrival_claim and not entry_authorized:
            reasons.append("arrival_claim_without_movement")

        if check_success is False:
            success_pattern = re.compile(
                r"(?:检定|尝试|行动|调查|搜索|破解|打开|说服|交涉|发现|找到|确认)"
                r"[^。！？\n]{0,24}(?:成功|顺利|找到了|发现了|打开了|说服了|破解了)"
            )
            uncertainty_pattern = re.compile(r"(?:未能|没有|无法|尚未|不确定|迹象|待核实|没有确认)")
            if any(
                success_pattern.search(sentence) and not uncertainty_pattern.search(sentence)
                for sentence in re.split(r"(?<=[。！？])", text)
            ):
                reasons.append("success_claim_after_failed_check")

        if check_success is False and newly_discovered_clues:
            if re.search(r"(?:证明|明确确认|完全确认|确定|认出|看清|查明|已经找到)", text) and not re.search(
                r"(?:未能|无法|尚未|不确定|迹象|待核实|没有确认)", text
            ):
                reasons.append("overconfident_clue_after_failed_check")

        if check_success is False and not newly_discovered_clues:
            failed_evidence_claim = re.search(
                r"(?:标题|地址|信中|纸上|剪报|照片中|字样|记录显示|写着|证明了|表明了|确认了|指向了)",
                text,
            )
            action_mentions_evidence = re.search(
                r"(?:标题|地址|信件|信中|纸上|剪报|照片|字样|记录|日记|笔记)",
                action_text,
            )
            if failed_evidence_claim and not action_mentions_evidence:
                reasons.append("evidence_claim_after_failed_check")

        if not newly_discovered_clues:
            artifact_claim = re.search(
                r"(?:地址|姓名|车牌|剪报|信件|信中|照片|日记|笔记|地图|时刻表|受害者名单|仪式记录|血迹)",
                text,
            )
            concrete_assertion = re.search(
                r"(?:写着|显示|指向|标注|圈画|圈出|可见|看出|辨认出|发现|找到|证明|表明|确认)",
                text,
            )
            action_mentions_artifact = bool(
                artifact_claim and self._fact_term_in_text(artifact_claim.group(0), action_text)
            )
            known_artifact_text = "".join(
                self.module.clues[clue_id].title + self.module.clues[clue_id].description
                for clue_id in discovered_clues
                if clue_id in self.module.clues
            )
            artifact_is_known = bool(
                artifact_claim and self._fact_term_in_text(artifact_claim.group(0), known_artifact_text)
            )
            if artifact_claim and concrete_assertion and not action_mentions_artifact and not artifact_is_known:
                reasons.append("plot_evidence_claim_without_record")

        public_fact_text = ""
        current_location = self.module.locations.get(self.session.current_location_id)
        if current_location is not None:
            public_fact_text += current_location.name + current_location.description
            # The arrival description is part of what the player can see on
            # entering a scene, so it must be accepted by the continuity guard.
            public_fact_text += current_location.arrival_description
        for clue_id in discovered_clues:
            clue = self.module.clues.get(clue_id)
            if clue is not None:
                public_fact_text += clue.title + clue.description
        public_fact_text += "".join(self.session.continuity_facts.values())
        for npc in self.session.npcs.values():
            if (
                npc.location_id == self.session.current_location_id
                and npc.is_present(self.session.day_count, self.session.flags)
            ):
                public_fact_text += "".join(npc.conversation_facts)

        exact_quantity = re.compile(
            r"(?:\d+|[一二两三四五六七八九十百]+)(?:天|日|晚|周|星期|个月|月|年|小时|分钟|英里|先令|英镑|镑|家|间|处)"
        )
        speech_marker = re.compile(r"(?:说|表示|告诉|声称|回答|补充|回忆|抱怨|嘀咕|喊|问|声音|语气)")
        compact_public_fact_text = re.sub(r"\s+", "", public_fact_text)
        compact_action_text = re.sub(r"\s+", "", action_text)
        nearby_npcs = [
            npc
            for npc in self.session.npcs.values()
            if npc.location_id == self.session.current_location_id
            and npc.is_present(self.session.day_count, self.session.flags)
        ]
        for paragraph in re.split(r"\n+", text):
            if not speech_marker.search(paragraph):
                continue
            npc_identified = any(self._fact_entity_mentioned(npc.name, paragraph) for npc in nearby_npcs)
            sole_npc_speaking = len(nearby_npcs) == 1 and self._contains_spoken_quote(paragraph)
            if not npc_identified and not sole_npc_speaking:
                continue
            if any(
                re.sub(r"\s+", "", match.group(0)) not in compact_public_fact_text
                and re.sub(r"\s+", "", match.group(0)) not in compact_action_text
                for match in exact_quantity.finditer(paragraph)
            ):
                reasons.append("unsupported_npc_exact_quantity")
                break

        # Titles and ordinary background characters are soft-canon details.
        # Guard only details that would function as evidence, hidden access or
        # an anachronistic communication channel.
        unsupported_specifics = []
        unsupported_specifics.extend(
            marker
            for marker in (
                "电话号码", "联系电话", "邮箱地址", "电子邮箱", "信纸", "账单", "回执",
                "运输合同", "送货单据",
            )
            if marker in text
        )
        unsupported_specifics.extend(
            marker
            for marker in ("鞋印", "脚印", "拖拽痕迹", "指纹", "弹壳", "暗门", "密道")
            if marker in text
        )
        unsupported_specifics.extend(
            match.group(0)
            for match in re.finditer(
                r"(?:标题|纸上|剪报上|信中)(?:写着|印着|标注)[：:]?[‘'\"“][^’'\"”]{2,50}[’'\"”]",
                text,
            )
        )
        if any(item not in public_fact_text for item in unsupported_specifics):
            reasons.append("unsupported_specific_detail")

        if not newly_discovered_clues:
            witness_roles = r"(?:老妇人|老人|妇人|女人|男人|女子|男子|邻居|当地人|路人|住客|店员|职员|村民|镇民|旁观者)"
            concrete_testimony = re.compile(
                r"(?:最近|昨晚|夜里|深夜|几周|几天|每天|经常|有人|看见|见过|听见|听到|"
                r"住在|去过|离开|运往|搬运|货车|木箱|访客)"
            )
            for paragraph in re.split(r"\n+", text):
                if not re.search(witness_roles, paragraph):
                    continue
                if not re.search(r"(?:说|表示|告诉|声称|回忆|抱怨|嘀咕|回答|补充)[：:]?", paragraph):
                    continue
                if concrete_testimony.search(paragraph) and not self._grounded_present_npc_testimony(
                    paragraph,
                    action_text,
                    nearby_npcs,
                ):
                    reasons.append("unsupported_witness_testimony")
                    break

        witness_roles = r"(?:老妇人|老人|妇人|女人|男人|女子|男子|邻居|当地人|本地人|路人|住客|店员|职员|村民|镇民|旁观者)"
        anomaly_markers = ("巨大黑影", "大鸟", "异光", "忽明忽暗", "翅膀声", "怪叫")
        for paragraph in re.split(r"\n+", text):
            if not re.search(witness_roles, paragraph):
                continue
            quoted_parts = re.findall(r"[“\"‘]([^”\"’]{2,})[”\"’]", paragraph)
            spoken_text = " ".join(quoted_parts)
            if not spoken_text and re.search(r"(?:说|表示|告诉|声称|回答|补充|回忆|抱怨|嘀咕)[：:]?", paragraph):
                spoken_text = paragraph
            unsupported_anomalies = [
                marker for marker in anomaly_markers if marker in spoken_text and marker not in public_fact_text
            ]
            if unsupported_anomalies:
                reasons.append("unsupported_witness_anomaly")
                break

        for clue_id, clue in self.module.clues.items():
            if clue_id in discovered_clues:
                continue
            clue_terms = [clue.title] + [part for part in clue.description.split("，") if len(part) >= 6]
            if not any(self._fact_term_in_text(term, text) for term in clue_terms):
                continue
            if self._fact_term_in_text(clue.title, action_text):
                continue
            if re.search(r"(?:发现|找到|翻出|确认|证实|看见|辨认|取得|获得|读到|查到)", text):
                reasons.append(f"undiscovered_clue_claim:{clue_id}")
                break

        location_id = self.session.current_location_id if self.session is not None else ""
        current_location = self.module.locations.get(location_id)
        allowed_fact_text = action_text
        if current_location is not None:
            allowed_fact_text += current_location.name + current_location.description
        for clue_id in discovered_clues:
            clue = self.module.clues.get(clue_id)
            if clue is not None:
                allowed_fact_text += clue.title + clue.description
        for npc in self.session.npcs.values():
            if npc.location_id == location_id and npc.is_present(self.session.day_count, self.session.flags):
                allowed_fact_text += npc.name + "".join(npc.conversation_facts)

        for npc in self.session.npcs.values():
            if (
                npc.location_id == location_id
                and npc.is_present(self.session.day_count, self.session.flags)
            ):
                continue
            if not self._npc_reference_mentioned(npc.name, text):
                continue
            presence_claim = any(
                self._npc_presence_claim_in_sentence(npc.name, sentence)
                for sentence in re.split(r"[。！？\n]", text)
            )
            if presence_claim:
                reasons.append(f"unavailable_npc_present:{npc.npc_id}")
                break

        for npc in self.module.npcs.values():
            if npc.location_id == location_id:
                continue
            if self._fact_entity_mentioned(npc.name, text) and not self._fact_entity_mentioned(npc.name, allowed_fact_text):
                reasons.append(f"unintroduced_npc_reference:{npc.npc_id}")
                break

        for other_location_id, other_location in self.module.locations.items():
            if other_location_id == location_id:
                continue
            if self._fact_entity_mentioned(other_location.name, text) and not self._fact_entity_mentioned(other_location.name, allowed_fact_text):
                reasons.append(f"unintroduced_location_reference:{other_location_id}")
                break

        return reasons

    @staticmethod
    def _is_conversation_action(action_text: str) -> bool:
        return any(
            token in action_text
            for token in (
                "询问", "追问", "请教", "盘问", "交谈", "说服", "话术", "安抚", "交涉",
                "谈判", "采访", "质问", "解释", "请求", "打听", "问问", "问他", "搭话",
            )
        )

    def _is_grounded_npc_dialogue(self, action_text: str) -> bool:
        if not self._is_conversation_action(action_text):
            return False
        # Plot-fact questions stay deterministic. Social roleplay and mundane
        # conversation may use the creative narrator; state guards still
        # enforce clues, continuity, location and NPC availability.
        fact_markers = (
            "职业", "合同", "失踪", "地址", "住址", "去向", "线索", "证据", "资料", "档案",
            "照片", "剪报", "信件", "日记", "笔记", "地图", "时刻表", "车牌", "货车", "木箱",
            "仪式", "神话", "凶手", "谋杀", "尸体", "血迹", "认识",
            "见过", "听说", "什么时候", "何时", "哪里", "何处", "谁是", "是否知道",
        )
        if any(marker in action_text for marker in fact_markers):
            return True
        if self.module is None:
            return False
        fact_question = any(marker in action_text for marker in ("询问", "追问", "盘问", "采访", "打听", "请教"))
        named_plot_entity = any(
            self._fact_entity_mentioned(npc.name, action_text)
            for npc in self.module.npcs.values()
        )
        module_plot_terms = list(self.module.environment_target_keywords)
        for clue in self.module.clues.values():
            module_plot_terms.extend([clue.title, *clue.keywords])
        return fact_question and (
            named_plot_entity
            or any(term and term in action_text for term in module_plot_terms)
        )

    def _is_grounded_investigation(self, action_text: str) -> bool:
        investigation_intent = any(
            token in action_text
            for token in (
                "查看", "观察", "寻找", "找寻", "搜寻", "查找", "翻找", "翻阅", "查阅",
                "检查", "搜查", "搜索", "调查", "核对", "辨认", "侦查", "聆听",
            )
        )
        hard_evidence_target = any(
            token in action_text
            for token in (
                "照片", "剪报", "信件", "信纸", "日记", "笔记", "地图", "时刻表", "档案", "记录",
                "账单", "回执", "合同", "车牌", "血迹", "尸体", "遗体", "雕像", "仪式",
                "魔法书", "地址", "姓名", "门锁", "钥匙", "暗门", "密道",
            )
        )
        module_plot_terms: List[str] = []
        if self.module is not None:
            module_plot_terms.extend(self.module.environment_target_keywords)
            for clue in self.module.clues.values():
                module_plot_terms.extend([clue.title, *clue.keywords])
        return investigation_intent and (
            hard_evidence_target
            or any(term and term in action_text for term in module_plot_terms)
        )

    @staticmethod
    def _is_grounded_access_action(action_text: str) -> bool:
        return any(
            token in action_text
            for token in (
                "潜入", "溜进", "进入", "入内", "进屋", "走进", "绕开", "越过", "翻窗", "翻入",
                "翻进", "撬门", "破门", "撞开", "砸窗", "砸碎", "打碎", "推开窗户",
                "开门", "打开房门", "打开公寓", "协助打开",
            )
        )

    @staticmethod
    def _contains_spoken_quote(text: str) -> bool:
        return bool(
            re.search(
                r"(?:说|问|喊|答|表示|告诉|声称|回答|补充|嘀咕|声音|语气)"
                r"[^。！？\n]{0,80}[：:]?[“\"][^”\"]{4,}[”\"]",
                text,
            )
            or re.search(
                r"[“\"][^”\"]{4,}[”\"][^。！？\n]{0,24}(?:说|问|喊|回答|补充|嘀咕)",
                text,
            )
        )

    def _clean_guarded_narration(self, narration: str, reasons: List[str], action_text: str = "") -> str:
        paragraphs = [part.strip() for part in re.split(r"\n+", narration) if part.strip()]
        for reason in reasons:
            if not reason.startswith("unrevealed_npc_identity:"):
                continue
            npc_id = reason.split(":", 1)[1]
            npc = self.session.npcs.get(npc_id) if self.session is not None else None
            if npc is None:
                continue
            name_parts = self._npc_name_parts(npc.name)
            paragraphs = [
                part
                for part in paragraphs
                if not any(self._fact_entity_mentioned(name_part, part) for name_part in name_parts)
            ]
        if "unsolicited_npc_testimony" in reasons:
            paragraphs = [part for part in paragraphs if not self._contains_spoken_quote(part)]
        if "unsupported_npc_exact_quantity" in reasons:
            assert self.session is not None
            allowed_text = action_text + self.module.setting_summary + "".join(self.module.canonical_facts)
            location = self.module.locations.get(self.session.current_location_id)
            if location is not None:
                allowed_text += location.name + location.description + location.arrival_description
            allowed_text += "".join(self.session.continuity_facts.values())
            for clue_id in self.session.discovered_clues:
                clue = self.module.clues.get(clue_id)
                if clue is not None:
                    allowed_text += clue.title + clue.description
            for npc in self.session.npcs.values():
                if npc.location_id == self.session.current_location_id:
                    allowed_text += "".join(npc.conversation_facts)

            exact_quantity = re.compile(
                r"(?:快|近|约|大约|整整|足足)?(?:\d+|[一二两三四五六七八九十百]+)"
                r"(?:天|日|周|星期|个月|月|年|小时|分钟|英里|先令|英镑|镑)"
            )

            def soften_quantity(match: re.Match) -> str:
                value = match.group(0)
                if re.sub(r"\s+", "", value) in re.sub(r"\s+", "", allowed_text):
                    return value
                if any(unit in value for unit in ("英里",)):
                    return "一段路程"
                if any(unit in value for unit in ("先令", "英镑", "镑")):
                    return "一笔钱"
                return "一段时间"

            paragraphs = [exact_quantity.sub(soften_quantity, part) for part in paragraphs]
        for reason in reasons:
            if not reason.startswith("unintroduced_location_reference:"):
                continue
            location_id = reason.split(":", 1)[1]
            location = self.module.locations.get(location_id) if self.module is not None else None
            if location is not None:
                paragraphs = [part for part in paragraphs if location.name not in part]
        return "\n\n".join(paragraphs).strip()

    def _continuity_guard_reasons(self, text: str, player_id: str) -> List[str]:
        assert self.module is not None
        assert self.session is not None

        reasons: List[str] = []
        canonical = "\n".join(self.module.canonical_facts)
        date_match = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月", canonical)
        if date_match:
            expected_month = int(date_match.group(2))
            for match in re.finditer(r"(?:(\d{1,2})|([一二三四五六七八九十]+))月", text):
                raw_month = match.group(1) or match.group(2)
                actual_month = self._parse_chinese_number(raw_month)
                context = text[max(0, match.start() - 16):match.end() + 20]
                claims_current_time = bool(
                    re.search(r"当前|现在|今天|时值|此时|当下|故事发生|日期(?:为|是)", context)
                    or re.search(r"月[^。！？]{0,12}(?:街景|天气|清晨|上午|下午|黄昏|夜晚|寒风)", context)
                )
                if claims_current_time and actual_month is not None and actual_month != expected_month:
                    reasons.append(f"canonical_month_conflict:{actual_month}")
                    break

        protected_counts = []
        for fact in self.module.canonical_facts:
            match = re.search(r"([一二三四五六七八九十百\d]+)具(?:尸体|遗体|躯体)", fact)
            if match:
                count = self._parse_chinese_number(match.group(1))
                if count is not None:
                    protected_counts.append(count)
        if protected_counts and re.search(r"尸体|遗体|躯体", text):
            for match in re.finditer(r"([一二三四五六七八九十百\d]+)具(?:尸体|遗体|躯体)", text):
                actual = self._parse_chinese_number(match.group(1))
                if actual is not None and actual not in protected_counts:
                    reasons.append(f"canonical_count_conflict:{actual}")
                    break

        continuity_text = "\n".join(self.session.continuity_facts.values())
        if "已经起火" in continuity_text and re.search(r"没有(?:任何)?(?:火|炊烟)|未点燃|完好无损", text):
            reasons.append("fire_continuity_conflict")
        if "门闩没有被破坏" in continuity_text and re.search(r"破门|门闩断裂|正门[^。！？]{0,12}(?:破|断)", text):
            reasons.append("entry_method_conflict")

        continuity_keys = set(self.session.continuity_facts)
        for constraint in self.module.narrative_constraints:
            required_keys = {str(key) for key in constraint.get("required_continuity_keys", [])}
            required_flags = {str(flag) for flag in constraint.get("required_flags", [])}
            if required_keys and not required_keys.issubset(continuity_keys):
                continue
            if required_flags and not required_flags.issubset(self.session.flags):
                continue
            for pattern in constraint.get("forbidden_patterns", []):
                if re.search(str(pattern), text):
                    reasons.append(f"module_constraint:{constraint.get('constraint_id')}")
                    break

        player = self.session.players.get(player_id)
        if player is not None and player.gender in {"男", "男性", "male"}:
            wrong_pronoun = "她"
            wrong_identity = r"(?:女人|女性|女士|姑娘)"
        elif player is not None and player.gender in {"女", "女性", "female"}:
            wrong_pronoun = "他"
            wrong_identity = r"(?:男人|男性|男士|小伙)"
        else:
            wrong_pronoun = ""
            wrong_identity = ""
        if wrong_pronoun:
            name = re.escape(player.investigator_name)
            explicit_pronoun_claim = re.search(
                name + r"[^。！？\n]{0,8}(?:说|表示|回答|认为|决定|承认|保证)" + wrong_pronoun,
                text,
            )
            possessive_claim = re.search(
                name + r"[^。！？\n]{0,5}" + wrong_pronoun + r"的(?:手|脸|目光|声音|衣服|身体|头发|脚步)",
                text,
            )
            identity_claim = re.search(name + r"[^。！？\n]{0,8}(?:是|作为)" + wrong_identity, text)
            if explicit_pronoun_claim or possessive_claim or identity_claim:
                reasons.append("player_gender_conflict")
        return reasons

    @staticmethod
    def _parse_chinese_number(raw: str) -> Optional[int]:
        value = raw.strip()
        if value.isdigit():
            return int(value)
        digits = {"零": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
        if value == "十":
            return 10
        if "十" in value:
            left, right = value.split("十", 1)
            tens = digits.get(left, 1) if left else 1
            ones = digits.get(right, 0) if right else 0
            return tens * 10 + ones
        if value in digits:
            return digits[value]
        return None

    @staticmethod
    def _fact_term_in_text(term: str, text: str) -> bool:
        if not term:
            return False
        return term.lower() in text.lower()

    @staticmethod
    def _compact_guard_text(value: str) -> str:
        return re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", str(value).lower())

    @classmethod
    def _grounded_present_npc_testimony(
        cls,
        paragraph: str,
        action_text: str,
        nearby_npcs: List[NPCProfile],
    ) -> bool:
        """Allow an addressed NPC to paraphrase its registered facts."""
        if not cls._is_conversation_action(action_text):
            return False
        targets = [
            npc
            for npc in nearby_npcs
            if cls._fact_entity_mentioned(npc.name, action_text)
            or (npc.public_label and cls._fact_entity_mentioned(npc.public_label, action_text))
        ]
        if not targets and len(nearby_npcs) == 1:
            targets = list(nearby_npcs)
        if not targets:
            return False

        compact_paragraph = cls._compact_guard_text(paragraph)
        paragraph_bigrams = {
            compact_paragraph[index:index + 2]
            for index in range(max(0, len(compact_paragraph) - 1))
        }
        for npc in targets:
            for fact in npc.conversation_facts:
                compact_fact = cls._compact_guard_text(fact)
                if not compact_fact:
                    continue
                if compact_fact in compact_paragraph:
                    return True
                fact_bigrams = {
                    compact_fact[index:index + 2]
                    for index in range(max(0, len(compact_fact) - 1))
                }
                if len(paragraph_bigrams.intersection(fact_bigrams)) >= 3:
                    return True
        return False

    @classmethod
    def _fact_entity_mentioned(cls, entity_name: str, text: str) -> bool:
        canonical_name = re.sub(r"[\s·•、,，。:：()（）\[\]【】]", "", entity_name).lower()
        canonical_text = re.sub(r"[\s·•、,，。:：()（）\[\]【】]", "", text).lower()
        if len(canonical_name) >= 3 and canonical_name in canonical_text:
            return True
        # AI may shorten Chinese NPC names to a surname or final name segment.
        for size in (4, 3):
            if len(canonical_name) > size and canonical_name[-size:] in canonical_text:
                return True
            if len(canonical_name) > size and canonical_name[:size] in canonical_text:
                return True
        return False

    @classmethod
    def _npc_presence_aliases(cls, name: str) -> List[str]:
        """Return identity aliases while excluding titles that are not unique names."""
        titles = (
            "警长", "探长", "警察", "警员", "夫人", "先生", "女士", "小姐", "太太",
            "医生", "护士", "老板", "店主", "店员", "秘书", "馆员", "售票员", "职员",
            "教师", "老师", "校长", "教授", "司机", "农场主", "伐木工", "邮差",
            "镇民", "村民", "工作人员", "搬运工", "侦探", "经纪人", "爵士",
        )
        generic = set(titles)
        aliases: set[str] = set()
        raw_parts = [name, *cls._npc_name_parts(name)]
        for raw_part in raw_parts:
            compact = cls._compact_guard_text(raw_part)
            if not compact:
                continue
            if compact not in generic:
                aliases.add(compact)

            base = compact
            for title in sorted(titles, key=len, reverse=True):
                if base.endswith(title) and len(base) > len(title) + 1:
                    base = base[: -len(title)]
                    break
            if base and base not in generic:
                aliases.add(base)
                # A surname or final name segment is useful for ordinary
                # Chinese references, but never use a title by itself.
                if len(base) >= 3:
                    aliases.add(base[-3:])
                if len(base) >= 4:
                    aliases.add(base[:4])

        return sorted(
            (alias for alias in aliases if len(alias) >= 2 and alias not in generic),
            key=lambda value: (-len(value), value),
        )

    @classmethod
    def _npc_reference_mentioned(cls, name: str, text: str) -> bool:
        compact_text = cls._compact_guard_text(text)
        return bool(compact_text) and any(alias in compact_text for alias in cls._npc_presence_aliases(name))

    @classmethod
    def _npc_presence_claim_in_sentence(cls, npc_name: str, sentence: str) -> bool:
        """Detect present-tense physical presence, not a historical NPC reference."""
        compact_sentence = cls._compact_guard_text(sentence)
        if not compact_sentence:
            return False

        aliases = cls._npc_presence_aliases(npc_name)
        mentions = [
            (compact_sentence.find(alias), alias)
            for alias in aliases
            if alias and alias in compact_sentence
        ]
        if not mentions:
            return False

        presence_pattern = re.compile(
            r"(?:站在|站着|坐在|坐着|躺在|蹲在|靠在|守在|守着|候在|等在|留在|待在|停在|"
            r"出现在|现身|在场|陪在|跟在|跟着|随行|同行|来到|走来|走到|走进|走出|进入|"
            r"踏入|守候|身旁站|旁边站|面前站|附近有|就在|拍了拍|递给|交给|拉住|抓住|"
            r"握住|扶住|拦住|挡住|看着|盯着|望着|注视|朝你|向你|对你|与你|和你|同你|"
            r"回答你|向你说|对你说|低声说|开口说|说道|回答|表示)"
        )
        historical_pattern = re.compile(
            r"(?:曾经?|此前|之前|过去|当时|那时|据说|据记载|记录中|记录里|日记中|日记里|"
            r"档案中|档案里|照片中|照片里|听说|得知|知道|记得|提到|关于|保存|保管|认识|"
            r"雇用|代理|调查|追查|前往|去了|离开|失踪|住过)"
        )
        absence_pattern = re.compile(r"(?:不在|没有在|并未在|未在|不曾在|没有出现|未出现|尚未到场)")
        speech_pattern = re.compile(r"(?:说道|回答|表示|低声说|开口说|对你说|向你说|回答你)")
        has_quote = bool(re.search(r"[“\"‘'][^”\"’']{2,}[”\"’']", sentence))

        for position, _ in mentions:
            if position < 0:
                continue
            window_start = max(0, position - 24)
            window_end = min(len(compact_sentence), position + 52)
            window = compact_sentence[window_start:window_end]
            before = compact_sentence[window_start:position]
            after = compact_sentence[position:window_end]
            if absence_pattern.search(window):
                continue
            # A historical marker immediately framing the name turns an
            # otherwise physical verb into a reported fact, not a current NPC.
            if historical_pattern.search(before[-18:]) or historical_pattern.search(after[:20]):
                continue
            match = presence_pattern.search(window)
            if not match:
                continue
            if speech_pattern.fullmatch(match.group(0)) and not (has_quote or "你" in window):
                continue
            verb_prefix = window[: match.start()]
            if re.search(r"(?:不|未|没有|尚未)[^，。！？]{0,8}$", verb_prefix):
                continue
            return True
        return False

    @staticmethod
    def _npc_name_parts(name: str) -> List[str]:
        parts = [part.strip() for part in re.split(r"(?:与|和|、|及)", name) if part.strip()]
        return parts or ([name.strip()] if name.strip() else [])

    def _npc_identity_is_public(self, npc: NPCProfile, action_text: str = "") -> bool:
        assert self.module is not None
        assert self.session is not None
        public_label = npc.public_label.strip()
        if not public_label or self._fact_entity_mentioned(npc.name, public_label):
            return True

        identity_question = self._is_conversation_action(action_text) and any(
            term in action_text
            for term in ("姓名", "名字", "叫什么", "怎么称呼", "你是谁", "你们是谁", "身份", "自我介绍")
        )
        if identity_question:
            return True

        public_text = "\n".join(record.kp_response for record in self.session.history)
        for clue_id in self.session.discovered_clues:
            clue = self.module.clues.get(clue_id)
            if clue is not None:
                public_text += "\n" + clue.title + " " + clue.description
        return any(
            self._fact_entity_mentioned(part, public_text)
            for part in self._npc_name_parts(npc.name)
        )

    def _build_authoritative_result(
        self,
        movement_succeeded: bool,
        explicit_move_target: Optional[str],
        check_success: Optional[bool],
        newly_discovered_clues: List[str],
        transition_applied: bool,
        action_text: str = "",
        player_id: str = "",
        same_location_entry: bool = False,
        access_previously_granted: bool = False,
    ) -> str:
        """Give the AI a compact, state-backed result ledger for this turn."""
        assert self.module is not None

        lines = []
        if any(token in action_text for token in ("交谈", "询问", "问", "说服", "话术", "解释", "质问")):
            nearby_npcs = [
                npc
                for npc in self.session.npcs.values()
                if npc.location_id == self.session.current_location_id
                and npc.is_present(self.session.day_count, self.session.flags)
            ] if self.session is not None else []
            named_targets = [npc.name for npc in nearby_npcs if self._fact_entity_mentioned(npc.name, action_text)]
            role_words = (
                "房东", "警长", "医生", "护士", "馆员", "售票员", "职员", "老板", "店主",
                "校长", "教师", "老师", "记者", "侦探", "经纪人", "村民", "镇民",
                "搬运工", "司机", "秘书", "前台", "接线员", "邻居", "本地人", "当地人",
                "路人", "目击者", "工作人员", "咨询员", "站务员",
                "农场主", "伐木工", "邮差", "邮局职员", "电报员", "邮政代办处",
                "电报局", "五金店", "五金店员", "铁匠", "铁匠铺",
            )
            addressed_roles = [
                role
                for role in role_words
                if role in action_text
                and not self._role_is_player_identity(role, action_text)
            ]
            role_targets = [
                npc.name
                for npc in nearby_npcs
                if any(role in npc.status + npc.motivation + "".join(npc.conversation_facts) for role in addressed_roles)
            ]
            targets = list(dict.fromkeys(named_targets + role_targets))
            if targets:
                lines.append(
                    "这是交谈行动；玩家实际点名或身份匹配的 NPC（" + "、".join(targets[:4])
                    + "）必须直接回答、明确拒绝或明确表示不知道，不得用无关环境描写代替回应。"
                )
            elif addressed_roles:
                lines.append(
                    "这是交谈行动；玩家询问的是“" + "、".join(addressed_roles)
                    + "”。现场已命名 NPC 的身份与该称呼不匹配，不得临时把他们改成该职业；"
                    "可让一名不具名当地人直接回答、拒绝或表示不知道。"
                )
            elif nearby_npcs:
                lines.append(
                    "这是未点名对象的交谈行动；可由符合现场情境的人直接回答，但不得给已命名 NPC"
                    "虚构新职业、经历或知识。"
                )
        if movement_succeeded:
            location = self.module.locations.get(self.session.current_location_id) if self.session else None
            lines.append(f"物理移动已发生；当前地点是「{location.name if location else self.session.current_location_id}」。")
        elif explicit_move_target:
            lines.append("本回合没有发生物理移动；不得描写已经抵达或进入目标地点。")
        else:
            lines.append("本回合没有发生物理移动；不得描写抵达其他地点。")

        if check_success is True:
            lines.append("本回合检定成功；必须给出与玩家目标直接相关的具体可感知后果，不得使用‘没有明确回应’或泛化占位句。")
        elif check_success is False:
            lines.append("本回合明确的检定结果为失败；不得描述该检定对应的成功结果，但可以描述失败带来的现场变化。")
        else:
            lines.append("本回合没有技能检定结果；不要虚构骰点或检定成败。")

        if self._is_failed_entry_action(action_text):
            lines.append("本回合包含真实入口操作意图；入口后果必须服从结构化移动与通行状态。")
        else:
            lines.append("本回合不是入口操作；不得声称门锁、窗框、遮挡或入口通行状态发生变化。")

        if newly_discovered_clues:
            titles = [self.module.clues[cid].title for cid in newly_discovered_clues if cid in self.module.clues]
            if titles:
                lines.append("本回合已登记的新线索只有：" + "、".join(titles) + "。")
        else:
            lines.append("本回合没有登记新线索；不要声称发现具体线索或调查结论。")

        if transition_applied:
            lines.append("本回合已完成一个合法剧情里程碑；只围绕当前新状态叙述，不要跳过后续里程碑。")
        if self.session is not None and self.session.continuity_facts:
            lines.append("必须维持的连续性事实：" + "；".join(self.session.continuity_facts.values()))
        if self.session is not None and self._location_access_granted(self.session.current_location_id):
            if access_previously_granted:
                lines.append("当前地点入口已经获准通过；后续检定失败只能影响本回合目标，不得改写为未能进入。")
            elif self._is_entry_crossing_action(action_text):
                lines.append("本回合行动刚刚取得并越过入口通行；必须明确描写成功进入，但不得同时声称已经搜索室内证据。")
            else:
                lines.append("本回合行动刚刚取得入口通行；只能描写入口已经打开，不得声称玩家已经跨过门槛或搜索室内证据。")
        if same_location_entry:
            lines.append("本回合是当前地点内部区域的进入行动；可以描写进入该区域，但不得改写物理地点。")
        return "\n".join(lines)

    @staticmethod
    def _role_is_player_identity(role: str, action_text: str) -> bool:
        escaped = re.escape(role)
        return bool(
            re.search(r"(?:以|作为|利用).{0,8}" + escaped + r"(?:的)?身份", action_text)
            or re.search(r"(?:我|本人|我们)(?:是|作为|担任)[^，。！？\n]{0,16}" + escaped, action_text)
            or re.search(
                r"(?:自报|表明|说明|亮明|声明)(?:自己|本人|我的)?(?:是|作为)?[^，。！？\n]{0,20}"
                + escaped
                + r"(?:的)?(?:身份)?",
                action_text,
            )
        )

    def _build_action_fallback(self, action_text: str) -> str:
        """Return a concrete, state-neutral outcome when narration is unusable."""
        location_name = "当前现场"
        setting_period = "当前时代"
        if self.module is not None:
            if self.session is not None:
                location = self.module.locations.get(self.session.current_location_id)
                if location is not None:
                    location_name = location.name
            period_match = re.search(r"\d{3,4}\s*年(?:代)?", self.module.setting_summary)
            if period_match:
                setting_period = period_match.group(0).replace(" ", "")

        action = (action_text or "").strip()
        impossible_terms = (
            "月球", "火星", "太空", "空间站", "宇宙飞船", "传送门", "时间机器",
            "互联网", "手机", "智能手机", "高铁", "无人机", "核弹",
        )
        impossible_target = next((term for term in impossible_terms if term in action), "")
        if impossible_target:
            return (
                f"【KP】你认真寻找实现这一行动的办法，但{setting_period}能够取得的交通与技术"
                f"无法把人送往{impossible_target}。尝试止于设想和徒劳的打听；你仍留在{location_name}，"
                "眼前的人与环境没有因此改变。"
            )

        ordinary_shop_terms = ("五金店", "杂货店", "商店", "市场", "铁匠铺")
        ordinary_item_terms = ("工具", "绳", "灯", "油", "钉", "锤", "撬棍", "铁丝", "锁")
        if any(term in action for term in ordinary_shop_terms) and any(
            term in action for term in ("买", "购买", "采购", "购置")
        ):
            item = next((term for term in ordinary_item_terms if term in action), "日常用品")
            return (
                f"【KP】你在{location_name}附近打听到一家普通店铺，按市价买到了可在"
                f"{setting_period}取得的{item}。这只是一次寻常交易，没有带来新的案件消息；"
                "办妥后，你回到原先的调查区域。"
            )

        travel_match = re.search(
            r"(?:前往|去往|去到|赶往|走向|到达|抵达|去)([^，。！？\n]{1,24})",
            action,
        )
        if travel_match:
            target = travel_match.group(1).strip(" 的")
            return (
                f"【KP】你先在{location_name}打听前往{target}的路线，但得到的只有零散方向，"
                "不足以让你确认已经抵达。你在真正离开当前调查区域前停下，周围的现场仍可继续行动。"
            )

        if any(term in action for term in ("等待", "休息", "发呆", "观察一会", "看看动静")):
            return (
                f"【KP】你在{location_name}停留片刻。时间过去，光线、街声或屋内细响有了轻微变化，"
                "但没有人主动出现，也没有新的事实自行送到你面前。"
            )

        return (
            f"【KP】你在{location_name}照自己的想法进行了尝试。最直接的结果是现场有人注意到了你的动作，"
            "近处的声响和戒备随之改变；除此之外，没有出现未经查证的新事实。"
        )

    def _finalize_player_narration(self, narration: str, action_text: str = "") -> str:
        """Avoid exposing a visibly truncated AI sentence to the player."""
        text = narration.rstrip()
        if not text:
            return self._build_action_fallback(action_text)

        if text.endswith(("：", ":")):
            return text + "后续内容被水渍与折痕遮住，暂时无法辨认。"

        if text.endswith(("\"", "“", "'", "‘")):
            if text.endswith("\"") and len(text) > 1 and text[-2] in "。！？…":
                return text[:-1]
            return text[:-1].rstrip() + "。后半段字迹已经模糊，需要进一步查证。"

        if text.count('"') % 2 == 1:
            return text + '"'
        if text.count("“") > text.count("”"):
            return text + "”"
        if text.count("‘") > text.count("’"):
            return text + "’"

        # A provider can stop at a token boundary without leaving an open
        # quote or colon. Complete common dangling Chinese function words
        # before adding punctuation, rather than exposing "像是从。".
        if text.endswith("从"):
            return text + "门内传来一阵细微的摩擦声。"
        if text.endswith(("被", "将", "把")):
            return text + "眼前的阻力挡住了。"
        if text.endswith(("的", "在", "与", "和", "但", "却", "而", "向", "对", "因", "如")):
            return text + "现场的动静随即停了下来。"

        terminal_marks = ("。", "！", "？", "…", "”", "」", "』", ".", "!", "?")
        if not text.endswith(terminal_marks):
            return text + "。门内的动静暂时停了下来。"
        return text

    def _format_clue_message(self, clue_ids: List[str], check_success: Optional[bool] = None) -> str:
        assert self.module is not None

        lines = ["【线索发现】"]
        for cid in clue_ids:
            clue = self.module.clues.get(cid)
            if clue is None:
                continue
            if check_success is False:
                lines.append(f"- {clue.title}: 你发现了与当前行动有关的迹象，但这次检定未能确认其完整含义。")
            else:
                lines.append(f"- {clue.title}: {clue.public_description}")
        return "\n".join(lines)

    def _collect_rule_context(self, action_text: str, check_skill: Optional[str], san_loss: int) -> List[str]:
        """Provide compact, relevant rulebook excerpts to the AI KP without exposing the full book."""
        if self.rule_kb is None:
            return []

        queries: List[str] = []
        if check_skill:
            queries.extend([check_skill, "检定"])
        if san_loss > 0:
            queries.extend(["理智", "SAN"])
        if any(token in action_text for token in ["奖励骰", "惩罚骰"]):
            queries.extend(["奖励骰", "惩罚骰"])
        if any(token in action_text for token in ["对抗", "opposed"]):
            queries.append("对抗检定")
        if any(token in action_text for token in ["孤注一掷", "pushed"]):
            queries.append("孤注一掷")
        queries.append(action_text[:32])

        seen_ids = set()
        context: List[str] = []
        for query in queries:
            for chunk in self.rule_kb.search(query, limit=3):
                if chunk.chunk_id in seen_ids:
                    continue
                seen_ids.add(chunk.chunk_id)
                excerpt = chunk.content[:520].strip().replace("\x00", " ")
                context.append(f"[{chunk.title}]\n{excerpt}")
                if len(context) >= 3:
                    return context
        return context

    def _build_rule_reference(self, action_text: str, check_skill: Optional[str], san_loss: int) -> str:
        if self.rule_kb is None:
            return ""

        queries: List[str] = []
        if check_skill:
            queries.append(check_skill)
            queries.append("检定")
        if san_loss > 0:
            queries.append("理智")
            queries.append("SAN")
        if any(token in action_text for token in ["奖励骰", "惩罚骰"]):
            queries.append("奖励骰")
            queries.append("惩罚骰")
        if any(token in action_text for token in ["对抗", "opposed"]):
            queries.append("对抗检定")
        if any(token in action_text for token in ["孤注一掷", "pushed"]):
            queries.append("孤注一掷")
        queries.append(action_text[:16])

        seen_ids = set()
        refs: List[str] = []
        for q in queries:
            for chunk in self.rule_kb.search(q, limit=3):
                if chunk.chunk_id in seen_ids:
                    continue
                seen_ids.add(chunk.chunk_id)
                preview = chunk.content[:40].replace("\n", " ")
                refs.append(f"- {chunk.chunk_id} | {chunk.title} | {preview}")
                if len(refs) >= 3:
                    break
            if len(refs) >= 3:
                break

        if not refs:
            return ""
        return "【规则依据】\n" + "\n".join(refs)

    def _build_state_summary(self, focus_player_id: str) -> str:
        assert self.session is not None
        assert self.module is not None

        node = self.module.story_nodes[self.session.current_node_id]
        player = self.session.players[focus_player_id]
        nearby_npcs = [
            npc
            for npc in self.session.npcs.values()
            if npc.location_id == self.session.current_location_id
            and npc.is_present(self.session.day_count, self.session.flags)
        ]
        if nearby_npcs:
            npc_lines = []
            for npc in nearby_npcs:
                relation = npc.relation_to_players.get(focus_player_id, 0)
                npc_lines.append(f"{npc.name}(HP={npc.hit_points}, status={npc.status}, relation={relation})")
            npc_text = "; ".join(npc_lines)
        else:
            npc_text = "无"

        doom_line = (
            f"- 灾厄时钟: {self.session.doom_clock}/{self.session.doom_max}\n"
            if self.is_doom_clock_enabled()
            else ""
        )
        return (
            "【结构化状态】\n"
            f"- 天数: 第{self.session.day_count}天\n"
            f"{doom_line}"
            f"- 引导开关: {'开启' if self.session.hint_enabled else '关闭'}\n"
            f"- 地点: {self.session.current_location_id}\n"
            f"- 节点: {node.node_id} ({node.title})\n"
            f"- 角色: HP={player.status.hp}, SAN={player.status.san}, MP={player.status.mp}, 状态={player.status.temporary_conditions or ['正常']}\n"
            f"- 今日SAN损失: {self.session.san_loss_today.get(focus_player_id, 0)}\n"
            f"- 停滞计数: {self.session.stall_rounds.get(focus_player_id, 0)}\n"
            f"- 成长标记: {self.session.skill_growth_marks.get(focus_player_id, [])}\n"
            f"- NPC: {npc_text}\n"
            f"- 已发现线索: {sorted(self.session.discovered_clues)}\n"
            f"- Flags: {sorted(self.session.flags)}"
        )

    def _append_condition(self, status: CharacterStatus, condition: str) -> None:
        if condition not in status.temporary_conditions:
            status.temporary_conditions.append(condition)

    def _track_san_loss(self, player_id: str, loss: int) -> None:
        assert self.session is not None
        if loss <= 0:
            return
        self.session.san_loss_today[player_id] = self.session.san_loss_today.get(player_id, 0) + int(loss)

    def _check_indefinite_madness(self, player_id: str, player: InvestigatorCard) -> str:
        assert self.session is not None
        day_loss = self.session.san_loss_today.get(player_id, 0)
        if day_loss >= 5 and "不定性疯狂" not in player.status.temporary_conditions:
            self._append_condition(player.status, "不定性疯狂")
            return f"触发不定性疯狂(日损失={day_loss})"
        return ""

    # -----------------------------
    # Reconstruction helpers
    # -----------------------------
    def _investigator_from_dict(self, raw: Dict) -> InvestigatorCard:
        attrs_raw = raw.get("attributes", {})
        status_raw = raw.get("status", {})

        attributes = CoC7Attributes(
            str_=int(attrs_raw["str_"]),
            con=int(attrs_raw["con"]),
            dex=int(attrs_raw["dex"]),
            app=int(attrs_raw["app"]),
            pow=int(attrs_raw["pow"]),
            siz=int(attrs_raw["siz"]),
            int_=int(attrs_raw["int_"]),
            edu=int(attrs_raw["edu"]),
        )
        status = CharacterStatus(
            hp=int(status_raw["hp"]),
            mp=int(status_raw["mp"]),
            san=int(status_raw["san"]),
            luck=int(status_raw["luck"]),
            location_id=str(status_raw["location_id"]),
            temporary_conditions=list(status_raw.get("temporary_conditions", [])),
        )
        skills = {str(k): int(v) for k, v in dict(raw.get("skills", {})).items()}
        skills.setdefault("克苏鲁神话", 0)
        card = InvestigatorCard(
            player_id=str(raw["player_id"]),
            investigator_name=str(raw["investigator_name"]),
            occupation=str(raw["occupation"]),
            age=int(raw["age"]),
            attributes=attributes,
            skills=skills,
            status=status,
            inventory=list(raw.get("inventory", [])),
            notes=str(raw.get("notes", "")),
            gender=str(raw.get("gender", "")),
        )
        card.validate()
        return card

    def _npc_from_dict(self, raw: Dict) -> NPCProfile:
        return NPCProfile(
            npc_id=str(raw.get("npc_id", "")),
            name=str(raw.get("name", "")),
            location_id=str(raw.get("location_id", "")),
            status=str(raw.get("status", "")),
            public_label=str(raw.get("public_label", "")),
            hit_points=int(raw.get("hit_points", 10)),
            relation_to_players={str(k): int(v) for k, v in dict(raw.get("relation_to_players", {})).items()},
            motivation=str(raw.get("motivation", "")),
            conversation_facts=[str(fact) for fact in raw.get("conversation_facts", [])],
            available_from_day=max(1, int(raw.get("available_from_day", 1))),
            available_until_day=(int(raw["available_until_day"]) if raw.get("available_until_day") is not None else None),
            presence_required_flags=[str(flag) for flag in raw.get("presence_required_flags", [])],
            presence_forbidden_flags=[str(flag) for flag in raw.get("presence_forbidden_flags", [])],
        )

    def _action_record_from_dict(self, raw: Dict) -> ActionRecord:
        return ActionRecord(
            turn=int(raw.get("turn", 0)),
            player_id=str(raw.get("player_id", "")),
            action_text=str(raw.get("action_text", "")),
            location_id=str(raw.get("location_id", "")),
            story_node_id=str(raw.get("story_node_id", "")),
            dice_roll=int(raw["dice_roll"]) if raw.get("dice_roll") is not None else None,
            check_skill=str(raw["check_skill"]) if raw.get("check_skill") is not None else None,
            check_success=bool(raw["check_success"]) if raw.get("check_success") is not None else None,
            san_loss=int(raw.get("san_loss", 0)),
            discovered_clues=list(raw.get("discovered_clues", [])),
            kp_response=str(raw.get("kp_response", "")),
        )
