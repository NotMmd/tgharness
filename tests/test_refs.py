import unittest
import importlib.util
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock

from tgharness.core.errors import HarnessError


class NativeRefs(unittest.IsolatedAsyncioTestCase):
    def test_grammar(self):
        from tgharness.core import refs
        for chat in (12, -22, -1001234567890):
            ref = refs.format_ref(9007199254740993, chat, 42, None)
            self.assertEqual(refs.parse_ref(ref), (9007199254740993, chat, 42, None))
        for bad in ("m1:1:0:42", "m1:01:12:42", "m1:1:12:42:0", "m1:1:12:-4", "m1:1:12:42\n",
                    "m1:1:12:2147483648", "m1:1:12:۴۲", "m2:1:12:42", "m1:1:12:42:1:7", "42"):
            with self.subTest(bad=bad), self.assertRaises(HarnessError):
                refs.parse_ref(bad)

    async def test_two_chats_same_number_and_revoked_scope(self):
        from tgharness.core.refs import inspect_message
        async def fetch(chat, message_ids, replies):
            return Obj(id=42, chat=Obj(id=chat), text=str(chat), empty=False)
        app = Obj(get_me=AsyncMock(return_value=Obj(id=101)),
                  get_chat=AsyncMock(side_effect=lambda cid, **kw: Obj(id=cid)),
                  get_messages=AsyncMock(side_effect=fetch))
        for cid in (12, 13):
            result, _ = await inspect_message(app, "inspect", {"ref": f"m1:101:{cid}:42", "_allowed": [str(cid)]}, "a")
            self.assertEqual(result["text"], str(cid))
        with self.assertRaises(HarnessError) as err:
            await inspect_message(app, "inspect", {"ref": "m1:101:13:42", "_allowed": ["12"]}, "a")
        self.assertEqual(err.exception.code, "ACCESS_DENIED")
        self.assertEqual(app.get_messages.await_count, 2)

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "install mcp")
    def test_bounded_shortcuts_expire_and_are_isolated(self):
        from tgharness.mcp_server import Bridge
        from unittest.mock import patch as clock
        a, b = Bridge(["work:12", "home:12"]), Bridge(["work:12"])
        with clock("time.monotonic", return_value=20) as timer:
            first = a.shorten("work", "m1:202:12:1")
            self.assertTrue(first.startswith("msg_"))
            for bridge, account in ((b, "work"), (a, "home")):
                with self.assertRaises(HarnessError) as err:
                    bridge.expand(account, first)
                self.assertEqual(err.exception.code, "REF_EXPIRED")
            self.assertEqual(a.expand("work", first), "m1:202:12:1")
            for i in range(2, 258):
                last = a.shorten("work", f"m1:202:12:{i}")
            self.assertEqual(len(a.shortcuts), 256)
            with self.assertRaises(HarnessError):
                a.expand("work", first)
            timer.return_value += 900
            with self.assertRaises(HarnessError):
                a.expand("work", last)

    async def test_source_and_discussion_are_independently_scoped(self):
        from tgharness.core.mcp_scope import scoped_read
        channel = Obj(id=-1001234567890, type=Obj(name="CHANNEL"))
        app = Obj(get_me=AsyncMock(return_value=Obj(id=101)), get_chat=AsyncMock(return_value=channel),
                  get_messages=AsyncMock(return_value=Obj(chat=channel, id=7, empty=False)),
                  get_discussion_message=AsyncMock(return_value=Obj(chat=Obj(id=13), id=42, empty=False)),
                  get_discussion_replies=AsyncMock())
        req = {"op": "replies", "allowed": [str(channel.id)], "inputs": {"ref": f"m1:101:{channel.id}:7"}}
        with self.assertRaises(HarnessError) as err:
            await scoped_read(app, req, "work")
        self.assertEqual(err.exception.code, "ACCESS_DENIED")
        app.get_discussion_replies.assert_not_called()
