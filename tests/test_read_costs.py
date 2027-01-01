"""Count requests below the high-level SDK, not just returned rows."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from tgharness.core import limits
from tgharness.core.errors import HarnessError
from tgharness.operations import search, threads


class ReadCosts(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.chat = NS(id=-1001234567890, is_forum=True, type=NS(name="SUPERGROUP"))

    async def test_normal_client_does_not_expand_parent_messages(self):
        from pyrogram import raw
        from tgharness.core.client import get_client
        from io import BytesIO
        from pyrogram.raw.core import TLObject

        cfg = Mock(api_id=1, api_hash="fixture")
        cfg.account.return_value = NS(session_name="fixture", workdir=Mock(), protocol="mtproto",
                                      in_memory=True, no_updates=True, sleep_threshold=0, bot_token=None, proxy=None)
        app = get_client(cfg=cfg)
        r = raw.types
        peer = r.PeerChat(chat_id=7)
        group = r.Chat(id=7, title="test", photo=r.ChatPhotoEmpty(), participants_count=2, date=1, version=1)
        msg = r.Message(id=42, peer_id=peer, date=100, message="hi", from_id=r.PeerUser(user_id=83),
                        reply_to=r.MessageReplyHeader(reply_to_msg_id=33))
        dialog = r.Dialog(peer=peer, top_message=42, read_inbox_max_id=0, read_outbox_max_id=0,
                          unread_count=1, unread_mentions_count=0, unread_reactions_count=0,
                          unread_poll_votes_count=0, notify_settings=r.PeerNotifySettings())
        payload = dict(messages=[msg], users=[r.User(id=83, first_name="A")], chats=[group])
        app.resolve_peer = AsyncMock(return_value=r.InputPeerChat(chat_id=7))
        app.get_replied_message = AsyncMock(return_value=None)
        for method, response in ((app.get_dialogs, r.messages.Dialogs(dialogs=[dialog], **payload)),
                                 (app.get_discussion_replies, r.messages.Messages(topics=[], **payload))):
            with self.subTest(method=method.__name__):
                app.get_replied_message.reset_mock()
                app.invoke = AsyncMock(return_value=TLObject.read(BytesIO(response.write())))
                args = () if method == app.get_dialogs else (-7, 33)
                rows = [row async for row in method(*args, limit=1)]
                self.assertEqual(getattr(rows[0], "top_message", rows[0]).reply_to_message_id, 33)
                app.get_replied_message.assert_not_awaited()

    def test_dialog_cost_matches_bounded_window(self):
        args = dict(scan_limit=2000, limit=1)
        self.assertEqual(limits.cost("dialogs", args), 1)
        self.assertEqual(limits.cost("dialogs", dict(args, cursor="p1.99." + "a" * 24)), 2)
        self.assertEqual(limits.cost("dialogs", dict(args, pinned_only=True)), 20)
        self.assertEqual(limits.cost("unread", args), 20)
        for allowed, units in [(["*"], 1), (["123"], 20)]:
            req = dict(op="dialogs", inputs=args, allowed=allowed)
            self.assertEqual(limits.cost("mcp_read", req), units)

    async def test_invalid_inputs_before_identity_and_admission(self):
        from tgharness.operations.gallery import gallery
        from tgharness.operations.inbox import inbox
        for op, handler, args, code in [
            ("inbox", inbox, {"cursor": "bad"}, "INVALID_CURSOR"),
            ("emoji_pack", gallery, dict(pack="AgentArt", limit=0), "INVALID_ARGUMENT"),
            ("emoji_art", gallery, dict(pack="AgentArt", after=1), "INVALID_ARGUMENT"),
        ]:
            with self.subTest(op=op):
                app = NS(get_me=AsyncMock(return_value=NS(id=202)), invoke=AsyncMock())
                with self.assertRaises(HarnessError) as err:
                    await handler(app, op, args, "work")
                self.assertEqual(err.exception.code, code)
                app.get_me.assert_not_awaited()
                app.invoke.assert_not_awaited()
                with self.assertRaises(HarnessError) as err:
                    limits.cost(op, args)
                self.assertEqual(err.exception.code, code)

    async def test_watch_stops_work_at_last_queued_item(self):
        from pyrogram import raw
        from tgharness.core import events
        app = NS(me=NS(id=202, username="test"))
        hub = events.EventHub(app)
        sub = events.Subscription(self.chat.id, dict(new=True, deletes=True, limit=1), 1)
        hub.watchers.add(sub)
        batch = raw.types.UpdateDeleteChannelMessages(channel_id=1234567890, messages=list(range(1, 101)),
                                                      pts=100, pts_count=100)
        with patch.object(events, "format_ref", wraps=events.format_ref) as refs, patch.object(
                events, "project", wraps=events.project) as project:
            await hub._raw(app, batch, {}, {})
            await hub._deliver(app, NS(chat=self.chat, id=101, text="later"))
        self.assertEqual(sub.queue.get_nowait()["message_id"], "1")
        self.assertEqual((refs.call_count, project.call_count), (1, 0))

    def test_explicit_fields_do_not_render_unrequested_details(self):
        from tgharness.core import views
        entity = NS(type=NS(name="BOLD"), offset=0, length=1)
        msg = NS(id=5, from_user=NS(id=3), text="test", entities=[entity], link="here",
                 reactions=NS(reactions=[NS(count=2)]))
        with patch.object(views, "_entity", wraps=views._entity) as entities, patch.object(
                views, "_reaction", wraps=views._reaction) as reactions, patch.object(
                views, "peer", wraps=views.peer) as peer:
            row = views.project(msg, {"id", "link"})
            self.assertEqual(row, {"id": "5", "link": "here"})
            self.assertEqual((entities.call_count, reactions.call_count, peer.call_count), (0, 0, 0))
        self.assertEqual(views.project(msg, {"entities"})["entities"][0]["type"], "bold")

    async def test_deleted_topics_do_not_hide_a_live_suffix(self):
        from pyrogram.raw import types as r
        peer = r.PeerChannel(channel_id=1234567890)
        app = NS(get_chat=AsyncMock(return_value=self.chat),
                 resolve_peer=AsyncMock(return_value=r.InputPeerChannel(channel_id=peer.channel_id, access_hash=1)))
        ids = list(range(101, 113))

        async def invoke(q, **kwargs):
            q.write()
            topics, messages = [], []
            start = ids.index(q.offset_topic) + 1 if q.offset_topic else 0
            for i in ids[start:start + q.limit]:
                if i in deleted:
                    topics.append(r.ForumTopicDeleted(id=i))
                    continue
                topics.append(r.ForumTopic(id=i, date=200-i, peer=peer, title="test", icon_color=0,
                              top_message=500-i, read_inbox_max_id=0, read_outbox_max_id=0, unread_count=0,
                              unread_mentions_count=0, unread_reactions_count=0, unread_poll_votes_count=0,
                              from_id=r.PeerUser(user_id=202), notify_settings=r.PeerNotifySettings()))
                messages.append(r.Message(id=500-i, peer_id=peer, date=500-i, message="body"))
            return NS(topics=topics, messages=messages, count=len(ids), order_by_create_date=False)

        app.invoke = invoke
        for deleted in ({102}, {104}, {103, 104, 105}, {101, 102, 103, 104}, set(ids)):
            with self.subTest(deleted=deleted):
                args = dict(chat_id=self.chat.id, limit=3)
                received = []
                for _ in range(5):
                    rows, meta = await threads.browse_thread(app, "topics", args, "work")
                    received.extend(int(row["topic_id"]) for row in rows)
                    if not meta["next_cursor"]:
                        break
                    args["cursor"] = meta["next_cursor"]
                self.assertTrue(meta["partial"])
                self.assertIsNone(meta["next_cursor"])
                self.assertEqual(received, [i for i in ids if i not in deleted])

    async def test_topics_send_query_and_survive_incomplete_tail(self):
        from io import BytesIO
        from pyrogram import Client, raw
        from pyrogram.raw.core import TLObject

        r = raw.types
        peer = r.PeerChannel(channel_id=1234567890)
        user = r.PeerUser(user_id=83)
        group = r.Channel(id=peer.channel_id, title="team", photo=r.ChatPhotoEmpty(), date=1,
                          forum=True, megagroup=True)
        calls = []

        async def invoke(rpc, **kwargs):
            request = TLObject.read(BytesIO(rpc.write()))
            calls.append((request.q, request.offset_topic))
            topics, messages = [], []
            for i, name in enumerate(("Music", "Support", "Support 2"), 1):
                if request.offset_topic >= i or request.q and request.q not in name:
                    continue
                topics.append(r.ForumTopic(id=i, date=100-i, peer=peer, title=name, icon_color=1,
                              top_message=40-i, read_inbox_max_id=0, read_outbox_max_id=0, unread_count=0,
                              unread_mentions_count=0, unread_reactions_count=0, unread_poll_votes_count=0,
                              from_id=user, notify_settings=r.PeerNotifySettings()))
                if i != 3:
                    messages.append(r.Message(id=40-i, peer_id=peer, date=200-i, message="body", from_id=user))
                break
            if request.offset_topic == 2:
                topics.append(r.ForumTopicDeleted(id=4))
            page = r.messages.ForumTopics(count=3, topics=topics, messages=messages, pts=1,
                                          users=[r.User(id=83, first_name="A")], chats=[group])
            return TLObject.read(BytesIO(page.write()))

        app = NS(get_chat=AsyncMock(return_value=self.chat), invoke=invoke, message_cache={}, fetch_replies=0,
                 resolve_peer=AsyncMock(return_value=r.InputPeerChannel(channel_id=peer.channel_id, access_hash=1)))
        app.get_forum_topics = Client.get_forum_topics.__get__(app)
        args = dict(chat_id=self.chat.id, query="Support", view="detail")
        rows, meta = await threads.browse_thread(app, "topics", args, "work")
        self.assertEqual(calls, [("Support", 0), ("Support", 2)])
        self.assertEqual([row["name"] for row in rows], ["Support", "Support 2"])
        self.assertEqual(rows[0]["last_message"]["text"], "body")
        self.assertNotIn("last_message", rows[1])
        self.assertTrue(meta["partial"])

    async def test_search_page_cost_is_independent_of_depth(self):
        from pyrogram import Client, raw, utils
        calls = []
        ids = list(range(5000, 1000, -3))
        chat = self.chat

        class App:
            search_messages = Client.search_messages

            async def resolve_peer(self, peer):
                return raw.types.InputPeerSelf()

            async def invoke(self, rpc, **kwargs):
                calls.append((rpc.add_offset, rpc.limit))
                return [NS(id=i, chat=chat, text="test") for i in ids[rpc.add_offset:rpc.add_offset + rpc.limit]]

        args = dict(chat_id=chat.id, query="test", limit=100, view="brief")
        with patch.object(utils, "parse_messages", AsyncMock(side_effect=lambda app, rows, **kw: rows)):
            found = []
            for n in range(10):
                self.assertLessEqual(limits.cost("search", args), 2)
                rows, meta = await search.search_messages(App(), "search", args, "work")
                found.extend(int(row["id"]) for row in rows)
                args["cursor"] = meta["next_cursor"]
                if n == 0:
                    first = args.copy()
            self.assertEqual(found, ids[:1000])
            self.assertLessEqual(sum(n for offset, n in calls), 1020)
            self.assertTrue(meta["partial"])
            self.assertIsNone(meta["next_cursor"])
            for changed in (dict(first, query="other"), dict(first, cursor="s1.099.bad")):
                with self.assertRaises(HarnessError) as err:
                    await search.search_messages(App(), "search", changed, "work")
                self.assertEqual(err.exception.code, "INVALID_CURSOR")
            ids.insert(0, 6000)
            with self.assertRaises(HarnessError) as err:
                await search.search_messages(App(), "search", first, "work")
            self.assertEqual(err.exception.code, "INVALID_CURSOR")
