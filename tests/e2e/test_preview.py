"""Photo preview through real fork file IDs and an isolated local renderer."""
import importlib.util
from pathlib import Path
import unittest

from .base import OfflineCase

PILLOW = importlib.util.find_spec("PIL") is not None
ACC = ("--account", "work")
CHAT = "-1001234567890"


def photos(root):
    from PIL import Image
    Image.new("RGB", (800, 600), "purple").save(root / "original.jpg")
    for mid, color in ((42, "red"), (44, "lime"), (47, "blue")):
        Image.new("RGB", (160, 120), color).save(root / f"thumb-{mid}.jpg")


@unittest.skipUnless(PILLOW, "install the preview extra")
class Preview(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()
        photos(self.home)
        self.log = self.home / "streams"

    def test_thumbnail_not_progressive_original(self):
        from PIL import Image
        row = self.invoke(*ACC, "--direct", "media", "preview", "@example", "42")
        self.assertEqual(self.log.read_text().splitlines(), ["42 m"])
        data = row["data"]
        self.assertEqual(data["items"][0]["source"], "thumbnail")
        self.assertEqual(data["items"][0]["ref"], f"m1:202:{CHAT}:42:7")
        file = Path(data["path"])
        self.assertEqual(file.parent, self.home / "downloads")
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        with Image.open(file) as image:
            self.assertEqual(image.format, "JPEG")
            self.assertGreater(image.getpixel((image.width // 2, image.height // 2))[0], 230)
            self.assertLessEqual(max(image.size), 640)

    def test_sorted_album_ipc_and_original_only_by_permission(self):
        from PIL import Image
        (self.home / "thumb-44.jpg").unlink()
        self.start_server()
        cmd = (*ACC, "media-preview", f"m1:202:{CHAT}:44:7", "--album")
        row = self.invoke(*cmd)
        self.assertEqual(row["meta"]["transport"], "ipc")
        self.assertEqual(row["meta"]["coverage"], "visible_members_only")
        self.assertTrue(row["meta"]["partial"])
        self.assertEqual(self.log.read_text().splitlines(), ["42 m", "47 m"])
        data = row["data"]
        self.assertEqual([i["index"] for i in data["items"]], [1, 2, 3])
        self.assertEqual([i["ref"] for i in data["items"]], [f"m1:202:{CHAT}:{i}:7" for i in (42, 44, 47)])
        self.assertEqual(data["items"][1]["error"], "NO_PREVIEW")
        with Image.open(data["path"]) as im:
            self.assertEqual(im.size, (672, 224))
            self.assertGreater(im.getpixel((112, 112))[0], 230)
            self.assertGreater(im.getpixel((560, 112))[2], 230)
            for x in (0, 224, 448):
                self.assertGreater(im.crop((x, 0, x+40, 30)).convert("L").getextrema()[1], 200)
        row = self.invoke(*cmd, "--allow-original")
        self.assertFalse(row["meta"]["partial"])
        self.assertEqual(self.log.read_text().splitlines()[-3:], ["42 m", "44 y", "47 m"])
        self.assertEqual(row["data"]["items"][1]["source"], "original")
        self.assertNotEqual(row["data"]["path"], data["path"])

    def test_budget_and_protection_before_any_stream(self):
        for mid, flags, reason in [("42", ("--album", "--max-bytes", "1"), "SIZE_LIMIT"),
                                   ("54", ("--allow-original",), "PROTECTED_MEDIA"),
                                   ("53", (), "NO_PREVIEW")]:
            res = self.invoke(*ACC, "media", "preview", CHAT, mid, *flags, code=1)
            self.assertEqual(res["error"]["code"], reason)
        self.assertFalse(self.log.exists())

    def test_bad_media_keeps_number_and_never_retries_original(self):
        (self.home / "thumb-44.jpg").write_bytes(b"not an image")
        row = self.invoke(*ACC, "media", "preview", CHAT, "42", "--album", "--allow-original")
        self.assertTrue(row["meta"]["partial"])
        self.assertEqual(row["data"]["items"][1]["error"], "INVALID_IMAGE")
        self.assertEqual(row["data"]["items"][2]["index"], 3)
        self.assertEqual(self.log.read_text().splitlines(), ["42 m", "44 m", "47 m"])

    def test_lie_about_size_and_short_transfer(self):
        from PIL import Image
        # A valid PNG header declaring a huge raster, without allocating it here.
        from io import BytesIO
        import struct
        import zlib
        buf = BytesIO()
        Image.new("RGB", (1, 1)).save(buf, format="PNG")
        img = bytearray(buf.getvalue())
        img[16:24] = struct.pack(">II", 5000, 5000)
        img[29:33] = struct.pack(">I", zlib.crc32(img[12:29]))
        (self.home / "thumb-42.jpg").write_bytes(img)
        cmd = (*ACC, "media-preview", CHAT, "42")
        self.assertEqual(self.invoke(*cmd, code=1)["error"]["code"], "PIXEL_LIMIT")
        (self.home / "short-file").touch()
        self.assertEqual(self.invoke(*cmd, code=1)["error"]["code"], "INCOMPLETE_DOWNLOAD")
        self.assertFalse(list((self.home / "downloads").iterdir()))

    def test_cannot_bypass_local_policy_or_overwrite(self):
        cmd = (*ACC, "media", "preview", CHAT, "42")
        self.assertEqual(self.invoke("--agent", *cmd, code=1)["error"]["code"], "READ_ONLY")
        self.assertFalse(self.log.exists())
        path = Path(self.invoke(*cmd)["data"]["path"])
        path.write_bytes(b"keep")
        self.assertEqual(self.invoke(*cmd, code=1)["error"]["code"], "FILE_EXISTS")
        self.assertEqual(path.read_bytes(), b"keep")
        self.assertEqual(self.log.read_text().splitlines(), ["42 m"])

    def test_busy_root_precedes_transfer(self):
        import fcntl
        import os
        root = self.home / "downloads"
        root.mkdir(exist_ok=True)
        fd = os.open(root, os.O_DIRECTORY | os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            row = self.invoke(*ACC, "media", "preview", CHAT, "42", code=1)
            self.assertEqual(row["error"]["code"], "BUSY")
        finally:
            os.close(fd)
        self.assertFalse(self.log.exists())

    def test_full_sheet_maps_tenth_cell_back_to_message(self):
        from PIL import Image
        (self.home / "ten-photos").touch()
        for i in range(10):
            Image.new("RGB", (160, 120), (20 * i, 0, 125)).save(self.home / f"thumb-{70 + i}.jpg")
        self.start_server()
        row = self.invoke(*ACC, "media", "preview", CHAT, "75", "--album")
        items = row["data"]["items"]
        self.assertEqual(len(items), 10)
        self.assertEqual(self.log.read_text().splitlines(), [f"{mid} m" for mid in range(70, 80)])
        self.assertEqual([x["index"] for x in items], list(range(1, 11)))
        with Image.open(row["data"]["path"]) as image:
            self.assertEqual(image.size, (896, 672))
            for i, item in enumerate(items):
                self.assertEqual(item["ref"], f"m1:202:{CHAT}:{70 + i}:7")
                self.assertAlmostEqual(image.getpixel((112 + 224 * (i % 4), 112 + 224 * (i // 4)))[0], 20 * i, delta=5)
        selected = self.invoke(*ACC, "media-preview", items[-1]["ref"])
        self.assertEqual(selected["data"]["items"][0]["ref"], items[-1]["ref"])

    def test_protected_late_member_denies_entire_sheet(self):
        (self.home / "protected-member").touch()
        row = self.invoke(*ACC, "media", "preview", CHAT, "42", "--album", "--allow-original", code=1)
        self.assertEqual(row["error"]["code"], "PROTECTED_MEDIA")
        self.assertFalse(self.log.exists())

    def test_document_thumbnail_and_not_filename(self):
        (self.home / "thumb-58.jpg").write_bytes((self.home / "thumb-42.jpg").read_bytes())
        row = self.invoke(*ACC, "media", "preview", CHAT, "58")
        self.assertEqual(self.log.read_text().splitlines(), ["58 m"])
        self.assertNotIn("private.jpg", str(row))


class OptionalLibrary(unittest.IsolatedAsyncioTestCase):
    async def test_missing_extra_before_transfer(self):
        from unittest.mock import AsyncMock, patch
        from tgharness.core.gateway import dispatch
        from support.fake_telegram import OfflineClient
        app = OfflineClient(name="office")
        app.stream_media = AsyncMock()
        with patch("tgharness.operations.preview.importlib.util.find_spec", return_value=None):
            row = await dispatch(app, "media_preview", {"chat_id": int(CHAT), "message_id": 42}, account="work")
        self.assertEqual(row["error"]["code"], "PREVIEW_UNAVAILABLE")
        app.stream_media.assert_not_called()
