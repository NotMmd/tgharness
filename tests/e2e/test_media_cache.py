"""Offline transfers: only the authenticated Telegram boundary is synthetic."""
import hashlib
from pathlib import Path

from .base import OfflineCase

WORK = ("--account", "work")
CHAT = "-1001234567890"
MIB = 1024**2


def enable(case, cap=4, ttl=3600):
    case.configure()
    with case.config.open("a") as out:
        out.write(f"  media_cache_mib: {cap}\n  media_cache_ttl: {ttl}\n")
    (case.home / "cache-fixture").touch()


class MediaCache(OfflineCase):
    def setUp(self):
        super().setUp()
        enable(self)
        self.log = self.home / "streams"
        self.root = self.home / "sessions" / ".media-cache-v1"

    def fetch(self, mid=42, *args, code=0):
        return self.invoke(*WORK, "download", CHAT, str(mid), *args, code=code)

    def test_direct_then_ipc_hit_without_overwrite(self):
        first = self.invoke(*WORK, "--direct", "download", CHAT, "42")["data"]
        self.start_server()
        same = self.fetch()["data"]
        self.assertEqual(same["cache"], "hit")
        self.assertEqual(same["path"], first["path"])
        self.assertEqual(same["sha256"], hashlib.sha256(b"*" * 9000).hexdigest())
        path = Path(first["path"])
        path.write_bytes(b"!" * 9000)
        self.assertEqual(self.fetch(code=1)["error"]["code"], "FILE_EXISTS")
        self.assertEqual(path.read_bytes(), b"!" * 9000)
        other = self.fetch(42, "--file-name", "next.pdf")["data"]
        self.assertEqual(Path(other["path"]).read_bytes(), b"*" * 9000)
        self.assertEqual(self.log.read_text().splitlines(), ["42 0"])

    def interrupted(self):
        (self.home / "large").touch()
        stop = self.home / "cut"
        stop.touch()
        self.assertEqual(self.fetch(code=1)["error"]["code"], "INCOMPLETE_DOWNLOAD")
        self.assertFalse(list((self.home / "downloads").iterdir()))
        stop.unlink()

    def test_resume_verified_whole_chunks_across_processes(self):
        self.interrupted()
        (self.home / "refresh").touch()
        self.start_server()
        row = self.fetch()["data"]
        self.assertEqual(self.log.read_text().splitlines(), ["42 0", "42 1"])
        self.assertEqual(row["transferred_bytes"], 19)
        self.assertEqual(row["cache"], "resumed")
        self.assertEqual(Path(row["path"]).read_bytes(), b"*" * MIB + b"z" * 19)
        self.assertFalse(list(self.root.glob("*.part")))
        self.assertEqual(self.fetch()["data"]["cache"], "hit")

    def test_cap_expiry_status_and_explicit_cleanup(self):
        import os
        enable(self, cap=2, ttl=60)
        (self.home / "large").touch()
        self.start_server()
        first = self.fetch()["data"]
        second = self.fetch(43)["data"]
        def inspect(*args):
            return self.invoke("media-cache", *args)["data"]
        stats = inspect("status")
        self.assertEqual((stats["entries"], stats["bytes"], stats["max_bytes"]), (1, MIB + 19, 2 * MIB))
        blob, = self.root.glob("*.full")
        self.assertEqual(blob.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.root.stat().st_mode & 0o777, 0o700)
        os.utime(blob, (1, 1))
        self.assertEqual(inspect("status")["entries"], 0)
        self.assertFalse(blob.exists())
        self.assertEqual(self.fetch(43, "--file-name", "new")["data"]["cache"], "miss")
        note = self.root / "unrelated"
        note.write_text("keep")
        self.assertEqual(inspect("purge")["removed"], 1)
        self.assertEqual(list(self.root.iterdir()), [note])
        self.assertTrue(all(Path(row["path"]).exists() for row in (first, second)))
        self.assertEqual(self.invoke("--agent", "media-cache", "purge", code=1)["error"]["code"], "READ_ONLY")

    def test_disabled_does_not_persist(self):
        self.configure()
        self.assertNotIn("cache", self.fetch()["data"])
        self.assertFalse(self.invoke("media-cache", "status")["data"]["enabled"])
        self.assertFalse(self.root.exists())


    def test_protection_rechecked_even_for_existing_destination(self):
        self.start_server()
        self.fetch()
        for marker in ("restricted", "temporary", "no-forward", "auto-delete"):
            flag = self.home / marker
            flag.touch()
            with self.subTest(marker=marker):
                self.assertEqual(self.fetch(code=1)["error"]["code"], "PROTECTED_MEDIA")
            flag.unlink()
        self.assertEqual(self.log.read_text().splitlines(), ["42 0"])

    def test_unavailable_or_revoked(self):
        self.start_server()
        self.fetch()
        for marker, code in (("unavailable", "NOT_FOUND"), ("revoked", "AUTH_REQUIRED")):
            flag = self.home / marker
            flag.touch()
            self.assertEqual(self.fetch(code=1)["error"]["code"], code)
            flag.unlink()
        self.assertEqual(self.log.read_text().splitlines(), ["42 0"])

    def test_different_alias_or_session_never_shares(self):
        self.start_server()
        self.fetch()
        other = self.invoke("--account", "home", "download", CHAT, "42", "--file-name", "other")
        self.assertEqual(other["data"]["cache"], "miss")
        (self.home / "switched").touch()
        self.assertEqual(self.fetch(42, "--file-name", "changed")["data"]["cache"], "miss")
        self.assertEqual(self.log.read_text().splitlines(), ["42 0"] * 3)

    def test_replacement_never_reuses_prefix(self):
        self.interrupted()
        (self.home / "swap-media").touch()
        row = self.fetch()["data"]
        self.assertEqual(row["cache"], "miss")
        self.assertEqual(Path(row["path"]).read_bytes(), bytes([1042 % 256]) * MIB + b"z" * 19)
        self.assertEqual(self.log.read_text().splitlines(), ["42 0", "42 0"])

    def test_replaced_during_transfer_never_published(self):
        (self.home / "switch-on-transfer").touch()
        self.assertEqual(self.fetch(code=1)["error"]["code"], "MEDIA_CHANGED")
        self.assertFalse(list(self.root.iterdir()))
        self.assertFalse(list((self.home / "downloads").iterdir()))

    def test_damaged_partial_and_complete_restart_at_zero(self):
        self.interrupted()
        for suffix, name in (("part", "a"), ("full", "b")):
            blob, = self.root.glob("*." + suffix)
            with blob.open("r+b") as out:
                out.write(b"!")
            row = self.fetch(42, "--file-name", name)["data"]
            self.assertEqual(row["cache"], "miss")
            self.assertEqual(Path(row["path"]).read_bytes(), b"*" * MIB + b"z" * 19)
        self.assertEqual(self.log.read_text().splitlines(), ["42 0"] * 3)

    def test_album_deduplicates_but_full_cost_applies(self):
        (self.home / "duplicate").touch()
        self.start_server()
        args = (*WORK, "download-album", CHAT, "42")
        rows = self.invoke(*args)["data"]["files"]
        self.assertEqual([row["cache"] for row in rows], ["miss", "hit"])
        self.assertFalse(Path(rows[0]["path"]).samefile(rows[1]["path"]))
        self.assertEqual(self.invoke(*args, "--max-bytes", "17999", code=1)["error"]["code"], "SIZE_LIMIT")
        self.assertEqual([row["cache"] for row in self.invoke(*args)["data"]["files"]], ["hit", "hit"])
        self.assertEqual(self.log.read_text().splitlines(), ["42 0"])

    def test_cache_directory_symlink_refused(self):
        self.root.parent.mkdir(exist_ok=True)
        outside = self.home / "other"
        outside.mkdir(mode=0o700)
        self.root.symlink_to(outside)
        self.assertEqual(self.fetch(code=1)["error"]["code"], "UNSAFE_CACHE")
        self.assertEqual(self.invoke("media-cache", "purge", code=1)["error"]["code"], "UNSAFE_CACHE")
        self.assertFalse(list(outside.iterdir()))
        self.assertFalse(self.log.exists())


    def test_private_chat_requires_both_protection_flags_clear(self):
        self.start_server()
        args = (*WORK, "download", "73", "42")
        self.invoke(*args)
        for marker in ("my-protection", "peer-protection"):
            flag = self.home / marker
            flag.touch()
            self.assertEqual(self.invoke(*args, code=1)["error"]["code"], "PROTECTED_CONTENT")
            flag.unlink()
        self.assertEqual(self.log.read_text().splitlines(), ["42 0"])

    def test_over_cache_cap_bypasses_without_changing_download_budget(self):
        enable(self, cap=1)
        (self.home / "large").touch()
        row = self.fetch()["data"]
        self.assertEqual(row["cache"], "bypass")
        self.assertEqual(row["size"], MIB + 19)
        self.assertFalse(list(self.root.iterdir()))

    def test_nonblocking_lock_protects_active_download(self):
        import fcntl
        import os
        self.root.mkdir(parents=True, mode=0o700)
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.assertEqual(self.invoke("media-cache", "purge", code=1)["error"]["code"], "BUSY")
            self.assertEqual(self.fetch(code=1)["error"]["code"], "BUSY")
            self.assertFalse(self.log.exists())
        finally:
            os.close(fd)
        self.assertEqual(self.fetch()["data"]["cache"], "miss")


    def test_unknown_offset_contract_never_resumes(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from tgharness.core.media_cache import resumable
        import asyncio

        async def check():
            self.assertFalse(resumable(SimpleNamespace(stream_media=lambda message, **kw: None)))
            with patch("pyrogram.__version__", "unknown"):
                self.assertFalse(resumable(SimpleNamespace(stream_media=lambda message, offset=0: None)))

        asyncio.run(check())

    def test_missing_identity_bypasses(self):
        (self.home / "cache-fixture").unlink()
        self.assertEqual(self.fetch()["data"]["cache"], "bypass")
        self.assertFalse(list(self.root.iterdir()))
