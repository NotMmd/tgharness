import tempfile
import unittest
from contextlib import ExitStack
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, patch

from pyrogram import Client, enums, raw
from pyrogram.parser import Parser
from tgharness.core import policy, receipts
from tgharness.core.config import Config


class DocumentSender:
    send_document = Client.send_document
    send_video = Client.send_video
    guess_mime_type = Client.guess_mime_type
    mimetypes = Client.mimetypes
    parse_mode = enums.ParseMode.DEFAULT
    me = None

    def __init__(self):
        self.parser = Parser(self)
        self.calls = 0

    def rnd_id(self):
        return 7

    async def resolve_peer(self, peer):
        return raw.types.InputPeerSelf()

    async def save_file(self, stream, **kwargs):
        if stream:
            return raw.types.InputFileBig(id=1, parts=1, name=stream.name)

    async def invoke(self, rpc, **kwargs):
        self.calls += 1
        if self.calls > 1:
            raise AssertionError("repeated submission")
        return Obj(updates=[])


class FileSubmission(unittest.IsolatedAsyncioTestCase):
    async def test_premium_sender_reaches_fork_size_check(self):
        with tempfile.TemporaryDirectory() as d, ExitStack() as files:
            path = Path(d) / "config.yaml"
            path.write_text(f"telegram:\n  workdir: {d}\n  accounts:\n    work: {{expected_id: 202}}\n")
            outbox = path.parent / "outbox"
            outbox.mkdir()
            (outbox / "f.bin").write_bytes(b"x")
            app = DocumentSender()
            app.get_me = AsyncMock(return_value=Obj(id=202, is_bot=False, is_premium=True))
            app.get_chat = AsyncMock(return_value=Obj(id=73))
            effect, stream = await policy.prepare(Config(path), app, "work", dict(operation="upload", chat_id=73,
                                                  file="f.bin"), files)
            self.assertIs(app.me, app.get_me.return_value)
            app.get_me.assert_awaited_once()
            # Simulate size without allocating the file or starting a session.
            with patch.object(stream, "tell", return_value=2100 * 1024**2), \
                    patch.object(app, "rnd_id", side_effect=RuntimeError("past size check")):
                with self.assertRaisesRegex(RuntimeError, "past size check"):
                    await Client.save_file(app, stream)

    async def run_file(self, app, op="upload"):
        effect = dict(account="work", sender_id="202", chat_id="73", topic=None, reply_to=None,
                      operation=op, caption="", silent=False, media_type="video")
        with BytesIO(b"abc") as fp, patch.object(receipts.review, "claim"), patch.object(receipts.review, "finish"):
            fp.name = "clip.mp4"
            return await receipts.execute(None, app, effect, "plan", "request", fp)

    async def test_unrecognized_update_never_replays_document(self):
        app = DocumentSender()
        result = await self.run_file(app)
        self.assertEqual(app.calls, 1)
        self.assertEqual(result["error"]["code"], "OUTCOME_UNKNOWN")

    async def test_seek_failure_is_before_submission(self):
        app = DocumentSender()
        with patch(__name__ + ".BytesIO") as stream:
            stream.return_value.__enter__.return_value.seek.side_effect = OSError("unavailable")
            result = await self.run_file(app)
        self.assertEqual(app.calls, 0)
        self.assertEqual(result["error"]["code"], "UPLOAD_PREPARATION_FAILED")

    async def test_missing_primary_handle_stops_before_send(self):
        for op in ("upload", "send_media"):
            with self.subTest(op=op):
                app = DocumentSender()
                app.save_file = AsyncMock(return_value=None)
                result = await self.run_file(app, op)
                self.assertEqual(app.calls, 0)
                self.assertEqual(result["data"]["status"], "not_applied")
                self.assertEqual(result["error"]["code"], "UPLOAD_PREPARATION_FAILED")

    async def test_file_failure_before_send_is_definitive(self):
        for op in ("upload", "send_media"):
            with self.subTest(op=op):
                app = DocumentSender()
                app.save_file = AsyncMock(side_effect=ValueError("size"))
                result = await self.run_file(app, op)
                app.save_file.assert_awaited_once()
                self.assertEqual(app.calls, 0)
                self.assertEqual(result["data"]["status"], "not_applied")
                self.assertEqual(result["error"]["code"], "UPLOAD_PREPARATION_FAILED")
