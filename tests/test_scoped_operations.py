import shlex
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tgharness.cli import build_parser, _command_args
from tgharness.core.config import config
from tgharness.core.errors import HarnessError
from tgharness.core.gateway import dispatch
from tgharness.core.operations import OPERATIONS
from tgharness.core.policy import check_command
from tgharness.operations.pages import page
from support.fake_telegram import OfflineClient


class Boundaries(unittest.IsolatedAsyncioTestCase):
    def test_examples_match_registered_operations(self):
        parser = build_parser()
        for name, spec in OPERATIONS.items():
            with self.subTest(command=name):
                parsed = parser.parse_args(shlex.split(spec.example))
                command, args = _command_args(parsed)
                self.assertEqual(command, name)
                if name in {"emoji_note", "emoji_save"}:
                    self.assertRegex(args["emoji_id"], r"^[1-9][0-9]{0,18}$")
                    self.assertRegex(args["pack_version"], r"^[0-9a-f]{32}$")
                # The local note store is privileged just like an exported file.
                local_write = name in {"download", "download_album", "emoji", "media_preview",
                                       "emoji_art", "emoji_note", "emoji_save"}
                self.assertEqual(spec.effect, "local_write" if local_write else "read")
                if local_write:
                    with self.assertRaises(HarnessError) as denied:
                        check_command(name, agent=True)
                    self.assertEqual(denied.exception.code, "READ_ONLY")

    def test_page_size_and_reordered_prefix(self):
        data, meta = page("unread", {}, "work", {1: "a" * 300000, 2: "ب" * 130000}, str)
        self.assertTrue(meta["truncated"])
        self.assertTrue(meta["has_more"])
        self.assertEqual(len(data), 1)
        with self.assertRaises(HarnessError) as raised:
            page("unread", {"cursor": meta["next_cursor"]}, "work", {2: "x", 1: "y"}, str)
        self.assertEqual(raised.exception.code, "INVALID_CURSOR")

    async def test_unavailable_access_is_not_an_empty_result(self):
        class Denied:
            def __getattr__(self, name):
                def fail(*args, **kwargs):
                    raise type("ChannelPrivate", (Exception,), {})("sensitive")
                return fail

        parser = build_parser()
        for name, spec in OPERATIONS.items():
            with self.subTest(command=name):
                command, args = _command_args(parser.parse_args(shlex.split(spec.example)))
                result = await dispatch(Denied(), command, args, account="work")
                self.assertEqual(result["error"]["code"], "ACCESS_DENIED")
                self.assertNotIn("sensitive", str(result))
                self.assertIsNone(result["data"])

    async def test_album_failure_leaves_no_first_file(self):
        class BrokenAlbum(OfflineClient):
            async def stream_media(self, message):
                yield b"x" * (9000 if message.id == 42 else 10)

        with tempfile.TemporaryDirectory() as tmp, patch.object(config, "download_dir", Path(tmp)):
            res = await dispatch(BrokenAlbum(name="test"), "download_album", {"chat_id": "@example", "message_id": 42})
            self.assertEqual(res["error"]["code"], "INCOMPLETE_DOWNLOAD")
            self.assertEqual(list(Path(tmp).iterdir()), [])

    async def test_no_overwrite_if_destination_appears_during_stream(self):
        class Concurrent(OfflineClient):
            async def stream_media(self, message):
                (config.download_dir / "report").write_bytes(b"existing")
                yield b"x" * 9000

        with tempfile.TemporaryDirectory() as tmp, patch.object(config, "download_dir", Path(tmp)):
            res = await dispatch(Concurrent(name="test"), "download",
                                 {"chat_id": "@example", "message_id": 42, "file_name": "report"})
            self.assertEqual(res["error"]["code"], "FILE_EXISTS")
            self.assertEqual((Path(tmp) / "report").read_bytes(), b"existing")

    async def test_empty_or_inaccessible_chat_messages(self):
        class NoMessages(OfflineClient):
            async def get_messages(self, *args, **kwargs):
                return None

        for name in ("media_info", "album", "download", "replies"):
            result = await dispatch(NoMessages(name="test"), name, {"chat_id": "@example", "message_id": 42})
            self.assertEqual(result["error"]["code"], "NOT_FOUND")
