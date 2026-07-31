from __future__ import annotations

from typing import Callable, Dict, Iterable, Optional, Set

from .chatbot import GroupChatCoC7Bot


class MultiGroupRuntime:
    """Per-group isolation plus an explicit ownership boundary for group operations."""

    _ADMIN_COMMANDS = (
        "/module ",
        "/gm ",
        "/rule ",
        "/save ",
        "/load ",
        "/nextday",
        "/hint",
        "/failforward",
        "/report ",
    )

    def __init__(
        self,
        bot_factory: Optional[Callable[[], GroupChatCoC7Bot]] = None,
        admin_user_ids: Optional[Iterable[str]] = None,
    ) -> None:
        self._bot_factory = bot_factory or (lambda: GroupChatCoC7Bot())
        self._bots: Dict[str, GroupChatCoC7Bot] = {}
        self._admins: Dict[str, Set[str]] = {}
        self._configured_admins = {str(user_id).strip() for user_id in (admin_user_ids or []) if str(user_id).strip()}

    def get_group_bot(self, group_id: str) -> GroupChatCoC7Bot:
        gid = str(group_id).strip()
        if not gid:
            raise ValueError("group_id cannot be empty")
        if gid not in self._bots:
            self._bots[gid] = self._bot_factory()
        return self._bots[gid]

    def get_group_admins(self, group_id: str) -> Set[str]:
        return set(self._admins.get(str(group_id), set()))

    def set_group_admins(self, group_id: str, user_ids: Iterable[str]) -> None:
        gid = str(group_id).strip()
        if not gid:
            raise ValueError("group_id cannot be empty")
        self._admins[gid] = {str(user_id).strip() for user_id in user_ids if str(user_id).strip()}

    def _ensure_bootstrap_admin(self, group_id: str, user_id: str) -> None:
        admins = self._admins.setdefault(group_id, set())
        if not admins and self._configured_admins:
            admins.update(self._configured_admins)
        if not admins and user_id:
            # A new local group needs an operator. The first sender becomes one and
            # deployments can replace this with explicit configured administrators.
            admins.add(user_id)

    def _is_admin(self, group_id: str, user_id: str) -> bool:
        return user_id in self._admins.get(group_id, set())

    def _is_admin_command(self, command: str) -> bool:
        return command.startswith(self._ADMIN_COMMANDS)

    def _validate_player_ownership(self, command: str, user_id: str, is_admin: bool) -> Optional[str]:
        if is_admin:
            return None
        for prefix in ("/player create ", "/player import ", "/action "):
            if command.startswith(prefix):
                body = command.removeprefix(prefix).strip()
                player_id = body.split(" ", 1)[0] if body else ""
                if player_id != user_id:
                    return "权限不足：只能创建、导入或操作自己绑定的角色卡。"
        if command.startswith("/player sheet ") or command.startswith("/risk ") or command.startswith("/growth "):
            player_id = command.split(" ", 2)[-1].strip()
            if player_id != user_id:
                return "权限不足：只能查看或结算自己的角色状态。"
        return None

    def handle_group_message(self, group_id: str, user_id: str, text: str) -> str:
        gid = str(group_id).strip()
        uid = str(user_id).strip()
        bot = self.get_group_bot(gid)
        content = text.strip()
        if not content:
            return "空消息。"

        self._ensure_bootstrap_admin(gid, uid)
        is_admin = self._is_admin(gid, uid)
        if content.startswith("/admin "):
            if not is_admin:
                return "权限不足：仅群主持人可管理管理员。"
            argument = content.removeprefix("/admin ").strip()
            if argument == "list":
                return "群主持人: " + ", ".join(sorted(self.get_group_admins(gid)))
            if argument.startswith("add "):
                target = argument.removeprefix("add ").strip()
                if not target:
                    return "用法：/admin add <user_id>"
                self._admins.setdefault(gid, set()).add(target)
                return f"已授予群主持人权限：{target}"
            if argument.startswith("remove "):
                target = argument.removeprefix("remove ").strip()
                self._admins.setdefault(gid, set()).discard(target)
                return f"已移除群主持人权限：{target}"
            return "用法：/admin <list|add|remove> [user_id]"

        if content.startswith("/"):
            if self._is_admin_command(content) and not is_admin:
                return "权限不足：该命令仅群主持人可执行。"
            ownership_error = self._validate_player_ownership(content, uid, is_admin)
            if ownership_error:
                return ownership_error
            return bot.handle_message(content)

        session = bot.engine.session
        if session is None:
            return "尚未加载模组，请群主持人先发送 /module load <path>。"
        if uid not in session.players:
            return f"群{gid}中未注册你的角色卡。请使用 /player import {uid} <path> 或 /player create {uid} <name>。"
        return bot.handle_message(f"/action {uid} {content}")

    def group_count(self) -> int:
        return len(self._bots)
