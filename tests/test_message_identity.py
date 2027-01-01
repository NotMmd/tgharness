"""Keep Telegram reply namespaces and observable message identities distinct."""
import unittest
from io import BytesIO
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, patch

from pyrogram import Client, raw, types
from pyrogram.raw.core import TLObject

from tgharness.core import policy, receipts, views
from tgharness.operations import context, preview, recheck

r = raw.types


def wire(obj):
    return TLObject.read(BytesIO(obj.write()))


class Identity(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.app = Client("offline", in_memory=True, fetch_replies=0)
        self.app.me = types.User(id=202, first_name="Test")
        self.app.get_me = AsyncMock(return_value=self.app.me)
        channel = r.Channel(id=1234567890, title="Forum", megagroup=True, forum=True,
                            photo=r.ChatPhotoEmpty(), date=1)
        self.chats = {channel.id: wire(channel)}
        self.users = {88: wire(r.User(id=88, first_name="Test"))}
        self.fields = dict(id=55, date=1700000000, from_id=r.PeerUser(user_id=88),
                           peer_id=r.PeerChannel(channel_id=channel.id))

    async def parse(self, **kw):
        msg = (r.MessageService(**self.fields, **kw) if "action" in kw
               else r.Message(**self.fields, message="", **kw))
        return await types.Message._parse(self.app, wire(msg), self.users, self.chats, replies=0)

    async def test_reply_namespaces(self):
        versions = set()
        for fields in [dict(forum_topic=True), dict(reply_to_scheduled=True),
                       dict(reply_to_peer_id=r.PeerUser(user_id=12)),
                       dict(reply_to_peer_id=r.PeerUser(user_id=13)), {}]:
            msg = await self.parse(reply_to=r.MessageReplyHeader(reply_to_msg_id=7, **fields))
            versions.add(views.observed_version(msg, 202))
            self.app.get_messages = AsyncMock(return_value=types.Message(id=7, chat=msg.chat, text="ordinary"))
            with patch.object(context, "linked_message", AsyncMock(return_value=(msg.chat, msg))):
                data, _ = await context.message_context(self.app, "t.me/example/55", focus="reply")
            with self.subTest(fields=fields):
                self.assertEqual(bool(data["parents"]), not fields)
                self.assertEqual(self.app.get_messages.await_count, int(not fields))
                self.assertEqual(recheck.local_parent(msg), None if fields else "7")
                self.assertEqual(views.project(msg, views.BRIEF).get("reply_to"), None if fields else "7")
        self.assertEqual(len(versions), 5)

    async def test_general_roundtrip(self):
        msg = await self.parse()
        self.app.get_forum_topic = AsyncMock(return_value=Obj(message_thread_id=1, is_closed=False))
        self.app.get_messages = AsyncMock(return_value=msg)
        cfg = Obj(account=lambda name: Obj(kind="user", protocol="mtproto", verify_sender=lambda *args: None))
        args = dict(operation="send", chat_id=msg.chat.id, text="reply", reply_to_message_id=55, topic=1)
        self.assertEqual(views.topic(msg), 1)
        with patch.object(context, "chat_metadata", AsyncMock(return_value=msg.chat)):
            await policy.prepare(cfg, self.app, "work", args, None)
        effect = dict(chat_id=str(msg.chat.id), sender_id="88", reply_to=None, topic=1)
        self.assertTrue(receipts.matches_scope(msg, effect, 55))
        self.assertFalse(receipts.matches_scope(msg, dict(effect, topic=55), 55))

    async def test_animated_group_photo(self):
        photo = r.Photo(id=13, access_hash=1, file_reference=b"abc", date=1700000000, dc_id=2,
                        sizes=[r.PhotoSize(type="m", w=90, h=90, size=773), r.PhotoSize(type="x", w=320, h=320, size=4096)],
                        video_sizes=[r.VideoSize(type="u", w=200, h=200, size=9000)])
        action = r.MessageActionChatEditPhoto(photo=photo)
        a, b = await self.parse(action=action), await self.parse(action=action)
        with self.subTest("stable version"):
            self.assertEqual(views.observed_version(a, 202), views.observed_version(b, 202))
        thumb, source = preview._select(a, False)
        self.assertEqual((source, thumb.file_size), ("thumbnail", 773))

    async def test_structured_media_versions(self):
        def text(s):
            return r.TextWithEntities(text=s, entities=[])

        def poll(n):
            answers = [r.PollAnswer(option=b"a", text=text("am")), r.PollAnswer(option=b"b", text=text("pm"))]
            p = r.Poll(id=123, hash=7, question=text(str(n)), answers=answers)
            return r.MessageMediaPoll(poll=p, results=r.PollResults())

        for make in [poll, lambda i: r.MessageMediaGeo(geo=r.GeoPoint(lat=float(i), long=4., access_hash=1)),
                     lambda i: r.MessageMediaGeoLive(geo=r.GeoPoint(lat=float(i), long=4., access_hash=1), period=3600),
                     lambda i: r.MessageMediaContact(first_name=str(i), last_name="", phone_number="000", user_id=1, vcard="")]:
            a, b = await self.parse(media=make(1)), await self.parse(media=make(2))
            with self.subTest(kind=a.media):
                self.assertNotEqual(views.observed_version(a, 202), views.observed_version(b, 202))
