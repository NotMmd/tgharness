"""Exercise the installed fork up to a disconnected Session.send boundary."""
import asyncio
import unittest
from contextlib import ExitStack
from io import BytesIO
from tempfile import NamedTemporaryFile
from types import MethodType, SimpleNamespace as Obj
from unittest.mock import AsyncMock, patch

from pyrogram import Client, enums, errors, raw, types
from pyrogram.raw.core import TLObject
from pyrogram.session import Session

from tgharness.core import policy, receipts, review
from tgharness.core.errors import HarnessError
from tgharness.operations.reactions import inspect_reactions

r = raw.types


def wire(obj):
    return TLObject.read(BytesIO(obj.write()))


class ReviewedWire(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        app = self.app = Client("offline", in_memory=True, fetch_replies=0, sleep_threshold=10)
        app.is_connected = True
        app.me = types.User(id=202, first_name="Me")
        app.fetch_peers = AsyncMock(return_value=False)
        app.resolve_peer = AsyncMock(return_value=r.InputPeerChat(chat_id=1))
        app.session = Obj(client=app, is_connected=asyncio.Event(), WAIT_TIMEOUT=1, send=self.send)
        app.session.is_connected.set()
        app.session.invoke = MethodType(Session.invoke, app.session)
        app.save_file = AsyncMock(side_effect=lambda stream, **kw: r.InputFileBig(
            id=90, parts=1, name=stream.name) if stream else None)
        app.get_messages = AsyncMock(side_effect=self.read)
        self.sent = []
        self.failure = None
        self.mapping = [42]
        self.order = [41, 42]

    async def send(self, query, timeout):
        q = wire(query)
        if isinstance(q, raw.functions.messages.UploadMedia):
            self.assertEqual(q.media.file.id, 90)
            return Obj(photo=Obj(id=825, access_hash=3, file_reference=b"ref"))
        self.sent.append(q)
        if self.failure and (isinstance(self.failure, TimeoutError) or len(self.sent) == 1):
            raise self.failure
        if self.mapping == "short":
            return wire(r.UpdateShortSentMessage(id=42, pts=1, pts_count=1, date=1, out=True))
        rows = [r.UpdateMessageID(random_id=q.random_id + 1, id=43)]
        rows.extend(r.UpdateMessageID(random_id=q.random_id, id=mid) for mid in self.mapping)
        for mid in self.order:
            media = None
            if isinstance(getattr(q, "media", None), r.InputMediaPhoto):
                size = r.PhotoSize(type="m", w=16, h=16, size=3)
                photo = r.Photo(id=783 + mid, access_hash=3, file_reference=b"ref", date=1, sizes=[size], dc_id=1)
                media = r.MessageMediaPhoto(photo=photo)
            elif isinstance(q, raw.functions.messages.SendMedia):
                attrs = [r.DocumentAttributeFilename(file_name="demo.bin")]
                if self.operation == "send_media":
                    attrs.append(r.DocumentAttributeVideo(duration=1, w=16, h=16))
                doc = r.Document(id=900 + mid, access_hash=1, file_reference=b"x", date=1, dc_id=1,
                                 mime_type=q.media.mime_type, size=3, attributes=attrs)
                media = r.MessageMediaDocument(document=doc)
            dest = r.PeerUser(user_id=202) if isinstance(q.peer, (r.InputPeerSelf, r.InputPeerUser)) else r.PeerChat(chat_id=1)
            msg = r.Message(id=mid, date=1, peer_id=dest, from_id=r.PeerUser(user_id=202),
                            out=True, message=q.message, media=media, entities=q.entities or None)
            rows.append(r.UpdateNewMessage(message=msg, pts=mid, pts_count=1))
        self.result = wire(r.Updates(updates=rows, chats=[r.ChatEmpty(id=1)],
                                     users=[r.User(id=202, first_name="Me", is_self=True)], date=1, seq=1))
        return self.result

    async def read(self, chat_id, message_ids, replies):
        if self.mapping == "short":
            return Obj(id=message_ids, text=self.sent[0].message, chat=Obj(id=chat_id), from_user=self.app.me)
        msg = next(u.message for u in self.result.updates if hasattr(u, "message") and u.message.id == message_ids)
        return await types.Message._parse(self.app, msg, {202: self.result.users[0]}, {1: self.result.chats[0]}, replies=0)

    async def execute(self, operation, text="hello", emoji=False):
        self.operation = operation
        self.sent.clear()
        self.app.get_messages.reset_mock()
        effect = dict(account="work", sender_id="202", chat_id="-1", topic=None, reply_to=None, silent=False,
                      operation=operation, text=text, caption=text, media_type="video", file=dict(name="demo.bin", size=3))
        with BytesIO(b"abc") as stream, patch.object(review, "claim"), patch.object(review, "finish"):
            stream.name = "demo.bin"
            content = stream
            if emoji:
                effect["custom_emoji"] = [dict(id="456", offset=4, length=2)]
                content = [types.MessageEntity(type=enums.MessageEntityType.CUSTOM_EMOJI,
                                               offset=4, length=2, custom_emoji_id="456")]
            return await receipts.execute(None, self.app, effect, "plan", "request", content)

    async def test_operator_write_once(self):
        from tgharness.core.gateway import dispatch_convenience
        for op in ("send", "edit", "forward", "delete"):
            for failure in (TimeoutError(), errors.FloodWait(2)):
                with self.subTest(op=op, failure=type(failure)), patch("asyncio.sleep", AsyncMock()) as sleep:
                    self.sent.clear()
                    async def fail(query, timeout):
                        self.sent.append(wire(query))
                        if len(self.sent) > 1:
                            self.fail("replayed a write")
                        raise failure

                    self.app.session.send = fail
                    args = dict(chat_id=-1, message_id=42, text="test", from_chat_id=-2, message_ids=[42])
                    with self.assertRaises(type(failure)):
                        await dispatch_convenience(self.app, op, args)
                    self.assertEqual(len(self.sent), 1)
                    sleep.assert_not_awaited()
                    self.assertEqual(self.app.sleep_threshold, 10)

    async def test_operator_edit_and_forward_acknowledgements(self):
        from tgharness.core.gateway import dispatch

        async def reply(query, timeout):
            q = wire(query)
            self.sent.append(q)
            edit = isinstance(q, raw.functions.messages.EditMessage)
            update = r.UpdateEditMessage if edit else r.UpdateNewMessage
            rows = []
            if not edit and mode != "unmapped":
                rows.extend(r.UpdateMessageID(random_id=rid, id=42+i) for i, rid in enumerate(q.random_id))
            for mid in order:
                msg = r.Message(id=mid, date=1, peer_id=r.PeerChat(chat_id=2 if mode == "foreign" else 1),
                                from_id=r.PeerUser(user_id=202), out=True, message=getattr(q, "message", "body"))
                rows.append(update(message=msg, pts=mid, pts_count=1))
            return wire(r.Updates(updates=rows, chats=[r.ChatEmpty(id=1)],
                                  users=[r.User(id=202, first_name="Me", is_self=True)], date=1, seq=1))

        self.app.session.send = reply
        for op, ids in (("edit", 32), ("forward", 32), ("forward", [32, 33])):
            args = dict(chat_id=-1, from_chat_id=-2, message_ids=ids, message_id=42, text="  😀 **bold**  \n")
            for mode, order in (("mixed", [43, 41, 42]), ("empty", []), ("duplicate", [42, 42]),
                                ("foreign", [42, 43]), ("unmapped", [42, 43])):
                if mode == "unmapped" and op == "edit":
                    continue
                with self.subTest(op=op, ids=ids, mode=mode):
                    result = await dispatch(self.app, op, args)
                    if mode != "mixed":
                        self.assertFalse(result["ok"], result)
                        self.assertEqual(result["error"]["code"], "OUTCOME_UNKNOWN")
                        continue
                    self.assertTrue(result["ok"], result)
                    if isinstance(ids, list):
                        self.assertEqual([m["id"] for m in result["data"]], [42, 43])
                    else:
                        self.assertEqual(result["data"]["id"], 42)
                    if op == "edit":
                        q = self.sent[-1]
                        self.assertEqual(q.message, "  😀 bold  \n")
                        self.assertEqual(q.entities[0].offset, 5)

    async def test_local_send_preserves_padding_and_formatting(self):
        from tgharness.core.gateway import dispatch_convenience
        await dispatch_convenience(self.app, "send", dict(chat_id=-1, text="  😀 **bold**  \n"))
        sent = self.sent[-1]
        self.assertEqual(sent.message, "  😀 bold  \n")
        entity, = sent.entities
        self.assertIsInstance(entity, r.MessageEntityBold)
        self.assertEqual((entity.offset, entity.length), (5, 4))

    async def test_local_send_mapping_caption_and_timeout(self):
        from tgharness.core.gateway import dispatch_convenience
        with NamedTemporaryFile(suffix=".mp4") as f:
            f.write(b"abc")
            f.flush()
            self.app.save_file = AsyncMock(side_effect=lambda path, **kw: r.InputFileBig(
                id=90, parts=1, name="demo.bin") if path else None)
            for op in ("send", "upload", "send_media"):
                with self.subTest(op=op):
                    self.operation = op
                    body = "  hello  \n"
                    args = dict(chat_id=-1, file=f.name, media_type="video_note", text=body, caption=body)
                    msg, _ = await dispatch_convenience(self.app, op, args)
                    self.assertEqual(self.sent[-1].message, body)
                    self.assertEqual(msg.id, 42)
        self.failure = TimeoutError()
        self.sent.clear()
        with patch("pyrogram.session.session.asyncio.sleep", AsyncMock()), self.assertRaises(TimeoutError):
            await dispatch_convenience(self.app, "send", dict(chat_id=-1, text="hello"))
        self.assertEqual(len(self.sent), 1)

    async def test_self_on_connect_only_client(self):
        from tgharness.core.gateway import dispatch
        self.app.me = None
        self.app.get_me = AsyncMock(return_value=types.User(id=202, first_name="Me"))
        self.app.resolve_peer.side_effect = lambda ref: (r.InputPeerUser(user_id=202, access_hash=1)
                                                        if ref == 202 else r.InputPeerSelf())
        self.app.get_messages = AsyncMock(return_value=types.Message(id=42, chat=types.Chat(id=202)))
        for alias in ("me", "self"):
            with self.subTest(alias=alias):
                result = await dispatch(self.app, "get_messages", dict(chat_id=alias, message_ids=42))
                self.assertTrue(result["ok"], result)
                self.app.get_messages.assert_awaited_with(chat_id=202, message_ids=42, replies=1)
        self.order = [42]
        result = await dispatch(self.app, "send", dict(chat_id="me", text="hello"))
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["data"]["id"], 42)
        self.assertEqual(self.app.get_me.await_count, 3)

    async def test_short_self_ack_uses_own_numeric_peer(self):
        from tgharness.core.gateway import dispatch
        self.mapping = "short"
        self.app.resolve_peer.side_effect = lambda ref: (r.InputPeerUser(user_id=202, access_hash=1)
                                                        if ref == 202 else r.InputPeerSelf())
        result = await dispatch(self.app, "send", dict(chat_id="self", text="hello"))
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["data"]["chat"]["id"], 202)

    async def test_get_messages_requires_requested_peer(self):
        from tgharness.core.gateway import dispatch_convenience
        other = types.Message(id=55, chat=Obj(id=88))
        for ids, value in [(55, other), ([55], [other])]:
            self.app.get_messages = AsyncMock(return_value=value)
            with self.assertRaises(HarnessError):
                await dispatch_convenience(self.app, "get_messages", dict(chat_id=87, message_ids=ids))
            rows, _ = await dispatch_convenience(self.app, "get_messages", dict(chat_id=88, message_ids=ids))
            self.assertIs(rows, value)

    async def test_part_errors_stop_before_send_and_preserve_wait(self):
        from pyrogram.client import Client as Native
        self.app.save_file = MethodType(Native.save_file, self.app)
        self.app.storage = Obj(dc_id=AsyncMock(return_value=1), auth_key=AsyncMock(), test_mode=AsyncMock())
        self.app.loop = asyncio.get_running_loop()
        for failure in (False, TimeoutError(), errors.FloodPremiumWait(29)):
            with self.subTest(failure=failure), patch("pyrogram.methods.advanced.save_file.Session") as pool:
                pool.return_value = AsyncMock()
                pool.return_value.invoke.side_effect = [failure]
                result = await self.execute("upload")
                self.assertFalse(self.sent)
                self.assertEqual(result["data"]["status"], "not_applied")
                if isinstance(failure, errors.FloodPremiumWait):
                    self.assertEqual(result["meta"]["telegram_wait_seconds"], 29)

    async def test_one_definite_repair_uses_same_request(self):
        from pyrogram.client import Client as Native
        self.app.save_file = MethodType(Native.save_file, self.app)
        self.app.storage = Obj(dc_id=AsyncMock(return_value=1), auth_key=AsyncMock(), test_mode=AsyncMock())
        self.app.loop = asyncio.get_running_loop()
        self.failure = errors.FilePartMissing(0)
        with patch("pyrogram.methods.advanced.save_file.Session") as pool:
            session = pool.return_value = AsyncMock()
            session.invoke.return_value = True
            result = await self.execute("upload")
            self.assertEqual(result["data"]["status"], "verified", result)
            self.assertEqual(session.invoke.await_count, 2)
            self.assertEqual(len(self.sent), 2)
            self.assertEqual(self.sent[0].write(), self.sent[1].write())

    async def test_only_mapped_message_is_read_back(self):
        for op in ("send", "upload", "send_media"):
            for self.order in ([41, 42], [42, 41]):
                with self.subTest(op=op, order=self.order):
                    result = await self.execute(op)
                    self.assertEqual(result["data"]["status"], "verified", result)
                    self.assertEqual(result["data"]["message_id"], "42")
                    self.app.get_messages.assert_awaited_once_with(-1, message_ids=42, replies=0)
                    self.assertEqual(len(self.sent), 1)

    async def test_photo_from_open_file_uses_same_ack_and_caption(self):
        caption = "  photo  \n"
        effect = dict(account="work", sender_id="202", chat_id="-1", topic=None, reply_to=None, silent=False,
                      operation="send_media", caption=caption, media_type="photo", file=dict(name="demo.jpg", size=3))
        with NamedTemporaryFile(suffix=".jpg") as stream, patch.object(review, "claim"), patch.object(review, "finish"):
            stream.write(b"abc")
            result = await receipts.execute(None, self.app, effect, "plan", "request", stream.file)
            self.app.save_file.assert_awaited_once_with(stream.file)
        self.assertEqual(result["data"]["status"], "verified", result)
        self.assertEqual(result["data"]["message_id"], "42")
        query, = self.sent
        self.assertEqual((query.media.id.id, query.message), (825, caption))

    async def test_same_name_and_size_do_not_verify_another_attachment(self):
        for op in ("upload", "send_media"):
            with self.subTest(op=op):
                async def swapped(chat_id, message_ids, replies):
                    other = await self.read(chat_id, 41, replies)
                    other.id = message_ids
                    return other
                self.app.get_messages.side_effect = swapped
                result = await self.execute(op)
                self.assertEqual(result["data"]["status"], "submitted_unverified")
                self.assertEqual(result["data"]["message_id"], "42")
                self.assertEqual(len(self.sent), 1)

    async def test_missing_or_conflicting_ack_never_guesses(self):
        for op in ("send", "upload", "send_media"):
            for self.mapping in ([], [41, 42], [42, 42]):
                with self.subTest(op=op, mapping=self.mapping):
                    result = await self.execute(op)
                    self.assertEqual(result["data"]["status"], "outcome_unknown")
                    self.app.get_messages.assert_not_awaited()
                    self.assertEqual(len(self.sent), 1)

    async def test_short_text_ack_still_needs_readback(self):
        self.mapping = "short"
        result = await self.execute("send")
        self.assertEqual(result["data"]["status"], "verified")
        self.app.get_messages.assert_awaited_once_with(-1, message_ids=42, replies=0)

    async def test_timeout_stops_at_one_serialized_attempt(self):
        self.failure = TimeoutError()
        for op in ("send", "upload", "send_media"):
            with self.subTest(op=op), patch("asyncio.sleep") as sleep:
                result = await self.execute(op)
                self.assertEqual(result["error"]["code"], "OUTCOME_UNKNOWN")
                self.assertEqual(len(self.sent), 1)
                sleep.assert_not_awaited()

    async def test_exact_body_caption_and_utf16_offsets(self):
        text = "  👋🔥 **literal**  \n"
        for op, emoji in (("send", True), ("send", False), ("upload", False), ("send_media", False)):
            with self.subTest(op=op, emoji=emoji):
                result = await self.execute(op, text, emoji)
                query, = self.sent
                self.assertEqual(query.message, text)
                if emoji:
                    entity, = query.entities
                    self.assertEqual((entity.document_id, entity.offset, entity.length), (456, 4, 2))
                self.assertEqual(result["data"]["status"], "verified", result)

    async def test_server_wait_never_replays_or_changes_shared_threshold(self):
        for op in ("send", "upload", "send_media"):
            for kind in (errors.FloodWait, errors.FloodPremiumWait):
                for seconds in (2, 11):
                    with self.subTest(op=op, wait=kind, seconds=seconds), patch("asyncio.sleep") as sleep:
                        self.failure = kind(seconds)
                        result = await self.execute(op)
                        self.assertEqual(len(self.sent), 1)
                        sleep.assert_not_awaited()
                        self.assertEqual(result["data"]["status"], "outcome_unknown")
                        self.assertFalse(result["error"]["retryable"])
                        self.assertEqual(result["meta"]["telegram_wait_seconds"], seconds)
                        self.assertEqual(result["meta"]["telegram_wait_type"], kind.__name__)
                        self.assertEqual(self.app.sleep_threshold, 10)
                        self.assertIs(self.app.session.client, self.app)


