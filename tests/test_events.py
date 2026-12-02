import asyncio
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from core.events import (
    GROUP_MEMBER_INTENT,
    EventMenuDispatcher,
    event_target,
    pick_menu,
)
from core.models import ButtonValidationError, default_preset, normalize_preset
from core.sender import QQOfficialButtonSender
from core.storage import ButtonStorage


def event_menu(menu_id, events, groups=(), enabled=True):
    return default_preset() | {
        "id": menu_id,
        "name": menu_id,
        "kind": "event",
        "triggers": [],
        "events": list(events),
        "event_groups": list(groups),
        "enabled": enabled,
    }


class EventMenuModelTests(unittest.TestCase):
    def test_old_menus_become_general(self):
        raw = default_preset()
        raw.pop("kind")
        preset = normalize_preset(raw)
        self.assertEqual(preset["kind"], "general")
        self.assertEqual((preset["events"], preset["event_groups"]), ([], []))
        self.assertEqual(preset["triggers"], ["/菜单"])

    def test_event_menu_drops_triggers_and_llm_and_orders_events(self):
        raw = event_menu("welcome", ["friend_add", "member_join"], ["G1"])
        raw |= {"triggers": ["/欢迎"], "expose_to_llm": True}
        preset = normalize_preset(raw)
        self.assertEqual(preset["triggers"], [])
        self.assertFalse(preset["expose_to_llm"])
        self.assertEqual(preset["events"], ["member_join", "friend_add"])
        self.assertEqual(preset["event_groups"], ["G1"])

    def test_friend_only_menu_has_no_groups(self):
        preset = normalize_preset(event_menu("friend", ["friend_add"], ["G1"]))
        self.assertEqual(preset["event_groups"], [])

    def test_invalid_event_menus(self):
        for raw in (
            event_menu("empty", []),
            event_menu("unknown", ["member_kick"]),
            default_preset() | {"kind": "timer"},
        ):
            with self.subTest(raw=raw.get("events")), self.assertRaises(
                ButtonValidationError
            ):
                normalize_preset(raw)


class EventMenuStorageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.storage = ButtonStorage(Path(self.temp.name) / "buttons.json")

    async def asyncTearDown(self):
        self.temp.cleanup()

    async def test_same_slot_conflicts_but_other_scopes_do_not(self):
        await self.storage.save(event_menu("all", ["member_join"]))
        with self.assertRaisesRegex(ButtonValidationError, "所有群.*成员进群"):
            await self.storage.save(event_menu("all2", ["member_join"]))
        # 指定群与所有群、不同的指定群、停用的菜单都不冲突。
        await self.storage.save(event_menu("g1", ["member_join"], ["G1"]))
        await self.storage.save(event_menu("g2", ["member_join"], ["G2"]))
        await self.storage.save(event_menu("off", ["member_join"], enabled=False))
        with self.assertRaisesRegex(ButtonValidationError, "群 G1"):
            await self.storage.save(event_menu("g1b", ["member_join"], ["G1", "G3"]))
        # 修改自己不算冲突。
        await self.storage.save(event_menu("g1", ["member_join"], ["G1", "G4"]))

    async def test_friend_add_allows_one_menu(self):
        await self.storage.save(event_menu("f1", ["friend_add"]))
        with self.assertRaisesRegex(ButtonValidationError, "私聊"):
            await self.storage.save(event_menu("f2", ["friend_add"], ["G1"]))

    async def test_duplicate_event_menu_starts_disabled(self):
        await self.storage.save(event_menu("all", ["member_join"]))
        copied = await self.storage.duplicate("all")
        self.assertFalse(copied["enabled"])
        general = await self.storage.duplicate("starter_menu")
        self.assertTrue(general["enabled"])

    async def test_import_rejects_conflicts(self):
        with self.assertRaisesRegex(ValueError, "成员退群"):
            await self.storage.replace_all(
                [event_menu("a", ["member_leave"]), event_menu("b", ["member_leave"])]
            )


