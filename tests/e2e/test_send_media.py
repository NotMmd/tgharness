"""Reviewed single-file sends. Generate small real containers, never contact Telegram."""
import subprocess
import unittest
from functools import lru_cache

from .base import OfflineCase


@lru_cache(maxsize=8)
def sample(ext, color="red"):
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / ("fixture." + ext)
        source = "anullsrc=r=48000:cl=mono" if ext == "ogg" else f"color={color}:s=512x256"
        options = {"ogg": ["-t", "0.2", "-c:a", "libopus"],
                   "mp4": ["-t", "0.2", "-c:v", "libx264"]}.get(ext, ["-frames:v", "1"])
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i", source,
                        *options, "-threads", "1", str(path)], check=True, timeout=10)
        return path.read_bytes()


class MediaTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()
        self.outbox = self.home / "outbox"
        self.outbox.mkdir()
        self.invoke("--agent", "--account", "work", "limits-set", "--burst", "12", "--read", "90")

    def media(self, kind, name, *args, code=0):
        return self.invoke("--agent", "--account", "work", "send-media", kind, "@example", name,
                           "--silent", "--topic", "7", "--reply-to", "42", *args, code=code)

    def test_photo(self):
        self.roundtrip("photo", "png")

    def test_video(self):
        self.roundtrip("video", "mp4")

    def test_voice(self):
        self.roundtrip("voice", "ogg")

    def test_sticker(self):
        self.roundtrip("sticker", "webp")

    def roundtrip(self, kind, ext):
        name = "sample." + ext
        payload = sample(ext)
        (self.outbox / name).write_bytes(payload)
        caption = "" if kind == "sticker" else "سلام **literal** 👋"
        args = (kind, name, "--caption", caption) if caption else (kind, name)
        plan = self.media(*args, "--dry-run")["data"]
        effect = plan["effect"]
        self.assertEqual((effect["media_type"], effect["caption"], effect["topic"], effect["reply_to"],
                          effect["silent"], effect["file"]["name"], effect["file"]["size"]),
                         (kind, caption, 7, 42, True, name, len(payload)))
        self.assertFalse((self.home / "writes").exists())
        key = plan["plan_id"]
        self.approve(key)
        result = self.media(*args, "--execute", key)["data"]
        self.assertEqual((result["status"], result["verification"], result["media_type"]),
                         ("verified", "media_metadata", kind))
        self.assertEqual((self.home / "writes").read_text().splitlines(), [kind])
        self.assertNotIn("literal", str(self.invoke("receipt", key)))

    def test_changed_file_cannot_use_approval(self):
        self.start_server()
        photo = self.outbox / "p.jpg"
        photo.write_bytes(sample("jpg"))
        key = self.media("photo", photo.name, "--dry-run")["data"]["plan_id"]
        self.approve(key)
        photo.write_bytes(sample("jpg", "blue"))
        r = self.media("photo", photo.name, "--execute", key, code=1)
        self.assertEqual(r["error"]["code"], "SCOPE_CHANGED")
        self.assertFalse((self.home / "writes").exists())

    def test_no_content_probe_for_single_attachments(self):
        self.start_server()
        for kind in ("animation", "audio", "video_note", "video", "voice", "sticker"):
            name = kind + ".bin"
            (self.outbox / name).write_bytes(b"opaque")
            plan = self.media(kind, name, "--dry-run")["data"]
            self.assertEqual(plan["effect"]["media_type"], kind)
            self.assertNotIn("sha256", plan["effect"]["file"])
        self.assertFalse((self.home / "writes").exists())

    def test_reject_before_review(self):
        self.start_server()
        (self.outbox / "empty.png").touch()
        (self.outbox / "link.png").symlink_to(self.outbox / "empty.png")
        for name in ("../a.jpg", "link.png", "empty.png", "absent.jpg"):
            self.assertEqual(self.media("photo", name, "--dry-run", code=1)["error"]["code"], "INVALID_FILE")
        for kind in ("sticker", "document"):
            self.assertEqual(self.media(kind, "x.webp", "--caption", "lost", "--dry-run", code=1)
                             ["error"]["code"], "INVALID_ARGUMENT")
        self.assertFalse((self.home / "writes").exists())

    def test_sticker_returned_as_document(self):
        self.start_server()
        (self.outbox / "s.webp").write_bytes(sample("webp"))
        (self.home / "as-document").touch()
        args = ("sticker", "s.webp")
        key = self.media(*args, "--dry-run")["data"]["plan_id"]
        self.approve(key)
        for error in ("SUBMITTED_UNVERIFIED", "ALREADY_CLAIMED"):
            result = self.media(*args, "--execute", key, code=1)
            self.assertEqual(result["error"]["code"], error)
        self.assertEqual((self.home / "writes").read_text().splitlines(), ["sticker"])


class ForkMediaTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_update_never_invokes_send_twice(self):
        from io import BytesIO
        from types import SimpleNamespace as Obj
        from pyrogram import Client, enums, raw
        from pyrogram.parser import Parser
        from pyrogram.raw.core import TLObject
        from tgharness.core.receipts import submit

        class Stub:
            send_photo = Client.send_photo
            send_sticker = Client.send_sticker
            send_voice = Client.send_voice
            send_video = Client.send_video
            guess_mime_type = Client.guess_mime_type
            mimetypes = Client.mimetypes
            parse_mode = enums.ParseMode.DEFAULT

            def rnd_id(self):
                return 9

            async def resolve_peer(self, peer):
                return raw.types.InputPeerSelf()

            async def save_file(self, stream, **kwargs):
                if stream is None:
                    return None
                assert stream.read() == data
                return raw.types.InputFile(id=4, parts=1, name=stream.name, md5_checksum="")

            async def invoke(self, request, **kwargs):
                rpc = TLObject.read(BytesIO(request.write()))
                if isinstance(rpc, raw.functions.messages.UploadMedia):
                    assert isinstance(rpc.media, raw.types.InputMediaUploadedPhoto)
                    return Obj(photo=Obj(id=5, access_hash=3, file_reference=b""))
                assert isinstance(rpc, raw.functions.messages.SendMedia)
                assert kwargs == {"retries": 0, "sleep_threshold": 0}
                attempts.append(rpc)
                if len(attempts) > 1:
                    raise AssertionError("fork retried SendMedia after an ambiguous response")
                return Obj(updates=[])

        app = Stub()
        app.parser = Parser(app)
        for kind, ext in (("photo", "png"), ("sticker", "webp"), ("video", "mp4"), ("voice", "ogg")):
            with self.subTest(kind=kind):
                attempts = []
                name, data = "f." + ext, sample(ext)
                caption = "" if kind == "sticker" else "**literal** 👋"
                effect = dict(chat_id="-123", operation="send_media", file=dict(name=name), media_type=kind,
                              caption=caption, topic=7, reply_to=42, silent=True)
                with BytesIO(data) as stream, self.assertRaises(RuntimeError):
                    stream.name = name
                    await submit(app, effect, stream)
                request, = attempts
                self.assertTrue(request.silent)
                self.assertEqual((request.reply_to.top_msg_id, request.reply_to.reply_to_msg_id), (7, 42))
                self.assertEqual(request.message, caption)
                self.assertFalse(request.entities)
