from __future__ import annotations

import argparse
import json
import mimetypes
import re
import threading
import time
from copy import deepcopy
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from .chatbot import GroupChatCoC7Bot
from .engine import EngineError
from .module_loader import module_quality_report
from .ai_kp import OpenAICompatNarrator, RuleBasedNarrator
from .rulebook_ingest import RuleKnowledgeBase


class WebUIBackend:
    def __init__(self, bot: Optional[GroupChatCoC7Bot] = None, root_dir: Optional[Path] = None) -> None:
        self.bot = bot or GroupChatCoC7Bot()
        self.root_dir = root_dir or Path(__file__).resolve().parent
        self.static_dir = self.root_dir / "webui"
        self.upload_dir = self.root_dir / "data" / "uploads"
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        self.monitor_log_path = self.root_dir / "data" / "runtime_monitor.jsonl"
        self.runtime_config_path = self.root_dir / "data" / "runtime_config.json"

        self._lock = threading.RLock()
        self._command_log: List[Dict[str, Any]] = []
        self._max_log = 300
        self._load_default_rule_kb()
        self._load_saved_runtime_config()

    def _load_saved_runtime_config(self) -> None:
        if not self.runtime_config_path.exists():
            return
        try:
            payload = json.loads(self.runtime_config_path.read_text(encoding="utf-8-sig"))
            if not isinstance(payload, dict):
                return
            if bool(payload.get("ai_enabled")):
                endpoint = str(payload.get("ai_endpoint", "")).strip()
                model = str(payload.get("ai_model", "")).strip()
                api_key = str(payload.get("ai_api_key", "")).strip()
                if endpoint and model:
                    self.bot.engine.narrator = OpenAICompatNarrator(
                        endpoint=endpoint,
                        model=model,
                        api_key=api_key or None,
                    )
        except Exception:
            return

    def _save_runtime_config(self) -> None:
        narrator = self.bot.engine.narrator
        payload: Dict[str, Any] = {"ai_enabled": isinstance(narrator, OpenAICompatNarrator)}
        if isinstance(narrator, OpenAICompatNarrator):
            payload.update(
                {
                    "ai_endpoint": narrator.endpoint,
                    "ai_model": narrator.model,
                    "ai_api_key": narrator.api_key,
                }
            )
        self.runtime_config_path.parent.mkdir(parents=True, exist_ok=True)
        self.runtime_config_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _load_default_rule_kb(self) -> None:
        path = self.root_dir / "data" / "coc7_rulebook_kb.json"
        if not path.exists() or self.bot.engine.rule_kb is not None:
            return
        try:
            kb = RuleKnowledgeBase.from_json(path.read_text(encoding="utf-8-sig"))
            self.bot.rule_kb = kb
            self.bot.engine.set_rule_kb(kb)
        except Exception:
            # The console can still run without an optional local rule index.
            return

    def get_state_payload(self) -> Dict[str, Any]:
        with self._lock:
            monitor_events = self._read_monitor_events()
            return {
                "ok": True,
                "state": self._safe_snapshot(),
                "log_tail": self._command_log[-80:],
                "monitor_tail": monitor_events,
                "samples": self._list_samples(),
                "defaults": self._defaults(),
                "server_time": int(time.time()),
            }

    def get_config_payload(self) -> Dict[str, Any]:
        with self._lock:
            narrator = self.bot.engine.narrator
            is_ai = isinstance(narrator, OpenAICompatNarrator)
            session = self._safe_snapshot()
            return {
                "ok": True,
                "runtime": {
                    "engine_ready": session["ready"],
                    "hint_enabled": bool(session.get("hint_enabled", True)),
                    "fail_forward_enabled": bool(session.get("fail_forward_enabled", True)),
                    "ai_enabled": is_ai,
                    "ai_endpoint": narrator.endpoint if is_ai else "",
                    "ai_model": narrator.model if is_ai else "",
                    "ai_key_configured": bool(narrator.api_key) if is_ai else False,
                    "rule_chunks": int(session.get("rule_chunks", 0)),
                },
            }

    def update_runtime_config(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            engine = self.bot.engine
            try:
                ai_enabled = payload.get("ai_enabled")
                if ai_enabled is not None:
                    if bool(ai_enabled):
                        endpoint = str(payload.get("ai_endpoint", "")).strip()
                        model = str(payload.get("ai_model", "")).strip()
                        api_key = str(payload.get("ai_api_key", "")).strip()
                        current = engine.narrator
                        if not endpoint and isinstance(current, OpenAICompatNarrator):
                            endpoint = current.endpoint
                        if not model and isinstance(current, OpenAICompatNarrator):
                            model = current.model
                        if not api_key and isinstance(current, OpenAICompatNarrator):
                            api_key = current.api_key
                        if not endpoint or not model:
                            return {"ok": False, "error": "启用 AI KP 需要填写兼容接口地址和模型名称。"}
                        engine.narrator = OpenAICompatNarrator(endpoint=endpoint, model=model, api_key=api_key or None)
                    else:
                        engine.narrator = RuleBasedNarrator()

                if engine.session is not None:
                    if "hint_enabled" in payload:
                        engine.set_hint_enabled(bool(payload["hint_enabled"]))
                    if "fail_forward_enabled" in payload:
                        engine.set_fail_forward_enabled(bool(payload["fail_forward_enabled"]))
                elif "hint_enabled" in payload or "fail_forward_enabled" in payload:
                    return {"ok": False, "error": "请先加载模组，再配置会话推进开关。"}

                if bool(payload.get("remember_ai_config")):
                    self._save_runtime_config()

                self._append_log(kind="runtime_config", title="调试配置已更新", content=json.dumps(self.get_config_payload()["runtime"], ensure_ascii=False))
                return {"ok": True, "runtime": self.get_config_payload()["runtime"], "state": self._safe_snapshot()}
            except Exception as exc:
                return {"ok": False, "error": f"配置更新失败: {exc}"}

    def load_builtin_module(self, module_name: str = "mad_art") -> Dict[str, Any]:
        samples = {
            "mad_art": self.root_dir / "samples" / "mad_art_1922_module.json",
            "haunted_manor": self.root_dir / "samples" / "haunted_manor_module.json",
        }
        target = samples.get(str(module_name).strip())
        if target is None or not target.exists():
            return {"ok": False, "error": "内置模组不可用。", "state": self._safe_snapshot()}
        quality = module_quality_report(target)
        if not quality["ok"]:
            return {
                "ok": False,
                "error": "内置模组未通过质量检查。",
                "quality": quality,
                "state": self._safe_snapshot(),
            }
        with self._lock:
            response = self.bot.handle_message(f"/module load {target}")
            ok = "已加载模组" in response
            self._append_log(kind="quick_start", title="加载内置模组", content=response)
            return {"ok": ok, "response": response, "quality": quality, "state": self._safe_snapshot()}

    def create_player_from_form(self, player_id: str, investigator_name: str) -> Dict[str, Any]:
        pid = str(player_id).strip()
        name = str(investigator_name).strip()
        if not pid or not name:
            return {"ok": False, "error": "请填写玩家编号和角色姓名。", "state": self._safe_snapshot()}
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", pid):
            return {"ok": False, "error": "玩家编号只能使用字母、数字、下划线或短横线。", "state": self._safe_snapshot()}
        if self.bot.engine.session is None:
            return {"ok": False, "error": "请先加载模组。", "state": self._safe_snapshot()}
        return self.execute_command(f"/player create {pid} {name}")

    def execute_player_action(self, player_id: str, action_text: str, skill: str = "") -> Dict[str, Any]:
        pid = str(player_id).strip()
        action = str(action_text).strip()
        requested_skill = str(skill).strip()
        session = self.bot.engine.session
        if session is None:
            return {"ok": False, "error": "请先加载模组。", "state": self._safe_snapshot()}
        player = session.players.get(pid)
        if player is None:
            return {"ok": False, "error": "请先创建或导入角色卡。", "state": self._safe_snapshot()}
        if not action:
            return {"ok": False, "error": "请写下角色要做的行动。", "state": self._safe_snapshot()}
        if requested_skill:
            if requested_skill not in player.skills:
                return {"ok": False, "error": "所选技能不在该角色卡中。", "state": self._safe_snapshot()}
            action = f"{action} [技能:{requested_skill}]"
        return self.execute_command(f"/action {pid} {action}")

    def run_diagnostics(self) -> Dict[str, Any]:
        with self._lock:
            state = self._safe_snapshot()
            checks: List[Dict[str, Any]] = []
            checks.append({"name": "引擎会话", "status": "ok" if state["ready"] else "error", "detail": "会话已就绪" if state["ready"] else "尚未加载模组"})
            checks.append({"name": "规则知识库", "status": "ok" if state.get("rule_chunks", 0) else "warn", "detail": f"规则分块: {state.get('rule_chunks', 0)}"})
            if state["ready"]:
                quality = module_quality_report(str(state.get("module_path", "")))
                checks.append({
                    "name": "当前模组质量",
                    "status": "ok" if quality["ok"] else "error",
                    "detail": "; ".join(quality["errors"] or quality["warnings"][:2] or ["质量门禁通过"]),
                    "quality": quality,
                })
                checks.append({"name": "玩家绑定", "status": "ok" if state.get("players") else "warn", "detail": f"已绑定角色: {len(state.get('players', {}))}"})
                checks.append({"name": "推进治理", "status": "ok", "detail": f"提示={'开' if state.get('hint_enabled') else '关'}，保底={'开' if state.get('fail_forward_enabled') else '关'}"})
            narrator = self.bot.engine.narrator
            checks.append({"name": "KP 叙事", "status": "ok", "detail": "AI 兼容接口" if isinstance(narrator, OpenAICompatNarrator) else "本地规则叙事"})
            healthy = all(item["status"] != "error" for item in checks)
            # A failed health check is still a successful diagnostics request.
            result = {"ok": True, "healthy": healthy, "checks": checks, "state": state, "runtime": self.get_config_payload()["runtime"]}
            self._append_log(kind="diagnostic", title="运行诊断", content=json.dumps(checks, ensure_ascii=False))
            return result

    def execute_command(self, command: str) -> Dict[str, Any]:
        cmd = command.strip()
        if not cmd:
            return {"ok": False, "error": "命令不能为空"}

        with self._lock:
            started = time.perf_counter()
            response = self.bot.handle_message(cmd)
            latency_ms = round((time.perf_counter() - started) * 1000, 1)
            ok = not (
                response.startswith("引擎错误")
                or response.startswith("命令执行失败")
                or response.startswith("未知命令")
            )
            self._append_log(kind="command", title=cmd, content=response, metadata={"latency_ms": latency_ms})
            if cmd.startswith("/action "):
                telemetry = self.bot.engine.get_last_action_telemetry()
                telemetry["latency_ms"] = latency_ms
                self._append_log(
                    kind="engine_telemetry",
                    title="GM internal trace",
                    content=json.dumps(telemetry, ensure_ascii=False),
                )
            return {"ok": ok, "response": response, "state": self._safe_snapshot()}

    def _read_monitor_events(self) -> List[Dict[str, Any]]:
        """Read QQ bridge events from the shared append-only diagnostic stream."""
        if not self.monitor_log_path.exists():
            return []
        try:
            lines = self.monitor_log_path.read_text(encoding="utf-8-sig").splitlines()[-80:]
            events: List[Dict[str, Any]] = []
            for line in lines:
                try:
                    item = json.loads(line)
                    if isinstance(item, dict):
                        events.append(item)
                except json.JSONDecodeError:
                    continue
            return events
        except OSError:
            return []

    def import_module_json(self, filename: str, content: str) -> Dict[str, Any]:
        try:
            json.loads(content)
        except Exception as exc:
            return {"ok": False, "error": f"模组 JSON 解析失败: {exc}"}

        target = self._write_upload(subdir="modules", filename=filename, content=content)
        quality = module_quality_report(target)
        if not quality["ok"]:
            message = "模组质量门禁阻断加载：\n" + "\n".join(f"- {item}" for item in quality["errors"])
            self._append_log(kind="upload_module_rejected", title=str(target), content=message)
            return {"ok": False, "path": str(target), "quality": quality, "error": message, "state": self._safe_snapshot()}
        lint_cmd = f"/module lint {target}"
        load_cmd = f"/module load {target}"

        with self._lock:
            lint_result = self.bot.handle_message(lint_cmd)
            load_result = self.bot.handle_message(load_cmd)
            ok = "已加载模组" in load_result
            merged = f"{lint_result}\n{load_result}"
            self._append_log(kind="upload_module", title=str(target), content=merged)
            return {
                "ok": ok,
                "path": str(target),
                "quality": quality,
                "lint": lint_result,
                "load": load_result,
                "state": self._safe_snapshot(),
            }

    def import_plot_json(self, filename: str, content: str, merge_mode: str = "append") -> Dict[str, Any]:
        """Merge an additive plot package into the loaded module without resetting the session."""
        with self._lock:
            engine = self.bot.engine
            if engine.module is None or engine.session is None or not engine.module_path:
                return {"ok": False, "error": "请先加载模组，再导入情节包。", "state": self._safe_snapshot()}

            try:
                package = json.loads(content)
            except Exception as exc:
                return {"ok": False, "error": f"情节包 JSON 解析失败: {exc}", "state": self._safe_snapshot()}

            if not isinstance(package, dict):
                return {"ok": False, "error": "情节包必须是 JSON 对象。", "state": self._safe_snapshot()}
            if merge_mode not in {"append", "replace"}:
                return {"ok": False, "error": "未知合并策略。", "state": self._safe_snapshot()}

            sections = {
                "locations": "location_id",
                "story_nodes": "node_id",
                "npcs": "npc_id",
                "clues": "clue_id",
            }
            if not any(package.get(name) for name in sections):
                return {"ok": False, "error": "情节包至少需要包含 locations、story_nodes、npcs 或 clues 之一。", "state": self._safe_snapshot()}

            try:
                base_path = Path(engine.module_path)
                base = json.loads(base_path.read_text(encoding="utf-8-sig"))
                merged = deepcopy(base)
                changes: Dict[str, int] = {}

                for section, id_key in sections.items():
                    incoming = package.get(section, [])
                    if incoming is None:
                        continue
                    if not isinstance(incoming, list):
                        raise ValueError(f"{section} 必须是数组")
                    existing = list(merged.get(section, []))
                    index = {str(item.get(id_key, "")): position for position, item in enumerate(existing)}
                    seen: set[str] = set()
                    count = 0
                    for item in incoming:
                        if not isinstance(item, dict) or not str(item.get(id_key, "")).strip():
                            raise ValueError(f"{section} 中每一项都需要 {id_key}")
                        item_id = str(item[id_key]).strip()
                        if item_id in seen:
                            raise ValueError(f"情节包内 {section} 存在重复 ID: {item_id}")
                        seen.add(item_id)
                        if item_id in index:
                            if merge_mode != "replace":
                                raise ValueError(f"{section} ID 已存在: {item_id}。请改用覆盖策略或更换 ID。")
                            existing[index[item_id]] = item
                        else:
                            existing.append(item)
                            index[item_id] = len(existing) - 1
                        count += 1
                    merged[section] = existing
                    changes[section] = count

                for section in ("world_boundaries", "global_rules"):
                    incoming_rules = package.get(section, [])
                    if incoming_rules is None:
                        continue
                    if not isinstance(incoming_rules, list) or not all(isinstance(item, str) for item in incoming_rules):
                        raise ValueError(f"{section} 必须是字符串数组")
                    merged[section] = list(dict.fromkeys([*merged.get(section, []), *incoming_rules]))
                    changes[section] = len(incoming_rules)
            except Exception as exc:
                return {"ok": False, "error": f"情节包校验失败: {exc}", "state": self._safe_snapshot()}

            target = self._write_upload(
                subdir="plots",
                filename=filename,
                content=json.dumps(merged, ensure_ascii=False, indent=2),
            )
            quality = module_quality_report(target)
            if not quality["ok"]:
                message = "情节包质量门禁阻断加载：\n" + "\n".join(f"- {item}" for item in quality["errors"])
                self._append_log(kind="upload_plot_rejected", title=str(target), content=message)
                return {"ok": False, "path": str(target), "quality": quality, "error": message, "state": self._safe_snapshot()}

            old_session = engine.session
            old_npcs = deepcopy(old_session.npcs)
            old_players = deepcopy(old_session.players)
            old_history = deepcopy(old_session.history)
            old_node_id = old_session.current_node_id
            old_location_id = old_session.current_location_id
            old_fields = {
                "turn": old_session.turn,
                "day_count": old_session.day_count,
                "hint_enabled": old_session.hint_enabled,
                "fail_forward_enabled": old_session.fail_forward_enabled,
                "flags": deepcopy(old_session.flags),
                "discovered_clues": deepcopy(old_session.discovered_clues),
                "gm_notes": deepcopy(old_session.gm_notes),
                "skill_growth_marks": deepcopy(old_session.skill_growth_marks),
                "san_loss_today": deepcopy(old_session.san_loss_today),
                "san_day_start": deepcopy(old_session.san_day_start),
                "stall_rounds": deepcopy(old_session.stall_rounds),
                "same_location_rounds": deepcopy(old_session.same_location_rounds),
                "last_location_by_player": deepcopy(old_session.last_location_by_player),
                "last_failed_skill": deepcopy(old_session.last_failed_skill),
                "same_skill_fail_streak": deepcopy(old_session.same_skill_fail_streak),
                "hint_trigger_count": deepcopy(old_session.hint_trigger_count),
            }

            engine.load_module_from_file(str(target))
            assert engine.module is not None and engine.session is not None
            session = engine.session
            for field, value in old_fields.items():
                setattr(session, field, value)
            if engine.is_doom_clock_enabled():
                session.doom_clock = min(old_session.doom_clock, session.doom_max)
                session.doom_delta_window = deepcopy(old_session.doom_delta_window)
            session.current_node_id = old_node_id if old_node_id in engine.module.story_nodes else engine.module.start_node_id
            session.current_location_id = old_location_id if old_location_id in engine.module.locations else engine.module.story_nodes[session.current_node_id].location_id
            session.players = old_players
            for player in session.players.values():
                if player.status.location_id not in engine.module.locations:
                    player.status.location_id = session.current_location_id
            session.history = old_history
            for npc_id, npc in old_npcs.items():
                if npc_id in engine.module.npcs and npc.location_id in engine.module.locations:
                    session.npcs[npc_id] = npc

            message = f"情节包已{('覆盖合并' if merge_mode == 'replace' else '追加合并')}：" + ", ".join(
                f"{name}+{count}" for name, count in changes.items() if count
            )
            self._append_log(kind="upload_plot", title=str(target), content=message)
            return {
                "ok": True,
                "path": str(target),
                "quality": quality,
                "response": message,
                "changes": changes,
                "state": self._safe_snapshot(),
            }

    def import_character_json(self, player_id: str, filename: str, content: str) -> Dict[str, Any]:
        pid = player_id.strip()
        if not pid:
            return {"ok": False, "error": "player_id 不能为空"}

        try:
            json.loads(content)
        except Exception as exc:
            return {"ok": False, "error": f"角色卡 JSON 解析失败: {exc}"}

        target = self._write_upload(subdir="cards", filename=filename, content=content)
        cmd = f"/player import {pid} {target}"
        with self._lock:
            result = self.bot.handle_message(cmd)
            ok = "已导入角色卡" in result
            self._append_log(kind="upload_card", title=f"{pid} <- {target}", content=result)
            return {"ok": ok, "path": str(target), "response": result, "state": self._safe_snapshot()}

    def import_rule_kb_json(self, filename: str, content: str) -> Dict[str, Any]:
        try:
            kb = RuleKnowledgeBase.from_json(content)
        except Exception as exc:
            return {"ok": False, "error": f"规则知识库 JSON 解析失败: {exc}"}

        target = self._write_upload(subdir="rule_kb", filename=filename, content=content)
        with self._lock:
            self.bot.rule_kb = kb
            self.bot.engine.set_rule_kb(kb)
            message = f"规则知识库已加载：{target}，分块数 {len(kb.chunks)}"
            self._append_log(kind="upload_rulekb", title=str(target), content=message)
            return {"ok": True, "path": str(target), "response": message, "state": self._safe_snapshot()}

    def _append_log(self, kind: str, title: str, content: str, metadata: Optional[Dict[str, Any]] = None) -> None:
        entry: Dict[str, Any] = {
            "ts": int(time.time()),
            "kind": kind,
            "title": title,
            "content": content,
        }
        if metadata:
            entry.update(metadata)
        self._command_log.append(entry)
        if len(self._command_log) > self._max_log:
            self._command_log = self._command_log[-self._max_log :]

    def _safe_snapshot(self) -> Dict[str, Any]:
        try:
            state = self.bot.engine.get_state_snapshot()
            state["ready"] = True
            return state
        except EngineError:
            return {
                "ready": False,
                "module_title": "",
                "module_id": "",
                "node_title": "",
                "node_summary": "",
                "turn": 0,
                "day_count": 0,
                "doom_clock": 0,
                "doom_max": 0,
                "doom_enabled": False,
                "players": {},
                "npcs": {},
                "discovered_clues": [],
                "flags": [],
                "hint_enabled": True,
                "fail_forward_enabled": True,
                "current_node_id": "",
                "current_location_id": "",
                "rule_chunks": 0,
            }

    def _defaults(self) -> Dict[str, str]:
        return {
            "session_path": str(self.root_dir / "data" / "webui_session.json"),
            "rule_kb_path": str(self.root_dir / "data" / "coc7_rulebook_kb.json"),
            "report_path": str(self.root_dir / "data" / "webui_report.json"),
        }

    def _list_samples(self) -> Dict[str, List[str]]:
        sample_dir = self.root_dir / "samples"
        modules = sorted([str(p) for p in sample_dir.glob("*module*.json")])
        cards = sorted([str(p) for p in sample_dir.glob("*investigator*.json")])
        return {"modules": modules, "cards": cards}

    def _write_upload(self, subdir: str, filename: str, content: str) -> Path:
        d = self.upload_dir / subdir
        d.mkdir(parents=True, exist_ok=True)

        base = Path(filename).name.strip() or "upload.json"
        # Keep CJK letters, digits, `_-.`.
        base = re.sub(r"[^\w\-\.\u4e00-\u9fff]+", "_", base)
        if not base.lower().endswith(".json"):
            base = f"{base}.json"
        ts = time.strftime("%Y%m%d_%H%M%S")
        target = d / f"{ts}_{base}"
        target.write_text(content, encoding="utf-8")
        return target


def _build_handler(backend: WebUIBackend):
    class Handler(BaseHTTPRequestHandler):
        def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _send_text(self, status: int, text: str) -> None:
            raw = text.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> Dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            if not raw:
                return {}
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/api/state":
                self._send_json(HTTPStatus.OK, backend.get_state_payload())
                return

            if path == "/api/config":
                self._send_json(HTTPStatus.OK, backend.get_config_payload())
                return

            if path == "/api/health":
                self._send_json(HTTPStatus.OK, {"ok": True, "ts": int(time.time())})
                return

            self._serve_static(path)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                payload = self._read_json_body()
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"请求体不是合法JSON: {exc}"})
                return

            if path == "/api/command":
                cmd = str(payload.get("command", ""))
                self._send_json(HTTPStatus.OK, backend.execute_command(cmd))
                return

            if path == "/api/config":
                self._send_json(HTTPStatus.OK, backend.update_runtime_config(payload))
                return

            if path == "/api/builtin/module":
                module_name = str(payload.get("module_name", "mad_art"))
                self._send_json(HTTPStatus.OK, backend.load_builtin_module(module_name))
                return

            if path == "/api/player/create":
                self._send_json(
                    HTTPStatus.OK,
                    backend.create_player_from_form(
                        player_id=str(payload.get("player_id", "")),
                        investigator_name=str(payload.get("investigator_name", "")),
                    ),
                )
                return

            if path == "/api/action":
                self._send_json(
                    HTTPStatus.OK,
                    backend.execute_player_action(
                        player_id=str(payload.get("player_id", "")),
                        action_text=str(payload.get("action_text", "")),
                        skill=str(payload.get("skill", "")),
                    ),
                )
                return

            if path == "/api/debug/diagnose":
                self._send_json(HTTPStatus.OK, backend.run_diagnostics())
                return

            if path == "/api/module/import":
                filename = str(payload.get("filename", "module.json"))
                content = str(payload.get("content", ""))
                self._send_json(HTTPStatus.OK, backend.import_module_json(filename=filename, content=content))
                return

            if path == "/api/plot/import":
                filename = str(payload.get("filename", "plot_package.json"))
                content = str(payload.get("content", ""))
                merge_mode = str(payload.get("merge_mode", "append"))
                self._send_json(HTTPStatus.OK, backend.import_plot_json(filename=filename, content=content, merge_mode=merge_mode))
                return

            if path == "/api/card/import":
                player_id = str(payload.get("player_id", ""))
                filename = str(payload.get("filename", "card.json"))
                content = str(payload.get("content", ""))
                self._send_json(
                    HTTPStatus.OK,
                    backend.import_character_json(player_id=player_id, filename=filename, content=content),
                )
                return

            if path == "/api/rulekb/import":
                filename = str(payload.get("filename", "rule_kb.json"))
                content = str(payload.get("content", ""))
                self._send_json(HTTPStatus.OK, backend.import_rule_kb_json(filename=filename, content=content))
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"未知API: {path}"})

        def _serve_static(self, route_path: str) -> None:
            relative = route_path.lstrip("/")
            if route_path in {"", "/"}:
                relative = "index.html"
            if not relative:
                relative = "index.html"

            target = (backend.static_dir / relative).resolve()
            static_root = backend.static_dir.resolve()

            if not str(target).startswith(str(static_root)) or not target.exists() or not target.is_file():
                self._send_text(HTTPStatus.NOT_FOUND, "not found")
                return

            content = target.read_bytes()
            ctype, _ = mimetypes.guess_type(str(target))
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", f"{ctype or 'application/octet-stream'}")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, format: str, *args: Any) -> None:
            # Keep server output clean.
            return

    return Handler


def run_webui(host: str = "127.0.0.1", port: int = 8765) -> None:
    backend = WebUIBackend()
    handler = _build_handler(backend)
    httpd = ThreadingHTTPServer((host, port), handler)
    print(f"CoC7 WebUI running on http://{host}:{port}")
    httpd.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run the CoC7 WebUI server.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    run_webui(host=args.host, port=args.port)
