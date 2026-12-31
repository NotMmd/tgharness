"""Offline cache I/O and contention at the download boundary."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, patch

from pyrogram.file_id import FileId, FileType

from tgharness.core import media_cache
from tgharness.core.errors import HarnessError
from tgharness.core.media_cache import CHUNK, Cache
from tgharness.operations import media


class CacheIO(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        cfg = Obj(workdir=root, download_dir=root / "downloads", media_cache_mib=4, media_cache_ttl=3600)
        config = patch.object(media, "config", cfg)
        config.start()
        self.addCleanup(config.stop)
        self.cache = Cache(cfg)
        self.chat = Obj(id=-42)
        self.messages = {}
        self.app = Obj(get_chat=AsyncMock(return_value=self.chat), get_me=AsyncMock(return_value=Obj(id=1)),
                       get_messages=AsyncMock(side_effect=self.get_messages), stream_media=self.stream)

    def get_messages(self, chat, message_ids, replies):
        if isinstance(message_ids, list):
            return list(self.messages.values())
        return self.messages[message_ids]

    def add(self, mid, size=4):
        fid = FileId(file_type=FileType.DOCUMENT, dc_id=2, media_id=mid, access_hash=456).encode()
        doc = Obj(file_id=fid, file_unique_id=str(mid), file_size=size)
        self.messages[mid] = Obj(id=mid, document=doc, chat=self.chat, empty=False, media_group_id=10)

    async def stream(self, msg, *, offset=0):
        yield bytes([msg.id]) * (msg.document.file_size - offset * CHUNK)

    async def download(self, mid, album=False, **kwargs):
        args = dict(chat_id=self.chat.id, message_id=mid, **kwargs)
        data, _ = await media.media_operation(self.app, "download_album" if album else "download", args, "work")
        return data

    async def test_hit_copies_and_verifies_in_one_read(self):
        self.add(7)
        first = await self.download(7)
        with patch.object(media_cache, "digest", wraps=media_cache.digest) as digest:
            hit = await self.download(7, file_name="copy")
        self.assertEqual((hit["cache"], hit["sha256"]), ("hit", first["sha256"]))
        self.assertEqual(Path(hit["path"]).read_bytes(), bytes([7]) * 4)
        self.assertEqual(digest.await_count, 1)

    async def test_album_scans_once_per_lookup_or_commit(self):
        for mid in range(7, 12):
            self.add(mid)
        scans = []
        iterdir = Path.iterdir

        def count(path):
            if path == self.cache.root:
                scans.append(path)
            return iterdir(path)

        with patch.object(Path, "iterdir", count):
            rows = (await self.download(7, album=True))["files"]
            self.assertEqual([r["cache"] for r in rows], ["miss"] * 5)
            self.assertLessEqual(len(scans), 2)
            scans.clear()
            rows = (await self.download(7, album=True))["files"]
            self.assertEqual([r["cache"] for r in rows], ["hit"] * 5)
            self.assertEqual(len(scans), 1)

    async def test_unrelated_downloads_can_stream_and_finish_together(self):
        self.add(7)
        self.add(8)
        started = set()
        both = asyncio.Event()

        async def stream(msg, *, offset=0):
            started.add(msg.id)
            if len(started) == 2:
                both.set()
            await asyncio.wait_for(both.wait(), 2)
            yield bytes([msg.id]) * 4

        self.app.stream_media = stream
        rows = await asyncio.gather(self.download(7), self.download(8))
        self.assertEqual([r["cache"] for r in rows], ["miss", "miss"])
        for mid, row in zip((7, 8), rows):
            self.assertEqual(Path(row["path"]).read_bytes(), bytes([mid]) * 4)
        self.assertEqual([p.suffix for p in self.cache.root.iterdir()], [".full", ".full"])

    async def test_late_partial_cannot_downgrade_concurrent_full_entry(self):
        self.add(7, CHUNK + 4)
        started = asyncio.Event()
        finish = asyncio.Event()

        async def stream(msg, *, offset=0):
            yield bytes([msg.id]) * CHUNK
            if not started.is_set():
                started.set()
                await finish.wait()
            else:
                yield b"tail"

        self.app.stream_media = stream
        slow = asyncio.create_task(self.download(7, file_name="slow"))
        await asyncio.wait_for(started.wait(), 2)
        try:
            await self.download(7)
        finally:
            finish.set()
        with self.assertRaises(HarnessError) as exc:
            await slow
        self.assertEqual(exc.exception.code, "INCOMPLETE_DOWNLOAD")
        self.assertEqual([p.suffix for p in self.cache.root.iterdir()], [".full"])
        hit = await self.download(7, file_name="retry")
        self.assertEqual(hit["cache"], "hit")

    async def test_album_resumes_repeated_file_with_one_prefix_read(self):
        self.add(7, CHUNK + 4)

        async def cut(msg, *, offset=0):
            yield bytes([msg.id]) * CHUNK

        self.app.stream_media = cut
        with self.assertRaises(HarnessError) as exc:
            await self.download(7)
        self.assertEqual(exc.exception.code, "INCOMPLETE_DOWNLOAD")
        self.add(8)
        self.messages[8].document = self.messages[7].document
        self.app.stream_media = self.stream
        with patch.object(media_cache, "digest", wraps=media_cache.digest) as digest:
            rows = (await self.download(7, album=True))["files"]
        self.assertEqual([r["cache"] for r in rows], ["resumed", "hit"])
        self.assertEqual([r["transferred_bytes"] for r in rows], [4, 0])
        for row in rows:
            self.assertEqual(Path(row["path"]).read_bytes(), bytes([7]) * (CHUNK + 4))
        prefixes = [c for c in digest.await_args_list if c.args[0].suffix == ".part"]
        self.assertEqual(len(prefixes), 1)

    async def test_unsupported_resume_skips_prefix_read(self):
        self.add(7, CHUNK + 4)

        async def cut(msg, *, offset=0):
            yield bytes([msg.id]) * CHUNK

        async def restart(msg):
            yield bytes([msg.id]) * msg.document.file_size

        self.app.stream_media = cut
        with self.assertRaises(HarnessError):
            await self.download(7)
        self.app.stream_media = restart
        with patch.object(media_cache, "digest", wraps=media_cache.digest) as digest:
            row = await self.download(7)
        self.assertEqual(row["cache"], "miss")
        self.assertFalse(any(c.args[0].suffix == ".part" for c in digest.await_args_list))

    async def test_recheck_is_unlocked_and_staged_mutation_fails_closed(self):
        self.add(7)
        recheck = media._recheck

        async def change(*args):
            await recheck(*args)
            self.assertEqual(self.cache.manage("status")["entries"], 0)
            staged, = media.config.download_dir.glob(".tg-*/*")
            staged.write_bytes(b"oops")

        with patch.object(media, "_recheck", change), self.assertRaises(HarnessError) as exc:
            await self.download(7)
        self.assertEqual(exc.exception.code, "INTEGRITY_ERROR")
        self.assertFalse(list(media.config.download_dir.iterdir()))
        self.assertFalse(list(self.cache.root.iterdir()))

    async def test_album_commit_bounds_bytes_and_entries_before_status(self):
        for mid in range(7, 11):
            self.add(mid, 2 * CHUNK)
        rows = (await self.download(7, album=True))["files"]
        self.assertEqual([r["cache"] for r in rows], ["miss"] * 4)
        self.assertEqual([p.stat().st_size for p in self.cache.root.iterdir()], [2 * CHUNK] * 2)
        with patch.object(media_cache, "MAX_ENTRIES", 1):
            await self.download(7, file_name="copy")
            self.assertEqual([p.suffix for p in self.cache.root.iterdir()], [".full"])
