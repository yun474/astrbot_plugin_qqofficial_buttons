from __future__ import annotations

import asyncio
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

from .models import EVENT_LABELS, GROUP_EVENTS, MENU_EVENT
from .sender import SUPPORTED_PLATFORMS

# QQ 事件名 → 菜单里的事件类型。
CLIENT_EVENTS = {
    "group_add_robot": "bot_join",
    "group_member_add": "member_join",
    "group_member_remove": "member_leave",
    "friend_add": "friend_add",
}
# botpy 没有内置成员进退群的解析器，需要补装；格式与群管插件一致，两者可共用。
MEMBER_PARSERS = ("group_member_add", "group_member_remove")
GROUP_MEMBER_INTENT = 1 << 24
GROUP_AND_C2C_INTENT = 1 << 25
EVENT_INTENTS = {
    "bot_join": GROUP_AND_C2C_INTENT,
    "member_join": GROUP_MEMBER_INTENT,
    "member_leave": GROUP_MEMBER_INTENT,
    "friend_add": GROUP_AND_C2C_INTENT,
}


def intent_value(value: Any) -> int:
    if isinstance(value, int):
        return value
    raw = getattr(value, "value", 0)
    return raw if isinstance(raw, int) else 0


def _member_parser(event_name: str) -> Callable[..., None]:
    def parser(state: Any, payload: dict[str, Any]) -> None:
        data = dict(payload.get("d", {}) or {})
        data["_event_id"] = str(payload.get("id") or "")
        state._dispatch(event_name, data)

    parser.__name__ = f"parse_{event_name}"
    return parser


def install_class_parsers() -> None:
    """在 QQ 连接创建前补上成员事件解析器；已存在（如群管插件装过）则跳过。

    解析器只负责把事件转交给机器人客户端，没有处理函数时什么也不做，
    卸载插件时保留，避免拆掉其他插件依赖的解析器。
    """
    try:
        from botpy.connection import ConnectionState
    except Exception:
        return
    for event_name in MEMBER_PARSERS:
        attr = f"parse_{event_name}"
        if not hasattr(ConnectionState, attr):
            setattr(ConnectionState, attr, _member_parser(event_name))


def pick_menu(
    presets: list[dict[str, Any]], event_type: str, group: str
) -> dict[str, Any] | None:
    """指定了该群的事件菜单优先，否则用对所有群生效的那份。"""
    fallback = None
    for preset in presets:
        if (
            preset.get("kind") != MENU_EVENT
            or not preset["enabled"]
            or event_type not in preset["events"]
        ):
            continue
        scoped = event_type in GROUP_EVENTS and preset["event_groups"]
        if scoped and group in preset["event_groups"]:
            return preset
        if not scoped and fallback is None:
            fallback = preset
    return fallback


def event_target(event_type: str, data: Any) -> SimpleNamespace | None:
    """把 QQ 事件整理成发送器认识的消息上下文；触发者用于 {{at}} 和“仅触发者本人”。"""

    def read(key: str) -> str:
        value = data.get(key) if isinstance(data, dict) else getattr(data, key, None)
        return str(value or "")

    event_id = read("_event_id") or read("event_id")
    if event_type == "friend_add":
        user = read("openid")
        return SimpleNamespace(user_openid=user, event_id=event_id) if user else None
    group = read("group_openid")
    if not group:
        return None
    user = read("op_member_openid") if event_type == "bot_join" else read(
        "member_openid"
    )
    return SimpleNamespace(
        group_openid=group, group_member_openid=user, event_id=event_id
    )


