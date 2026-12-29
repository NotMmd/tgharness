import unittest
from importlib.util import find_spec, module_from_spec
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from pyrogram import raw
from pyrogram.file_id import FileId
from pyrogram.raw.core import TLObject

from tgharness.core.errors import HarnessError
from tgharness.operations import emoji, emoji_pack


class PackNames(unittest.TestCase):
    def test_canonical_name_without_pyrogram(self):
        spec = find_spec("tgharness.operations.emoji_pack")
        self.assertIsNotNone(spec)
        module = module_from_spec(spec)
        with patch.dict("sys.modules", {"pyrogram": None}):
            spec.loader.exec_module(module)
            for prefix in ("", "t.me/addemoji/", "https://t.me/addemoji/"):
                self.assertEqual(module.normalize(prefix + "Hi_2By_Bot"), "hi_2by_bot")
            self.assertEqual(module.normalize("A" * 64), "a" * 64)

    def test_only_literal_short_name_or_addemoji_link(self):
        for value in (None, 123, b"pack", "", "A" * 65, "@pack", " pack", "pack\n", "Pаck", "pa\u200bck",
                      "pack-2", "pack/", "../pack", "t.me/addstickers/pack", "http://t.me/addemoji/pack",
                      "https://t.me@other.org/addemoji/pack", "https://t.me:443/addemoji/pack", "t.me/addemoji/",
                      "t.me/addemoji/%70ack", "t.me/addemoji/../pack", "t.me/addemoji/pack/extra",
                      "t.me/addemoji/pack?x=1", "t.me/addemoji/pack#", "t.me/addemoji/pack\x00"):
            with self.subTest(value=value), self.assertRaises(HarnessError) as error:
                emoji_pack.normalize(value)
            self.assertEqual(error.exception.code, "INVALID_ARGUMENT")


r = raw.types
PACK_ID = 6000000000000000001
IDS = [5000000000000000003, 5000000000000000001, 5000000000000000002]


def wire(obj):
    buf = BytesIO(obj.write())
    parsed = TLObject.read(buf)
    if buf.read():
        raise AssertionError("Trailing TL data")
    return parsed


def response():
    header = r.StickerSet(id=PACK_ID, access_hash=-4567, title="Waves 👋", short_name="Hi_2By_Bot",
                          emojis=True, count=len(IDS), hash=-123)
    docs = []
    for eid, mime in zip(IDS, ("image/webp", "video/webm", "application/x-tgsticker")):
        attr = r.DocumentAttributeCustomEmoji(alt="👋", free=eid == IDS[0],
                                              stickerset=r.InputStickerSetID(id=PACK_ID, access_hash=-4567))
        docs.append(r.Document(id=eid, access_hash=-890, file_reference=b"private", dc_id=2, size=500,
                               date=1, mime_type=mime, attributes=[r.DocumentAttributeImageSize(w=100, h=100), attr]))
    packs = [r.StickerPack(emoticon="👋", documents=IDS[::-1])]
    return r.messages.StickerSet(set=header, packs=packs, keywords=[], documents=docs)


