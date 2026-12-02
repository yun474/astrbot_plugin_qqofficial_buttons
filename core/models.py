from __future__ import annotations

import copy
import re
import uuid
from typing import Any
from urllib.parse import urlparse

from .deny import MAX_DENY_LENGTH, MAX_DENY_REPLIES
from .media import MEDIA_PREFIX, MediaError, is_local_url, is_media_url, local_name


class ButtonValidationError(ValueError):
    """Raised when a button preset is unsafe or malformed."""


ACTION_TYPES = {
    "command",
    "input",
    "link",
    "send_text",
    "show_preset",
    "callback_text",
    "callback_preset",
    "callback_command",
    "callback_llm",
}
FUNCTION_ACTIONS = {
    "send_text",
    "show_preset",
    "callback_text",
    "callback_preset",
    "callback_command",
    "callback_llm",
}
STYLE_VALUES = {0, 1, 3, 4}
# 0～3 是 QQ 原生权限；10 起是插件自己的权限，发送前再换成 QQ 能识别的类型。
PERMISSION_TRIGGER = 10
PERMISSION_BOT_ADMIN = 11
PERMISSION_TYPES = {0, 1, 2, 3, PERMISSION_TRIGGER, PERMISSION_BOT_ADMIN}
# 这两种权限插件自己也能判断，可以改为“所有人可点、插件拒绝”。
INTERCEPTABLE_PERMISSIONS = {0, PERMISSION_TRIGGER}
ID_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{1,48}$")
# 通用菜单靠指令或 LLM 发送；事件菜单在绑定的 QQ 事件发生时自动发送。
MENU_GENERAL = "general"
MENU_EVENT = "event"
MENU_KINDS = {MENU_GENERAL, MENU_EVENT}
EVENT_LABELS = {
    "bot_join": "机器人被拉进群",
    "member_join": "成员进群",
    "member_leave": "成员退群",
    "friend_add": "用户加机器人好友",
}
# 发生在群里的事件，受“生效群”限制；加好友发生在私聊，不分群。
GROUP_EVENTS = {"bot_join", "member_join", "member_leave"}
MAX_EVENT_GROUPS = 100
TRIGGER_PATTERN = re.compile(r"^/[a-zA-Z0-9_\u4e00-\u9fff-]{1,32}$")


def new_id(prefix: str = "item") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def default_preset() -> dict[str, Any]:
    return {
        "id": "starter_menu",
        "name": "云云的快捷菜单",
        "description": "一个可以直接修改的示例菜单",
        "content": "想做什么？点下面就行。",
        "image_url": "",
        "image_width": 600,
        "image_height": 300,
        "kind": MENU_GENERAL,
        "triggers": ["/菜单"],
        "enabled": True,
        "expose_to_llm": True,
        "rows": [
            [
                {
                    "id": "help",
                    "label": "看看帮助",
                    "visited_label": "帮助已发送",
                    "style": 1,
                    "action": {"type": "command", "value": "/help"},
                    "permission": {"type": 2, "user_ids": [], "role_ids": []},
                },
                {
                    "id": "docs",
                    "label": "AstrBot 文档",
                    "visited_label": "已打开文档",
                    "style": 0,
                    "action": {
                        "type": "link",
                        "value": "https://docs.astrbot.app/",
                    },
                    "permission": {"type": 2, "user_ids": [], "role_ids": []},
                },
            ],
            [
                {
                    "id": "hello",
                    "label": "和云云打招呼",
                    "visited_label": "打过招呼啦",
                    "style": 1,
                    "action": {
                        "type": "send_text",
                        "value": "主人好呀，云云今天也在认真干活。",
                    },
                    "permission": {"type": 2, "user_ids": [], "role_ids": []},
                }
            ],
        ],
    }


def _clean_text(value: Any, field: str, *, maximum: int, required: bool = False) -> str:
    text = str(value or "").strip()
    if required and not text:
        raise ButtonValidationError(f"{field} 不能为空")
    if len(text) > maximum:
        raise ButtonValidationError(f"{field} 不能超过 {maximum} 个字符")
    return text


