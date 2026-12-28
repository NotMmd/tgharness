"""Exercise the installed isolated decoder through CLI and the Telegram adapter."""
import gzip
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import unittest

from .base import OfflineCase
from .test_preview import ACC, CHAT, PILLOW

VIDEO = PILLOW and importlib.util.find_spec("av") and shutil.which("ffmpeg")
TGS = PILLOW and importlib.util.find_spec("rlottie_python")
FRAMES = ("--frames", "3", "--allow-original")


def movie(root, *, sticker=False):
    # Five distinguishable frames; the fixture's Telegram duration deliberately lies.
    colors = [(240, 0, 0), (220, 60, 0), (0, 240, 0), (0, 120, 135), (0, 0, 240)]
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-filter_threads", "1", "-f", "rawvideo",
                    "-pix_fmt", "rgb24", "-s", "96x96", "-r", "4", "-i", "pipe:0", "-pix_fmt", "yuv420p",
                    "-c:v", "libvpx-vp9" if sticker else "mpeg4", "-threads", "1", "-f", "webm" if sticker else "mp4",
                    str(root / "clip")], input=b"".join(bytes(c) * (96 * 96) for c in colors), check=True, timeout=10)


def sticker(root, **changes):
    # A red square moves from left to right over five 30 fps frames.
    pos = {"a": 1, "k": [{"t": 0, "s": [100, 256, 0], "e": [412, 256, 0],
                          "i": {"x": [0.66], "y": [0.66]}, "o": {"x": [0.33], "y": [0.33]}},
                         {"t": 4, "s": [412, 256, 0]}]}
    layer = dict(ty=1, ind=1, ip=0, op=5, st=0, sr=1, sw=144, sh=144, sc="#ff0000",
                 ks={"p": pos, "a": {"a": 0, "k": [72, 72, 0]}, "s": {"a": 0, "k": [100, 100, 100]},
                     "r": {"a": 0, "k": 0}, "o": {"a": 0, "k": 100}})
    obj = dict(v="5.7.4", tgs=1, fr=30, w=512, h=512, ip=0, op=5, layers=[layer], assets=[])
    obj.update(changes)
    (root / "clip").write_bytes(gzip.compress(json.dumps(obj).encode(), mtime=0))


