from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from typing import Dict, List, Optional
from urllib import request
from urllib.error import HTTPError

from .models import ActionRecord, AdventureModule, SessionState, StoryNode


def normalize_openai_chat_endpoint(endpoint: str) -> str:
    """Accept either an OpenAI API base URL or a chat-completions URL."""
    normalized = endpoint.strip().rstrip("/")
    if normalized.endswith("/chat/completions"):
        return normalized
    if normalized.endswith("/v1"):
        return f"{normalized}/chat/completions"
    return normalized


@dataclass
class KPContext:
    module: AdventureModule
    session: SessionState
    node: StoryNode
    action_text: str
    player_name: str
    check_summary: str
    player_id: str = ""
    rule_context: List[str] = None
    authoritative_result: str = ""

    def __post_init__(self) -> None:
        if self.rule_context is None:
            self.rule_context = []


class KPPromptBuilder:
    def build_system_prompt(self, ctx: KPContext) -> str:
        world_boundaries = "\n".join(f"- {x}" for x in ctx.module.world_boundaries)
        rules = "\n".join(f"- {x}" for x in ctx.module.global_rules)
        canonical_facts = "\n".join(f"- {x}" for x in ctx.module.canonical_facts) or "- 无额外固定事实。"
        return (
            "你是《克苏鲁的呼唤》第七版的 KP。全程使用中文叙事。\n"
            "硬性约束：\n"
            "1) 绝不离开模组世界观、地点、人物关系和已给出的神话设定。\n"
            "2) 剧情节点是里程碑，不是玩家行动白名单。接受合理的自由行动，并让行动影响现场氛围、NPC 态度、风险、线索呈现或时间压力。\n"
            "3) 不得跳过未满足的剧情里程碑、检定、Flag 或地点连接；对不可能的尝试应叙述其合理后果，而不是把玩家赶回菜单。\n"
            "4) 严格尊重已给出的骰子结果、角色状态、NPC 状态、SAN 结果和规则书片段。\n"
            "5) 每回合至少叙述一个可感知后果，不得替玩家决定下一步行动。\n"
            "6) 不得输出规则依据、检定公式、内部地点 ID、节点 ID、推进/停滞计数、结构化状态或任何系统标签。\n"
            "7) 当前节点标题、节点摘要、目标和可用里程碑都是 KP 内部资料，绝不能原文复述，也不能把尚未被玩家发现的事实当作已知信息。\n"
            "8) 回复必须完整结束在自然句号、问号或感叹号；不要以半个词、冒号、未闭合引号或系统提示语结尾。\n"
            "9) 只叙述本回合已经执行的动作；玩家说‘抵达后、然后、再、准备、打算’的内容属于未来计划，不得提前执行或描写结果。\n"
            "10) 允许即兴补充符合年代、地域和当前场景的天气、陈设、普通店铺、无名路人、日常对话与非关键支线；这些软设定不能成为关键证据、通行权限、神话真相或主线转场依据。后台未登记新线索时，不得把即兴细节写成已确认的剪报、信件、照片、日记、车牌、地图、仪式记录等调查证据。\n"
            "11) 不可变事实和连续性事实优先级高于文风与想象；不得改变日期、数量、角色性别、进入方式、火灾和已破坏物体。\n"
            "12) 交谈行动必须让现场 NPC 直接回答、明确拒绝或明确表示不知道；成功检定必须给出与行动目标一致的具体可感知结果。\n"
            "13) 已命名 NPC 的主线事实只能依据 Allowed conversation facts；可以即兴其语气、习惯、情绪和不影响调查结论的生活化反应。无名当地人可提供符合背景的常识与闲谈，但不能确认隐藏线索或替关键 NPC 作证。\n"
            "14) 当前地点可能覆盖一片较大区域。玩家点名 NPC 时只让该 NPC 回答；玩家询问某种职业时，只有 status 或 Allowed conversation facts 明确匹配该职业的 NPC 才能回答。否则使用不具名当地人，不得把已命名 NPC 临时改成售票员、馆员、房东等其他身份。\n"
            "15) 文风应像现场主持而不是状态日志：用具体动作、语气、停顿、目光和环境声承载结果，避免反复使用‘直接回应’‘明确表示’‘现场仍保持原状’等模板句。\n"
            "16) NPC 对话可以使用符合身份和情绪的自然口语，并允许不改变事实的措辞发挥；不得逐字照抄 Allowed conversation facts，也不得为了生动新增经历、证词、线索或承诺。\n"
            "17) 玩家没有发起交谈时，不得让 NPC 主动提供证词、债务、日期、行踪或其他调查事实；可以描写其出现、神态和不含事实的招呼。\n"
            "18) 不得把‘几天’‘多日’‘一段时间’擅自改成精确天数、日期、距离或金额；精确数量只能来自 Authoritative result、已知线索或 Allowed conversation facts。\n"
            "19) NPC state 中的 backend identity 是 GM 内部身份。若 player-facing label 与其不同，必须只使用 player-facing label；只有玩家明确询问姓名或先前公开线索已给出姓名时，才可首次公开 backend identity。\n"
            "模组边界：\n"
            f"{world_boundaries}\n"
            "模组规则：\n"
            f"{rules}\n"
            "不可变事实（GM 内部约束，不得提前泄露）：\n"
            f"{canonical_facts}"
        )

    def build_user_prompt(self, ctx: KPContext, factual_draft: str = "") -> str:
        npc_state = []
        for npc in ctx.session.npcs.values():
            if (
                npc.location_id != ctx.session.current_location_id
                or not npc.is_present(ctx.session.day_count, ctx.session.flags)
            ):
                continue
            relation = npc.relation_to_players.get(ctx.player_id, 0)
            allowed_facts = "；".join(npc.conversation_facts) or "无；对具体事实问题应明确表示不知道"
            public_label = npc.public_label or npc.name
            identity_state = "unrevealed" if public_label != npc.name else "player-facing"
            npc_state.append(
                f"{npc.name} status={npc.status} relation={relation}; "
                f"backend identity={npc.name}; player-facing label={public_label}; identity={identity_state}; "
                f"Allowed conversation facts={allowed_facts}"
            )

        location = ctx.module.locations.get(ctx.session.current_location_id)
        rules = "\n\n".join(ctx.rule_context[:3]) or "未检索到直接规则片段；仅按已给出的检定结果裁定。"
        known_clues = []
        for clue_id in sorted(ctx.session.discovered_clues):
            clue = ctx.module.clues.get(clue_id)
            if clue is not None:
                known_clues.append(f"{clue.title}: {clue.public_description}")
        known_facts = "\n- ".join(known_clues) or "暂无已登记线索；不要替玩家补出具体调查结论。"
        continuity = "\n- ".join(ctx.session.continuity_facts.values()) or "暂无额外连续性事实。"
        player = ctx.session.players.get(ctx.player_id)
        gender = player.gender if player is not None and player.gender else "未指定"
        return (
            f"Turn: {ctx.session.turn}\n"
            f"Current scene: {location.name if location else 'none'}\n"
            f"Current scene description: {location.description if location else 'none'}\n"
            f"Action by {ctx.player_name}: {ctx.action_text}\n"
            f"Player gender: {gender}. 性别未指定时只使用角色姓名或‘调查员’，不要猜测代词。\n"
            f"Dice/check: {ctx.check_summary}\n"
            "NPCs physically present in this scene:\n- " + ("\n- ".join(npc_state) or "none") + "\n"
            "Authoritative result for this turn (must be followed exactly):\n" + (ctx.authoritative_result or "仅以当前行动和已登记状态为准。") + "\n"
            "Known clue facts available to the player:\n- " + known_facts + "\n"
            "Authoritative continuity facts:\n- " + continuity + "\n"
            "Controlled factual draft (rewrite its presentation, but preserve its facts and outcome exactly):\n"
            + (factual_draft or "未提供；仍不得新增事实。") + "\n"
            "Rulebook excerpts (GM only, never quote them to the player):\n" + rules + "\n"
            "输出要求：把 Controlled factual draft 改写成 2-3 段简洁但有现场感的中文叙事；只能改变措辞、节奏、动作神态和不承载信息的感官细节，不能新增草稿中没有的事件、证词、精确数量、物品、玩家动作或进入行为。人物交谈时优先写一两句符合其身份和情绪的直接引语；不要逐字复述草稿的模板句，也不要输出后台字段。不要罗列菜单、规则依据或状态面板，不要透露玩家尚未获得的隐藏线索原文。"
        )

    def build_director_prompt(self, ctx: KPContext, candidates: List[Dict[str, str]]) -> str:
        return (
            self.build_user_prompt(ctx)
            + "\n\n可用的下一剧情里程碑（已通过 Flag 和检定条件过滤）：\n"
            + json.dumps(candidates, ensure_ascii=False)
            + "\n\n判断玩家刚才的自由行动是否已经合理地达成其中某个里程碑。"
            "若达成，仅返回 JSON：{\"target_node_id\": \"...\"}；"
            "否则仅返回 JSON：{\"target_node_id\": null}。"
            "不得选择列表外节点，不得添加字段或解释。"
        )