def _clean_string_list(value: Any, field: str, maximum: int = 100) -> list[str]:
    if value in (None, ""):
        return []
    if not isinstance(value, list):
        raise ButtonValidationError(f"{field} 必须是列表")
    result = []
    for item in value:
        item_text = str(item).strip()
        if item_text and item_text not in result:
            result.append(item_text)
    if len(result) > maximum:
        raise ButtonValidationError(f"{field} 数量不能超过 {maximum}")
    return result


def normalize_permission(raw: Any) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    try:
        permission_type = int(raw.get("type", 2))
    except (TypeError, ValueError) as exc:
        raise ButtonValidationError("按钮权限类型无效") from exc
    if permission_type not in PERMISSION_TYPES:
        raise ButtonValidationError("按钮权限类型无效")
    result = {
        "type": permission_type,
        "user_ids": _clean_string_list(raw.get("user_ids"), "指定用户"),
        "role_ids": _clean_string_list(raw.get("role_ids"), "指定身份组"),
    }
    if permission_type == 0 and not result["user_ids"]:
        raise ButtonValidationError("指定用户权限至少需要一个用户 OpenID")
    if permission_type == 3 and not result["role_ids"]:
        raise ButtonValidationError("身份组权限至少需要一个身份组 ID")
    return result


def plugin_intercepts(button: dict[str, Any]) -> bool:
    """按钮是否由插件判断权限：QQ 客户端对所有人放行，插件拒绝没权限的人。"""
    permission_type = button["permission"]["type"]
    return permission_type == PERMISSION_BOT_ADMIN or (
        permission_type in INTERCEPTABLE_PERMISSIONS and button.get("intercept") is True
    )


def _clean_deny_replies(value: Any) -> list[str]:
    replies = _clean_string_list(value, "拒绝语", MAX_DENY_REPLIES)
    for reply in replies:
        if len(reply) > MAX_DENY_LENGTH:
            raise ButtonValidationError(f"每条拒绝语不能超过 {MAX_DENY_LENGTH} 个字符")
    return replies


