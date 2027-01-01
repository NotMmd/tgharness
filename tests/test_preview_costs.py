import importlib.util
import io
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from tgharness.operations import media, preview
from tgharness.core.errors import HarnessError


class PreviewCosts(unittest.IsolatedAsyncioTestCase):
    async def test_exact_chunk_and_short_input(self):
        block = bytes(1024 ** 2)

        async def stream(key):
            yield block
            yield b""

        app = NS(stream_media=stream)
        self.assertEqual(await media._fetch_asset(app, "a", len(block)), block)
        for n in (len(block) - 1, len(block) + 1):
            with self.assertRaises(HarnessError):
                await media._fetch_asset(app, "a", n)

    async def test_album_reuses_identical_inputs(self):
        asset = NS(file_id="same", file_size=4)
        with patch.object(preview, "_fetch_asset", AsyncMock(return_value=b"data")) as fetch, \
                patch.object(preview, "_render", AsyncMock()) as render:
            await preview._build(None, [asset, None, asset], None)
            fetch.assert_awaited_once()
            render.assert_awaited_once_with([b"data", b"", b"data"], None)

    async def test_bounded_pipe_writes(self):
        sizes = []
        pipe = NS(write=lambda piece: sizes.append(len(piece)), drain=AsyncMock(), close=lambda: None)
        process = NS(stdin=pipe, stdout=NS(read=AsyncMock(return_value=b"done")), wait=AsyncMock())
        data = bytes(1024 ** 2 + 1)
        self.assertEqual(await preview._exchange(process, b"header", [data]), b"done")
        self.assertEqual(sum(sizes), len(data) + 6)
        self.assertLessEqual(max(sizes), 65536)
        self.assertEqual(pipe.drain.await_count, len(sizes) - 1)

    async def test_best_fitting_thumbnails(self):
        def image(size):
            return NS(file_id=str(size), file_size=size, width=size // 8, height=size // 8)
        msg = NS(photo=NS(sizes=[image(512), image(2048), image(4000)]))
        self.assertEqual(preview._select(msg, False)[0].file_size, 2048)
        self.assertEqual(preview._select(msg, False, 512)[0].file_size, 512)
        with self.assertRaises(HarnessError) as cm:
            preview._select(msg, False, 511)
        self.assertEqual(cm.exception.code, "SIZE_LIMIT")

    async def test_emoji_sheet_shared_budget(self):
        from pyrogram.raw import types as r
        from tgharness.operations import emoji_sheet
        docs = {}
        for i in (1, 2):
            doc = r.Document(id=i, access_hash=2, file_reference=b"a", date=1, mime_type="video/webm",
                             dc_id=1, attributes=[], size=12345,
                             thumbs=[r.PhotoSize(type="s", w=32, h=32, size=1024),
                                     r.PhotoSize(type="m", w=64, h=64, size=8192)])
            docs[str(i)] = doc, NS(alt="a")
        items = [dict(emoji_id=key) for key in docs]
        with patch.object(emoji_sheet, "_fetch_asset", AsyncMock(return_value=b"data")) as fetch, \
                patch.object(emoji_sheet, "_render", AsyncMock(return_value=([[], []], b"sheet"))):
            for budget, expected in [(2047, None), (2048, 2048), (9216, 9216), (16384, 16384)]:
                if expected is None:
                    with self.assertRaises(HarnessError) as cm:
                        await emoji_sheet._build(None, items, False, 3, budget, docs=docs)
                    self.assertEqual(cm.exception.code, "SIZE_LIMIT")
                    fetch.assert_not_awaited()
                else:
                    size, _ = await emoji_sheet._build(None, items, False, 3, budget, docs=docs)
                    self.assertEqual(size, expected)
                    self.assertEqual([item["source"] for item in items], ["thumbnail"] * 2)

    @unittest.skipUnless(importlib.util.find_spec("PIL"), "requires preview extra")
    async def test_art_budget_precedes_stream(self):
        from tgharness.operations import gallery, emoji_sheet
        with patch.object(gallery.config, "preview_input_bytes", 32), \
                patch.object(emoji_sheet, "_select", return_value=("a", 33, "still")), \
                patch.object(emoji_sheet, "_fetch_asset", AsyncMock(return_value=b"x" * 33)) as fetch:
            with self.assertRaises(HarnessError) as cm:
                await gallery.render(None, {"1": (None, NS(alt=""))},
                                     {"pack": {"id": "1"}, "items": [{"emoji_id": "1"}]}, {}, {"_inline": True})
            self.assertEqual(cm.exception.code, "SIZE_LIMIT")
            fetch.assert_not_awaited()

    async def test_layout_has_separate_bound(self):
        from tgharness.operations import preview_worker
        data = io.BytesIO(b'[[3],["layout",[],3]]\n[1]')
        with patch("tgharness.operations.layout_worker.render", return_value=(None, {})) as render:
            preview_worker.process(data, io.BytesIO(), max_input=1)
            render.assert_called_once()

    @unittest.skipUnless(importlib.util.find_spec("av"), "requires frames extra")
    async def test_two_endpoints(self):
        from tgharness.operations import frames
        from unittest.mock import MagicMock
        stream = NS(codec_context=NS(width=8, height=8))
        source = MagicMock()
        source.__enter__.return_value.streams.video = [stream]
        pictures = [NS(pts=i, time_base=0.01, width=8, height=8) for i in range(240)]
        with patch("av.open", return_value=source), patch.object(frames, "_video_frames", return_value=pictures), \
                patch.object(frames, "small", return_value=None) as convert:
            self.assertEqual(frames.video(b"", "mov", 2), [(0, None), (2390, None)])
            self.assertEqual(convert.call_count, 2)