class Frames(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()

    @unittest.skipUnless(VIDEO, "install frames extra and ffmpeg")
    def test_video_pts_and_pixels(self):
        from PIL import Image
        movie(self.home)
        row = self.invoke(*ACC, "--direct", "media", "preview", CHAT, "80", *FRAMES)
        self.assertEqual((self.home / "streams").read_text().splitlines(), ["80"])
        data = row["data"]
        self.assertEqual([i["time_ms"] for i in data["items"]], [0, 500, 1000])
        self.assertEqual([i["index"] for i in data["items"]], [1, 2, 3])
        self.assertEqual({i["ref"] for i in data["items"]}, {f"m1:202:{CHAT}:80:7"})
        self.assertFalse(row["meta"]["partial"])
        self.assertLessEqual(data["size"], 256 * 1024)
        with Image.open(data["path"]) as sheet:
            self.assertEqual(sheet.format, "JPEG")
            for i in range(3):
                self.assertGreater(sheet.getpixel((112 + i * 224, 120))[i], 200)
        self.assertEqual(Path(data["path"]).stat().st_mode & 0o777, 0o600)

    @unittest.skipUnless(VIDEO, "install frames extra and ffmpeg")
    def test_thinning_keeps_real_first_and_last_pts(self):
        # 100 frames; double the interval after frame 49, with non-zero start.
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-filter_threads", "1",
                        "-f", "lavfi", "-i", "testsrc2=s=96x96:r=25:d=4",
                        "-vf", "setpts=PTS+50+max(0\\,N-49)", "-fps_mode", "vfr",
                        "-c:v", "mpeg4", "-threads", "1", "-f", "mp4", str(self.home / "clip")],
                       check=True, timeout=10)
        row = self.invoke(*ACC, "--direct", "media-preview", CHAT, "80", *FRAMES)
        times = [i["time_ms"] for i in row["data"]["items"]]
        self.assertEqual((times[0], times[-1]), (0, 5960))
        self.assertIn(times[1], [40 * (2 * n - 49) for n in range(60, 65)])

    @unittest.skipUnless(TGS, "install frames extra")
    def test_tgs_motion(self):
        from PIL import Image
        sticker(self.home)
        self.start_server()
        row = self.invoke(*ACC, "media-preview", CHAT, "82", *FRAMES)
        self.assertEqual(row["meta"]["transport"], "ipc")
        self.assertEqual([i["time_ms"] for i in row["data"]["items"]], [0, 67, 133])
        with Image.open(row["data"]["path"]) as sheet:
            for i, x in enumerate((54, 112, 170)):
                self.assertLess(sheet.getpixel((224 * i + x, 124))[1], 40)
                self.assertGreater(sheet.getpixel((224 * i + x, 124))[0], 210)
                self.assertGreater(sheet.getpixel((224 * i + (170 if not i else 54), 124))[1], 210)

    @unittest.skipUnless(VIDEO, "install frames extra and ffmpeg")
    def test_webm_sticker_shorter_than_request(self):
        movie(self.home, sticker=True)
        row = self.invoke(*ACC, "--direct", "media-preview", CHAT, "81", "--allow-original", "--frames", "6")
        self.assertTrue(row["meta"]["partial"])
        self.assertEqual([i["time_ms"] for i in row["data"]["items"]], [0, 250, 500, 750, 1000])

    @unittest.skipUnless(TGS, "install frames extra")
    def test_custom_emoji_only_on_its_message(self):
        sticker(self.home)
        (self.home / "no-thumb").touch()
        self.start_server()
        eid = "9007199254740993"
        for mid, reason in (("42", "EMOJI_NOT_FOUND"), ("54", "PROTECTED_MEDIA")):
            row = self.invoke(*ACC, "media-preview", CHAT, mid, *FRAMES, "--emoji-id", eid, code=1)
            self.assertEqual(row["error"]["code"], reason)
        self.assertFalse((self.home / "emoji-lookups").exists())
        self.assertFalse((self.home / "streams").exists())
        row = self.invoke(*ACC, "media-preview", CHAT, "62", *FRAMES, "--emoji-id", eid)
        self.assertEqual(row["data"]["emoji_id"], eid)
        self.assertEqual([i["time_ms"] for i in row["data"]["items"]], [0, 67, 133])
        self.assertEqual((self.home / "streams").read_text().splitlines(), ["original"])

    @unittest.skipUnless(TGS, "install frames extra")
    def test_reject_unapproved_or_ambiguous(self):
        sticker(self.home)
        self.start_server()
        for args in (("--frames", "3"), ("--frames", "7", "--allow-original"),
                     (*FRAMES, "--album"), ("--emoji-id", "42")):
            row = self.invoke(*ACC, "media-preview", CHAT, "82", *args, code=1)
            self.assertEqual(row["error"]["code"], "INVALID_ARGUMENT")
        self.assertFalse((self.home / "streams").exists())

    @unittest.skipUnless(TGS, "install frames extra")
    def test_reject_untrusted_data(self):
        sticker(self.home, assets=[{"p": "external.jpg", "u": "https://example.invalid/"}])
        self.start_server()
        for payload, reason in ((None, "INVALID_ANIMATION"), (b"corrupt", "INVALID_ANIMATION"),
                                (gzip.compress(b" " * (1024**2 + 1)), "FRAME_LIMIT")):
            if payload:
                (self.home / "clip").write_bytes(payload)
            row = self.invoke(*ACC, "media-preview", CHAT, "82", *FRAMES, code=1)
            self.assertEqual(row["error"]["code"], reason)
        self.assertFalse(list((self.home / "downloads").iterdir()))


class Isolation(unittest.IsolatedAsyncioTestCase):
    async def test_unavailable_before_stream(self):
        from types import SimpleNamespace as NS
        from unittest.mock import AsyncMock, patch
        from tgharness.core.errors import HarnessError
        from tgharness.operations.preview import preview
        app = NS(stream_media=AsyncMock())
        msg = NS(chat=NS(), video=NS(mime_type="video/mp4", file_size=123, file_id="example"))
        with patch("tgharness.operations.preview.target", return_value=(msg.chat, msg, 1)), \
                patch("importlib.util.find_spec", side_effect=lambda name: name == "PIL"), \
                self.assertRaises(HarnessError) as exc:
            await preview(app, "media_preview", {"frames": 2, "allow_original": True}, "work")
        self.assertEqual(exc.exception.code, "CODEC_UNAVAILABLE")
        app.stream_media.assert_not_called()

    async def test_decoder_not_found_is_not_corrupt_file(self):
        if not VIDEO:
            self.skipTest("install frames extra and ffmpeg")
        from unittest.mock import patch
        import av
        from tgharness.operations.frames import decode
        with patch("av.open", side_effect=av.error.DecoderNotFoundError(1, "missing")):
            self.assertEqual(decode(b"", "mov", 2), (None, ["CODEC_UNAVAILABLE"]))

    async def test_cancel_worker_reaps_process(self):
        import asyncio
        import sys
        from unittest.mock import patch
        from tgharness.operations.preview import _render
        proc = await asyncio.create_subprocess_exec(sys.executable, "-I", "-c", "import time;time.sleep(30)",
                                                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        started = asyncio.Event()
        async def spawn(*args, **kwargs):
            started.set()
            return proc
        try:
            with patch("asyncio.create_subprocess_exec", spawn):
                task = asyncio.create_task(_render([b"test"], ("mov", 3)))
                await asyncio.wait_for(started.wait(), 2)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 3)
                self.assertIsNotNone(proc.returncode)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