class BaseKPNarrator:
    def narrate(self, ctx: KPContext) -> str:
        raise NotImplementedError

    def select_transition(self, ctx: KPContext, candidates: List[Dict[str, str]]) -> Optional[str]:
        return None


class RuleBasedNarrator(BaseKPNarrator):
    @staticmethod
    def _npc_name_mentioned(name: str, action: str) -> bool:
        compact_action = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", action.lower())
        compact_name = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", name.lower())
        if compact_name and compact_name in compact_action:
            return True
        # Chinese players commonly address a named NPC by a surname or final
        # name segment when the segment is specific enough.
        for size in (4, 3):
            if len(compact_name) > size and (
                compact_name[-size:] in compact_action
                or compact_name[:size] in compact_action
            ):
                return True
        for part in re.split(r"(?:与|和|、|及)", name):
            compact_part = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", part.lower())
            if len(compact_part) >= 2 and compact_part in compact_action:
                return True
        return False

    @staticmethod
    def _npc_name_excluded(name: str, action: str) -> bool:
        terms = [name, *re.split(r"(?:与|和|、|及)", name)]
        for term in (item for item in terms if len(item) >= 2):
            escaped = re.escape(term)
            if re.search(r"(?:除了|除|不找|不问)[^，。！？\n]{0,12}" + escaped, action):
                return True
            if re.search(escaped + r"[^，。！？\n]{0,6}(?:以外|之外|除外)", action):
                return True
        return False

    @staticmethod
    def _role_matches_npc(role: str, npc_text: str) -> bool:
        aliases = {
            "警员": ("警员", "警察", "警长"),
            "警察": ("警员", "警察", "警长"),
            "马车夫": ("马车夫", "车夫", "司机"),
            "搬运工": ("搬运工", "搬运", "搬上", "搬走"),
        }
        return any(term in npc_text for term in aliases.get(role, (role,)))

    @staticmethod
    def _conversation_fact_score(action: str, fact: str) -> int:
        compact_action = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", action.lower())
        compact_fact = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", fact.lower())
        if not compact_action or not compact_fact:
            return 0
        action_bigrams = {compact_action[i:i + 2] for i in range(len(compact_action) - 1)}
        fact_bigrams = {compact_fact[i:i + 2] for i in range(len(compact_fact) - 1)}
        return len(action_bigrams & fact_bigrams)

    @classmethod
    def _select_conversation_facts(
        cls,
        action: str,
        facts: List[str],
        check_success: Optional[bool] = None,
    ) -> List[str]:
        access_intent = any(token in action for token in ("开门", "钥匙", "准许", "允许", "进入房间", "进屋"))
        cooperation_terms = ("愿意", "同意", "允许", "准许", "协助", "交出", "提供", "透露", "带领")
        eligible_facts = [
            (index, fact)
            for index, fact in enumerate(facts)
            if check_success is not False or not any(term in fact for term in cooperation_terms)
        ]
        if not eligible_facts:
            eligible_facts = list(enumerate(facts))
        ranked = sorted(
            (
                (
                    cls._conversation_fact_score(action, fact)
                    + (20 if access_intent and any(token in fact for token in ("开门", "钥匙", "进入")) else 0),
                    index,
                    fact,
                )
                for index, fact in eligible_facts
            ),
            key=lambda item: (-item[0], item[1]),
        )
        matched = [fact for score, _, fact in ranked if score > 0][:2]
        return matched or facts[:1]

    def narrate(self, ctx: KPContext) -> str:
        location = ctx.module.locations.get(ctx.session.current_location_id)
        location_name = location.name if location is not None else "眼前的现场"
        location_description = location.description if location is not None else ""
        nearby_npcs = [
            npc for npc in ctx.session.npcs.values()
            if npc.location_id == ctx.session.current_location_id
            and npc.is_present(ctx.session.day_count, ctx.session.flags)
        ]
        known_clues = [
            ctx.module.clues[clue_id]
            for clue_id in sorted(ctx.session.discovered_clues)
            if clue_id in ctx.module.clues
        ]
        action = ctx.action_text
        check_success = self._check_success(ctx.check_summary)
        physical_movement = "物理移动已发生" in ctx.authoritative_result
        new_clue_registered = "本回合已登记的新线索只有" in ctx.authoritative_result
        access_already_granted = "当前地点入口已经获准通过" in ctx.authoritative_result
        same_location_entry = "本回合是当前地点内部区域的进入行动" in ctx.authoritative_result
        entry_authorized = bool(
            physical_movement
            or same_location_entry
            or "本回合行动刚刚取得并越过入口通行" in ctx.authoritative_result
        )
        arrival_body = f"你按自己选择的路线完成了这段移动。抵达{location_name}后，周围的声音与景物确认了当前位置。"
        if location is not None and location.arrival_description:
            stale_access_terms = ("紧锁", "上锁", "锁着", "无法进入", "没有开门", "入口受阻")
            if access_already_granted and any(term in location.arrival_description for term in stale_access_terms):
                arrival_body += "先前已经处理的入口仍保持可通行。"
            else:
                arrival_body += location.arrival_description
        if nearby_npcs:
            arrival_body += f"你还注意到{nearby_npcs[0].public_label or nearby_npcs[0].name}就在附近，可以直接与其交谈。"
        conversation_intent = any(
            token in action
            for token in (
                "询问", "追问", "请教", "盘问", "交谈", "说服", "话术", "安抚", "交涉",
                "谈判", "采访", "质问", "解释", "请求", "打听", "问问", "问他", "搭话",
            )
        )
        access_action = (
            (not access_already_granted or same_location_entry)
            and "本回合包含真实入口操作意图" in ctx.authoritative_result
        )
        investigation_action = not conversation_intent and any(
            token in action
            for token in (
                "查看", "观察", "寻找", "找寻", "搜寻", "查找", "翻找", "翻阅", "查阅",
                "检查", "搜查", "搜索", "调查", "核对", "辨认", "侦查", "聆听",
            )
        )
        target_match = re.search(
            r"(?:进入|走进|溜进)([^，。！？\n]{1,24}?)(?:进行|并|，|。|！|？|$)",
            action,
        )
        access_target = target_match.group(1).strip() if target_match else location_name
        if new_clue_registered and check_success is False:
            body = (
                "你找到了一些与行动目标有关的迹象，但这次检定没有确认它们的完整含义；"
                "记录下来的内容仍需要后续核实。"
            )
        elif new_clue_registered:
            body = "你完成了这次核查，并把刚刚确认的内容作为明确线索记录下来；除此之外，现场没有出现未经证实的新结论。"
        elif conversation_intent:
            role_words = (
                "房东", "警长", "医生", "护士", "馆员", "售票员", "职员", "老板", "店主",
                "警员", "警察", "校长", "教师", "老师", "记者", "侦探", "经纪人", "村民", "镇民",
                "搬运工", "司机", "秘书", "前台", "接线员", "邻居", "本地人", "当地人",
                "路人", "目击者", "马车夫", "导游", "工作人员", "咨询员", "站务员",
                "农场主", "伐木工", "邮差", "邮局职员", "电报员", "邮政代办处",
                "电报局", "五金店", "五金店员", "铁匠", "铁匠铺",
            )
            named_targets = [
                npc
                for npc in nearby_npcs
                if self._npc_name_mentioned(npc.name, action)
                and not self._npc_name_excluded(npc.name, action)
            ]
            addressed_roles = [
                role
                for role in role_words
                if role in action
                and not self._role_is_player_identity(role, action)
            ]
            role_targets = [
                npc for npc in nearby_npcs
                if any(
                    self._role_matches_npc(
                        role,
                        npc.status + npc.motivation + "".join(npc.conversation_facts),
                    )
                    for role in addressed_roles
                )
            ]
            targets = role_targets or named_targets or ([] if addressed_roles else nearby_npcs)
            if targets:
                npc = targets[0]
                npc_label = npc.public_label or npc.name
                if npc.conversation_facts:
                    selected_facts = self._select_conversation_facts(
                        action,
                        npc.conversation_facts,
                        check_success=check_success,
                    )
                    fact_text = "；".join(fact.rstrip("。！？；; ") for fact in selected_facts)
                    body = (
                        f"{npc_label}直接回应了你的问题：{fact_text}。"
                        "对方明确表示，你问到但这些信息没有涵盖的具体细节，自己并不知情。"
                    )
                elif known_clues:
                    clue = known_clues[0]
                    body = (
                        f"{npc_label}直接回应了你的问题，并再次确认目前能够交给你的信息：{clue.public_description}"
                        "对方明确表示没有更多可确认的细节；这项已知信息已经提供了可以继续核查的对象。"
                    )
                else:
                    body = f"{npc_label}听完问题后明确表示暂时没有更多可确认的信息，神情仍与其当前处境一致。"
            elif addressed_roles:
                body = f"被你问到的{addressed_roles[0]}直接表示，只能确认眼前已经公开的信息，其他细节并不知情。"
            else:
                body = "周围有人听见了你的问题，但没人能提供超出现场公开信息的可核实细节。"
            if physical_movement:
                body = f"{arrival_body}{body}"
        elif access_action and access_already_granted and same_location_entry:
            if investigation_action and check_success is False:
                body = (
                    f"你仍可进入{access_target}，但这次搜查没有确认新的可靠证据。"
                    "入口权限和先前发生的进入事实保持不变。"
                )
            else:
                body = (
                    f"你进入{access_target}，完成了这次内部移动。"
                    "入口状态保持连续；尚未执行的调查目标仍需另行确认。"
                )
        elif access_action and check_success is True and entry_authorized:
            body = (
                f"你避开了当前入口处的阻碍，已经进入{location_name}中想要接近的区域。"
                "这次行动解决的是进入与接近问题；你尚未搜索室内证据，可以在下一步明确查看目标。"
            )
        elif access_action and check_success is True:
            body = (
                f"你对{location_name}的入口施加了有效影响，锁具、窗框或遮挡已经出现可见变化，"
                "但当前状态尚未确认你越过入口；下一步仍从入口外继续。"
            )
        elif access_action and check_success is False:
            body = f"你尝试越过{location_name}当前的入口阻碍，但没能进入想要接近的区域。"
        elif access_action:
            if entry_authorized:
                body = (
                    f"你进入{access_target}，完成了这次内部移动。"
                    "当前没有触发技能检定；现场状态保持连续，后续搜索仍需明确行动。"
                )
            else:
                body = (
                    f"你对{access_target}的入口采取了行动，但尚未越过当前场景边界。"
                    "入口处留下了可见变化，后续行动仍从当前位置继续。"
                )
        elif physical_movement and any(token in action for token in ("前往", "前去", "移动到", "去往", "去到", "走向", "走到", "改走", "赶往", "赶到", "抵达", "到达", "上到", "回到", "返回", "回去", "走回", "出发", "进发", "启程", "动身", "前进", "深入", "步行", "跟踪", "跟随", "跟上", "追踪", "尾随", "追赶", "追逐", "去")):
            body = arrival_body
        elif investigation_action and check_success is False:
            body = f"你按计划检查了{location_name}中与行动目标有关的部分，但这次没有确认新的可靠证据。现场仍保持原状。"
        elif investigation_action and check_success is True:
            body = (
                f"你完成了对{location_name}中目标范围的细致核查，确认其中没有与本次目标相符的记录。"
                "这项结果排除了当前检索方向，但没有形成新的可确认线索。"
            )
        elif investigation_action:
            body = f"你细致核对了{location_name}中与行动目标有关的可见细节，目前没有得到新的可确认事实。"
        elif any(token in action for token in ("敲门", "门锁", "门框", "推门", "破门", "开门")) and not any(
            token in location_name + location_description for token in ("门", "入口", "公寓", "小屋", "住宅", "建筑")
        ):
            present = (
                f"{nearby_npcs[0].public_label or nearby_npcs[0].name}就在你面前"
                if nearby_npcs
                else "你身边没有隔门交谈的人"
            )
            body = f"你重新确认了自己所处的场景：{location_description}{present}，并没有隔着你所描述的那扇门。"
        elif any(token in action for token in ("敲门", "门锁", "门框", "推门", "破门", "开门")):
            if check_success is True:
                body = "门锁在压力下发出一声轻响，门缝被推开。屋内没有立刻传来脚步，只有炉火和某种黏稠液体滴落的声音。"
            elif check_success is False:
                body = "锁具被雾气和昏暗的光线遮住，你没能确认门闩的位置。门内传来一声短促的碰撞，随后重新归于寂静。"
            else:
                body = "门板吸收了敲击声。几秒后，屋内传来家具被拖动的摩擦声，却没有人回答。"
        elif any(token in action for token in ("侧窗", "窗", "帘")):
            body = "帘布后有一道影子迅速退开，窗沿留下新鲜的潮气。屋里的人已经知道你在观察，但仍刻意保持沉默。"
        elif any(token in action for token in ("调查", "检查", "观察", "搜查", "寻找", "查看")):
            body = "你逐项检查了眼前可见的部分，没有发现足以单独改变判断的新证据；原有环境仍保持着与先前一致的状态。"
        else:
            body = "你的行动在现场留下了明确变化：环境中的声音、人物的戒备或可利用的细节出现了偏移。眼下的结果仍需要你亲自判断。"
        public_checks = re.findall(r"(?:技能检定|SAN检定)：[^;；\n]+", ctx.check_summary or "")
        check_line = "".join(f"【检定】{item}\n" for item in public_checks)
        return f"【KP】{check_line}你在{location_name}采取行动后，{body}"

    @staticmethod
    def _check_success(check_summary: str) -> Optional[bool]:
        if not check_summary or check_summary == "未触发技能检定":
            return None
        if any(token in check_summary for token in ("fumble", "failure", "失败")):
            return False
        if any(token in check_summary for token in ("success", "成功")):
            return True
        return None

    @staticmethod
    def _role_is_player_identity(role: str, action_text: str) -> bool:
        escaped = re.escape(role)
        return bool(
            re.search(r"(?:以|作为|利用).{0,8}" + escaped + r"(?:的)?身份", action_text)
            or re.search(r"(?:我|本人|我们)(?:是|作为|担任)[^，。！？\n]{0,16}" + escaped, action_text)
            or re.search(
                r"(?:自报|表明|说明|亮明|声明)(?:自己|本人|我的)?(?:是|作为)?"
                r"[^，。！？\n]{0,20}" + escaped + r"(?:的)?(?:身份)?",
                action_text,
            )
        )


