from __future__ import annotations

import argparse
import atexit
from copy import deepcopy
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional
from urllib import request
from urllib.error import HTTPError

# Support both `python -m coc7_kp_bot.scripts_iterative_blind_test` and the
# documented direct-file invocation from the repository root.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from coc7_kp_bot.ai_kp import OpenAICompatNarrator, normalize_openai_chat_endpoint
from coc7_kp_bot.dice import DiceRoller
from coc7_kp_bot.engine import CoC7GameEngine
from coc7_kp_bot.module_loader import load_character_card
from coc7_kp_bot.rulebook_ingest import RuleKnowledgeBase


def _acquire_run_lock(lock_path: Path):
    """Hold an OS-level single-writer lock for one blind-test run."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+b")
    if lock_path.stat().st_size == 0:
        handle.write(b"0")
        handle.flush()
    handle.seek(0)
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        raise RuntimeError(f"run is already active: {lock_path}") from exc

    handle.seek(0)
    handle.truncate()
    handle.write(str(os.getpid()).encode("ascii"))
    handle.flush()
    return handle


def _release_run_lock(handle) -> None:
    if handle.closed:
        return
    try:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


class BlindPlayerAgent:
    """Choose actions from player-visible text only."""

    # Keep the blind-run contract explicit.  The evaluator owns the module and
    # telemetry, but the player model receives only this public card subset and
    # the two message types a real player can see in chat.
    _PUBLIC_PROFILE_FIELDS = (
        "name",
        "occupation",
        "age",
        "gender",
        "skills",
        "inventory",
        "notes",
    )
    _PLAYER_VISIBLE_ROLES = frozenset({"kp", "player"})

    def __init__(self, endpoint: str, model: str, api_key: str, timeout_seconds: int = 45) -> None:
        self.endpoint = normalize_openai_chat_endpoint(endpoint)
        self.model = model
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds
        self.last_error = ""
        self.last_raw_response = ""
        self.last_latency_ms = 0
        self.last_attempts = 0
        self.last_input_audit: Dict[str, object] = {}

    @classmethod
    def build_player_visible_context(
        cls,
        public_profile: Dict[str, object],
        transcript: List[Dict[str, str]],
    ) -> tuple[Dict[str, object], List[Dict[str, str]], Dict[str, object]]:
        """Build the only context allowed to cross into the player-model request.

        The caller may hold a richer engine/session object, and a transcript may
        contain diagnostic records while a run is being assembled.  Copying a
        whitelist here prevents accidental metadata leakage even when a caller
        passes those richer dictionaries by mistake.
        """
        source_profile = public_profile if isinstance(public_profile, dict) else {}
        safe_profile = {
            field: deepcopy(source_profile[field])
            for field in cls._PUBLIC_PROFILE_FIELDS
            if field in source_profile
        }
        safe_transcript: List[Dict[str, str]] = []
        excluded_roles: set[str] = set()
        excluded_messages = 0
        for message in transcript if isinstance(transcript, list) else []:
            if not isinstance(message, dict):
                excluded_messages += 1
                excluded_roles.add("<non-dict>")
                continue
            role = str(message.get("role", "")).strip().lower()
            if role not in cls._PLAYER_VISIBLE_ROLES:
                excluded_messages += 1
                excluded_roles.add(role or "<missing>")
                continue
            if "content" not in message:
                excluded_messages += 1
                excluded_roles.add(f"{role}:missing-content")
                continue
            safe_transcript.append({"role": role, "content": str(message.get("content", ""))})
        audit = {
            "allowed_profile_fields": list(cls._PUBLIC_PROFILE_FIELDS),
            "sent_profile_fields": sorted(safe_profile),
            "allowed_transcript_roles": sorted(cls._PLAYER_VISIBLE_ROLES),
            "sent_transcript_messages": len(safe_transcript),
            "excluded_transcript_messages": excluded_messages,
            "excluded_transcript_roles": sorted(excluded_roles),
        }
        return safe_profile, safe_transcript, audit

    @staticmethod
    def extract_player_visible_clue_ledger(transcript: List[Dict[str, str]]) -> List[str]:
        """Retain only clue bullets that have actually appeared to the player."""
        ledger: List[str] = []
        for message in transcript:
            if message.get("role") != "kp":
                continue
            collecting = False
            for raw_line in str(message.get("content", "")).splitlines():
                line = raw_line.strip()
                if line in ("【已知线索】", "【线索发现】"):
                    collecting = True
                    continue
                if line.startswith("【"):
                    collecting = False
                if collecting and line.startswith("- ") and line not in ledger:
                    ledger.append(line)
        return ledger

    @staticmethod
    def extract_player_visible_location_ledger(transcript: List[Dict[str, str]]) -> List[str]:
        """Remember locations explicitly shown in player-facing messages."""
        ledger: List[str] = []
        patterns = (
            re.compile(r"【当前场景】([^：:\n]+)"),
            re.compile(r"【KP】队伍移动到：([^。\n]+)"),
        )
        for message in transcript:
            if message.get("role") != "kp":
                continue
            content = str(message.get("content", ""))
            for pattern in patterns:
                for match in pattern.finditer(content):
                    location_name = match.group(1).strip()
                    if location_name and location_name not in ledger:
                        ledger.append(location_name)
        return ledger

    @staticmethod
    def extract_player_visible_fact_ledger(transcript: List[Dict[str, str]]) -> List[str]:
        """Keep explicit player-facing records and unresolved public affordances."""
        ledger: List[str] = []
        durable_tags = ("【现场记录】", "【入口变化】", "【门内动静】", "【意外发现】")
        for message in transcript:
            if message.get("role") != "kp":
                continue
            content = str(message.get("content", ""))
            for raw_line in content.splitlines():
                line = raw_line.strip()
                if line.startswith(durable_tags) and line not in ledger:
                    ledger.append(line)
            for sentence in re.split(r"(?<=[。！？])", content):
                fact = sentence.strip()
                if not fact or len(fact) > 180:
                    continue
                if re.search(r"(?:之后可以|可以在这里|可以据此).{0,50}(?:查询|调取|查阅|跟进)", fact):
                    if fact not in ledger:
                        ledger.append(fact)
        return ledger[-20:]

    @staticmethod
    def extract_latest_public_destinations(transcript: List[Dict[str, str]]) -> List[str]:
        """Extract explicit destinations from the newest visible clue block."""
        clue_text = ""
        for message in reversed(transcript):
            if message.get("role") != "kp":
                continue
            content = str(message.get("content", ""))
            if "【线索发现】" in content:
                clue_text = content.split("【线索发现】", 1)[1]
                break
        destinations: List[str] = []
        for pattern in (
            r"确认([\u4e00-\u9fff·]{2,12}?)是",
            r"指向([\u4e00-\u9fff·]{2,12})(?=[，。；])",
            r"前往([\u4e00-\u9fff·]{2,12}?)(?=的|[，。；])",
        ):
            for match in re.finditer(pattern, clue_text):
                destination = match.group(1).strip()
                if destination and destination not in destinations:
                    destinations.append(destination)
        return destinations

    @staticmethod
    def _public_name_matches(text: str, name: str) -> bool:
        compact_text = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", text).lower()
        compact_name = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", name).lower()
        if len(compact_name) < 2:
            return False
        return compact_name in compact_text or (
            len(compact_name) >= 4 and compact_name[-4:] in compact_text
        )

    @staticmethod
    def extract_current_visible_location(transcript: List[Dict[str, str]]) -> str:
        current = ""
        patterns = (
            re.compile(r"【当前场景】([^：:\n]+)"),
            re.compile(r"【KP】队伍移动到：([^。\n]+)"),
            re.compile(r"本回合先抵达：([^。\n]+)"),
        )
        for message in transcript:
            if message.get("role") != "kp":
                continue
            content = str(message.get("content", ""))
            for pattern in patterns:
                matches = list(pattern.finditer(content))
                if matches:
                    current = matches[-1].group(1).strip()
        return current

    @staticmethod
    def extract_pending_visible_destination(transcript: List[Dict[str, str]]) -> str:
        """Keep following a player-visible multi-hop journey until arrival."""
        latest_kp_message = next(
            (str(message.get("content", "")) for message in reversed(transcript) if message.get("role") == "kp"),
            "",
        )
        match = re.search(r"【KP】你启程前往([^，,\n]+)[，,]本回合先抵达：", latest_kp_message)
        return match.group(1).strip() if match else ""

    def choose_action(self, public_profile: Dict[str, object], transcript: List[Dict[str, str]]) -> Dict[str, object]:
        self.last_error = ""
        self.last_raw_response = ""
        public_profile, transcript, self.last_input_audit = self.build_player_visible_context(
            public_profile,
            transcript,
        )
        recent = transcript[-10:]
        clue_ledger = self.extract_player_visible_clue_ledger(transcript)
        location_ledger = self.extract_player_visible_location_ledger(transcript)
        fact_ledger = self.extract_player_visible_fact_ledger(transcript)
        latest_destinations = self.extract_latest_public_destinations(transcript)
        current_visible_location = self.extract_current_visible_location(transcript)
        pending_visible_destination = self.extract_pending_visible_destination(transcript)
        skills = {str(skill) for skill in dict(public_profile.get("skills", {}))}
        messages = [
            {
                "role": "system",
                "content": (
                    "你是第一次接触当前剧情的普通 CoC7 玩家。你不知道模组原文、隐藏节点、Flag、NPC后台状态或结局。"
                    "只能依据下方玩家可见对话决定下一步。适度角色扮演，优先核实公开线索、与现场人物交谈、保护证据和人身安全。"
                    "每回合只执行一个清晰的主要行动，不要把多个地点和多步计划塞进同一回合。"
                    "action 字符串内部不得使用英文双引号；不要使用‘随后’‘然后’连接第二个行动。"
                    "如果连续两回合没有得到新信息，应停止重复同类动作，改为跟进一个已经公开的地址、人物或地点。"
                    "不要仅因一次无果就返回已访问地点；除非出现指向旧地点的新信息，否则优先尝试当前现场尚未做过的合理行动。"
                    "只有你明确希望进行技能检定时才在末尾写 [技能:技能名]，且技能名必须来自角色卡；普通交谈和移动不必检定。"
                    "必须使用上述方括号格式；只写‘进行某技能检定’或‘触发某技能检定’不会生效。"
                    "当你要主动搜索具体证据且前一次普通观察没有确认事实时，下一次应选择角色卡中最相关的调查技能并明确触发一次检定。"
                    "如果 KP 明确说当前地点可以查询、调取或查阅某项公开资料，普通询问无果后应留在当前地点，"
                    "用角色卡中最相关的技能按标准格式检定一次，再决定是否离开。"
                    "current_visible_location 是最新且权威的玩家可见地点；旧记录若与它冲突，以该字段为准。"
                    "pending_visible_destination 若非空，表示上一回合公开旅程尚未完成，应优先继续前往该目的地。"
                    "不要使用系统命令，不要猜测未公开专名，不要提及节点、Flag、模组或后台。"
                    "只返回两行纯文本，不要使用 Markdown 或 JSON：\n"
                    "ACTION: 玩家行动\n"
                    "REASON: 仅依据哪些公开信息做出决定"
                ),
            },
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "character": public_profile,
                        "player_visible_clue_ledger": clue_ledger,
                        "player_visible_fact_ledger": fact_ledger,
                        "player_visible_visited_locations": location_ledger,
                        "current_visible_location": current_visible_location,
                        "pending_visible_destination": pending_visible_destination,
                        "player_visible_transcript": recent,
                    },
                    ensure_ascii=False,
                ),
            },
        ]
        content = self._request(messages)
        self.last_raw_response = content
        parsed = self._parse_response(content)
        action = str(parsed.get("action", "")).strip()
        reason = str(parsed.get("reason", "")).strip()
        if content and (not action or self._action_looks_truncated(action)):
            repaired_content = self._request(
                messages
                + [
                    {"role": "assistant", "content": content},
                    {
                        "role": "user",
                        "content": (
                            "你的上一条内容没有给出可执行的完整 ACTION，或 ACTION 被截断。"
                            "请立刻把刚才的思路压缩成一条具体、完整的单步玩家行动，"
                            "不要解释过程，只返回两行：ACTION: 一条行动；REASON: 一句理由。"
                        ),
                    },
                ]
            )
            repaired = self._parse_response(repaired_content)
            repaired_action = str(repaired.get("action", "")).strip()
            if repaired_action and not self._action_looks_truncated(repaired_action):
                self.last_raw_response = repaired_content
                action = repaired_action
                reason = str(repaired.get("reason", "")).strip()
        last_kp_message = next(
            (str(message.get("content", "")) for message in reversed(transcript) if message.get("role") == "kp"),
            "",
        )
        if action and any(
            marker in last_kp_message
            for marker in (
                "不要继续等待或重复同一调查",
                "对应的就是当前所在",
                "继续留在同一区域重复调查不会产生新的事实",
            )
        ):
            repair_messages = messages + [
                {"role": "assistant", "content": content},
                {
                    "role": "user",
                    "content": (
                        "上一个 ACTION 仍可能重复当前地点或已被 KP 判定无效。请重新选择："
                        "优先完成玩家可见事实台账里写明‘可以查询、调取或跟进’但尚未闭环的事项；"
                        "否则从玩家可见线索台账中选一个不同的明确人物、地址或交通方向；"
                        "不得继续搜索当前地点，也不得前往 KP 刚说明就是当前位置的别名。"
                        "仍只返回 ACTION 和 REASON 两行。"
                    ),
                },
            ]
            repaired_content = self._request(repair_messages)
            repaired = self._parse_response(repaired_content)
            repaired_action = str(repaired.get("action", "")).strip()
            if repaired_action:
                self.last_raw_response = repaired_content
                action = repaired_action
                reason = str(repaired.get("reason", "")).strip()
        unvisited_destinations = [
            destination
            for destination in latest_destinations
            if not any(self._public_name_matches(visited, destination) for visited in location_ledger)
        ]
        recent_kp_text = "\n".join(
            str(message.get("content", ""))
            for message in transcript[-8:]
            if message.get("role") == "kp"
        )
        recent_dead_end = any(
            marker in recent_kp_text
            for marker in ("并不知情", "真的一点都不知道", "没有得到新的", "没有形成新的", "拒绝透露")
        )
        blocked_entrance = any("屋内确实有人" in fact and "没有开门" in fact for fact in fact_ledger)
        exterior_locations = [location for location in location_ledger if location.endswith("外")]
        unresolved_exteriors = [
            exterior
            for exterior in exterior_locations
            if not (
                any(
                    visited != exterior and self._public_name_matches(visited, exterior[:-1])
                    for visited in location_ledger
                )
            )
        ]
        if blocked_entrance and recent_dead_end and unresolved_exteriors and not pending_visible_destination:
            exterior = unresolved_exteriors[-1]
            if not self._public_name_matches(current_visible_location, exterior):
                action = f"返回{exterior}，重新处理尚未解决的入口"
                reason = f"公开记录确认{exterior}屋内有人但没有开门，其他旧线索近期没有新结果。"
            else:
                access_skill = "潜行" if "潜行" in skills else "侦查" if "侦查" in skills else ""
                skill_suffix = f" [技能:{access_skill}]" if access_skill else ""
                action = f"检查侧窗并尝试从侧窗潜入{skill_suffix}"
                reason = "屋内有人但正门未开，需要在当前入口采取不同的进入方式。"
        if unvisited_destinations and recent_dead_end and not pending_visible_destination and not any(
            self._public_name_matches(action, destination) for destination in unvisited_destinations
        ):
            destination = unvisited_destinations[0]
            action = f"前往{destination}，沿刚确认的公开线索继续调查"
            reason = f"最新公开线索明确指向{destination}，近期回访没有取得新信息。"
        if pending_visible_destination:
            action = f"继续前往{pending_visible_destination}"
            reason = f"上一回合公开回复表明前往{pending_visible_destination}的旅程尚未完成。"
        if not action:
            action = self._fallback_public_action(
                transcript=transcript,
                location_ledger=location_ledger,
                latest_destinations=latest_destinations,
                current_visible_location=current_visible_location,
                pending_visible_destination=pending_visible_destination,
            )
            detail = self.last_error or "响应没有完整 ACTION 行"
            reason = f"AI 玩家失败：{detail}；使用不引入新事实的保底行动。"
            return {"action": action, "reason": reason, "fallback": True}
        shorthand = re.search(r"\[([^\]:：]+)\]\s*$", action)
        if shorthand and shorthand.group(1).strip() in skills:
            skill = shorthand.group(1).strip()
            action = action[:shorthand.start()] + f"[技能:{skill}]"
        if not re.search(r"\[(?:技能|skill|check)\s*[:：]", action, flags=re.IGNORECASE):
            explicit_check = re.search(
                r"(?:使用|进行|触发|发起)\s*([^，。！？\s]{1,12}?)(?:技能)?(?:检定|检查)",
                action,
            )
            if explicit_check:
                requested = explicit_check.group(1).strip()
                matching_skill = next(
                    (skill for skill in skills if requested == skill or requested.endswith(skill)),
                    "",
                )
                if matching_skill:
                    action = f"{action} [技能:{matching_skill}]"
        action = re.split(r"(?:，|,)?(?:随后|然后|之后再)", action, maxsplit=1)[0].strip()
        return {"action": action, "reason": reason, "fallback": False}

    @staticmethod
    def _action_looks_truncated(action: str) -> bool:
        text = str(action or "").strip()
        return len(text) < 8 or text.endswith(("的", "上", "巴", "与", "在"))

    @staticmethod
    def _fallback_public_action(
        transcript: List[Dict[str, str]],
        location_ledger: List[str],
        latest_destinations: List[str],
        current_visible_location: str,
        pending_visible_destination: str,
    ) -> str:
        """Keep a blind run moving using only facts visible in its transcript."""
        if pending_visible_destination:
            return f"继续前往{pending_visible_destination}"
        visited = "、".join(location_ledger)
        unvisited = next(
            (destination for destination in latest_destinations if destination not in visited),
            "",
        )
        recent_kp = "\n".join(
            str(message.get("content", ""))
            for message in transcript[-4:]
            if message.get("role") == "kp"
        )
        recent_actions = [
            str(message.get("content", "")).strip()
            for message in transcript[-6:]
            if message.get("role") == "player"
        ]
        neighbour_action = "我向现场那位邻居礼貌打招呼，询问她是否知道委托目标最近的去向"
        if (
            any(term in recent_kp for term in ("灰发", "邻居", "半开的门", "有人看着", "走廊尽头"))
            and neighbour_action not in recent_actions
        ):
            return neighbour_action
        public_target = next(
            (
                match.group(1).strip()
                for pattern in (
                    r"(?:前往|去了|去往|指向|地址是)([\u4e00-\u9fff·]{2,12})",
                    r"([\u4e00-\u9fff·]{2,12})说.{0,8}(?:回来|失踪|离开)",
                )
                for match in re.finditer(pattern, recent_kp)
                if match.group(1).strip() not in visited
            ),
            "",
        )
        if public_target:
            return f"我前往{public_target}，跟进刚刚公开提到的方向"
        if unvisited:
            return f"我前往{unvisited}，跟进刚刚确认的公开线索"
        interview_action = "我向刚才的委托人继续询问目前公开材料中尚未确认的细节"
        if (
            any(term in recent_kp for term in ("委托人", "剪报", "照片", "公开材料", "文件", "地址"))
            and interview_action not in recent_actions
        ):
            return interview_action
        if current_visible_location:
            return f"我在{current_visible_location}向现场的人询问与当前调查有关的公开情况"
        return "我观察周围环境和在场人物，寻找一个可以直接跟进的公开线索"

    def _request(self, messages: List[Dict[str, str]]) -> str:
        started = time.perf_counter()
        self.last_latency_ms = 0
        self.last_attempts = 0
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": 0.8,
            # Reasoning models may spend most of a small budget in
            # reasoning_content and never emit the required ACTION line.
            "max_tokens": 700,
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
                with request.urlopen(req, timeout=self.timeout_seconds) as response:
                    data = json.loads(response.read().decode("utf-8"))
                message = data["choices"][0].get("message", {})
                content = message.get("content") or data["choices"][0].get("text")
                if isinstance(content, list):
                    content = "".join(
                        str(item.get("text", "")) if isinstance(item, dict) else str(item)
                        for item in content
                    )
                # Some OpenAI-compatible reasoning models put the only usable
                # answer in reasoning_content and leave content empty. This is
                # test-agent input only; production KP output never exposes it.
                if not content and isinstance(message, dict):
                    reasoning_content = message.get("reasoning_content")
                    if isinstance(reasoning_content, str):
                        content = reasoning_content
                if isinstance(content, str) and content.strip():
                    self.last_error = ""
                    self.last_latency_ms = round((time.perf_counter() - started) * 1000)
                    return content.strip()
                self.last_error = "API response did not contain message content"
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                if isinstance(exc, HTTPError) and exc.code == 429 and attempt < 2:
                    time.sleep(2.0 * (attempt + 1))
        self.last_latency_ms = round((time.perf_counter() - started) * 1000)
        return ""

    @classmethod
    def _parse_response(cls, content: str) -> Dict[str, object]:
        parsed = cls._parse_json(content)
        if parsed.get("action"):
            return parsed
        action_match = re.search(r"(?:^|\n)\s*ACTION\s*[:：]\s*(.+?)(?=\n|$)", content, flags=re.IGNORECASE)
        if not action_match:
            return {}
        reason_match = re.search(r"(?:^|\n)\s*REASON\s*[:：]\s*(.+?)(?=\n|$)", content, flags=re.IGNORECASE)
        return {
            "action": action_match.group(1).strip(),
            "reason": reason_match.group(1).strip() if reason_match else "依据当前玩家可见信息行动。",
        }

    @staticmethod
    def _parse_json(content: str) -> Dict[str, object]:
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip(), flags=re.IGNORECASE)
        try:
            parsed = json.loads(cleaned)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            start = cleaned.find("{")
            if start < 0:
                return {}
            try:
                parsed, _ = json.JSONDecoder().raw_decode(cleaned[start:])
                return parsed if isinstance(parsed, dict) else {}
            except Exception:
                # Some compatible providers truncate the trailing reason while
                # leaving a complete action string. Recover only that public
                # player action instead of inventing module knowledge.
                match = re.search(r'"action"\s*:\s*"((?:\\.|[^"\\])*)"', cleaned)
                if not match:
                    return {}
                try:
                    action = json.loads('"' + match.group(1) + '"')
                except Exception:
                    action = match.group(1)
                return {"action": action, "reason": "模型理由字段被截断；行动字段已完整恢复。"}


def _public_profile(card) -> Dict[str, object]:
    return {
        "name": card.investigator_name,
        "occupation": card.occupation,
        "age": card.age,
        "gender": card.gender,
        "skills": card.skills,
        "inventory": card.inventory,
        "notes": card.notes,
    }


def _evaluate_run(engine: CoC7GameEngine, turns: List[Dict[str, object]]) -> Dict[str, object]:
    assert engine.module is not None
    assert engine.session is not None
    checks = [turn for turn in turns if turn["telemetry"].get("check", {}).get("skill")]
    successes = [turn for turn in checks if turn["telemetry"]["check"].get("success") is True]
    implicit_checks = [
        turn
        for turn in checks
        if not re.search(r"\[(?:技能|skill|check)\s*[:：]", str(turn["action"]), flags=re.IGNORECASE)
    ]
    generic_phrases = (
        "重新核对了路牌和手中的记录",
        "现场暂时没有给出明确回应",
        "你的行动在现场留下了明确变化",
        "没有登记新线索",
    )
    generic_turns = [turn for turn in turns if any(item in str(turn["response"]) for item in generic_phrases)]
    route_blocks = [
        turn
        for turn in turns
        if any(item in str(turn["response"]) for item in ("当前记录不足以定位具体入口", "没有可执行的通路"))
    ]
    guard_turns = [turn for turn in turns if turn["telemetry"].get("narrative_guard", {}).get("triggered")]
    guard_cleanups = [
        turn for turn in turns
        if turn["telemetry"].get("narrative_guard", {}).get("resolution") == "paragraph_cleanup"
    ]
    guard_full_fallbacks = [
        turn for turn in turns
        if turn["telemetry"].get("narrative_guard", {}).get("resolution") == "full_fallback"
    ]
    remote_ai_transitions = [
        turn
        for turn in turns
        if turn["telemetry"].get("transition", {}).get("ai_transition")
        and turn["telemetry"].get("transition", {}).get("from_location")
        != turn["telemetry"].get("transition", {}).get("to_location")
        and not CoC7GameEngine._action_allows_remote_milestone(str(turn.get("action", "")))
    ]
    node_changes = [
        turn
        for turn in turns
        if turn["telemetry"].get("transition", {}).get("from_node")
        != turn["telemetry"].get("transition", {}).get("to_node")
    ]
    progress_turns = [turn for turn in turns if turn["telemetry"].get("progress", {}).get("reasons")]
    hints = [turn for turn in turns if turn["telemetry"].get("progress", {}).get("hint_shown")]
    max_stagnant_streak = 0
    stagnant_streak = 0
    max_plot_stagnant_streak = 0
    plot_stagnant_streak = 0
    last_location = ""
    plot_progress_reasons = {"节点推进", "发现线索", "关键标记更新"}
    for turn in turns:
        location = str(turn["telemetry"].get("transition", {}).get("to_location", ""))
        reasons = set(turn["telemetry"].get("progress", {}).get("reasons", []))
        has_progress = bool(reasons)
        if has_progress or location != last_location:
            stagnant_streak = 0
        else:
            stagnant_streak += 1
        max_stagnant_streak = max(max_stagnant_streak, stagnant_streak)
        if reasons & plot_progress_reasons:
            plot_stagnant_streak = 0
        else:
            plot_stagnant_streak += 1
        max_plot_stagnant_streak = max(max_plot_stagnant_streak, plot_stagnant_streak)
        last_location = location
    structural_scene_desync_turns = [
        turn
        for turn in turns
        if (
            (node_id := str(turn["telemetry"].get("transition", {}).get("to_node", "")))
            and node_id in engine.module.story_nodes
            and (
                (location_id := str(turn["telemetry"].get("transition", {}).get("to_location", "")))
                != engine.module.story_nodes[node_id].location_id
            )
            and engine.module.location_node_map.get(location_id) != node_id
        )
    ]
    narrated_scene_desync_turns = [
        turn
        for turn in turns
        if (
            turn["telemetry"].get("transition", {}).get("from_location")
            == turn["telemetry"].get("transition", {}).get("to_location")
            and not turn["telemetry"].get("movement_intent", {}).get("same_location_entry")
            and not turn["telemetry"].get("movement_intent", {}).get("access_granted")
            and re.search(r"(?:已经进入|完成了这次内部移动|翻身进入|进入了?屋内)", str(turn.get("response", "")))
        )
    ]
    scene_desync_turns = list({id(turn): turn for turn in structural_scene_desync_turns + narrated_scene_desync_turns}.values())
    responses = [re.sub(r"\s+", "", str(turn["response"])) for turn in turns]
    duplicate_pairs = sum(1 for left, right in zip(responses, responses[1:]) if left == right)
    player_agent_fallbacks = sum(1 for turn in turns if turn.get("player_agent_fallback"))
    player_latencies = [int(turn.get("player_agent_latency_ms", 0) or 0) for turn in turns]
    kp_latencies = [
        int(turn["telemetry"].get("ai", {}).get("latency_ms", 0) or 0)
        for turn in turns
        if int(turn["telemetry"].get("ai", {}).get("latency_ms", 0) or 0) > 0
    ]
    infrastructure_valid = player_agent_fallbacks < 3
    terminal = not engine.module.story_nodes[engine.session.current_node_id].transitions
    total = max(1, len(turns))

    unique_nodes_visited = {
        str(turn["telemetry"].get("transition", {}).get("to_node", ""))
        for turn in turns
        if turn["telemetry"].get("transition", {}).get("to_node")
    }
    completion_score = 10.0 if terminal else min(
        8.0,
        2.0
        + len(engine.session.discovered_clues) * 0.4
        + max(0, len(unique_nodes_visited) - 1) * 0.6,
    )
    if scene_desync_turns:
        completion_score = min(completion_score, 2.0)

    scores = {
        "freedom": max(1.0, 10.0 - 20.0 * len(route_blocks) / total - (3.0 if not progress_turns else 0.0)),
        "feedback": max(
            1.0,
            10.0 - 18.0 * len(generic_turns) / total - 10.0 * duplicate_pairs / total,
        ),
        "continuity": max(
            1.0,
            10.0
            - 4.0 * len(guard_cleanups) / total
            - 12.0 * len(guard_full_fallbacks) / total
            - 24.0 * len(scene_desync_turns) / total,
        ),
        "agency": max(1.0, 10.0 - 20.0 * len(remote_ai_transitions) / total),
        "pacing": max(1.0, 10.0 - 1.0 * max(0, max_plot_stagnant_streak - 4)),
        "rules": 10.0 if not implicit_checks else max(1.0, 10.0 - 2.0 * len(implicit_checks)),
        "completion": completion_score,
        "test_reliability": 10.0 if infrastructure_valid else 1.0,
    }
    mean_score = sum(scores.values()) / len(scores)
    scores["overall"] = round(0.65 * mean_score + 0.35 * min(scores.values()), 2)
    return {
        "turns": len(turns),
        "checks": len(checks),
        "check_successes": len(successes),
        "implicit_checks": len(implicit_checks),
        "discovered_clues": len(engine.session.discovered_clues),
        "total_clues": len(engine.module.clues),
        "route_blocks": len(route_blocks),
        "generic_turns": len(generic_turns),
        "narrative_guard_turns": len(guard_turns),
        "narrative_guard_cleanups": len(guard_cleanups),
        "narrative_guard_full_fallbacks": len(guard_full_fallbacks),
        "remote_ai_transitions": len(remote_ai_transitions),
        "max_stagnant_streak": max_stagnant_streak,
        "max_plot_stagnant_streak": max_plot_stagnant_streak,
        "scene_desync_turns": len(scene_desync_turns),
        "node_changes": len(node_changes),
        "unique_nodes_visited": len(unique_nodes_visited),
        "progress_turns": len(progress_turns),
        "hints": len(hints),
        "duplicate_adjacent_responses": duplicate_pairs,
        "player_agent_fallbacks": player_agent_fallbacks,
        "blind_input_excluded_messages": sum(
            int(turn.get("player_input_audit", {}).get("excluded_transcript_messages", 0) or 0)
            for turn in turns
        ),
        "blind_input_excluded_roles": sorted(
            {
                str(role)
                for turn in turns
                for role in turn.get("player_input_audit", {}).get("excluded_transcript_roles", [])
            }
        ),
        "player_agent_avg_latency_ms": round(sum(player_latencies) / max(1, len(player_latencies))),
        "player_agent_max_latency_ms": max(player_latencies, default=0),
        "kp_ai_avg_latency_ms": round(sum(kp_latencies) / max(1, len(kp_latencies))) if kp_latencies else 0,
        "kp_ai_max_latency_ms": max(kp_latencies, default=0),
        "infrastructure_valid": infrastructure_valid,
        "terminal": terminal,
        "final_node_id": engine.session.current_node_id,
        "final_location_id": engine.session.current_location_id,
        "doom_enabled": engine.is_doom_clock_enabled(),
        "doom": engine.session.doom_clock if engine.is_doom_clock_enabled() else None,
        "scores": scores,
    }


def _write_outputs(
    out_dir: Path,
    run_name: str,
    engine: CoC7GameEngine,
    briefing: str,
    turns: List[Dict[str, object]],
    evaluation: Dict[str, object],
) -> None:
    assert engine.session is not None
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "run_name": run_name,
        "blindness_contract": {
            "player_input_sources": ["public_character_profile", "player_visible_transcript"],
            "excluded_from_player": ["module_json", "story_nodes", "flags", "telemetry", "undiscovered_clues"],
            "enforced_by": "BlindPlayerAgent.build_player_visible_context",
            "allowed_profile_fields": list(BlindPlayerAgent._PUBLIC_PROFILE_FIELDS),
            "allowed_transcript_roles": sorted(BlindPlayerAgent._PLAYER_VISIBLE_ROLES),
        },
        "briefing": briefing,
        "turns": turns,
        "evaluation": evaluation,
        "final_session": engine.session.to_dict(),
    }
    (out_dir / f"{run_name}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    transcript_lines = [f"# {run_name}", "", "## 开场", "", briefing, ""]
    for item in turns:
        transcript_lines.extend(
            [
                f"## 回合 {item['turn']}",
                "",
                f"**玩家选择依据：** {item['reason']}",
                "",
                f"**玩家：** {item['action']}",
                "",
                f"**KP：** {item['response']}",
                "",
            ]
        )
    (out_dir / f"{run_name}_对话.md").write_text("\n".join(transcript_lines), encoding="utf-8")

    score_lines = [
        f"# {run_name} 量化评估",
        "",
        f"- 回合数：{evaluation['turns']}",
        f"- 已登记线索：{evaluation['discovered_clues']} / {evaluation['total_clues']}",
        f"- 显式技能检定：{evaluation['checks']}，成功 {evaluation['check_successes']}",
        f"- 非显式误触发检定：{evaluation['implicit_checks']}",
        f"- 路线阻断：{evaluation['route_blocks']}",
        f"- 泛化反馈回合：{evaluation['generic_turns']}",
        f"- 叙事守卫回退：{evaluation['narrative_guard_turns']}",
        f"- 段落级清理：{evaluation['narrative_guard_cleanups']}",
        f"- 整条安全回退：{evaluation['narrative_guard_full_fallbacks']}",
        f"- AI 跨地点代行：{evaluation['remote_ai_transitions']}",
        f"- 最长连续无进展：{evaluation['max_stagnant_streak']} 回合",
        f"- 最长剧情无进展：{evaluation['max_plot_stagnant_streak']} 回合",
        f"- 场景状态失配：{evaluation['scene_desync_turns']} 回合",
        f"- 节点推进：{evaluation['node_changes']}",
        f"- 有效进展回合：{evaluation['progress_turns']}",
        f"- 提示触发：{evaluation['hints']}",
        f"- 玩家 Agent 保底：{evaluation['player_agent_fallbacks']}",
        f"- 盲输入被过滤的消息：{evaluation['blind_input_excluded_messages']}",
        f"- 盲输入被过滤的角色：{', '.join(evaluation['blind_input_excluded_roles']) or '无'}",
        f"- 玩家 Agent 平均/最大延迟：{evaluation['player_agent_avg_latency_ms']} / {evaluation['player_agent_max_latency_ms']} ms",
        f"- KP AI 平均/最大延迟：{evaluation['kp_ai_avg_latency_ms']} / {evaluation['kp_ai_max_latency_ms']} ms",
        f"- 测试基础设施有效：{evaluation['infrastructure_valid']}",
        f"- 是否进入终局：{evaluation['terminal']}",
        "",
        "## 评分",
        "",
    ]
    if evaluation.get("doom_enabled"):
        score_lines.insert(-3, f"- Doom：{evaluation['doom']}")
    score_lines.extend(f"- {key}: {value:.2f}/10" for key, value in evaluation["scores"].items())
    (out_dir / f"{run_name}_评估.md").write_text("\n".join(score_lines), encoding="utf-8")


def _write_checkpoint(
    out_dir: Path,
    run_name: str,
    briefing: str,
    turns: List[Dict[str, object]],
    engine: CoC7GameEngine,
    *,
    status: str = "running",
    error: str = "",
) -> None:
    assert engine.session is not None
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "run_name": run_name,
        "status": status,
        "error": error,
        "blindness_contract": {
            "player_input_sources": ["public_character_profile", "player_visible_transcript"],
            "excluded_from_player": ["module_json", "story_nodes", "flags", "telemetry", "undiscovered_clues"],
            "enforced_by": "BlindPlayerAgent.build_player_visible_context",
            "allowed_profile_fields": list(BlindPlayerAgent._PUBLIC_PROFILE_FIELDS),
            "allowed_transcript_roles": sorted(BlindPlayerAgent._PLAYER_VISIBLE_ROLES),
        },
        "module_path": engine.module_path,
        "briefing": briefing,
        "turns": turns,
        "current_session": engine.session.to_dict(),
    }
    (out_dir / f"{run_name}.partial.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _resume_from_checkpoint(
    checkpoint_path: Path,
    engine: CoC7GameEngine,
) -> tuple[str, List[Dict[str, object]]]:
    payload = json.loads(checkpoint_path.read_text(encoding="utf-8-sig"))
    module_path = str(payload.get("module_path") or engine.module_path or "").strip()
    current_session = payload.get("current_session")
    if not module_path or not isinstance(current_session, dict):
        raise ValueError("checkpoint is missing module_path or current_session")

    resume_path = checkpoint_path.with_name(f".{checkpoint_path.stem}.resume-session.json")
    resume_path.write_text(
        json.dumps(
            {"version": "0.5.0", "module_path": module_path, "session": current_session},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    try:
        engine.load_session(str(resume_path))
    finally:
        resume_path.unlink(missing_ok=True)

    turns = payload.get("turns", [])
    if not isinstance(turns, list):
        raise ValueError("checkpoint turns must be a list")
    restored_turns = [dict(turn) for turn in turns if isinstance(turn, dict)]
    if engine.session is not None and restored_turns:
        last_turn = restored_turns[-1]
        transition = dict(dict(last_turn.get("telemetry", {})).get("transition", {}))
        from_location = str(transition.get("from_location", ""))
        to_location = str(transition.get("to_location", ""))
        player_id = str(last_turn.get("telemetry", {}).get("player_id", ""))
        if (
            player_id in engine.session.players
            and from_location
            and from_location != to_location == engine.session.current_location_id
            and not engine._location_clues_exhausted(
                node_id=engine.session.current_node_id,
                location_id=engine.session.current_location_id,
            )
        ):
            engine.session.stall_rounds[player_id] = 0
            engine.session.hint_trigger_count[player_id] = 0
    return str(payload.get("briefing", "")), restored_turns


def main() -> int:
    parser = argparse.ArgumentParser(description="Run an isolated AI-player blind test.")
    parser.add_argument("--module", required=True)
    parser.add_argument("--card", required=True)
    parser.add_argument("--player-id", default="blind_player")
    parser.add_argument("--max-turns", type=int, default=24)
    parser.add_argument("--seed", type=int, default=20260730)
    parser.add_argument("--run-name", required=True)
    parser.add_argument("--player-model", default="")
    parser.add_argument("--kp-model", default="")
    parser.add_argument("--out-dir", default="coc7_kp_bot/data/exports")
    parser.add_argument("--rule-kb", default="coc7_kp_bot/data/coc7_rulebook_kb.json")
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()

    endpoint = os.getenv("COC7_KP_AI_ENDPOINT", "").strip()
    model = os.getenv("COC7_KP_AI_MODEL", "").strip()
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not endpoint or not model:
        raise SystemExit("COC7_KP_AI_ENDPOINT and COC7_KP_AI_MODEL are required")

    kp_model = args.kp_model.strip() or model
    player_model = args.player_model.strip() or model
    narrator = OpenAICompatNarrator(endpoint=endpoint, model=kp_model, api_key=api_key, timeout_seconds=60)
    engine = CoC7GameEngine(narrator=narrator, dice=DiceRoller(seed=args.seed))
    out_dir = Path(args.out_dir)
    try:
        run_lock = _acquire_run_lock(out_dir / f".{args.run_name}.lock")
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from exc
    atexit.register(_release_run_lock, run_lock)
    checkpoint_path = out_dir / f"{args.run_name}.partial.json"
    if args.resume:
        if not checkpoint_path.exists():
            raise SystemExit(f"resume checkpoint does not exist: {checkpoint_path}")
        engine.load_module_from_file(args.module)
        briefing, turns = _resume_from_checkpoint(checkpoint_path, engine)
        if engine.session is None or args.player_id not in engine.session.players:
            raise SystemExit(f"resume checkpoint does not contain player: {args.player_id}")
        card = engine.session.players[args.player_id]
    else:
        engine.load_module_from_file(args.module)
        card = load_character_card(args.card, player_id=args.player_id)
        engine.add_player(card)
        briefing = engine.build_initial_briefing()
        turns = []
    kb_path = Path(args.rule_kb)
    if kb_path.exists():
        engine.set_rule_kb(RuleKnowledgeBase.from_json(kb_path.read_text(encoding="utf-8-sig")))

    player = BlindPlayerAgent(endpoint=endpoint, model=player_model, api_key=api_key, timeout_seconds=25)
    transcript: List[Dict[str, str]] = [{"role": "kp", "content": briefing}]
    for prior_turn in turns:
        transcript.extend(
            [
                {"role": "player", "content": str(prior_turn.get("action", ""))},
                {"role": "kp", "content": str(prior_turn.get("response", ""))},
            ]
        )
    profile = _public_profile(card)
    consecutive_player_failures = 0
    for prior_turn in reversed(turns):
        if not prior_turn.get("player_agent_fallback"):
            break
        consecutive_player_failures += 1

    run_status = "completed"
    stop_reason = "max_turns_reached"
    run_error = ""
    try:
        for turn_number in range(len(turns) + 1, max(1, args.max_turns) + 1):
            try:
                choice = player.choose_action(profile, transcript)
                is_fallback = bool(choice.get("fallback"))
                consecutive_player_failures = consecutive_player_failures + 1 if is_fallback else 0
                response = engine.process_action(args.player_id, str(choice["action"]))
            except KeyboardInterrupt:
                run_status = "interrupted"
                stop_reason = "keyboard_interrupt"
                run_error = "测试被人工中断。"
                print("aborted=keyboard_interrupt", flush=True)
                break
            except Exception as exc:
                run_status = "failed"
                stop_reason = "turn_exception"
                run_error = f"{type(exc).__name__}: {exc}"
                print(f"aborted=turn_exception error={run_error}", flush=True)
                break

            telemetry = engine.get_last_action_telemetry()
            turns.append(
                {
                    "turn": turn_number,
                    "reason": choice["reason"],
                    "action": choice["action"],
                    "response": response,
                    "telemetry": telemetry,
                    "player_agent_fallback": is_fallback,
                    "player_agent_error": player.last_error,
                    "player_agent_latency_ms": player.last_latency_ms,
                    "player_agent_attempts": player.last_attempts,
                    "player_input_audit": dict(player.last_input_audit),
                    "player_agent_raw_response": player.last_raw_response if is_fallback else "",
                }
            )
            transcript.extend(
                [
                    {"role": "player", "content": choice["action"]},
                    {"role": "kp", "content": response},
                ]
            )
            _write_checkpoint(out_dir, args.run_name, briefing, turns, engine)
            print(f"turn={turn_number} node={engine.session.current_node_id} location={engine.session.current_location_id}", flush=True)
            if consecutive_player_failures >= 3:
                stop_reason = "player_agent_failed_three_consecutive_turns"
                print("aborted=player_agent_failed_three_consecutive_turns", flush=True)
                break
            if not engine.module.story_nodes[engine.session.current_node_id].transitions:
                stop_reason = "terminal_node"
                break
            time.sleep(1.0)
    except KeyboardInterrupt:
        run_status = "interrupted"
        stop_reason = "keyboard_interrupt"
        run_error = "测试被人工中断。"
        print("aborted=keyboard_interrupt", flush=True)
    finally:
        # Leave a truthful checkpoint even when a provider or parser fails
        # between two normal turn checkpoints, so resume is diagnosable.
        _write_checkpoint(
            out_dir,
            args.run_name,
            briefing,
            turns,
            engine,
            status=run_status,
            error=run_error,
        )

    evaluation = _evaluate_run(engine, turns)
    evaluation["run_status"] = run_status
    evaluation["stop_reason"] = stop_reason
    if run_error:
        evaluation["run_error"] = run_error
    _write_outputs(out_dir, args.run_name, engine, briefing, turns, evaluation)
    print(json.dumps(evaluation, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
