"""Pure offline tests including optional SDK round-trip. No network or real credentials."""

from importlib.util import find_spec
import json
import os
from pathlib import Path
import tempfile
from threading import Event
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import bot


CFG = {"app_id": "cli_offline", "app_secret": "fake-secret-for-local-test", "open_id": "ou_me"}
MSG = {
    "title": "测试",
    "body": "<text>\n第二行",
    "color": "red",
    "actions": [{"label": "现在还成立吗？", "text": "复核 600000"}],
}


def event(user="ou_me", app="cli_offline", chat="p2p", text="帮助", kind="user"):
    sender = NS(sender_type=kind, sender_id=NS(open_id=user))
    msg = NS(chat_type=chat, message_id="om_1", message_type="text", content=json.dumps({"text": text}))
    return NS(header=NS(app_id=app), event=NS(sender=sender, message=msg))


def click(user="ou_me", app="cli_offline"):
    return NS(
        header=NS(app_id=app, event_id="e1"),
        event=NS(operator=NS(open_id=user), action=NS(tag="button", value={"gutan": "复核 600000"})),
    )


class BotTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        config = patch.object(bot, "CONFIG", Path(temp.name) / "gutan" / "feishu.json")
        config.start()
        self.addCleanup(config.stop)
        # Ignore any runtime environment and never read real config.
        env = patch.dict(os.environ, {bot.ENV + "ENABLED": "0"})
        env.start()
        self.addCleanup(env.stop)
        self.b = bot.Bot(Mock(return_value=MSG))

    def test_disabled(self):
        with patch.object(self.b, "_launch") as launch:
            self.b.start()
            self.assertFalse(self.b.send(MSG))
            self.assertFalse(self.b.status()["enabled"])
            self.assertFalse(self.b.status()["connected"])
            launch.assert_not_called()

    def test_long_cards_keep_all_text_in_mobile_sized_blocks(self):
        for body in (
            "甲" * 440,
            "中" * 512 + "末行",
            "行一\n\n" + "📊" * 511 + " 📈\n结尾",
            ("中 · 文。" * 300) + "回执",
        ):
            parts = bot._card({**MSG, "body": body})["body"]["elements"]
            self.assertEqual(parts[-1]["tag"], "button")
            chunks = [x["text"]["content"] for x in parts[:-1]]
            self.assertEqual("".join(chunks), body)
            self.assertTrue(all(0 < len(c.encode("utf-16-le")) <= 880 for c in chunks))
            self.assertTrue(all(x["text"]["tag"] == "plain_text" for x in parts[:-1]))

    @unittest.skipIf(os.name == "nt", "POSIX permissions")
    def test_local_config_permissions(self):
        os.environ.pop(bot.ENV + "ENABLED")
        bot._save(CFG)
        self.assertEqual(bot.CONFIG.stat().st_mode & 0o777, 0o600)
        self.assertEqual(bot._credentials(), CFG)
        bot.CONFIG.chmod(0o644)
        with patch.object(self.b, "_launch") as launch:
            self.b.start()
            self.assertFalse(self.b.status()["enabled"])
            self.assertNotIn(CFG["app_secret"], str(self.b.status()))
            launch.assert_not_called()

    def test_environment_and_start_once(self):
        env = {bot.ENV + k.upper(): v for k, v in CFG.items()}
        env[bot.ENV + "ENABLED"] = "1"
        with patch.dict(os.environ, env), patch.object(self.b, "_launch") as launch:
            self.b.start()
            self.b.start()
            launch.assert_called_once()
            self.assertTrue(self.b.status()["enabled"])
            self.assertNotIn(CFG["open_id"], str(self.b.status()))

    def test_only_intended_private_human_once(self):
        self.b._cfg = CFG.copy()
        for wrong in [
            event("ou_other"),
            event(chat="group"),
            event(app="cli_other"),
            event(kind="app"),
            event(text=""),
            event(text="a" * 514),
            NS(),
        ]:
            self.b._receive(wrong)
        self.assertTrue(self.b._queue.empty())
        self.b._receive(event())
        self.b._receive(event())
        self.assertEqual(self.b._queue.get_nowait(), "帮助")
        self.assertTrue(self.b._queue.empty())

    def test_pair_only_matching_private_code(self):
        self.b._cfg = {"app_id": CFG["app_id"], "app_secret": CFG["app_secret"]}
        self.b._pair_code = "配对 abc"
        self.b._receive(event(chat="group", text=self.b._pair_code))
        self.b._receive(event(text="wrong"))
        self.assertFalse(self.b._paired.is_set())
        self.b._receive(event(text=self.b._pair_code))
        self.b._receive(event("ou_other", text=self.b._pair_code))
        self.assertEqual(self.b._cfg["open_id"], CFG["open_id"])
        self.assertTrue(self.b._paired.is_set())
        self.assertFalse(self.b._action(click()))
        self.assertFalse(self.b.send(MSG))

    def test_authorized_card_only(self):
        self.b._cfg = CFG.copy()
        self.assertFalse(self.b._action(click("ou_other")))
        self.assertFalse(self.b._action(click(app="cli_wrong")))
        self.assertTrue(self.b._action(click()))
        self.assertFalse(self.b._action(click()))
        self.assertEqual(self.b._queue.get_nowait(), "复核 600000")
        self.assertTrue(self.b._queue.empty())

    def test_card_plaintext(self):
        card = bot._card(MSG)
        self.assertFalse(card["config"]["enable_forward"])
        self.assertEqual(card["body"]["elements"][0]["text"], {"tag": "plain_text", "content": MSG["body"]})
        self.assertEqual(card["body"]["elements"][1]["behaviors"][0]["value"], {"gutan": "复核 600000"})

    def test_busy_analyst_does_not_block_local_or_repeat_cloud_commands(self):
        self.b._cfg = CFG.copy()
        started, release = Event(), Event()

        def handle(text):
            if text == "研判 热点":
                started.set()
                release.wait(2)
            return {"title": text}

        self.b.handle = Mock(side_effect=handle)
        self.b.send = Mock(return_value=True)

        def dispatch(tag, text):
            self.assertTrue(self.b._accept(tag, text))
            self.b._dispatch(self.b._queue.get_nowait())

        try:
            dispatch("r1", "研判 热点")
            self.assertTrue(started.wait(1))
            dispatch("r2", "研判 热点")
            dispatch("local", "报价 000001")
            self.assertEqual(self.b.handle.call_count, 2)
            self.assertEqual(self.b.send.call_args.args[0]["title"], "报价 000001")
            self.assertFalse(self.b._accept("r1", "研判 热点"))
        finally:
            release.set()
            self.b._queue.join()
        self.assertEqual(self.b.send.call_count, 3)
        self.assertIn("研判暂忙", [call.args[0]["title"] for call in self.b.send.call_args_list])

    @unittest.skipUnless(find_spec("lark_oapi"), "Optional Feishu SDK is not installed")
    def test_offline_sdk_roundtrip(self):
        import lark_oapi as lark

        self.b._cfg = CFG.copy()
        with (
            patch.object(lark.ws.Client, "start") as start,
            patch.object(bot, "Thread"),
            patch("socket.socket.connect", side_effect=AssertionError("offline only")),
        ):
            self.b._listen()
            start.assert_called_once()
            dispatcher = self.b._ws._event_handler

            def dispatch(kind, payload):
                return dispatcher._do_without_validation(
                    json.dumps(
                        {
                            "schema": "2.0",
                            "header": {"app_id": "cli_offline", "event_type": kind, "event_id": "e1"},
                            "event": payload,
                        },
                        default=vars,
                    ).encode()
                )

            dispatch("im.message.receive_v1", event().event)
            self.assertEqual(self.b._queue.get_nowait(), "帮助")
            ack = dispatch("card.action.trigger", click().event)
            self.assertEqual(ack.toast.type, "info")
            self.assertEqual(self.b._queue.get_nowait(), "复核 600000")
            # Replay the native 2.0 callback payload taken directly from a rendered button.
            menu = bot._card(
                {
                    "title": "股探研判",
                    "color": "blue",
                    "layout": {"kind": "menu", "code": "", "ready": True, "mode": "智能解读"},
                }
            )
            buttons = [b for b in menu["body"]["elements"] if b["tag"] == "button"]
            action = buttons[0]["behaviors"][0]
            self.assertEqual(action["type"], "callback")
            self.assertEqual(action["value"]["gutan"], "研判 综合")
            payload = click().event
            payload.action.value = action["value"]
            self.b._seen.clear()
            self.assertEqual(dispatch("card.action.trigger", payload).toast.type, "info")
            self.assertEqual(self.b._queue.get_nowait(), "研判 综合")
            self.assertEqual(dispatch("card.action.trigger", payload).toast.type, "warning")
            self.assertTrue(self.b._queue.empty())
            with patch.object(self.b._api.im.v1.message, "create") as create:
                create.return_value.success.return_value = True
                self.assertTrue(self.b.send(MSG))
                req = create.call_args.args[0]
                self.assertEqual(req.receive_id_type, "open_id")
                self.assertEqual(req.request_body.receive_id, "ou_me")
                self.assertEqual(req.request_body.msg_type, "interactive")
                self.assertEqual(json.loads(req.request_body.content), bot._card(MSG))
                self.assertIsNone(req.request_body.uuid)
                for bad in (None, 1234, "0" * 31, "g" * 32, "a" * 33):
                    self.assertFalse(self.b.send({**MSG, "_dedup": bad}))
                create.assert_called_once()
                ident = "abcdeF09" * 4
                for _ in range(2):
                    self.assertTrue(self.b.send({**MSG, "_dedup": ident}))
                    sent = create.call_args.args[0].request_body
                    self.assertEqual(sent.uuid, ident)
                    self.assertNotIn(ident, sent.content)
                create.side_effect = RuntimeError(CFG["app_secret"])
                self.assertFalse(self.b.send(MSG))
                self.assertNotIn(CFG["app_secret"], str(self.b.status()))


if __name__ == "__main__":
    unittest.main()
