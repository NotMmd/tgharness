import unittest
from io import BytesIO
from unittest.mock import Mock

from pyrogram import types
from pyrogram.raw import types as r
from pyrogram.raw.core import TLObject

from tgharness.core.views import AUTO, DETAIL, observed_version, project
from tgharness.operations.recheck import differences, snapshot


def wire(obj):
    return TLObject.read(BytesIO(obj.write()))


async def photo(pid=888, *, empty=False, spoiler=False, above=False, reactions=None):
    size = r.PhotoSizeEmpty(type="s") if empty else r.PhotoSize(type="x", w=512, h=256, size=200)
    image = r.Photo(id=pid, access_hash=1, file_reference=b"x", dc_id=1, date=1, sizes=[size])
    msg = r.Message(id=42, peer_id=r.PeerUser(user_id=55), date=1735819200, message="caption",
                    media=r.MessageMediaPhoto(photo=image, spoiler=spoiler), invert_media=above,
                    reactions=reactions)
    user = wire(r.User(id=55, first_name="Test"))
    return await types.Message._parse(Mock(message_cache={}), wire(msg), users={55: user}, chats={}, replies=0)


class PhotoObservations(unittest.IsolatedAsyncioTestCase):
    async def test_photo_identity_without_downloadable_sizes(self):
        full = await photo()
        sparse = await photo(empty=True)
        other = await photo(999, empty=True)
        self.assertNotEqual(snapshot(sparse, "s")["body"], snapshot(other, "s")["body"])
        self.assertNotEqual(observed_version(sparse, 55), observed_version(other, 55))
        self.assertEqual(snapshot(full, "s")["body"], snapshot(sparse, "s")["body"])
        self.assertEqual(observed_version(full, 55), observed_version(sparse, 55))

    async def test_photo_sizes_without_deprecated_accessors(self):
        full, sparse = await photo(), await photo(empty=True)
        with self.assertNoLogs("pyrogram.types.messages_and_media.photo", level="WARNING"):
            for fields in (DETAIL, AUTO):
                self.assertEqual(project(full, fields)["file"], {"size": 200})
                self.assertNotIn("file", project(sparse, fields))
                for msg in (full, sparse):
                    observed_version(msg, 55)
                    snapshot(msg, "s")

    async def test_presentation_only_edit(self):
        original = await photo()
        for flags in ({"spoiler": True}, {"above": True}):
            with self.subTest(flags=flags):
                changed = await photo(**flags)
                self.assertNotEqual(observed_version(original, 55), observed_version(changed, 55))
                before, after = snapshot(original, "s"), snapshot(changed, "s")
                for pair in ((before, after), (after, before)):
                    self.assertEqual(list(differences(*pair, "ref")), [{"type": "edited", "ref": "ref"}])

    async def test_saved_tags_do_not_trigger_reaction_changes(self):
        async def sample(emoji, tags):
            count = r.ReactionCount(reaction=r.ReactionEmoji(emoticon=emoji), count=1)
            return snapshot(await photo(reactions=r.MessageReactions(results=[count], reactions_as_tags=tags)), "s")

        for tags in (False, True):
            before, after = await sample("👍", tags), await sample("🔥", tags)
            events = [e["type"] for e in differences(before, after, "ref")]
            self.assertEqual(events, [] if tags else ["reactions_changed"])

    async def test_paid_counts_are_identifiable(self):
        counts = [r.ReactionCount(reaction=r.ReactionEmoji(emoticon="👍"), count=5),
                  r.ReactionCount(reaction=r.ReactionPaid(), count=3)]
        msg = await photo(reactions=r.MessageReactions(results=counts))
        for fields in (AUTO, DETAIL):
            self.assertEqual(project(msg, fields)["reactions"],
                             [{"emoji": "👍", "count": 5}, {"type": "paid", "count": 3}])