class PackRead(unittest.IsolatedAsyncioTestCase):
    async def test_one_metadata_call_and_ordered_renderable_documents(self):
        result = wire(response())
        app = SimpleNamespace(invoke=AsyncMock(return_value=result))
        info, docs = await emoji_pack.fetch(app, "https://t.me/addemoji/HI_2by_Bot")
        app.invoke.assert_awaited_once()
        (request,), options = app.invoke.await_args
        self.assertEqual(options, dict(retries=0, sleep_threshold=0))
        request = wire(request)
        self.assertIsInstance(request, raw.functions.messages.GetStickerSet)
        self.assertIsInstance(request.stickerset, r.InputStickerSetShortName)
        self.assertEqual((request.stickerset.short_name, request.hash), ("hi_2by_bot", 0))
        version = info.pop("version")
        self.assertIsInstance(version, str)
        self.assertTrue(version)
        self.assertEqual(info, dict(id=str(PACK_ID), short_name="hi_2by_bot", title="Waves 👋", count=3))
        self.assertEqual(list(docs), list(map(str, IDS)))
        for eid, (doc, attr) in docs.items():
            self.assertIs(attr, doc.attributes[1])
            file_id, size, thumb = emoji._asset(doc, original=True)
            self.assertEqual((FileId.decode(file_id).media_id, size, thumb), (int(eid), 500, False))

    async def test_invalid_link_does_not_invoke(self):
        app = SimpleNamespace(invoke=AsyncMock())
        with self.assertRaises(HarnessError):
            await emoji_pack.fetch(app, "t.me/addemoji/pack?x=1")
        app.invoke.assert_not_called()

    async def test_invalid_pack_is_public_error_but_flood_wait_propagates(self):
        from pyrogram.errors import FloodWait, StickersetInvalid

        app = SimpleNamespace(invoke=AsyncMock(side_effect=StickersetInvalid()))
        with self.assertRaises(HarnessError):
            await emoji_pack.fetch(app, "gone")
        app.invoke.side_effect = FloodWait(5)
        with self.assertRaises(FloodWait):
            await emoji_pack.fetch(app, "limited")
        self.assertEqual(app.invoke.await_count, 2)

    async def rejected(self, result, reason):
        app = SimpleNamespace(invoke=AsyncMock(return_value=result))
        with self.assertRaises(HarnessError, msg=reason) as error:
            await emoji_pack.fetch(app, "hi_2by_bot")
        self.assertNotIn("private", str(error.exception.payload()))
        app.invoke.assert_awaited_once()

    async def test_exact_emoji_pack_and_complete_response_required(self):
        for field, value in (("short_name", "Other"), ("short_name", "t.me/addemoji/Hi_2By_Bot"),
                             ("emojis", False), ("masks", True), ("id", 0), ("id", -1), ("title", ""),
                             ("count", 2), ("count", 4)):
            result = response()
            setattr(result.set, field, value)
            await self.rejected(wire(result), (field, value))
        empty = response()
        empty.set.count, empty.documents, empty.packs = 0, [], []
        await self.rejected(wire(empty), "empty set")
        await self.rejected(wire(r.messages.StickerSetNotModified()), "no documents")
        for field, value in (("short_name", None), ("emojis", 1), ("id", True), ("id", 2**63),
                             ("title", None), ("count", 3.0), ("hash", None)):
            result = response()
            setattr(result.set, field, value)
            await self.rejected(result, (field, value))
        result = response()
        result.documents = None
        await self.rejected(result, "missing document vector")

    async def test_unique_emoji_documents_bound_to_numeric_set_id(self):
        for eid in (IDS[0], 0, -1):
            result = response()
            result.documents[-1].id = eid
            await self.rejected(wire(result), eid)
        result = response()
        result.documents[-1] = r.DocumentEmpty(id=IDS[-1])
        await self.rejected(wire(result), "empty document")
        for owner in (r.InputStickerSetID(id=PACK_ID + 1, access_hash=-4567), r.InputStickerSetEmpty(),
                      r.InputStickerSetShortName(short_name="hi_2by_bot")):
            result = response()
            result.documents[-1].attributes[1].stickerset = owner
            await self.rejected(wire(result), type(owner))
        attr = response().documents[0].attributes[1]
        for attrs in ([], [r.DocumentAttributeSticker(alt="👋", stickerset=attr.stickerset)], [attr, attr]):
            result = response()
            result.documents[-1].attributes = attrs
            await self.rejected(wire(result), "missing or ambiguous custom emoji attribute")

    async def test_secondary_index_cannot_reference_an_outside_id(self):
        result = response()
        result.packs[0].documents.append(999)
        await self.rejected(wire(result), "foreign emoji index entry")
        result.packs = []  # The index is not the membership source or the display order.
        app = SimpleNamespace(invoke=AsyncMock(return_value=wire(result)))
        _, docs = await emoji_pack.fetch(app, "hi_2by_bot")
        self.assertEqual(list(docs), list(map(str, IDS)))

    async def test_malformed_asset_metadata_fails_closed(self):
        for field, value in (("size", 0), ("size", -1), ("dc_id", 0), ("mime_type", "image/jpeg")):
            result = response()
            setattr(result.documents[-1], field, value)
            await self.rejected(wire(result), (field, value))
        for field, value in (("id", True), ("id", 2**63), ("size", True), ("access_hash", None),
                             ("file_reference", "private"), ("attributes", None)):
            result = response()
            setattr(result.documents[-1], field, value)
            await self.rejected(result, (field, value))
        for fallback in (None, "", "x" * 65):
            result = response()
            result.documents[-1].attributes[1].alt = fallback
            await self.rejected(result, "invalid fallback")

    async def test_version_tracks_pack_and_document_order_but_not_credentials(self):
        async def version(result):
            app = SimpleNamespace(invoke=AsyncMock(return_value=wire(result)))
            info, _ = await emoji_pack.fetch(app, "hi_2by_bot")
            return info["version"]

        initial = await version(response())
        refreshed = response()
        refreshed.set.access_hash = 900
        refreshed.set.short_name = "HI_2BY_BOT"
        for doc in refreshed.documents:
            doc.attributes[1].stickerset.access_hash = 900
            doc.access_hash = 901
            doc.file_reference = b"new reference"
        self.assertEqual(await version(refreshed), initial)
        reordered = response()
        reordered.documents.reverse()
        self.assertNotEqual(await version(reordered), initial)
        replaced = response()
        replaced.documents[-1].id = replaced.packs[0].documents[0] = 42
        self.assertNotEqual(await version(replaced), initial)
        for field, value in (("title", "Another title"), ("hash", 0), ("id", PACK_ID + 1)):
            result = response()
            setattr(result.set, field, value)
            for doc in result.documents:
                doc.attributes[1].stickerset.id = result.set.id
            self.assertNotEqual(await version(result), initial, field)