class OpenAICompatNarrator(BaseKPNarrator):
    def __init__(
        self,
        endpoint: str,
        model: str,
        api_key: Optional[str] = None,
        timeout_seconds: int = 30,
    ) -> None:
        self.endpoint = normalize_openai_chat_endpoint(endpoint)
        self.model = model
        self.api_key = api_key or os.getenv("OPENAI_API_KEY", "")
        self.timeout_seconds = timeout_seconds
        self.last_request_ok: Optional[bool] = None
        self.last_error = ""
        self.last_latency_ms = 0
        self.last_attempts = 0
        self._fallback = RuleBasedNarrator()
        self._builder = KPPromptBuilder()

    def narrate(self, ctx: KPContext) -> str:
        factual_draft = self._fallback.narrate(ctx)
        content = self._request_completion(
            messages=[
                {"role": "system", "content": self._builder.build_system_prompt(ctx)},
                {"role": "user", "content": self._builder.build_user_prompt(ctx, factual_draft=factual_draft)},
            ],
            temperature=0.7,
            # Reasoning-compatible gateways may spend a substantial part of
            # the completion budget before emitting the player-facing prose.
            max_tokens=1200,
        )
        if content:
            return content
        return self._fallback.narrate(ctx)

    def select_transition(self, ctx: KPContext, candidates: List[Dict[str, str]]) -> Optional[str]:
        if not candidates:
            return None
        content = self._request_completion(
            messages=[
                {
                    "role": "system",
                    "content": self._builder.build_system_prompt(ctx)
                    + "\n你现在只做受约束的剧情里程碑判定，必须返回指定 JSON。",
                },
                {"role": "user", "content": self._builder.build_director_prompt(ctx, candidates)},
            ],
            temperature=0.1,
            # The director response is short, but reasoning models still need
            # room to reach the JSON answer.
            max_tokens=400,
        )
        if not content:
            return None
        try:
            parsed = json.loads(content)
        except Exception:
            match = re.search(r"\{\s*\"target_node_id\"\s*:\s*(null|\"[^\"]+\")\s*\}", content)
            if not match:
                return None
            parsed = json.loads(match.group(0))
        target = parsed.get("target_node_id") if isinstance(parsed, dict) else None
        return str(target) if isinstance(target, str) and target else None

    def _request_completion(self, messages: List[Dict[str, str]], temperature: float, max_tokens: int) -> Optional[str]:
        self.last_request_ok = None
        self.last_error = ""
        self.last_latency_ms = 0
        self.last_attempts = 0
        started = time.perf_counter()
        request_budget = max(128, int(max_tokens))
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": request_budget,
        }
        for attempt in range(3):
            self.last_attempts = attempt + 1
            req = request.Request(
                self.endpoint,
                method="POST",
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    **({"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}),
                },
            )
            try:
                with request.urlopen(req, timeout=self.timeout_seconds) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                choice = data["choices"][0]
                message = choice.get("message") or {}
                content = message.get("content") if isinstance(message, dict) else None
                if isinstance(content, list):
                    content = "".join(
                        str(item.get("text", "")) if isinstance(item, dict) else str(item)
                        for item in content
                    )
                if not content and isinstance(choice, dict):
                    content = choice.get("text")
                if isinstance(content, str) and content.strip():
                    self.last_request_ok = True
                    self.last_error = ""
                    self.last_latency_ms = round((time.perf_counter() - started) * 1000)
                    return content.strip()
                self.last_request_ok = False
                self.last_error = "API response did not contain message content"
                # Do not expose reasoning_content as narration.  A reasoning
                # gateway commonly returns it with finish_reason=length; give
                # the model a larger budget and ask again for a real content
                # field instead of leaking its hidden chain of thought.
                if attempt < 2:
                    request_budget = min(2400, max(request_budget + 400, request_budget * 2))
                    payload["max_tokens"] = request_budget
                    continue
            except Exception as exc:
                self.last_request_ok = False
                self.last_error = f"{type(exc).__name__}: {exc}"
                if isinstance(exc, HTTPError) and exc.code == 429 and attempt < 2:
                    time.sleep(2.0 * (attempt + 1))
                    continue
                break
        self.last_latency_ms = round((time.perf_counter() - started) * 1000)
        return None


def narrator_from_environment() -> BaseKPNarrator:
    """Use an OpenAI-compatible KP only when all required runtime values exist."""
    endpoint = os.getenv("COC7_KP_AI_ENDPOINT", "").strip()
    model = os.getenv("COC7_KP_AI_MODEL", "").strip()
    if endpoint and model:
        return OpenAICompatNarrator(endpoint=endpoint, model=model)
    return RuleBasedNarrator()


def record_to_context(
    module: AdventureModule,
    session: SessionState,
    node: StoryNode,
    action_text: str,
    player_name: str,
    check_summary: str,
    player_id: str = "",
    rule_context: Optional[List[str]] = None,
    authoritative_result: str = "",
) -> KPContext:
    return KPContext(
        module=module,
        session=session,
        node=node,
        action_text=action_text,
        player_name=player_name,
        check_summary=check_summary,
        player_id=player_id,
        rule_context=rule_context or [],
        authoritative_result=authoritative_result,
    )
