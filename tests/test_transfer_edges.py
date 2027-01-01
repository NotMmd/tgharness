import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from pyrogram import Client, errors, raw, types, enums
from pyrogram.file_id import FileId, FileType

from tgharness.operations import media, preview
from tgharness.core.errors import HarnessError, public_error
from tgharness.core.media_cache import CHUNK


class TransferEdges(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.app = Client("test", in_memory=True, sleep_threshold=0)
        self.session = NS(invoke=AsyncMock())
        self.app.media_sessions[2] = self.session
        self.fid = FileId(file_type=FileType.DOCUMENT, dc_id=2, media_id=77,
                          access_hash=1, file_reference=b"abc").encode()

    async def test_no_eof_probe_at_chunk_boundary(self):
        block = raw.types.upload.File(type=raw.types.storage.FileUnknown(), mtime=1, bytes=bytes(CHUNK))
        eof = raw.types.upload.File(type=raw.types.storage.FileUnknown(), mtime=1, bytes=b"")
        for mode in ("preview", "file"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                self.session.invoke.reset_mock()
                self.session.invoke.side_effect = [block, block, eof]
                if mode == "preview":
                    self.assertEqual(len(await media._fetch_asset(self.app, self.fid, 2 * CHUNK)), 2 * CHUNK)
                else:
                    path = Path(tmp) / "out"
                    await media._stage(self.app, self.fid, path.open("wb"), 2 * CHUNK)
                    self.assertEqual(path.stat().st_size, 2 * CHUNK)
                self.assertEqual([c.args[0].offset for c in self.session.invoke.await_args_list], [0, CHUNK])

    async def test_media_wait_survives_fork_error_handling(self):
        for exc, code in ((errors.FloodWait, "FLOOD_WAIT"), (errors.FloodPremiumWait, "FLOOD_PREMIUM_WAIT")):
            for mode in ("preview", "file"):
                with self.subTest(mode=mode, code=code), tempfile.TemporaryDirectory() as tmp:
                    self.session.invoke.side_effect = exc(37)
                    with self.assertRaises(exc) as caught:
                        if mode == "preview":
                            await media._fetch_asset(self.app, self.fid, 1)
                        else:
                            await media._stage(self.app, self.fid, (Path(tmp) / "out").open("wb"), 1)
                    result = public_error(caught.exception, "download")
                    self.assertEqual(result["code"], code)
                    self.assertEqual(result["retry_after"], 37)

    async def test_media_info_service_photo(self):
        chat = types.Chat(id=-1, type=enums.ChatType.GROUP)
        msg = types.Message(id=35, chat=chat, new_chat_photo=NS(file_size=4096))
        self.app.get_chat = AsyncMock(return_value=chat)
        self.app.get_messages = AsyncMock(return_value=msg)
        data, _ = await media.media_operation(self.app, "media_info", {"chat_id": -1, "message_id": 35}, "work")
        self.assertEqual(data.get("media"), "new_chat_photo")
        self.assertEqual(data["file"], {"size": 4096})

    def test_chat_photo_in_media_changes(self):
        from tgharness.operations.changes import render
        msg = types.Message(id=35, new_chat_photo=NS(file_size=4096))
        rows, meta = render([msg], 202, -1, {"kind": "media"}, 34, 35)
        self.assertEqual([row["media"] for row in rows], ["new_chat_photo"])
        self.assertEqual(meta["through"], "35")

    def test_chat_photo_preview_obeys_original_permission(self):
        thumb = NS(file_id="t", file_size=773, width=90, height=90)
        original = NS(file_id="x", file_size=4096, width=320, height=320)
        msg = types.Message(id=35, new_chat_photo=NS(sizes=[thumb, original]))
        self.assertEqual(preview._select(msg, False, 2048), (thumb, "thumbnail"))
        msg.new_chat_photo.sizes = [original]
        self.assertEqual(preview._select(msg, False), (None, None))
        self.assertEqual(preview._select(msg, True), (original, "original"))

    async def test_preview_prefers_thumbnail_unless_only_allowed_original_fits(self):
        thumb = NS(file_id="thumb", file_size=2229, width=320, height=320)
        doc = NS(file_id="png", mime_type="image/png", file_size=1877, thumbs=[thumb])
        msg = NS(document=doc)
        with self.assertRaises(HarnessError) as denied:
            preview._select(msg, False, 1877)
        self.assertEqual(denied.exception.code, "SIZE_LIMIT")
        self.assertEqual(preview._select(msg, True, 2229), (thumb, "thumbnail"))
        self.assertEqual(preview._select(msg, True, 1877), (doc, "original"))
        self.assertEqual(preview._select(msg, True, smallest=True), (doc, "original"))