class EventMenuDispatcher:
    """把事件菜单挂到 AstrBot 已有的 botpy 客户端上，事件发生时发送对应菜单。"""

    def __init__(self, plugin: Any, log: Callable[[str], None]) -> None:
        self.plugin = plugin
        self.log = log
        self._bindings: dict[int, tuple[Any, dict[str, Any], dict[str, Any]]] = {}
        self._tasks: set[asyncio.Task] = set()

    @staticmethod
    def _client(platform: Any) -> Any:
        return platform.get_client() if hasattr(platform, "get_client") else platform.client

    def _platforms(self) -> list[Any]:
        return [
            platform
            for platform in self.plugin.context.platform_manager.get_insts()
            if platform.meta().name in SUPPORTED_PLATFORMS
        ]

    def required_intents(self) -> int:
        intents = 0
        for preset in self.plugin.storage.list():
            if preset.get("kind") == MENU_EVENT and preset["enabled"]:
                for event_type in preset["events"]:
                    intents |= EVENT_INTENTS[event_type]
        return intents

    async def bind_available(self) -> None:
        # 其他插件卸载时可能拆掉共用的成员事件解析器，平台重载前补回来。
        install_class_parsers()
        platforms = self._platforms()
        active = {id(self._client(platform)) for platform in platforms}
        for key in list(self._bindings):
            if key not in active:
                self._unbind_client(key)
        required = self.required_intents()
        for platform in platforms:
            client = self._client(platform)
            if id(client) not in self._bindings:
                self._bind_client(platform, client)
            self._install_connection_parsers(platform, client)
            if required and platform.meta().name == "qq_official":
                await self._ensure_intents(platform, client, required)

    def _bind_client(self, platform: Any, client: Any) -> None:
        previous = {
            name: getattr(client, f"on_{name}", None) for name in CLIENT_EVENTS
        }
        owned: dict[str, Any] = {}
        for name, event_type in CLIENT_EVENTS.items():

            async def receive(
                data: Any,
                *,
                _client=client,
                _platform=platform,
                _type=event_type,
                _previous=previous[name],
            ) -> None:
                # 后台发送菜单，不耽误其他插件处理同一事件。
                if id(_client) in self._bindings:
                    task = asyncio.create_task(
                        self._handle_logged(_platform, _type, data)
                    )
                    self._tasks.add(task)
                    task.add_done_callback(self._tasks.discard)
                if _previous is not None:
                    result = _previous(data)
                    if hasattr(result, "__await__"):
                        await result

            setattr(client, f"on_{name}", receive)
            owned[name] = receive
        self._bindings[id(client)] = (client, previous, owned)
        self.log(f"[QQ官Bot按钮] 已为 {platform.meta().id} 接入事件菜单。")

    def _install_connection_parsers(self, platform: Any, client: Any) -> None:
        webhook = getattr(platform, "webhook_helper", None)
        for connection in (
            getattr(client, "_connection", None),
            getattr(webhook, "_connection", None),
        ):
            parsers = getattr(connection, "parser", None)
            if not isinstance(parsers, dict):
                continue
            for event_name in MEMBER_PARSERS:
                if event_name not in parsers:
                    parser = _member_parser(event_name)
                    parsers[event_name] = (
                        lambda payload, _p=parser, _s=connection.state: _p(_s, payload)
                    )

    async def _ensure_intents(self, platform: Any, client: Any, required: int) -> None:
        """WebSocket 模式需要订阅对应事件；已连接时重连一次让 QQ 按新订阅推送。"""
        current = intent_value(getattr(client, "intents", 0))
        wanted = current | required
        if current != wanted:
            client.intents = wanted
            platform_intents = getattr(platform, "intents", None)
            if hasattr(platform_intents, "value"):
                platform_intents.value = intent_value(platform_intents) | required
            self.log(f"[QQ官Bot按钮] 已为事件菜单订阅 QQ 事件，当前 intents：{wanted}")
        connection = getattr(client, "_connection", None)
        for session in getattr(connection, "_session_list", None) or []:
            if isinstance(session, dict):
                session["intent"] = intent_value(session.get("intent", 0)) | required
        for websocket in list(getattr(client, "_active_websockets", None) or []):
            session = getattr(websocket, "_session", None)
            if not isinstance(session, dict):
                continue
            if intent_value(session.get("intent", 0)) & required == required:
                continue
            session["intent"] = intent_value(session.get("intent", 0)) | wanted
            session["session_id"] = ""
            session["last_seq"] = 0
            try:
                close = getattr(websocket, "close", None)
                if callable(close):
                    await close()
                else:
                    socket = getattr(websocket, "_conn", None)
                    if socket is not None and not getattr(socket, "closed", True):
                        websocket._can_reconnect = False
                        await socket.close()
                self.log("[QQ官Bot按钮] 已重连 QQ WebSocket，以接收事件菜单需要的事件。")
            except Exception as exc:
                self.log(f"[QQ官Bot按钮] 重连 QQ WebSocket 失败，请手动重载平台：{exc}")

    def _unbind_client(self, key: int) -> None:
        client, previous, owned = self._bindings.pop(key)
        for name, receive in owned.items():
            # 被其他插件再包了一层时保留原链，自己的处理函数已因解绑而只做转交。
            if getattr(client, f"on_{name}", None) is not receive:
                continue
            if previous[name] is None:
                delattr(client, f"on_{name}")
            else:
                setattr(client, f"on_{name}", previous[name])

    def unbind(self) -> None:
        for key in list(self._bindings):
            self._unbind_client(key)
        for task in list(self._tasks):
            task.cancel()

    async def _handle_logged(self, platform: Any, event_type: str, data: Any) -> None:
        """后台任务入口：记录意外异常，避免只留下难以排查的未取回异常警告。"""
        try:
            await self.handle(platform, event_type, data)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.log(
                f"[QQ官Bot按钮] 处理{EVENT_LABELS.get(event_type, event_type)}事件时出错：{exc!r}"
            )

    async def handle(self, platform: Any, event_type: str, data: Any) -> bool:
        target = event_target(event_type, data)
        if target is None:
            return False
        preset = pick_menu(
            self.plugin.storage.list(),
            event_type,
            str(getattr(target, "group_openid", "") or ""),
        )
        if preset is None:
            return False
        # 停用本插件或被黑名单、白名单拦下的会话不发送。
        if not await self.plugin.callback_allowed(platform, target):
            return False
        api = self._client(platform).api
        label = EVENT_LABELS[event_type]
        try:
            await self.plugin.sender.send_interaction(api, target, preset)
        except Exception as exc:
            if not target.event_id:
                self.log(f"[QQ官Bot按钮] {label}的事件菜单发送失败：{exc}")
                return False
            # 部分事件的 ID 不能用作被动回复，退回主动消息再试一次。
            self.log(f"[QQ官Bot按钮] {label}的事件菜单被动回复失败，改为主动发送：{exc}")
            try:
                target.event_id = ""
                await self.plugin.sender.send_interaction(api, target, preset)
            except Exception as retry_exc:
                self.log(f"[QQ官Bot按钮] {label}的事件菜单发送失败：{retry_exc}")
                return False
        self.log(f"[QQ官Bot按钮] {label}，已发送事件菜单“{preset['name']}”。")
        return True
