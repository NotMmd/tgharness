"""Review and verify a native album without connecting to Telegram."""
import json
import unittest
from unittest.mock import patch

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
        result = self.album(key)
        self.assertEqual(result["meta"]["transport"], "direct")
        receipt = result["data"]
        self.assertEqual(receipt["status"], "verified")
        self.assertEqual(receipt["media_group_id"], "9007199254740995")
        self.assertEqual([x["message_id"] for x in receipt["items"]], ["101", "104"])
        self.assertEqual(receipt["verified_count"], 2)
        self.assertNotIn("literal", str(receipt))
        self.assertEqual((self.home / "writes").read_text().splitlines(), ["album"])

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


class LimitsTests(unittest.TestCase):
    def test_aggregate_bound_includes_repeated_members(self):
        from tgharness.operations import send_album
        from tgharness.core.errors import HarnessError
        with patch.object(send_album, "MAX_TOTAL", 3), patch.object(send_album, "snapshot", return_value=(
                {"size": 2, "name": "one.png"}, b"xy")), patch.object(send_album, "inspect_file", return_value={}):
            with self.assertRaises(HarnessError) as failure:
                send_album.stage(None, [ITEMS[0]] * 2)
            self.assertEqual(failure.exception.code, "INVALID_FILE")
