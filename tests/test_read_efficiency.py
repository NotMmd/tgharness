"""Offline checks for bounded reads and cursor continuity."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from tgharness.core.errors import HarnessError
from tgharness.operations import changes, dialogs, search


class ReadEfficiency(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.chat = NS(id=-1001234567890)
        self.app = NS(get_chat=AsyncMock(return_value=self.chat), get_me=AsyncMock(return_value=NS(id=202)))

    async def test_pending_replay_fetches_original_span(self):
        sizes = []

        async def history(peer, *, limit, reverse, **kwargs):
            sizes.append(limit)
            ids = [i for i in (7, 17, 81) if i > kwargs["min_id"]] if reverse else [81, 17, 7]
            for mid in ids[:limit]:
                yield NS(id=mid, chat=self.chat, text="hi")

        self.app.get_chat_history = history
        with tempfile.TemporaryDirectory() as tmp:
            args = dict(chat_id=self.chat.id, _root=Path(tmp), consumer="example", since_last=True)
            first, meta = await changes.changes(self.app, "changes", dict(args, backfill=3), "work")
            again, replay = await changes.changes(self.app, "changes", args, "work")
            self.assertEqual((again, replay["ack"]), (first, meta["ack"]))
            self.assertEqual(sizes, [3, 3])
            sizes.clear()
            args["consumer"] = "single"
            await changes.changes(self.app, "changes", dict(args, backfill=1), "work")
            await changes.changes(self.app, "changes", args, "work")
            self.assertEqual(sizes, [1, 2])  # Forward scan reserves one boundary slot.

    async def test_bad_cursor_rejected_before_search(self):
        requested = []

        async def messages(*args, limit, **kwargs):
            requested.append(limit)
            for mid in range(1, limit + 1):
                yield NS(id=mid, chat=self.chat, text="example")

        self.app.search_messages = messages
        for cursor in ("x.9999.wrong", "p1.999.wrong", "p1.1000." + "a" * 24):
            args = dict(chat_id=self.chat.id, query="example", limit=1, cursor=cursor)
            with self.assertRaises(HarnessError) as error:
                await search.search_messages(self.app, "search", args, "work")
            self.assertEqual(error.exception.code, "INVALID_CURSOR")
        self.assertEqual(requested, [])

    async def test_small_dialog_pages_only_fetch_prefix_and_lookahead(self):
        requested = []

        async def stream(*, limit, **kwargs):
            requested.append(limit)
            for i in range(limit):
                yield NS(chat=NS(id=i + 1, type=NS(name="PRIVATE")), top_message=None, is_pinned=False,
                         unread_messages_count=0, unread_mentions_count=0, unread_mark=False)

        self.app.get_dialogs = stream
        self.app.get_dialogs_count = AsyncMock(return_value=500)
        args = dict(limit=1, view="brief")
        for i in (1, 2, 3):
            rows, meta = await dialogs.list_dialogs(self.app, "dialogs", args, "work")
            self.assertEqual(rows[0]["id"], str(i))
            self.assertTrue(meta["has_more"])
            args["cursor"] = meta["next_cursor"]
        self.assertEqual(requested, [2, 3, 4])
        self.app.get_dialogs_count.assert_not_awaited()

    async def test_history_cursor_rejects_peer_or_account_change(self):
        from pyrogram.raw.types import InputPeerChannel
        from tgharness.core.history import history_page

        async def history(peer, **kwargs):
            self.assertIn(peer, ("@example", self.chat.id))
            for mid in (42, 41, 40):
                if not kwargs["max_id"] or mid < kwargs["max_id"]:
                    yield NS(id=mid, chat=self.chat, text="hi")

        self.app.get_chat_history = history
        self.app.resolve_peer = AsyncMock(side_effect=lambda ref: InputPeerChannel(
            channel_id=-1000000000000 - self.chat.id, access_hash=1))
        for refs in (False, True):
            self.app.storage = NS(user_id=AsyncMock(return_value=202))
            self.app.get_me.return_value = NS(id=202)
            args = dict(chat_id="@example", view="brief", limit=1, refs=refs)
            _, meta = await history_page(self.app, args, "work")
            args["cursor"] = meta["next_cursor"]
            rows, _ = await history_page(self.app, args, "work")
            self.assertEqual(rows[0]["id"], "41")
            for peer, uid in [(-1001234567891, 202), (-1001234567890, 203)]:
                self.chat.id = peer
                self.app.storage.user_id.return_value = uid
                self.app.get_me.return_value = NS(id=uid)
                with self.subTest(peer=peer, uid=uid, refs=refs):
                    with self.assertRaises(HarnessError) as err:
                        await history_page(self.app, args, "work")
                    self.assertEqual(err.exception.code, "INVALID_CURSOR")