def normalize_button(
    raw: Any,
    *,
    allow_http_links: bool = False,
    allow_functions: bool = True,
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ButtonValidationError("按钮必须是对象")
    button_id = _clean_text(raw.get("id") or new_id("btn"), "按钮 ID", maximum=48)
    if not ID_PATTERN.fullmatch(button_id):
        raise ButtonValidationError("按钮 ID 只能包含字母、数字、下划线和短横线")
    label = _clean_text(raw.get("label"), "按钮文字", maximum=32, required=True)
    visited_label = _clean_text(
        raw.get("visited_label") or (f"{label} ✓" if len(label) <= 30 else label),
        "点击后文字",
        maximum=32,
    )
    try:
        style = int(raw.get("style", 0))
    except (TypeError, ValueError) as exc:
        raise ButtonValidationError("按钮样式无效") from exc
    if style not in STYLE_VALUES:
        raise ButtonValidationError("按钮样式不受支持")

    action = raw.get("action")
    if not isinstance(action, dict):
        raise ButtonValidationError(f"按钮“{label}”缺少动作")
    action_type = str(action.get("type") or "").strip()
    if action_type not in ACTION_TYPES:
        raise ButtonValidationError(f"按钮“{label}”的动作类型无效")
    if action_type in FUNCTION_ACTIONS and not allow_functions:
        raise ButtonValidationError("配置已禁止插件功能按钮")
    value = _clean_text(
        action.get("value"), "按钮动作内容", maximum=1000, required=True
    )
    if action_type == "link":
        parsed = urlparse(value)
        allowed_schemes = {"https"} | ({"http"} if allow_http_links else set())
        if parsed.scheme.lower() not in allowed_schemes or not parsed.netloc:
            protocol = "HTTP/HTTPS" if allow_http_links else "HTTPS"
            raise ButtonValidationError(f"链接按钮必须使用有效的 {protocol} 地址")
    if action_type in {"show_preset", "callback_preset"} and not ID_PATTERN.fullmatch(
        value
    ):
        raise ButtonValidationError("目标菜单 ID 无效")
    if action_type == "callback_command":
        if value == "/" or (value.startswith("/") and value[1].isspace()):
            raise ButtonValidationError("请填写指令名称，可在空格后携带参数")
        if value.removeprefix("/").split()[0] in {"qqbtn_action", "qqbtn_llm"}:
            raise ButtonValidationError("回调不能执行插件内部动作指令")
    normalized_action: dict[str, Any] = {"type": action_type, "value": value}
    if action_type == "callback_llm":
        # 只给直接调用按钮加开关字段，避免改变其他按钮的签名导致旧菜单失效。
        normalized_action["at_user"] = action.get("at_user") is True

    permission = normalize_permission(raw.get("permission"))
    if (
        permission["type"] == PERMISSION_BOT_ADMIN
        and action_type not in FUNCTION_ACTIONS
    ):
        # 普通指令、输入框和链接不经过插件，无法校验 AstrBot 管理员身份。
        raise ButtonValidationError(
            f"按钮“{label}”：仅 AstrBot 管理员权限只能用于插件功能按钮和原生回调"
        )

    result = {
        "id": button_id,
        "label": label,
        "visited_label": visited_label,
        "style": style,
        "action": normalized_action,
        "permission": permission,
    }
    # 拦截开关和拒绝语不进签名，改动后已发出的旧菜单仍然有效；
    # 只有插件真的会拦人时才保存，没配置过拒绝语的按钮沿用旧版默认提示。
    if action_type in FUNCTION_ACTIONS:
        if (
            permission["type"] in INTERCEPTABLE_PERMISSIONS
            and raw.get("intercept") is True
        ):
            result["intercept"] = True
        if plugin_intercepts(result) and raw.get("deny_replies") is not None:
            result["deny_replies"] = _clean_deny_replies(raw["deny_replies"])
    return result


def normalize_preset(
    raw: Any,
    *,
    max_rows: int = 5,
    max_per_row: int = 5,
    allow_http_links: bool = False,
    allow_functions: bool = True,
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ButtonValidationError("菜单必须是对象")
    preset_id = _clean_text(raw.get("id") or new_id("menu"), "菜单 ID", maximum=48)
    if not ID_PATTERN.fullmatch(preset_id):
        raise ButtonValidationError("菜单 ID 只能包含字母、数字、下划线和短横线")
    image_url = _clean_text(raw.get("image_url"), "图片 URL", maximum=1000)
    if is_local_url(image_url):
        try:
            local_name(image_url)
        except MediaError as exc:
            raise ButtonValidationError(str(exc)) from exc
    elif is_media_url(image_url):
        if len(image_url) <= len(MEDIA_PREFIX):
            raise ButtonValidationError("素材库图片链接无效")
    elif image_url:
        parsed_image = urlparse(image_url)
        if parsed_image.scheme.lower() != "https" or not parsed_image.netloc:
            raise ButtonValidationError(
                "图片需填写公网 HTTPS URL、素材库链接或 local:// 本机图片"
            )
    try:
        image_width = int(raw.get("image_width", 600))
        image_height = int(raw.get("image_height", 300))
    except (TypeError, ValueError) as exc:
        raise ButtonValidationError("图片宽高必须是整数") from exc
    if not 1 <= image_width <= 4096 or not 1 <= image_height <= 4096:
        raise ButtonValidationError("图片宽高必须在 1～4096 像素之间")
    triggers = _clean_string_list(raw.get("triggers"), "自定义指令", maximum=20)
    for trigger in triggers:
        if not TRIGGER_PATTERN.fullmatch(trigger):
            raise ButtonValidationError(
                "自定义指令须以 / 开头，只能包含中英文、数字、下划线和短横线"
            )
        if trigger in {"/qqbtn_action", "/qqbtn_llm"}:
            raise ButtonValidationError(f"自定义指令与插件内置指令冲突：{trigger}")
    rows = raw.get("rows")
    if not isinstance(rows, list) or not rows:
        raise ButtonValidationError("菜单至少需要一行按钮")
    if len(rows) > max_rows:
        raise ButtonValidationError(f"菜单最多允许 {max_rows} 行")

    clean_rows: list[list[dict[str, Any]]] = []
    seen_button_ids: set[str] = set()
    for row_index, row in enumerate(rows, 1):
        if not isinstance(row, list) or not row:
            raise ButtonValidationError(f"第 {row_index} 行不能为空")
        if len(row) > max_per_row:
            raise ButtonValidationError(f"每行最多允许 {max_per_row} 个按钮")
        clean_row = []
        for raw_button in row:
            button = normalize_button(
                raw_button,
                allow_http_links=allow_http_links,
                allow_functions=allow_functions,
            )
            if button["id"] in seen_button_ids:
                raise ButtonValidationError(f"按钮 ID 重复：{button['id']}")
            seen_button_ids.add(button["id"])
            clean_row.append(button)
        clean_rows.append(clean_row)

    # 旧数据没有类型字段，一律视为通用菜单。
    kind = str(raw.get("kind") or MENU_GENERAL)
    if kind not in MENU_KINDS:
        raise ButtonValidationError("菜单类型无效")
    events: list[str] = []
    event_groups: list[str] = []
    expose_to_llm = bool(raw.get("expose_to_llm", False))
    if kind == MENU_EVENT:
        events = _clean_string_list(raw.get("events"), "触发事件", len(EVENT_LABELS))
        if not events:
            raise ButtonValidationError("事件菜单至少需要选择一个触发事件")
        unknown = [item for item in events if item not in EVENT_LABELS]
        if unknown:
            raise ButtonValidationError(f"不支持的触发事件：{unknown[0]}")
        # 按固定顺序保存，界面勾选顺序不影响数据。
        events = [item for item in EVENT_LABELS if item in events]
        if GROUP_EVENTS.intersection(events):
            event_groups = _clean_string_list(
                raw.get("event_groups"), "生效群", MAX_EVENT_GROUPS
            )
        # 事件菜单自动发送，不响应自定义指令，也不交给 LLM。
        triggers = []
        expose_to_llm = False

    return {
        "id": preset_id,
        "name": _clean_text(raw.get("name"), "菜单名称", maximum=64, required=True),
        "description": _clean_text(raw.get("description"), "菜单说明", maximum=240),
        "content": _clean_text(raw.get("content"), "消息正文", maximum=2000),
        "image_url": image_url,
        "image_width": image_width,
        "image_height": image_height,
        "kind": kind,
        "triggers": triggers,
        "events": events,
        "event_groups": event_groups,
        "enabled": bool(raw.get("enabled", True)),
        "expose_to_llm": expose_to_llm,
        "rows": clean_rows,
    }


def event_slots(preset: dict[str, Any]) -> set[tuple[str, str]]:
    """事件菜单占用的（事件, 群）位置；群为空字符串表示“所有群”。"""
    if preset.get("kind") != MENU_EVENT or not preset.get("enabled"):
        return set()
    slots = set()
    for event in preset["events"]:
        if event in GROUP_EVENTS and preset["event_groups"]:
            slots.update((event, group) for group in preset["event_groups"])
        else:
            slots.add((event, ""))
    return slots


def find_event_conflict(presets: list[dict[str, Any]]) -> str:
    """同一事件在同一层级（所有群 / 某个指定群）只能有一份启用的事件菜单。"""
    owners: dict[tuple[str, str], dict[str, Any]] = {}
    for preset in presets:
        for slot in sorted(event_slots(preset)):
            other = owners.get(slot)
            if other is None:
                owners[slot] = preset
                continue
            event, group = slot
            scope = f"群 {group}" if group else (
                "所有群" if event in GROUP_EVENTS else "私聊"
            )
            return (
                f"“{preset['name']}”与“{other['name']}”都在{scope}绑定了"
                f"“{EVENT_LABELS[event]}”，请停用其中一个或改成不同的生效群"
            )
    return ""


def clone_preset(preset: dict[str, Any]) -> dict[str, Any]:
    cloned = copy.deepcopy(preset)
    cloned["id"] = new_id("menu")
    cloned["name"] = f"{cloned['name'][:59]} - 副本"
    cloned["triggers"] = []
    if cloned.get("kind") == MENU_EVENT:
        # 副本与原菜单绑定的事件相同，先停用，避免直接冲突。
        cloned["enabled"] = False
    for row in cloned["rows"]:
        for button in row:
            button["id"] = new_id("btn")
    return cloned