class ReactionWire(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.app = Client("offline", in_memory=True, fetch_replies=0)
        self.app.get_me = AsyncMock(return_value=types.User(id=202, first_name="Me", is_premium=True))
        self.app.resolve_peer = AsyncMock(return_value=r.InputPeerChat(chat_id=1))
        self.app.invoke = self.invoke
        self.calls = []
        self.pin = 99
        self.partial = self.fail_full = False
        self.args = dict(chat_id=-1, message_id=62)

    async def invoke(self, q, **kwargs):
        f = raw.functions.messages
        self.calls.append(type(q).__name__)
        chat = r.Chat(id=1, title="Group", photo=r.ChatPhotoEmpty(), participants_count=3, date=1, version=2)
        if isinstance(q, f.GetChats):
            return wire(r.messages.Chats(chats=[chat]))
        if isinstance(q, f.GetFullChat):
            if self.fail_full:
                raise TimeoutError()
            full = r.ChatFull(id=1, about="Group", participants=r.ChatParticipantsForbidden(chat_id=1),
                              notify_settings=r.PeerNotifySettings(), pinned_msg_id=self.pin,
                              available_reactions=r.ChatReactionsSome(reactions=[r.ReactionEmoji(emoticon="🔥")]))
            return wire(r.messages.ChatFull(full_chat=full, chats=[chat], users=[]))
        if isinstance(q, f.GetMessages):
            mid = q.id[0].id
            self.calls[-1] += str(mid)
            choice = r.ReactionCount(reaction=r.ReactionEmoji(emoticon="👌"), count=2, chosen_order=0)
            msg = r.Message(id=mid, date=1, peer_id=r.PeerChat(chat_id=1), from_id=r.PeerUser(user_id=83),
                            message="hello", reactions=r.MessageReactions(results=[choice], min=self.partial))
            return wire(r.messages.Messages(messages=[msg], topics=[], chats=[chat], users=[r.User(id=83, first_name="A")]))
        self.fail(type(q).__name__)

    async def plan(self, mode):
        account = Obj(kind="user", protocol="mtproto", verify_sender=lambda uid, bot: self.assertEqual(uid, 202))
        args = dict(self.args, operation="react", reaction="👌" if mode == "remove" else "🔥", mode=mode)
        with ExitStack() as files:
            return await policy.prepare(Obj(account=lambda _: account), self.app, "work", args, files)

    async def test_remove_does_not_need_policy_but_requires_complete_state(self):
        self.fail_full = True
        effect, query = await self.plan("remove")
        self.assertEqual(effect["after"], [])
        self.assertEqual(query.peer.chat_id, 1)
        self.assertIsNone(query.reaction)
        self.assertEqual(self.calls, ["GetChats", "GetMessages62"])
        self.partial = True
        with self.assertRaises(HarnessError) as cm:
            await self.plan("remove")
        self.assertEqual(cm.exception.code, "REACTIONS_INCOMPLETE")

    async def test_policy_once_without_pinned_message(self):
        for self.pin in (62, 99):
            for mode in ("set", "add", "inspect"):
                with self.subTest(mode=mode, pin=self.pin):
                    self.calls.clear()
                    if mode == "inspect":
                        data, _ = await inspect_reactions(self.app, "reactions", self.args, "work")
                        self.assertEqual(data["mine"], ["👌"])
                        self.assertEqual(data["policy"]["allowed"], ["🔥"])
                    else:
                        effect, _ = await self.plan(mode)
                        self.assertEqual(effect["after"], ["🔥"] if mode == "set" else ["👌", "🔥"])
                    self.assertEqual(self.calls, ["GetFullChat", "GetMessages62"])

    async def test_scope_and_resolved_peer_still_checked(self):
        with self.assertRaises(HarnessError):
            await inspect_reactions(self.app, "reactions", dict(self.args, _allowed=["-2"]), "work")
        self.assertFalse(self.calls)
        self.app.resolve_peer.return_value = r.InputPeerChat(chat_id=2)
        for mode in ("remove", "set"):
            with self.subTest(mode=mode), self.assertRaises(HarnessError) as cm:
                await self.plan(mode)
            self.assertEqual(cm.exception.code, "TARGET_MISMATCH")
