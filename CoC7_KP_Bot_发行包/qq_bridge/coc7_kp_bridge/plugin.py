"""MaiBot plugin: CoC7 KP bridge for group roleplay.

This plugin routes QQ group messages to the local coc7_kp_bot engine and adds:
1) per-stream CoC session isolation
2) QQ user <-> player card binding
3) optional auto-action message entry
4) session autosave/autoload
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from typing import Any

from maibot_sdk import Command, EventHandler, Field, MaiBotPlugin, PluginConfigBase
from maibot_sdk.types import EventType


def _workspace_root() -> Path:
    # .../MaiBot/plugins/coc7_kp_bridge/plugin.py -> .../跑团
    return Path(__file__).resolve().parents[3]


def _ensure_workspace_import_path(configured_root: str = "") -> None:
    root = str(Path(configured_root).expanduser().resolve()) if configured_root.strip() else str(_workspace_root())
    if root not in sys.path:
        sys.path.insert(0, root)


def _safe_name(raw: str) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z_-]", "_", raw.strip())
    return cleaned[:96] if cleaned else "default"


class PluginSectionConfig(PluginConfigBase):
    __ui_label__ = "Plugin"
    __ui_icon__ = "package"
    __ui_order__ = 0

    enabled: bool = Field(default=True, description="Enable CoC7 bridge plugin")
    command_prefix: str = Field(default="/coc", description="Main command prefix")
    config_version: str = Field(default="1.0.0", description="Plugin config version")


class RuntimeConfig(PluginConfigBase):
    __ui_label__ = "Runtime"
    __ui_icon__ = "settings"
    __ui_order__ = 1

    auto_action_enabled: bool = Field(default=True, description="Enable auto action mode")
    auto_action_prefix: str = Field(default=">", description="Prefix for auto action, empty means all non-command text")
    warn_on_unbound_auto_action: bool = Field(default=True, description="Warn user when auto action is used without bind")
    unbound_notice_cooldown_seconds: int = Field(default=120, description="Cooldown for unbound warning per user")
    auto_save_session: bool = Field(default=True, description="Autosave session after each command/action")
    auto_resume_session: bool = Field(default=True, description="Load existing stream session file at first contact")
    auto_bind_after_import: bool = Field(default=True, description="Bind sender to imported player_id after /coc import")
    auto_bind_after_create: bool = Field(default=True, description="Bind sender to created player_id after /coc create")
    admin_user_ids: list[str] = Field(default_factory=list, description="QQ user IDs allowed to manage module and GM commands")
    bootstrap_first_user_as_admin: bool = Field(default=True, description="Make the first user in a new stream the temporary GM")


class PathsConfig(PluginConfigBase):
    __ui_label__ = "Paths"
    __ui_icon__ = "folder"
    __ui_order__ = 2

    default_module_path: str = Field(default="", description="Optional default module path loaded for new stream")
    default_rule_kb_path: str = Field(default="", description="Optional default CoC rule KB json loaded for new stream")
    engine_root: str = Field(default="", description="Folder containing the coc7_kp_bot package; empty uses the MaiBot parent folder")
    session_dir: str = Field(
        default="plugins/coc7_kp_bridge/data/sessions",
        description="Directory for per-stream autosave sessions",
    )
    bindings_file: str = Field(
        default="plugins/coc7_kp_bridge/data/bindings.json",
        description="File for storing stream user-role bindings",
    )


class CoC7BridgeConfig(PluginConfigBase):
    plugin: PluginSectionConfig = Field(default_factory=PluginSectionConfig)
    runtime: RuntimeConfig = Field(default_factory=RuntimeConfig)
    paths: PathsConfig = Field(default_factory=PathsConfig)


class CoC7KPBridgePlugin(MaiBotPlugin):
    config_model = CoC7BridgeConfig

    def __init__(self) -> None:
        super().__init__()
        self._GroupChatCoC7Bot: Any = None
        self._import_error: str = ""
        self._bots_by_stream: dict[str, Any] = {}
        self._bindings: dict[str, dict[str, str]] = {}
        self._last_unbound_notice_at: dict[str, float] = {}
        self._admins_by_stream: dict[str, set[str]] = {}

    async def on_load(self) -> None:
        try:
            _ensure_workspace_import_path(self.config.paths.engine_root)
            from coc7_kp_bot.chatbot import GroupChatCoC7Bot

            self._GroupChatCoC7Bot = GroupChatCoC7Bot
            self._import_error = ""
        except Exception as exc:
            self._GroupChatCoC7Bot = None
            self._import_error = f"{type(exc).__name__}: {exc}"

        self._load_bindings()

    async def on_unload(self) -> None:
        # Keep method explicitly implemented to satisfy plugin interface checks.
        return

    async def on_config_update(self, scope: str, config_data: dict[str, object], version: str) -> None:
        # Refresh bindings path/runtime settings after hot reload.
        del scope, config_data, version
        self._load_bindings()

    @Command("coc7_kp_bridge", description="CoC7 KP bridge commands", pattern=r"^/coc(?:\s+(?P<args>[\s\S]+))?$")
    async def handle_coc_command(self, stream_id: str = "", message: Any = None, **kwargs: Any):
        if not self.config.plugin.enabled:
            return False, "CoC7 bridge is disabled in plugin config.", True

        if not stream_id:
            return False, "Missing stream_id.", True

        if self._import_error:
            await self._send_text(f"CoC7 引擎加载失败：{self._import_error}", stream_id)
            return False, "engine import failed", True

        args = self._extract_command_args(kwargs)
        user_id = self._extract_user_id(message, fallback=str(kwargs.get("user_id") or ""))
        self._ensure_stream_admin(stream_id, user_id)

        if not args or args.lower() in {"help", "-h", "--help"}:
            await self._send_text(self._help_text(stream_id, user_id), stream_id)
            return True, "Displayed help.", True

        lower = args.lower().strip()

        if self._requires_admin(lower) and not self._is_admin(stream_id, user_id):
            await self._send_text("权限不足：该命令仅群主持人可执行。", stream_id)
            return False, "permission denied", True

        if lower == "whoami":
            player_id = self._get_bound_player(stream_id, user_id)
            if player_id:
                await self._send_text(f"当前绑定：QQ={user_id} -> 玩家={player_id}", stream_id)
            else:
                await self._send_text("你当前没有绑定角色。使用 /coc bind <player_id>", stream_id)
            return True, "whoami", True

        if lower == "unbind":
            if not user_id:
                await self._send_text("无法识别当前用户ID，解绑失败。", stream_id)
                return False, "missing user id", True
            self._unbind_player(stream_id, user_id)
            await self._send_text(f"已解除绑定：QQ={user_id}", stream_id)
            return True, "unbind", True

        if lower.startswith("bind "):
            if not user_id:
                await self._send_text("无法识别当前用户ID，绑定失败。", stream_id)
                return False, "missing user id", True
            player_id = args.split(" ", 1)[1].strip()
            if not player_id:
                await self._send_text("用法：/coc bind <player_id>", stream_id)
                return False, "invalid bind usage", True
            if self._player_bound_to_other_user(stream_id, user_id, player_id) and not self._is_admin(stream_id, user_id):
                await self._send_text("该角色已绑定给其他群成员，不能抢占绑定。", stream_id)
                return False, "player already bound", True
            self._bind_player(stream_id, user_id, player_id)
            await self._send_text(f"绑定成功：QQ={user_id} -> 玩家={player_id}", stream_id)
            return True, "bind", True

        if lower.startswith("load "):
            path = args.split(" ", 1)[1].strip()
            reply = self._run_engine_command(stream_id, f"/module load {path}")
            await self._send_text(reply, stream_id)
            return True, "module load", True

        if lower.startswith("ruleload "):
            path = args.split(" ", 1)[1].strip()
            reply = self._run_engine_command(stream_id, f"/rule load {path}")
            await self._send_text(reply, stream_id)
            return True, "rule load", True

        if lower.startswith("ruleingest "):
            path = args.split(" ", 1)[1].strip()
            reply = self._run_engine_command(stream_id, f"/rule ingest {path}")
            await self._send_text(reply, stream_id)
            return True, "rule ingest", True

        if lower.startswith("import "):
            parts = args.split(" ", 2)
            if len(parts) < 3:
                await self._send_text("用法：/coc import <player_id> <card_json_path>", stream_id)
                return False, "invalid import usage", True
            player_id, card_path = parts[1].strip(), parts[2].strip()
            if player_id != user_id and not self._is_admin(stream_id, user_id):
                await self._send_text("权限不足：只能导入并绑定自己的角色卡。", stream_id)
                return False, "player ownership denied", True
            reply = self._run_engine_command(stream_id, f"/player import {player_id} {card_path}")
            if self.config.runtime.auto_bind_after_import and user_id and "已导入角色卡" in reply:
                self._bind_player(stream_id, user_id, player_id)
                reply += f"\n已自动绑定：QQ={user_id} -> 玩家={player_id}"
            await self._send_text(reply, stream_id)
            return True, "player import", True

        if lower.startswith("create "):
            payload = args.split(" ", 1)[1].strip()
            player_id = user_id.strip() if user_id else ""
            name = payload

            # /coc create <name> OR /coc create <player_id> <name>
            if " " in payload:
                maybe_id, maybe_name = payload.split(" ", 1)
                if maybe_id and maybe_name:
                    player_id = maybe_id.strip()
                    name = maybe_name.strip()

            if not player_id:
                await self._send_text("无法识别当前用户ID，请使用 /coc create <player_id> <角色名>", stream_id)
                return False, "missing player id", True
            if player_id != user_id and not self._is_admin(stream_id, user_id):
                await self._send_text("权限不足：只能创建自己的角色卡。", stream_id)
                return False, "player ownership denied", True
            if not name:
                await self._send_text("用法：/coc create <name> 或 /coc create <player_id> <name>", stream_id)
                return False, "invalid create usage", True

            reply = self._run_engine_command(stream_id, f"/player create {player_id} {name}")
            if self.config.runtime.auto_bind_after_create and user_id and "已创建角色" in reply:
                self._bind_player(stream_id, user_id, player_id)
                reply += f"\n已自动绑定：QQ={user_id} -> 玩家={player_id}"
            await self._send_text(reply, stream_id)
            return True, "player create", True

        if lower.startswith("sheet"):
            parts = args.split(" ", 1)
            player_id = parts[1].strip() if len(parts) > 1 else self._get_bound_player(stream_id, user_id)
            if not player_id:
                await self._send_text("请先绑定角色：/coc bind <player_id>", stream_id)
                return False, "no bound player", True
            if player_id != self._get_bound_player(stream_id, user_id) and not self._is_admin(stream_id, user_id):
                await self._send_text("权限不足：只能查看自己绑定的角色卡。", stream_id)
                return False, "player ownership denied", True
            reply = self._run_engine_command(stream_id, f"/player sheet {player_id}")
            await self._send_text(reply, stream_id)
            return True, "player sheet", True

        if lower.startswith("risk"):
            parts = args.split(" ", 1)
            player_id = parts[1].strip() if len(parts) > 1 else self._get_bound_player(stream_id, user_id)
            if not player_id:
                await self._send_text("请先绑定角色：/coc bind <player_id>", stream_id)
                return False, "no bound player", True
            if player_id != self._get_bound_player(stream_id, user_id) and not self._is_admin(stream_id, user_id):
                await self._send_text("权限不足：只能查看自己绑定的角色风险。", stream_id)
                return False, "player ownership denied", True
            reply = self._run_engine_command(stream_id, f"/risk {player_id}")
            await self._send_text(reply, stream_id)
            return True, "risk", True

        if lower.startswith("act "):
            player_id = self._get_bound_player(stream_id, user_id)
            if not player_id:
                await self._send_text("你还没有绑定角色。先用 /coc bind <player_id>", stream_id)
                return False, "no bound player", True
            action_text = args.split(" ", 1)[1].strip()
            if not action_text:
                await self._send_text("用法：/coc act <行动描述>", stream_id)
                return False, "invalid act usage", True
            reply = self._run_engine_command(stream_id, f"/action {player_id} {action_text}")
            await self._send_text(reply, stream_id)
            return True, "action", True

        if lower in {"state", "doctor", "day", "nextday", "doom", "hint"}:
            command_map = {
                "state": "/state",
                "doctor": "/doctor",
                "day": "/day",
                "nextday": "/nextday",
                "doom": "/doom",
                "hint": "/hint",
            }
            reply = self._run_engine_command(stream_id, command_map[lower])
            await self._send_text(reply, stream_id)
            return True, f"shortcut {lower}", True

        if lower == "save":
            ok, msg = self._save_stream_session(stream_id)
            await self._send_text(msg, stream_id)
            return ok, msg, True

        if lower.startswith("cmd "):
            raw = args.split(" ", 1)[1].strip()
            if not raw:
                await self._send_text("用法：/coc cmd </engine_command ...>", stream_id)
                return False, "invalid cmd usage", True
            if not raw.startswith("/"):
                raw = f"/{raw}"
            reply = self._run_engine_command(stream_id, raw)
            await self._send_text(reply, stream_id)
            return True, "raw command", True

        if args.startswith("/"):
            reply = self._run_engine_command(stream_id, args.strip())
            await self._send_text(reply, stream_id)
            return True, "raw slash command", True

        await self._send_text(
            "未知子命令。输入 /coc help 查看用法，或用 /coc cmd <engine命令> 透传原始命令。",
            stream_id,
        )
        return False, "unknown coc subcommand", True

    @EventHandler("coc7_auto_action", description="CoC7 auto action mode", event_type=EventType.ON_MESSAGE)
    async def handle_auto_action(self, message: Any = None, stream_id: str = "", **kwargs: Any):
        del kwargs

        if not self.config.plugin.enabled or not self.config.runtime.auto_action_enabled:
            return True, True, None, None, None
        if self._import_error or not stream_id:
            return True, True, None, None, None

        text = self._extract_plain_text(message).strip()
        if not text or text.startswith("/"):
            return True, True, None, None, None

        prefix = self.config.runtime.auto_action_prefix
        if prefix and not text.startswith(prefix):
            return True, True, None, None, None
        action_text = text[len(prefix) :].strip() if prefix else text
        if not action_text:
            return True, True, None, None, None

        user_id = self._extract_user_id(message)
        if not user_id:
            return True, True, None, None, None

        player_id = self._get_bound_player(stream_id, user_id)
        if not player_id:
            if self.config.runtime.warn_on_unbound_auto_action:
                if self._should_send_unbound_notice(stream_id, user_id):
                    await self._send_text(
                        "你还没绑定角色，先用 /coc bind <player_id>。也可以 /coc create <角色名> 直接创建。",
                        stream_id,
                    )
            return True, True, None, None, None

        reply = self._run_engine_command(stream_id, f"/action {player_id} {action_text}")
        await self._send_text(reply, stream_id)
        return True, True, None, None, None

    def _extract_command_args(self, kwargs: dict[str, Any]) -> str:
        matched_groups = kwargs.get("matched_groups")
        if isinstance(matched_groups, dict):
            raw = matched_groups.get("args")
            if isinstance(raw, str):
                return raw.strip()

        text = str(kwargs.get("text") or "").strip()
        if text.startswith(self.config.plugin.command_prefix):
            return text[len(self.config.plugin.command_prefix) :].strip()
        return ""

    def _extract_plain_text(self, message: Any) -> str:
        if isinstance(message, dict):
            for key in ("plain_text", "processed_plain_text", "raw_message", "text"):
                value = message.get(key)
                if isinstance(value, str) and value.strip():
                    return value
            inner_raw = message.get("raw_message")
            if isinstance(inner_raw, dict):
                candidate = inner_raw.get("text")
                if isinstance(candidate, str) and candidate.strip():
                    return candidate

        if hasattr(message, "processed_plain_text"):
            value = getattr(message, "processed_plain_text")
            if isinstance(value, str) and value.strip():
                return value

        return str(message or "")

    def _extract_user_id(self, message: Any, fallback: str = "") -> str:
        if isinstance(message, dict):
            candidates: list[Any] = [
                message.get("user_id"),
                (message.get("message_base_info") or {}).get("user_id"),
                ((message.get("message_info") or {}).get("user_info") or {}).get("user_id"),
            ]
            for candidate in candidates:
                if candidate is None:
                    continue
                value = str(candidate).strip()
                if value:
                    return value

        if hasattr(message, "message_info"):
            message_info = getattr(message, "message_info")
            user_info = getattr(message_info, "user_info", None) if message_info is not None else None
            user_id = getattr(user_info, "user_id", None) if user_info is not None else None
            if user_id is not None:
                value = str(user_id).strip()
                if value:
                    return value

        return fallback.strip()

    def _send_chunks(self, text: str, chunk_limit: int = 1600) -> list[str]:
        if len(text) <= chunk_limit:
            return [text]
        chunks: list[str] = []
        current: list[str] = []
        current_len = 0
        for line in text.splitlines():
            line_len = len(line) + 1
            if current and current_len + line_len > chunk_limit:
                chunks.append("\n".join(current))
                current = [line]
                current_len = line_len
            else:
                current.append(line)
                current_len += line_len
        if current:
            chunks.append("\n".join(current))
        return chunks

    async def _send_text(self, text: str, stream_id: str) -> None:
        for chunk in self._send_chunks(text):
            await self.ctx.send.text(chunk, stream_id)

    def _resolve_runtime_path(self, raw: str) -> Path:
        path = Path(raw).expanduser()
        if path.is_absolute():
            return path
        return (Path.cwd() / path).resolve()

    def _bindings_file_path(self) -> Path:
        configured = self.config.paths.bindings_file.strip()
        if configured:
            return self._resolve_runtime_path(configured)
        return (Path(__file__).resolve().parent / "data" / "bindings.json").resolve()

    def _session_path_for_stream(self, stream_id: str) -> Path:
        configured = self.config.paths.session_dir.strip()
        session_dir = self._resolve_runtime_path(configured) if configured else (Path.cwd() / "data" / "coc7_sessions")
        session_dir.mkdir(parents=True, exist_ok=True)
        return (session_dir / f"{_safe_name(stream_id)}.json").resolve()

    def _load_bindings(self) -> None:
        path = self._bindings_file_path()
        if not path.exists():
            self._bindings = {}
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                normalized: dict[str, dict[str, str]] = {}
                for stream_id, mapping in data.items():
                    if not isinstance(stream_id, str) or not isinstance(mapping, dict):
                        continue
                    normalized_mapping: dict[str, str] = {}
                    for user_id, player_id in mapping.items():
                        if not isinstance(user_id, str):
                            continue
                        pid = str(player_id).strip()
                        if pid:
                            normalized_mapping[user_id] = pid
                    normalized[stream_id] = normalized_mapping
                self._bindings = normalized
                return
        except Exception:
            pass
        self._bindings = {}

    def _save_bindings(self) -> None:
        path = self._bindings_file_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self._bindings, ensure_ascii=False, indent=2), encoding="utf-8")

    def _bind_player(self, stream_id: str, user_id: str, player_id: str) -> None:
        self._bindings.setdefault(stream_id, {})[user_id] = player_id
        self._save_bindings()

    def _unbind_player(self, stream_id: str, user_id: str) -> None:
        stream_map = self._bindings.get(stream_id)
        if not stream_map:
            return
        stream_map.pop(user_id, None)
        if not stream_map:
            self._bindings.pop(stream_id, None)
        self._save_bindings()

    def _get_bound_player(self, stream_id: str, user_id: str) -> str:
        if not stream_id or not user_id:
            return ""
        return str((self._bindings.get(stream_id) or {}).get(user_id) or "").strip()

    def _ensure_stream_admin(self, stream_id: str, user_id: str) -> None:
        admins = self._admins_by_stream.setdefault(stream_id, set())
        if not admins:
            admins.update(str(item).strip() for item in self.config.runtime.admin_user_ids if str(item).strip())
        if not admins and self.config.runtime.bootstrap_first_user_as_admin and user_id:
            admins.add(user_id)

    def _is_admin(self, stream_id: str, user_id: str) -> bool:
        return bool(user_id) and user_id in self._admins_by_stream.get(stream_id, set())

    def _requires_admin(self, args: str) -> bool:
        protected = (
            "load ", "ruleload ", "ruleingest ", "nextday", "save",
            "cmd /gm", "cmd /module", "cmd /rule", "cmd /save", "cmd /load", "cmd /report", "cmd /hint", "cmd /failforward", "cmd /nextday",
            "/gm", "/module", "/rule", "/save", "/load", "/report", "/hint", "/failforward", "/nextday",
        )
        return args.startswith(protected)

    def _player_bound_to_other_user(self, stream_id: str, user_id: str, player_id: str) -> bool:
        for owner_id, bound_player in (self._bindings.get(stream_id) or {}).items():
            if owner_id != user_id and bound_player == player_id:
                return True
        return False

    def _get_stream_bot(self, stream_id: str):
        if self._GroupChatCoC7Bot is None:
            raise RuntimeError(f"CoC7 引擎不可用：{self._import_error}")

        existing = self._bots_by_stream.get(stream_id)
        if existing is not None:
            return existing

        bot = self._GroupChatCoC7Bot()
        self._bots_by_stream[stream_id] = bot

        if self.config.runtime.auto_resume_session:
            session_path = self._session_path_for_stream(stream_id)
            if session_path.exists():
                try:
                    bot.handle_message(f"/load {session_path}")
                except Exception:
                    pass

        default_rule_kb = self.config.paths.default_rule_kb_path.strip()
        if default_rule_kb:
            try:
                bot.handle_message(f"/rule load {default_rule_kb}")
            except Exception:
                pass

        default_module = self.config.paths.default_module_path.strip()
        if default_module:
            try:
                bot.handle_message(f"/module load {default_module}")
            except Exception:
                pass

        return bot

    def _save_stream_session(self, stream_id: str) -> tuple[bool, str]:
        try:
            bot = self._get_stream_bot(stream_id)
            if bot.engine.session is None or bot.engine.module is None:
                return False, "当前群聊尚未初始化模组，会话未保存。"
            path = self._session_path_for_stream(stream_id)
            bot.engine.save_session(str(path))
            return True, f"会话已保存：{path}"
        except Exception as exc:
            return False, f"保存会话失败：{exc}"

    def _run_engine_command(self, stream_id: str, command: str) -> str:
        bot = self._get_stream_bot(stream_id)
        reply = bot.handle_message(command if command.startswith("/") else f"/{command}")

        if self.config.runtime.auto_save_session:
            self._save_stream_session(stream_id)

        return reply

    def _should_send_unbound_notice(self, stream_id: str, user_id: str) -> bool:
        cooldown = max(int(self.config.runtime.unbound_notice_cooldown_seconds), 0)
        key = f"{stream_id}:{user_id}"
        now = time.time()
        last = self._last_unbound_notice_at.get(key, 0.0)
        if now - last < cooldown:
            return False
        self._last_unbound_notice_at[key] = now
        return True

    def _help_text(self, stream_id: str, user_id: str) -> str:
        bound = self._get_bound_player(stream_id, user_id)
        binding_line = f"当前绑定：{bound}" if bound else "当前绑定：未绑定"
        return (
            "CoC7 群跑团命令:\n"
            "/coc load <module_json_path>\n"
            "/coc ruleload <rule_kb_json_path>\n"
            "/coc ruleingest <rulebook_txt_or_pdf>\n"
            "/coc import <player_id> <card_json_path>\n"
            "/coc create <name>  或 /coc create <player_id> <name>\n"
            "/coc bind <player_id>\n"
            "/coc unbind\n"
            "/coc whoami\n"
            "/coc act <行动描述>\n"
            "/coc sheet [player_id]\n"
            "/coc risk [player_id]\n"
            "/coc state | doctor | day | nextday | doom | hint\n"
            "/coc save\n"
            "/coc cmd </engine_command>\n"
            "\n"
            "自动行动:\n"
            f"- 前缀: `{self.config.runtime.auto_action_prefix}`\n"
            "- 例: `。我在图书馆进行侦查 [技能:侦查][奖励骰:1]`\n"
            f"- {binding_line}"
        )


def create_plugin() -> CoC7KPBridgePlugin:
    return CoC7KPBridgePlugin()
