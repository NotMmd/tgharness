"""Direct, offline byte accounting and cancellation at the streaming boundary."""
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, patch

from pyrogram.file_id import FileId, FileType

from tgharness.core import media_cache
from tgharness.core.errors import HarnessError
from tgharness.core.media_cache import CHUNK, Cache
from tgharness.core.progress import reporter
from tgharness.operations import emoji, media, preview


class MediaProgress(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.cfg = Obj(workdir=root, download_dir=root / "downloads", media_cache_mib=4, media_cache_ttl=3600,
                       preview_input_bytes=8 * 1024**2)
        cfg = patch.object(media, "config", self.cfg)
        cfg.start()
        self.addCleanup(cfg.stop)
        self.cache = Cache(self.cfg)
        fid = FileId(file_type=FileType.DOCUMENT, dc_id=2, media_id=123, access_hash=456).encode()
        doc = Obj(file_id=fid, file_unique_id="file", file_size=2 * CHUNK + 3)
        self.msg = Obj(chat=Obj(id=-42), id=7, document=doc, empty=False, media_group_id=10)
        self.app = Obj(get_chat=AsyncMock(return_value=self.msg.chat), get_me=AsyncMock(return_value=Obj(id=1)),
                       get_messages=AsyncMock(return_value=self.msg))
        self.args = {"chat_id": -42, "message_id": 7}

    def use_reporter(self, callback):
        token = reporter.set(callback)

        async def restore():
            # On Python 3.10 synchronous cleanups run outside the test task's context.
            reporter.reset(token)

        self.addAsyncCleanup(restore)

    async def download(self, stream):
        self.app.stream_media = stream
        return await media.media_operation(self.app, "download", self.args, "work")

    async def test_cancelled_transfer_does_not_checkpoint(self):
        waiting = asyncio.Event()

        async def stream(msg, *, offset=0):
            yield b"a" * CHUNK
            waiting.set()
            await asyncio.Event().wait()

        task = asyncio.create_task(self.download(stream))
        await asyncio.wait_for(waiting.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(list(self.cfg.download_dir.iterdir()), [])
        with self.cache.locked():
            self.assertEqual(list(self.cache.root.iterdir()), [])

    async def checkpoint(self):
        async def interrupted(msg, *, offset=0):
            yield b"a" * CHUNK

        with self.assertRaises(HarnessError) as exc:
            await self.download(interrupted)
        self.assertEqual(exc.exception.code, "INCOMPLETE_DOWNLOAD")
        prefix, = self.cache.root.glob("*.part")
        self.assertEqual(prefix.read_bytes(), b"a" * CHUNK)
        return prefix

    async def test_resume_counts_only_new_chunks_and_hits_stay_silent(self):
        prefix = await self.checkpoint()
        self.assertIsNone(reporter.get())
        deltas = []

        async def report(delta):
            deltas.append(delta)

        async def rest(msg, *, offset=0):
            self.assertEqual(offset, 1)
            yield b"b" * CHUNK
            self.assertEqual(deltas, [CHUNK])
            yield b"end"
            yield b""

        self.use_reporter(report)
        row, _ = await self.download(rest)
        self.assertEqual((row["cache"], row["transferred_bytes"]), ("resumed", CHUNK + 3))
        self.assertEqual(Path(row["path"]).read_bytes(), b"a" * CHUNK + b"b" * CHUNK + b"end")
        self.assertFalse(prefix.exists())
        self.args["file_name"] = "copy"
        hit, _ = await self.download(rest)
        self.assertEqual((hit["cache"], hit["transferred_bytes"]), ("hit", 0))
        self.assertEqual(deltas, [CHUNK, 3])

    async def test_cancel_in_callback_closes_stream_before_return(self):
        closed = False

        async def stream(msg, *, offset=0):
            nonlocal closed
            try:
                yield b"a" * CHUNK
            finally:
                closed = True

        async def cancel(delta):
            raise asyncio.CancelledError

        self.use_reporter(cancel)
        with self.assertRaises(asyncio.CancelledError):
            await self.download(stream)
        self.assertTrue(closed)
        self.assertEqual(list(self.cfg.download_dir.iterdir()), [])
        self.assertEqual(list(self.cache.root.iterdir()), [])

    async def test_inline_emoji_and_preview_count_input_not_rendered_bytes(self):
        async def stream(file_id):
            yield b"RIFF"
            yield b"0000WEBP"

        self.app.stream_media = stream
        self.msg.text = "x"
        self.msg.entities = [Obj(custom_emoji_id="123", offset=0, length=1)]
        doc = Obj(id=123, mime_type="image/webp", dc_id=2, access_hash=456, file_reference=b"", size=12)
        self.msg.document.mime_type = "image/webp"
        self.msg.document.thumbs = [Obj(file_id="small", width=10, height=10, file_size=12)]
        report = AsyncMock()
        self.use_reporter(report)
        args = dict(self.args, _inline=True)
        with patch.object(emoji, "documents", return_value={"123": (doc, Obj(alt="x"))}):
            info, _ = await emoji.download(self.app, "emoji", dict(args, emoji_id="123"), "work")
        self.assertEqual(info["size"], 12)
        with patch.object(preview, "config", self.cfg), patch.object(preview.importlib.util, "find_spec"), \
                patch.object(preview, "_render", return_value=([None], b"jpeg")):
            info, _ = await preview.preview(self.app, "media_preview", args, "work")
        self.assertEqual((info["input_bytes"], info["size"]), (12, 4))
        self.assertEqual([call.args for call in report.await_args_list], [(4,), (8,), (4,), (8,)])
        self.assertEqual(list(self.cfg.download_dir.iterdir()), [])

    async def test_cancel_during_album_cache_copy_preserves_old_prefix(self):
        prefix = await self.checkpoint()
        other = Obj(**vars(self.msg))
        other.id = 8
        other.document = Obj(file_id=self.msg.document.file_id, file_unique_id="other", file_size=4)
        self.app.get_messages.side_effect = lambda chat, message_ids, replies: (
            [other, self.msg] if isinstance(message_ids, list) else self.msg)

        async def stream(msg, *, offset=0):
            if msg.id == 7:
                self.assertEqual(offset, 1)
                yield b"b" * CHUNK
                yield b"end"
            else:
                yield b"next"

        digest = media_cache.digest

        async def cancel_second_copy(path, size, out=None):
            if size == 4 and out is not None:
                raise asyncio.CancelledError
            return await digest(path, size, out)

        self.app.stream_media = stream
        report = AsyncMock()
        self.use_reporter(report)
        with patch.object(media_cache, "digest", cancel_second_copy), self.assertRaises(asyncio.CancelledError):
            await media.media_operation(self.app, "download_album", self.args, "work")
        self.assertEqual([call.args for call in report.await_args_list], [(CHUNK,), (3,), (4,)])
        self.assertEqual(list(self.cfg.download_dir.iterdir()), [])
        self.assertEqual(list(self.cache.root.iterdir()), [prefix])
        self.assertEqual(prefix.read_bytes(), b"a" * CHUNK)
        report.reset_mock()
        row, _ = await media.media_operation(self.app, "download_album", self.args, "work")
        self.assertEqual([item["cache"] for item in row["files"]], ["resumed", "miss"])
        self.assertEqual([call.args for call in report.await_args_list], [(CHUNK,), (3,), (4,)])
        self.assertEqual([p.suffix for p in self.cache.root.iterdir()], [".full", ".full"])

    async def test_cancel_with_backpressured_worker_stdout_reaps_process(self):
        # Cancel during input streaming while the worker's stdout is already full.
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-c", "import os,time; os.write(1, b'x'*4096); time.sleep(10)",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, limit=64)
        try:
            await asyncio.wait_for(proc.stdout.readexactly(1), 2)
            with patch.object(asyncio, "create_subprocess_exec", return_value=proc), \
                    patch.object(proc.stdin, "drain", side_effect=asyncio.CancelledError) as drain:
                task = asyncio.create_task(preview._render([b"input"]))
                done, _ = await asyncio.wait([task], timeout=2)
                self.assertIn(task, done, "worker cleanup blocked on an unread pipe")
                with self.assertRaises(asyncio.CancelledError):
                    await task
                drain.assert_awaited_once()
                self.assertTrue(proc.stdin.is_closing())
            self.assertIsNotNone(proc.returncode)
            self.assertTrue(proc.stdout.at_eof())
        finally:
            if proc.returncode is None:
                proc.kill()
            await proc.stdout.read()
            await proc.wait()

    async def test_overrun_not_reported_or_saved_without_cache(self):
        self.cfg.media_cache_mib = 0
        self.msg.document.file_size = 4

        async def stream(msg):
            yield b"ok"
            yield b"too much"

        report = AsyncMock()
        self.use_reporter(report)
        with self.assertRaises(HarnessError) as exc:
            await self.download(stream)
        self.assertEqual(exc.exception.code, "INCOMPLETE_DOWNLOAD")
        report.assert_awaited_once_with(2)
        self.assertEqual(list(self.cfg.download_dir.iterdir()), [])
        self.assertFalse(self.cache.root.exists())
