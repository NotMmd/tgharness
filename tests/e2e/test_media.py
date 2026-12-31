from pathlib import Path

from .base import OfflineCase


class MediaTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()
        self.downloads = self.home / "downloads"

    def test_metadata_and_album_never_download(self):
        self.start_server()
        info = self.invoke("media-info", "@example", "42")["data"]
        self.assertEqual(info["file"]["size"], 9000)
        self.assertEqual(info["message_id"], "42")
        album = self.invoke("--view", "detail", "album", "@example", "42")
        self.assertEqual([m["id"] for m in album["data"]], ["42", "43"])
        self.assertEqual(album["meta"]["album_id"], "9999999999999999")
        self.assertEqual(self.invoke("album", "@example", "52", code=1)["error"]["code"], "NOT_ALBUM")
        self.assertFalse((self.home / "streams").exists())

    def test_large_download_budget(self):
        cmd = ("download", "@example", "42", "--max-bytes", str(1024**3))
        self.assertEqual(self.invoke(*cmd)["data"]["size"], 9000)

    def test_single_receipt_and_no_overwrite(self):
        cmd = ("download", "@example", "42", "--file-name", "تست.pdf")
        receipt = self.invoke(*cmd)["data"]
        self.assertEqual(receipt["size"], 9000)
        path = Path(receipt["path"])
        self.assertEqual(path, self.downloads / "تست.pdf")
        self.assertEqual(path.read_bytes(), b"*" * 9000)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.invoke(*cmd, code=1)["error"]["code"], "FILE_EXISTS")
        self.assertEqual(path.read_bytes(), b"*" * 9000)

    def test_reject_unsafe_or_incomplete_files(self):
        self.downloads.mkdir(exist_ok=True)
        (self.downloads / "link").symlink_to(self.home / "escape")
        for mid, flags, reason in [("42", ("--file-name", "../outside"), "INVALID_PATH"),
                                   ("42", ("--file-name", "link"), "FILE_EXISTS"),
                                   ("42", ("--max-bytes", "1"), "SIZE_LIMIT"),
                                   ("54", (), "PROTECTED_MEDIA"), ("55", (), "INCOMPLETE_DOWNLOAD"),
                                   ("56", (), "INCOMPLETE_DOWNLOAD"), ("57", (), "SIZE_UNKNOWN")]:
            with self.subTest(mid=mid, flags=flags):
                res = self.invoke("download", "@example", mid, *flags, code=1)
                self.assertEqual(res["error"]["code"], reason)
        self.assertFalse((self.home / "escape").exists())
        self.assertFalse((self.home / "outside").exists())
        self.assertEqual([f.name for f in self.downloads.iterdir()], ["link"])

    def test_album_budget_and_receipts(self):
        self.start_server()
        cmd = ("download-album", "@example", "42")
        result = self.invoke(*cmd, "--max-bytes", "10000", code=1)
        self.assertEqual(result["error"]["code"], "SIZE_LIMIT")
        self.assertFalse((self.home / "streams").exists())
        data = self.invoke(*cmd)["data"]
        self.assertEqual(data["total_bytes"], 18000)
        self.assertEqual(len(data["files"]), 2)
        for row in data["files"]:
            self.assertEqual(Path(row["path"]).read_bytes(), bytes([int(row["message_id"])]) * row["size"])
