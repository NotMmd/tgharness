"""Local custom emoji notes; no Telegram session or network."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import stat
import tempfile
import threading
import unittest
from unittest.mock import patch

from tgharness.core import emoji_library as library
from tgharness.core.errors import HarnessError


class EmojiLibraryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.scope = self.root, "local_demo", 12345, "23456"
        self.emoji = "9007199254740993"

    def test_interpretation_is_optional_and_not_reverified_by_tag_edits(self):
        args = *self.scope, self.emoji
        legacy = library.edit(*args, description="صورت زرد")
        self.assertNotIn("pack_version", legacy)
        self.reject("INVALID_ARGUMENT", library.edit, *args, revision=legacy["revision"],
                    interpretation="طنز", pack_version="a" * 32)
        first = library.edit(*args, revision=legacy["revision"], description="چشمک می‌زند",
                             interpretation="شاید شوخي", pack_version="a" * 32)
        self.assertTrue(library.matches(first, "شوخی چشمک"))
        updated = library.edit(*args, revision=first["revision"], tags=["صورت"], pack_version="b" * 32)
        self.assertEqual(updated["pack_version"], "a" * 32)
        self.assertEqual(updated["interpretation"], "شاید شوخي")
        self.reject("NOTE_CONFLICT", library.edit, *args, revision=updated["revision"],
                    interpretation="تعجب", pack_version="b" * 32)
        for invalid in (" ", 1, "\x00", "a" * 257):
            self.reject("INVALID_ARGUMENT", library.edit, *args, revision=updated["revision"],
                        interpretation=invalid, pack_version="a" * 32)
        current = library.edit(*args, revision=updated["revision"], description="لبخند", pack_version="b" * 32)
        self.assertNotIn("interpretation", current)
        self.assertEqual(current["pack_version"], "b" * 32)
        self.assertEqual(library.notes(*self.scope)[self.emoji], current)

    def test_private_root_rejects_unsafe_override_without_fallback(self):
        link = self.root / "symlink"
        link.symlink_to(self.root)
        shared = self.root / "shared"
        shared.mkdir()
        shared.chmod(0o755)
        for value in ("", "relative", str(shared), str(link), str(self.root / "missing")):
            with patch.dict(os.environ, {"TGHARNESS_EMOJI_LIBRARY_ROOT": value}):
                self.reject("INVALID_ARGUMENT", library.owner_root, self.root)

    def test_private_scoped_round_trip(self):
        self.assertEqual(library.notes(*self.scope), {})
        self.assertFalse(list(self.root.iterdir()))
        note = library.edit(*self.scope, self.emoji, description="می‌خندد")
        self.assertEqual(note["description"], "می‌خندد")
        self.assertEqual(note["tags"], [])
        self.assertIsInstance(note["revision"], str)
        self.assertTrue(note["revision"])
        folder, = self.root.iterdir()
        file, = folder.iterdir()
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)
        self.assertNotIn("local_demo", file.read_text())
        for scope in [("other", 12345, "23456"), ("local_demo", 67890, "23456"), ("local_demo", 12345, "999")]:
            self.assertEqual(library.notes(self.root, *scope), {})
        self.assertEqual(library.notes(*self.scope), {self.emoji: note})

    def reject(self, code, func, *args, **kwargs):
        with self.assertRaises(HarnessError) as raised:
            func(*args, **kwargs)
        self.assertEqual(raised.exception.code, code)
        public = json.dumps(raised.exception.payload())
        for private in (str(self.root), self.emoji, "private-value"):
            self.assertNotIn(private, public)

    def test_partial_replacement_and_conditional_delete(self):
        args = *self.scope, self.emoji
        first = library.edit(*args, description="old", tags=["شادی"])
        self.reject("NOTE_CONFLICT", library.edit, *args, tags=[])
        second = library.edit(*args, revision=first["revision"], description="new")
        self.assertEqual(second["tags"], ["شادی"])
        third = library.edit(*args, revision=second["revision"], tags=[])
        self.assertEqual(third["tags"], [])
        self.assertEqual(third["description"], "new")
        self.assertIsNone(library.edit(*args, revision=third["revision"], delete=True))
        self.assertEqual(library.notes(*self.scope), {})

    def test_revision_never_reused_for_same_data_or_after_recreate(self):
        args = *self.scope, self.emoji
        first = library.edit(*args, description="again")["revision"]
        second = library.edit(*args, revision=first, description="again")["revision"]
        self.assertNotEqual(first, second)
        library.edit(*args, revision=second, delete=True)
        self.reject("NOTE_CONFLICT", library.edit, *args, revision=second, description="again")
        self.reject("NOTE_CONFLICT", library.edit, *args, revision=second, delete=True)
        current = library.edit(*args, description="again")
        for stale in [None, first, second, "private-value"]:
            self.reject("NOTE_CONFLICT", library.edit, *args, revision=stale, delete=True)
            self.reject("NOTE_CONFLICT", library.edit, *args, revision=stale, description="private-value")
        self.assertEqual(library.notes(*self.scope), {self.emoji: current})

    def test_invalid_input_and_delete_payloads_never_mutate(self):
        args = *self.scope, self.emoji
        for kwargs in [{}, {"tags": ["alone"]}, {"description": 7}, {"description": " \u200c"},
                       {"description": "a" * 513}, {"description": "private-value\x00"},
                       {"description": "\ud800"}, {"description": "bad\u202e"},
                       {"delete": 1, "description": "wrong"}]:
            self.reject("INVALID_ARGUMENT", library.edit, *args, **kwargs)
        for tags in ("abc", [4], [" "], ["x" * 33], ["private-value"] * 13):
            self.reject("INVALID_ARGUMENT", library.edit, *args, description="ok", tags=tags)
        tags = [str(i).zfill(32) for i in range(12)]
        note = library.edit(*args, description="😄" * 512, tags=tags)
        for kwargs in [{}, {"delete": True, "tags": []}, {"delete": True, "description": "wrong"}]:
            self.reject("INVALID_ARGUMENT", library.edit, *args, revision=note["revision"], **kwargs)
        self.assertEqual(library.notes(*self.scope)[self.emoji]["tags"], tags)

    def test_invalid_scope_and_document_ids(self):
        for scope in [("", 1, "1"), ("../demo", 1, "1"), ("demo", True, "1"), ("demo", 0, "1"),
                      ("demo", 1, ""), ("demo", 1, 2)]:
            self.reject("INVALID_ARGUMENT", library.notes, self.root, *scope)
            self.reject("INVALID_ARGUMENT", library.edit, self.root, *scope, self.emoji, description="a")
        for invalid in (1, "", "01", "۰۱", "-1", str(2**63), "private-value"):
            self.reject("INVALID_ARGUMENT", library.edit, *self.scope, invalid, description="a")
        self.assertFalse(list(self.root.iterdir()))

    def test_concurrent_writers_have_one_winner_and_no_lost_siblings(self):
        start = threading.Barrier(8, timeout=10)

        def write(i):
            start.wait()
            return library.edit(*self.scope, str(i), description=str(i))

        with ThreadPoolExecutor(max_workers=8) as pool:
            expected = {str(i): note for i, note in enumerate(pool.map(write, range(1, 9)), 1)}
            self.assertEqual(library.notes(*self.scope), expected)
            revision = expected["1"]["revision"]

            def update(i):
                start.wait()
                try:
                    return library.edit(*self.scope, "1", description=str(i), revision=revision)
                except HarnessError as exc:
                    self.assertEqual(exc.code, "NOTE_CONFLICT")
                    return None

            winner, = filter(None, pool.map(update, range(8)))
        expected["1"] = winner
        self.assertEqual(library.notes(*self.scope), expected)

    def test_failed_publish_keeps_snapshot_and_no_temporary(self):
        args = *self.scope, self.emoji
        note = library.edit(*args, description="first")
        folder, = self.root.iterdir()
        file, = folder.iterdir()
        original = file.read_bytes()
        with patch.object(os, "replace", side_effect=OSError("private-value")):
            self.reject("INVALID_ARGUMENT", library.edit, *args, description="next", revision=note["revision"])
        self.assertEqual(list(folder.iterdir()), [file])
        self.assertEqual(file.read_bytes(), original)

    def reject_access(self):
        self.reject("INVALID_ARGUMENT", library.notes, *self.scope)
        self.reject("INVALID_ARGUMENT", library.edit, *self.scope, "123", description="new")

    def test_directory_and_file_symlinks_never_followed(self):
        library.edit(*self.scope, self.emoji, description="original")
        folder, = self.root.iterdir()
        file, = folder.iterdir()
        saved = self.root / "moved"
        original = file.read_bytes()
        file.rename(saved)
        file.symlink_to(saved)
        self.reject_access()
        self.assertEqual(saved.read_bytes(), original)
        file.unlink()
        saved.rename(file)
        folder.rename(saved)
        folder.symlink_to(saved, target_is_directory=True)
        self.reject_access()
        self.assertEqual((saved / file.name).read_bytes(), original)

    def test_unsafe_modes_and_hardlinks_block_all_access(self):
        library.edit(*self.scope, self.emoji, description="original")
        folder, = self.root.iterdir()
        file, = folder.iterdir()
        folder.chmod(0o755)
        self.reject_access()
        folder.chmod(0o700)
        file.chmod(0o644)
        self.reject_access()
        file.chmod(0o600)
        (self.root / "other").hardlink_to(file)
        self.reject_access()

    def test_cap_rejects_new_content_without_evicting_other_packs(self):
        first = library.edit(*self.scope, self.emoji, description="👍")
        folder, = self.root.iterdir()
        file, = folder.iterdir()
        before = file.read_bytes()
        with patch.object(library, "MAX_BYTES", len(before)):
            self.reject("INVALID_ARGUMENT", library.edit, self.root, "other", 1, "99", "1", description="👍")
            self.assertEqual(library.notes(*self.scope), {self.emoji: first})
            self.assertEqual(file.read_bytes(), before)
            file.write_bytes(before + b" ")
            self.reject_access()
            self.assertEqual(file.read_bytes(), before + b" ")

    def test_bad_snapshot_never_ignored_repaired_or_overwritten(self):
        note = library.edit(*self.scope, self.emoji, description="first")
        folder, = self.root.iterdir()
        file, = folder.iterdir()
        scope, = json.loads(file.read_bytes())
        invalid = [b"[]", b"", b"{", b"\xff", b"[" * 2000, b'{"x":2}',
                   json.dumps({scope: {"01": note}}).encode()]
        raw = file.read_bytes()
        invalid.append(raw[:-1] + b"," + raw[1:])  # Duplicate, otherwise valid scope.
        for bad in [dict(note, tags=None), dict(note, revision="x"), dict(note, extra="private-value"),
                    dict(note, description=""), {}, None]:
            invalid.append(json.dumps({scope: {self.emoji: bad}}).encode())
        for data in invalid:
            file.write_bytes(data)
            self.reject_access()
            self.assertEqual(file.read_bytes(), data)

    def test_search_normalizes_persian_and_requires_every_term(self):
        note = {"description": "كودك مي‌خَندد", "tags": ["CheerFUL", "شادی"], "revision": "opaque"}
        for query in ["میخندد کودک", "شادِي  CHEERFUL", "کودک  می خندد", "cheer کودک"]:
            self.assertTrue(library.matches(note, query))
        self.assertTrue(library.matches({"description": "میخندد", "tags": []}, "مي‌خندد"))
        for query in ["cheer غم", "opaque", "  ‌ "]:
            self.assertFalse(library.matches(note, query))
        self.assertFalse(library.matches({}, "cheer"))
        self.assertEqual(note["description"], "كودك مي‌خَندد")

    def test_snapshot_input_before_waiting_for_the_lock(self):
        tags = ["original"]
        locked = library.fcntl.flock

        def acquire(fd, op):
            tags.append("x" * 33)
            locked(fd, op)

        with patch.object(library.fcntl, "flock", acquire):
            note = library.edit(*self.scope, self.emoji, description="hello", tags=tags)
        self.assertEqual(note["tags"], ["original"])
        self.assertEqual(library.notes(*self.scope), {self.emoji: note})

    def test_interrupted_stage_is_never_used_as_current_or_followed(self):
        first = library.edit(*self.scope, self.emoji, description="first")
        folder, = self.root.iterdir()
        stage = folder / ".notes.tmp"
        outside = self.root / "outside"
        outside.write_bytes(b"private-value")
        stage.symlink_to(outside)
        self.reject("INVALID_ARGUMENT", library.edit, *self.scope, "44", description="other")
        self.assertTrue(stage.is_symlink())
        self.assertEqual(outside.read_bytes(), b"private-value")
        stage.unlink()
        stage.touch(mode=0o600)
        stage.write_bytes(b"partial")
        self.assertEqual(library.notes(*self.scope), {self.emoji: first})
        second = library.edit(*self.scope, "44", description="other")
        self.assertFalse(stage.exists())
        self.assertEqual(library.notes(*self.scope), {self.emoji: first, "44": second})