class PickMenuTests(unittest.TestCase):
    def test_scoped_menu_wins_and_falls_back_to_all_groups(self):
        menus = [
            normalize_preset(event_menu("all", ["member_join", "friend_add"])),
            normalize_preset(event_menu("g1", ["member_join"], ["G1"])),
            normalize_preset(event_menu("off", ["member_leave"], enabled=False)),
            normalize_preset(default_preset()),
        ]
        self.assertEqual(pick_menu(menus, "member_join", "G1")["id"], "g1")
        self.assertEqual(pick_menu(menus, "member_join", "G2")["id"], "all")
        self.assertEqual(pick_menu(menus, "friend_add", "")["id"], "all")
        self.assertIsNone(pick_menu(menus, "member_leave", "G1"))
        self.assertIsNone(pick_menu(menus, "bot_join", "G1"))

    def test_event_target_reads_trigger_user(self):
        bot = types.SimpleNamespace(
            event_id="E1", group_openid="G1", op_member_openid="U1"
        )
        self.assertEqual(
            vars(event_target("bot_join", bot)),
            {"group_openid": "G1", "group_member_openid": "U1", "event_id": "E1"},
        )
        member = {"group_openid": "G1", "member_openid": "U2", "_event_id": "E2"}
        self.assertEqual(event_target("member_leave", member).group_member_openid, "U2")
        friend = types.SimpleNamespace(event_id="E3", openid="U3")
        self.assertEqual(
            vars(event_target("friend_add", friend)),
            {"user_openid": "U3", "event_id": "E3"},
        )
        self.assertIsNone(event_target("member_join", {"member_openid": "U2"}))


class FakeAPI:
    def __init__(self, fail_passive=False):
        self.calls = []
        self.fail_passive = fail_passive

    async def _post(self, scene, kwargs):
        if self.fail_passive and kwargs.get("event_id"):
            raise RuntimeError("event_id 不能用于被动回复")
        self.calls.append((scene, kwargs))
        return {"id": "sent"}

    async def post_group_message(self, **kwargs):
        return await self._post("group", kwargs)

    async def post_c2c_message(self, **kwargs):
        return await self._post("c2c", kwargs)


class DispatcherTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        storage = ButtonStorage(Path(self.temp.name) / "buttons.json")
        await storage.save(
            event_menu("welcome", ["member_join", "friend_add"])
            | {"content": "欢迎 {{at}}"}
        )
        self.api = FakeAPI()
        self.previous = AsyncMock()
        connection = types.SimpleNamespace(parser={}, state=types.SimpleNamespace())
        self.client = types.SimpleNamespace(
            api=self.api,
            _connection=connection,
            on_group_member_add=self.previous,
            intents=1 << 25,
        )
        self.platform = types.SimpleNamespace(
            meta=lambda: types.SimpleNamespace(id="qq", name="qq_official_webhook"),
            client=self.client,
        )
        self.allowed = AsyncMock(return_value=True)
        self.plugin = types.SimpleNamespace(
            storage=storage,
            sender=QQOfficialButtonSender(
                signing_secret=storage.signing_secret, action_command="/qqbtn_action"
            ),
            callback_allowed=self.allowed,
            context=types.SimpleNamespace(
                platform_manager=types.SimpleNamespace(get_insts=lambda: [self.platform])
            ),
        )
        self.logs = []
        self.dispatcher = EventMenuDispatcher(self.plugin, self.logs.append)

    async def asyncTearDown(self):
        self.temp.cleanup()

    async def test_member_join_sends_passive_menu_with_mention(self):
        data = {"group_openid": "G1", "member_openid": "U1", "_event_id": "E1"}
        self.assertTrue(await self.dispatcher.handle(self.platform, "member_join", data))
        scene, payload = self.api.calls[0]
        self.assertEqual(scene, "group")
        self.assertEqual((payload["group_openid"], payload["event_id"]), ("G1", "E1"))
        self.assertIn('<qqbot-at-user id="U1" />', payload["markdown"]["content"])
        self.assertNotIn("msg_id", payload)

    async def test_friend_add_sends_in_private_chat(self):
        data = types.SimpleNamespace(event_id="E2", openid="U2")
        self.assertTrue(await self.dispatcher.handle(self.platform, "friend_add", data))
        self.assertEqual(self.api.calls[0][0], "c2c")
        self.assertEqual(self.api.calls[0][1]["openid"], "U2")

    async def test_disabled_session_or_unbound_event_sends_nothing(self):
        data = {"group_openid": "G1", "member_openid": "U1", "_event_id": "E1"}
        self.assertFalse(await self.dispatcher.handle(self.platform, "member_leave", data))
        self.allowed.return_value = False
        self.assertFalse(await self.dispatcher.handle(self.platform, "member_join", data))
        self.assertEqual(self.api.calls, [])

    async def test_passive_failure_retries_as_active_message(self):
        self.api.fail_passive = True
        data = {"group_openid": "G1", "member_openid": "U1", "_event_id": "E1"}
        self.assertTrue(await self.dispatcher.handle(self.platform, "member_join", data))
        self.assertEqual(len(self.api.calls), 1)
        self.assertNotIn("event_id", self.api.calls[0][1])

    async def test_bind_chains_previous_handler_and_unbind_restores(self):
        await self.dispatcher.bind_available()
        parsers = self.client._connection.parser
        self.assertIn("group_member_add", parsers)
        self.assertIn("group_member_remove", parsers)
        handler = self.client.on_group_member_add
        self.assertIsNot(handler, self.previous)
        data = {"group_openid": "G1", "member_openid": "U1", "_event_id": "E1"}
        await handler(data)
        await asyncio.gather(*self.dispatcher._tasks)
        self.previous.assert_awaited_once_with(data)
        self.assertEqual(len(self.api.calls), 1)
        self.dispatcher.unbind()
        self.assertIs(self.client.on_group_member_add, self.previous)
        self.assertFalse(hasattr(self.client, "on_group_add_robot"))

    async def test_existing_parser_from_other_plugin_is_kept(self):
        other = object()
        self.client._connection.parser["group_member_add"] = other
        await self.dispatcher.bind_available()
        self.assertIs(self.client._connection.parser["group_member_add"], other)

    async def test_bind_restores_class_parsers_removed_by_other_plugin(self):
        from botpy.connection import ConnectionState

        saved = {
            name: ConnectionState.__dict__.get(name)
            for name in ("parse_group_member_add", "parse_group_member_remove")
        }
        try:
            for name in saved:
                if saved[name] is not None:
                    delattr(ConnectionState, name)
            await self.dispatcher.bind_available()
            for name in saved:
                self.assertTrue(hasattr(ConnectionState, name))
        finally:
            for name, value in saved.items():
                if value is not None:
                    setattr(ConnectionState, name, value)

    async def test_background_errors_are_logged(self):
        self.allowed.side_effect = RuntimeError("会话配置读取失败")
        await self.dispatcher.bind_available()
        data = {"group_openid": "G1", "member_openid": "U1", "_event_id": "E1"}
        await self.client.on_group_member_add(data)
        await asyncio.gather(*self.dispatcher._tasks)
        self.assertTrue(any("会话配置读取失败" in line for line in self.logs))
        self.previous.assert_awaited_once_with(data)

    async def test_websocket_intents_only_added_when_member_events_used(self):
        self.platform.meta = lambda: types.SimpleNamespace(id="qq", name="qq_official")
        self.platform.intents = types.SimpleNamespace(value=1 << 25)
        await self.dispatcher.bind_available()
        self.assertTrue(self.client.intents & GROUP_MEMBER_INTENT)
        self.assertTrue(self.platform.intents.value & GROUP_MEMBER_INTENT)

        self.dispatcher.unbind()
        await self.plugin.storage.delete("welcome")
        self.client.intents = 1 << 25
        await self.dispatcher.bind_available()
        self.assertEqual(self.client.intents, 1 << 25)


if __name__ == "__main__":
    unittest.main()
