"""Review and verify a native album without connecting to Telegram."""
import importlib.util
import json
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from .base import OfflineCase
from .test_send_media import sample

ITEMS = [{"media_type": "photo", "file": "one.png", "caption": "اول **literal** 👋"},
         {"media_type": "video", "file": "two.mp4", "caption": "دوم"}]


def stage(home):
    folder = home / "outbox"
    folder.mkdir()
    for item in ITEMS:
        (folder / item["file"]).write_bytes(sample(item["file"].split(".")[1]))
    return folder


class AlbumTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()
        self.folder = stage(self.home)
        self.invoke("--agent", "--account", "work", "limits-set", "--burst", "12", "--read", "90", "--per-chat", "8")

    def test_premium_caption_boundaries(self):
        (self.home / "premium").touch()
        for count, code in [(2048, 0), (2049, 1)]:
            caption = "ا" * count
            for op in [("upload",), ("send-media", "photo")]:
                result = self.invoke("--agent", "--account", "work", *op, "@example", "one.png",
                                     "--caption", caption, "--dry-run", code=code)
                if not code:
                    self.assertEqual(result["data"]["effect"]["caption"], caption)
            self.album(items=[ITEMS[0], dict(ITEMS[1], caption=caption)], code=code)
        (self.home / "premium").unlink()
        self.invoke("--agent", "--account", "work", "upload", "@example", "one.png",
                    "--caption", "a" * 1025, "--dry-run", code=1)

    def album(self, key=None, *, items=ITEMS, code=0, body=None):
        flags = ("--execute", key) if key else ("--dry-run",)
        with patch.dict(self.options, stdin=None, input=body or json.dumps({"items": items}, ensure_ascii=False)):
            return self.invoke("--agent", "--json", "--account", "work", "send-album", "@example",
                               "--silent", "--topic", "7", "--reply-to", "42", *flags, code=code)

    def test_review_order_and_one_group(self):
        plan = self.album()["data"]
        effect = plan["effect"]
        self.assertEqual((effect["reply_to"], effect["topic"], effect["silent"]), (42, 7, True))
        self.assertEqual([i["caption"] for i in effect["items"]], [i["caption"] for i in ITEMS])
        self.assertEqual(effect["total_bytes"], sum(i["file"]["size"] for i in effect["items"]))
        key = plan["plan_id"]
        self.approve(key)
        for items in (ITEMS[::-1], [ITEMS[0], dict(ITEMS[1], caption="different")]):
            self.assertEqual(self.album(key, items=items, code=1)["error"]["code"], "SCOPE_CHANGED")
        (self.folder / "one.png").write_bytes(sample("png", "blue"))
        self.assertEqual(self.album(key, code=1)["error"]["code"], "SCOPE_CHANGED")
        (self.folder / "one.png").write_bytes(sample("png"))
        self.assertFalse((self.home / "uploads").exists())
        key = self.album()["data"]["plan_id"]
        self.approve(key)
        result = self.album(key)
        self.assertEqual(result["meta"]["transport"], "direct")
        receipt = result["data"]
        self.assertEqual(receipt["status"], "verified")
        self.assertEqual(receipt["media_group_id"], "9007199254740995")
        self.assertEqual([x["message_id"] for x in receipt["items"]], ["101", "104"])
        self.assertEqual(receipt["verified_count"], 2)
        self.assertNotIn("literal", str(receipt))
        self.assertEqual((self.home / "writes").read_text().splitlines(), ["album"])

    def test_invalid_video_stops_before_first_upload(self):
        (self.folder / "two.mp4").write_bytes(b"not an MP4")
        key = self.album()["data"]["plan_id"]
        self.approve(key)
        result = self.album(key, code=1)
        self.assertEqual(result["error"]["code"], "ALBUM_PREPARATION_FAILED")
        self.assertEqual(result["data"]["status"], "not_applied")
        self.assertEqual([row["status"] for row in result["data"]["items"]], ["not_applied"] * 2)
        self.assertEqual(self.invoke("receipt", key)["data"]["status"], "not_applied")
        self.assertEqual(self.album(key, code=1)["error"]["code"], "ALREADY_CLAIMED")
        self.assertFalse((self.home / "uploads").exists())
        self.assertFalse((self.home / "writes").exists())

    def test_missing_mapping_preserves_other_member(self):
        self.start_server()
        (self.home / "partial-album").touch()
        key = self.album()["data"]["plan_id"]
        self.approve(key)
        r = self.album(key, code=1)
        self.assertEqual(r["error"]["code"], "SUBMITTED_UNVERIFIED")
        self.assertEqual([x["status"] for x in r["data"]["items"]], ["outcome_unknown", "verified"])
        self.assertEqual(r["data"]["items"][1]["message_id"], "104")
        self.assertEqual(self.invoke("receipt", key)["data"]["items"], r["data"]["items"])
        self.assertEqual(self.album(key, code=1)["error"]["code"], "ALREADY_CLAIMED")
        self.assertEqual((self.home / "writes").read_text().splitlines(), ["album"])

    def test_group_or_attachment_mismatch(self):
        self.start_server()
        for flag in ("split-album", "bad-album-caption", "wrong-album-file", "album-timeout"):
            marker = self.home / flag
            marker.touch()
            key = self.album()["data"]["plan_id"]
            self.approve(key)
            result = self.album(key, code=1)
            reason = "OUTCOME_UNKNOWN" if flag == "album-timeout" else "SUBMITTED_UNVERIFIED"
            self.assertEqual(result["error"]["code"], reason)
            self.assertEqual(len(result["data"]["items"]), 2)
            self.assertLess(result["data"]["verified_count"], 2)
            if flag == "album-timeout":
                self.assertEqual(result["data"]["status"], "outcome_unknown")
                self.assertEqual([row["status"] for row in result["data"]["items"]], ["outcome_unknown"] * 2)
            marker.unlink()

    def test_invalid_manifest_never_uploads(self):
        self.start_server()
        for items in (ITEMS[:1], ITEMS * 6, [ITEMS[0], None], [ITEMS[0], dict(ITEMS[1], caption="a" * 1025)],
                      [ITEMS[0], dict(ITEMS[1], media_type="voice")], [ITEMS[0], dict(ITEMS[1], extra=1)]):
            self.assertEqual(self.album(items=items, code=1)["error"]["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.album(items=[ITEMS[0], dict(ITEMS[1], file="../two.mp4")], code=1)
                         ["error"]["code"], "INVALID_FILE")
        self.assertEqual(self.album(body='{"items":[],"items":[]}', code=2)["error"]["code"], "INVALID_ARGUMENT")
        self.assertFalse((self.home / "uploads").exists())
        self.assertFalse((self.home / "writes").exists())


class VideoTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_probe_is_a_preparation_error(self):
        from pyrogram import raw
        from tgharness.core import receipts
        item = dict(ITEMS[1], file={"name": "two.mp4", "version": "same"})
        effect = dict(account="work", sender_id="202", chat_id="123", reply_to=None, topic=None,
                      operation="send_album", items=[item, item])
        app = SimpleNamespace(rnd_id=iter([1, 2]).__next__, save_file=AsyncMock(), invoke=AsyncMock())
        with tempfile.TemporaryFile() as stream, patch.object(receipts.review, "claim"), \
                patch.object(receipts.review, "finish") as finish, \
                patch.dict("sys.modules", av=None), patch("subprocess.run", side_effect=FileNotFoundError) as probe:
            prepared = (raw.types.InputPeerSelf(), [stream, stream])
            result = await receipts.execute(None, app, effect, "plan", "rid", prepared)
        probe.assert_called_once()
        app.save_file.assert_not_awaited()
        app.invoke.assert_not_awaited()
        self.assertEqual(result["error"]["code"], "ALBUM_PREPARATION_FAILED")
        self.assertEqual(finish.call_args.args[2]["status"], "not_applied")

    @unittest.skipUnless(importlib.util.find_spec("av"), "install the frames extra")
    def test_video_metadata_without_subprocess_or_unbounded_read(self):
        from tgharness.operations import send_album
        with tempfile.NamedTemporaryFile() as stream:
            stream.write(sample("mp4"))
            stream.seek(0)
            with patch.object(stream, "read", wraps=stream.read) as read, \
                    patch("subprocess.run", side_effect=AssertionError("unnecessary ffprobe")):
                info = send_album._video_info(stream)
            self.assertEqual(info, dict(width=512, height=256, duration=1))
            self.assertTrue(read.called)
            self.assertTrue(all(0 < call.args[0] <= 1024**2 for call in read.call_args_list))
            self.assertFalse(stream.closed)

    async def test_repeated_video_probed_once_before_upload_failure(self):
        from pyrogram import raw
        from tgharness.operations import send_album
        item = dict(ITEMS[1], file={"name": "two.mp4", "version": "same"})
        app = SimpleNamespace(rnd_id=iter([1, 2]).__next__, save_file=AsyncMock(return_value=None))
        data = {}
        with tempfile.NamedTemporaryFile() as stream:
            stream.write(sample("mp4"))
            stream.seek(0)
            with open(stream.name, "rb") as duplicate, patch.dict("sys.modules", av=None), \
                    patch("subprocess.run", wraps=subprocess.run) as probe:
                with self.assertRaisesRegex(RuntimeError, "Upload unavailable"):
                    await send_album.execute(app, {"items": [item, item]},
                                             (raw.types.InputPeerSelf(), [stream, duplicate]), data)
            self.assertEqual(probe.call_count, 1)
            self.assertEqual(stream.tell(), 0)
        app.save_file.assert_awaited_once()
        self.assertEqual(data["status"], "not_applied")


class LimitsTests(unittest.TestCase):
    def test_aggregate_above_old_limit_includes_repeated_members(self):
        from tgharness.operations import send_album
        with patch.object(send_album, "open_upload", return_value=(
                {"size": 20 * 1024**2, "name": "two.mp4"}, b"xy")):
            manifest, _ = send_album.stage(None, [ITEMS[1]] * 2, None)
            self.assertEqual(manifest["total_bytes"], 40 * 1024**2)
