from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Optional

from .ai_kp import narrator_from_environment
from .engine import CoC7GameEngine, EngineError
from .models import CharacterStatus, CoC7Attributes, InvestigatorCard
from .module_loader import lint_module, load_character_card, module_quality_report
from .rulebook_ingest import RuleKnowledgeBase, ingest_rulebook_text


class GroupChatCoC7Bot:
    def __init__(self, engine: Optional[CoC7GameEngine] = None) -> None:
        self.engine = engine or CoC7GameEngine(narrator=narrator_from_environment())
        self.rule_kb: Optional[RuleKnowledgeBase] = None

    def handle_message(self, raw: str) -> str:
        text = raw.strip()
        if not text:
            return "空消息。"

        try:
            if text.startswith("/help"):
                return self._help_text()
            if text.startswith("/module load "):
                path = text.removeprefix("/module load ").strip()
                module = self.engine.load_module_from_file(path)
                return f"已加载模组：{module.title} ({module.module_id})\n{self.engine.build_initial_briefing()}"
            if text.startswith("/module lint "):
                path = text.removeprefix("/module lint ").strip()
                warnings = lint_module(path)
                if not warnings:
                    return f"模组质检通过：{path}"
                return "模组质检发现问题：\n" + "\n".join([f"- {x}" for x in warnings[:20]])
            if text.startswith("/module quality "):
                path = text.removeprefix("/module quality ").strip()
                report = module_quality_report(path)
                lines = [f"【模组质量门禁】{'通过' if report['ok'] else '阻断'}"]
                lines.extend([f"- {key}: {value}" for key, value in report.get("metrics", {}).items()])
                lines.extend([f"- 错误: {item}" for item in report.get("errors", [])])
                lines.extend([f"- 警告: {item}" for item in report.get("warnings", [])[:20]])
                return "\n".join(lines)
            if text.startswith("/module info"):
                return self._module_info()
            if text.startswith("/briefing"):
                return self.engine.build_initial_briefing()
            if text.startswith("/doctor"):
                return self._doctor_report()
            if text.startswith("/player import "):
                return self._handle_player_import(text)
            if text.startswith("/player create "):
                return self._handle_player_create(text)
            if text.startswith("/player sheet "):
                player_id = text.removeprefix("/player sheet ").strip()
                return self._player_sheet(player_id)
            if text.startswith("/rule ingest "):
                return self._rule_ingest(text)
            if text.startswith("/rule query "):
                keyword = text.removeprefix("/rule query ").strip()
                return self._rule_query(keyword)
            if text.startswith("/rule topic "):
                tag = text.removeprefix("/rule topic ").strip()
                return self._rule_topic(tag)
            if text.startswith("/rule tags"):
                return self._rule_tags()
            if text.startswith("/rule save "):
                path = text.removeprefix("/rule save ").strip()
                return self._rule_save(path)
            if text.startswith("/rule load "):
                path = text.removeprefix("/rule load ").strip()
                return self._rule_load(path)
            if text.startswith("/save "):
                path = text.removeprefix("/save ").strip()
                self.engine.save_session(path)
                return f"会话已保存：{path}"
            if text.startswith("/load "):
                path = text.removeprefix("/load ").strip()
                self.engine.load_session(path)
                return f"会话已加载：{path}"
            if text.startswith("/gm node "):
                node_id = text.removeprefix("/gm node ").strip()
                self.engine.gm_force_node(node_id)
                return f"GM 已强制切换节点：{node_id}"
            if text.startswith("/gm flag "):
                body = text.removeprefix("/gm flag ").strip()
                if " " in body:
                    flag, toggle = body.split(" ", 1)
                    enabled = toggle.strip().lower() not in {"off", "0", "false", "disable"}
                else:
                    flag, enabled = body, True
                self.engine.gm_set_flag(flag, enabled=enabled)
                return f"GM 已设置 flag：{flag} => {enabled}"
            if text.startswith("/gm npc "):
                body = text.removeprefix("/gm npc ").strip()
                npc_id, status = body.split(" ", 1)
                self.engine.gm_set_npc_status(npc_id, status)
                return f"GM 已更新 NPC 状态：{npc_id} => {status}"
            if text.startswith("/gm note "):
                note = text.removeprefix("/gm note ").strip()
                self.engine.gm_note(note)
                return "GM 注记已记录。"
            if text.startswith("/gm doom "):
                value = int(text.removeprefix("/gm doom ").strip())
                self.engine.gm_set_doom(value)
                return f"GM 已设置灾厄时钟：{value}"
            if text.startswith("/hint "):
                mode = text.removeprefix("/hint ").strip().lower()
                if mode in {"on", "1", "true", "enable"}:
                    self.engine.set_hint_enabled(True)
                    return "提示系统已开启。"
                if mode in {"off", "0", "false", "disable"}:
                    self.engine.set_hint_enabled(False)
                    return "提示系统已关闭。"
                return "用法：/hint <on|off>"
            if text.startswith("/hint"):
                enabled = self.engine.get_hint_enabled()
                return f"提示系统：{'开启' if enabled else '关闭'}"
            if text.startswith("/failforward "):
                mode = text.removeprefix("/failforward ").strip().lower()
                if mode in {"on", "1", "true", "enable"}:
                    self.engine.set_fail_forward_enabled(True)
                    return "保底推进已开启。"
                if mode in {"off", "0", "false", "disable"}:
                    self.engine.set_fail_forward_enabled(False)
                    return "保底推进已关闭。"
                return "用法：/failforward <on|off>"
            if text.startswith("/report "):
                body = text.removeprefix("/report ").strip()
                parts = body.split(" ", 1)
                if len(parts) != 2:
                    return "用法：/report <json|markdown> <output_path>"
                fmt, path = parts
                self.engine.export_session_report(path, fmt=fmt)
                return f"结构化战报已导出：{path}"
            if text.startswith("/nextday"):
                return self.engine.next_day()
            if text.startswith("/day"):
                state = self.engine.get_state_snapshot()
                return f"当前天数：第{state['day_count']}天"
            if text.startswith("/risk "):
                player_id = text.removeprefix("/risk ").strip()
                return self.engine.build_risk_report(player_id)
            if text.startswith("/growth marks "):
                player_id = text.removeprefix("/growth marks ").strip()
                marks = self.engine.get_growth_marks(player_id)
                return f"成长标记[{player_id}]：{marks}"
            if text.startswith("/growth "):
                player_id = text.removeprefix("/growth ").strip()
                return self.engine.run_skill_improvement(player_id)
            if text.startswith("/doom"):
                state = self.engine.get_state_snapshot()
                if not state.get("doom_enabled", False):
                    return "当前模组未启用灾厄时钟。"
                return f"灾厄时钟：{state['doom_clock']}/{state['doom_max']}"
            if text.startswith("/action "):
                payload = text.removeprefix("/action ").strip()
                player_id, action = self._split_action_payload(payload)
                return self.engine.process_action(player_id, action)
            if text.startswith("/state"):
                return json.dumps(self.engine.get_state_snapshot(), ensure_ascii=False, indent=2)
        except EngineError as exc:
            return f"引擎错误: {exc}"
        except Exception as exc:
            return f"命令执行失败: {exc}"

        return "未知命令，输入 /help 查看。"

    def _module_info(self) -> str:
        if self.engine.module is None or self.engine.session is None:
            return "尚未加载模组。"
        module = self.engine.module
        session = self.engine.session
        node = module.story_nodes[session.current_node_id]
        return (
            f"模组：{module.title}\n"
            f"当前节点：{node.node_id} - {node.title}\n"
            f"当前位置：{session.current_location_id}\n"
            f"玩家数：{len(session.players)}"
        )

    def _doctor_report(self) -> str:
        if self.engine.module is None or self.engine.session is None:
            return "【Doctor】未加载模组。请先执行 /module load <path>。"
        state = self.engine.get_state_snapshot()
        doom_line = (
            f"\n- Doom: {state['doom_clock']}/{state['doom_max']}"
            if state.get("doom_enabled", False)
            else ""
        )
        return (
            "【Doctor】运行诊断\n"
            f"- 模组: {state['module_title']} ({state['module_id']})\n"
            f"- 模组路径: {state['module_path']}\n"
            f"- 节点: {state['current_node_id']} @ {state['current_location_id']}\n"
            f"- 天数: 第{state['day_count']}天\n"
            f"- 回合: {state['turn']}\n"
            f"- 玩家数: {len(state['players'])}\n"
            f"- NPC数: {len(state['npcs'])}\n"
            f"- 线索数: {len(state['discovered_clues'])}\n"
            f"- 规则分块: {state['rule_chunks']}"
            f"{doom_line}"
        )

    def _handle_player_import(self, text: str) -> str:
        body = text.removeprefix("/player import ").strip()
        player_id, file_path = body.split(" ", 1)
        card = load_character_card(file_path.strip(), player_id=player_id)
        self.engine.add_player(card)
        return f"已导入角色卡：{card.investigator_name} ({player_id})"

    def _handle_player_create(self, text: str) -> str:
        body = text.removeprefix("/player create ").strip()
        player_id, name = body.split(" ", 1)

        status = CharacterStatus(hp=12, mp=10, san=55, luck=50, location_id="unknown")
        attrs = CoC7Attributes(str_=55, con=50, dex=55, app=45, pow=50, siz=60, int_=65, edu=60)
        card = InvestigatorCard(
            player_id=player_id,
            investigator_name=name.strip(),
            occupation="调查员",
            age=25,
            attributes=attrs,
            skills={"侦查": 50, "聆听": 45, "说服": 40, "潜行": 35, "图书馆使用": 40},
            status=status,
            inventory=["手电筒", "记事本"],
        )
        self.engine.add_player(card)
        return f"已创建角色：{card.investigator_name} ({player_id})"

    def _player_sheet(self, player_id: str) -> str:
        if self.engine.session is None:
            return "尚未加载模组。"
        card = self.engine.session.players.get(player_id)
        if not card:
            return f"未找到玩家：{player_id}"
        return json.dumps(asdict(card), ensure_ascii=False, indent=2)

    def _split_action_payload(self, payload: str) -> tuple[str, str]:
        if " " not in payload:
            raise ValueError("/action 格式: /action <player_id> <行动文本>")
        player_id, action = payload.split(" ", 1)
        if not action.strip():
            raise ValueError("行动文本不能为空")
        return player_id, action.strip()

    def _rule_ingest(self, text: str) -> str:
        path = text.removeprefix("/rule ingest ").strip()
        kb = ingest_rulebook_text(path)
        self.rule_kb = kb
        self.engine.set_rule_kb(kb)
        return f"规则书已导入：{kb.source_path}，共 {len(kb.chunks)} 个规则分块。"

    def _rule_query(self, keyword: str) -> str:
        if self.rule_kb is None:
            return "尚未导入规则书，请先执行 /rule ingest <path>。"
        hits = self.rule_kb.search(keyword, limit=5)
        if not hits:
            return f"未找到关键词：{keyword}"
        lines = [f"规则检索：{keyword}"]
        for chunk in hits:
            preview = chunk.content[:120].replace("\n", " ")
            lines.append(f"- {chunk.chunk_id} | {chunk.title} | tags={chunk.tags} | {preview}")
        return "\n".join(lines)

    def _rule_topic(self, tag: str) -> str:
        if self.rule_kb is None:
            return "尚未导入规则书，请先执行 /rule ingest <path>。"
        hits = self.rule_kb.search_by_tag(tag, limit=12)
        if not hits:
            return f"未找到标签：{tag}"
        lines = [f"规则标签检索：{tag}"]
        for chunk in hits:
            preview = chunk.content[:90].replace("\n", " ")
            lines.append(f"- {chunk.chunk_id} | {chunk.title} | {preview}")
        return "\n".join(lines)

    def _rule_tags(self) -> str:
        if self.rule_kb is None:
            return "尚未导入规则书，请先执行 /rule ingest <path>。"
        stats = self.rule_kb.tag_stats()
        if not stats:
            return "当前规则知识库没有可用标签。"
        ordered = sorted(stats.items(), key=lambda x: x[1], reverse=True)
        return "规则标签统计：\n" + "\n".join([f"- {k}: {v}" for k, v in ordered])

    def _rule_save(self, path: str) -> str:
        if self.rule_kb is None:
            return "尚未导入规则书，无法保存。"
        p = Path(path)
        p.write_text(self.rule_kb.to_json(), encoding="utf-8")
        return f"规则知识库已保存：{p}"

    def _rule_load(self, path: str) -> str:
        p = Path(path)
        if not p.exists():
            return f"文件不存在：{p}"
        self.rule_kb = RuleKnowledgeBase.from_json(p.read_text(encoding="utf-8"))
        self.engine.set_rule_kb(self.rule_kb)
        return f"规则知识库已加载：{p}，分块数 {len(self.rule_kb.chunks)}"

    def _help_text(self) -> str:
        return (
            "可用命令：\n"
            "/doctor\n"
            "/module load <module_json_path>\n"
            "/module lint <module_json_path>\n"
            "/module quality <module_json_path>\n"
            "/module info\n"
            "/briefing\n"
            "/player create <player_id> <name>\n"
            "/player import <player_id> <card_json_path>\n"
            "/player sheet <player_id>\n"
            "/rule ingest <rulebook_txt_path>\n"
            "/rule query <keyword>\n"
            "/rule tags\n"
            "/rule topic <tag>\n"
            "/rule save <kb_json_path>\n"
            "/rule load <kb_json_path>\n"
            "/save <session_json_path>\n"
            "/load <session_json_path>\n"
            "/gm node <node_id>\n"
            "/gm flag <flag> [on|off]\n"
            "/gm npc <npc_id> <status>\n"
            "/gm note <text>\n"
            "/gm doom <value>  # 仅限启用灾厄时钟的定制模组\n"
            "/hint [on|off]\n"
            "/failforward <on|off>\n"
            "/day\n"
            "/nextday\n"
            "/risk <player_id>\n"
            "/growth marks <player_id>\n"
            "/growth <player_id>\n"
            "/doom  # 仅限启用灾厄时钟的定制模组\n"
            "/report <json|markdown> <output_path>\n"
            "/action <player_id> <行动文本>\n"
            "/state"
        )


def run_cli() -> None:
    bot = GroupChatCoC7Bot()
    print("CoC7 Group Chat Bot CLI 已启动。输入 /help 查看命令，输入 /exit 退出。")
    while True:
        line = input("> ").strip()
        if line in {"/exit", "exit", "quit"}:
            break
        print(bot.handle_message(line))


if __name__ == "__main__":
    run_cli()
