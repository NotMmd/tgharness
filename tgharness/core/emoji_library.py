"""Private local emoji annotations. Pack access and membership are checked by the caller."""
from contextlib import contextmanager, suppress
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import stat
import unicodedata

from .checkpoints import digest
from .errors import HarnessError


_FOLDER = ".tgharness-emoji-library"
_FILE = "notes.json"
MAX_BYTES = 2 * 1024**2
MAX_TAGS = 12

_LETTERS = str.maketrans("كيىأإٱ", "کییااا", "\u200cـ")


def _normalize(text):
    text = unicodedata.normalize("NFKC", text).casefold().translate(_LETTERS)
    return re.sub(r"[\u064b-\u065f\u0670]", "", text)


def matches(note: dict, query: str) -> bool:
    """Match every nonempty term across visual descriptions, interpretations and tags, never metadata."""
    terms = _normalize(query).split()
    content = _normalize(" ".join([note.get("description", ""), note.get("interpretation", ""), *note.get("tags", [])]))
    return bool(terms) and all(term in content for term in terms)


def _scope(account, owner, pack_id):
    if (not isinstance(account, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", account)
            or type(owner) is not int or not 0 < owner < 2**63
            or not isinstance(pack_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", pack_id)):
        raise HarnessError("INVALID_ARGUMENT", "Invalid emoji note scope.", "Check account, owner and pack.")
    return digest(account, owner, pack_id)


def _valid_id(value):
    return isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,18}", value) and int(value) < 2**63


def _text(value, limit):
    return (isinstance(value, str) and 0 < len(value) <= limit
            and value.replace("\u200c", "").replace("\u200d", "").strip()
            and all(c in "\u200c\u200d" or unicodedata.category(c) not in {"Cc", "Cs", "Cf"} for c in value))


def _version(value):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{32}", value) is not None


def _tags(values):
    return isinstance(values, list) and len(values) <= MAX_TAGS and all(_text(v, 32) for v in values)


def _private_file(info):
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise PermissionError


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _read(fd):
    try:
        source = os.open(_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except FileNotFoundError:
        return {}
    with os.fdopen(source, "rb") as file:
        info = os.fstat(source)
        _private_file(info)
        if not 0 < info.st_size <= MAX_BYTES:
            raise ValueError
        data = file.read(info.st_size + 1)
        if len(data) != info.st_size:
            raise ValueError
    records = json.loads(data.decode(), object_pairs_hook=_unique)
    if not isinstance(records, dict):
        raise ValueError
    for scope, pack in records.items():
        if not re.fullmatch("[a-f0-9]{32}", scope) or not isinstance(pack, dict) or not pack:
            raise ValueError
        for key, note in pack.items():
            if (not _valid_id(key) or not isinstance(note, dict)
                    or note.keys() - {"description", "tags", "revision", "pack_version", "interpretation"}
                    or not {"description", "tags", "revision"} <= note.keys()
                    or ("pack_version" in note and not _version(note["pack_version"]))
                    or ("interpretation" in note and ("pack_version" not in note or not _text(note["interpretation"], 256)))
                    or not _text(note["description"], 512) or not _tags(note["tags"])
                    or not _version(note["revision"])):
                raise ValueError
    return records


def _publish(fd, records):
    data = json.dumps(records, ensure_ascii=False, separators=(",", ":")).encode()
    if len(data) > MAX_BYTES:
        raise HarnessError("INVALID_ARGUMENT", "Emoji note storage is full.",
                           "Shorten or explicitly delete a note first.")
    # One staging name bounds leftovers even after a crash. Never reopen it for writing.
    stage = ".notes.tmp"
    with suppress(FileNotFoundError):
        _private_file(os.stat(stage, dir_fd=fd, follow_symlinks=False))
        os.unlink(stage, dir_fd=fd)
    tmp = os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    try:
        with os.fdopen(tmp, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(tmp)
        os.replace(stage, _FILE, src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(stage, dir_fd=fd)


@contextmanager
def _store(root, *, write=False):
    try:
        if root.resolve() != root.absolute():
            raise PermissionError
        folder = root / _FOLDER
        if write:
            with suppress(FileExistsError):
                folder.mkdir(mode=0o700)
        try:
            fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except FileNotFoundError:
            if write:
                raise
            yield {}
            return
        try:
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise PermissionError
            # Lock the directory inode, not the snapshot replaced at each commit.
            fcntl.flock(fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
            records = _read(fd)
            yield records
            if write:
                _publish(fd, records)
        finally:
            os.close(fd)
    except (OSError, ValueError, RuntimeError):
        raise HarnessError("INVALID_ARGUMENT", "Cannot safely access emoji notes.",
                           "Check storage, permissions and note integrity.") from None


def owner_root(default: Path) -> Path:
    """Only the local operator or session owner may choose a different library."""
    path = os.environ.get("TGHARNESS_EMOJI_LIBRARY_ROOT")
    if path is None:
        return default
    root = Path(path)
    try:
        info = root.lstat()
        if (not root.is_absolute() or not stat.S_ISDIR(info.st_mode) or root.resolve() != root
                or info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise PermissionError
    except (OSError, RuntimeError):
        raise HarnessError("INVALID_ARGUMENT", "Unsafe emoji library root.",
                           "Use an existing absolute private directory owned by the session owner.") from None
    return root


def notes(root: Path, account: str, owner: int, pack_id: str) -> dict:
    scope = _scope(account, owner, pack_id)
    with _store(root) as records:
        return records.get(scope, {})


def edit(root: Path, account: str, owner: int, pack_id: str, emoji_id: str, *,
         description: str | None = None, tags: list[str] | None = None,
         revision: str | None = None, delete: bool = False, pack_version: str | None = None,
         interpretation: str | None = None, clear_interpretation: bool = False) -> dict | None:
    """Create without a revision; replace supplied fields or delete at an exact revision."""
    scope = _scope(account, owner, pack_id)
    if isinstance(tags, list):
        tags = tags[:MAX_TAGS + 1]  # Snapshot caller-owned data before validation and locking.
    change_meaning = interpretation is not None or clear_interpretation
    has_content = description is not None or tags is not None or change_meaning
    if (not _valid_id(emoji_id) or type(delete) is not bool or delete == has_content
            or (pack_version is not None and not _version(pack_version))
            or type(clear_interpretation) is not bool
            or (clear_interpretation and (not revision or interpretation is not None))
            or (interpretation is not None and (not _text(interpretation, 256) or not pack_version))
            or (description is not None and not _text(description, 512))
            or (tags is not None and not _tags(tags))
            or (revision is not None and (not isinstance(revision, str) or not revision))):
        raise HarnessError("INVALID_ARGUMENT", "Invalid emoji note edit.",
                           "Provide a description (1–512 characters) on create, up to 12 tags (1–32 each), "
                           "or delete without content.")
    with _store(root, write=True) as records:
        pack = records.setdefault(scope, {})
        old = pack.get(emoji_id, {})
        if revision != old.get("revision") or (delete and not old):
            raise HarnessError("NOTE_CONFLICT", "Emoji note missing or changed.",
                               "Read the current note and review its revision before editing.")
        if not old and description is None:
            raise HarnessError("INVALID_ARGUMENT", "Missing emoji description.",
                               "Include a description when creating a note.")
        if delete:
            del pack[emoji_id]
            if not pack:
                del records[scope]
            note = None
        else:
            note = dict(description=old["description"] if description is None else description,
                        tags=old.get("tags", []) if tags is None else tags, revision=secrets.token_hex(16))
            # Tags or guesses alone never certify a new visual observation.
            recorded = old.get("pack_version") if description is None else pack_version
            if recorded:
                note["pack_version"] = recorded
            if interpretation is not None:
                if not recorded:
                    raise HarnessError("INVALID_ARGUMENT", "Unversioned observation.", "Review the art and supply description.")
                if recorded != pack_version:
                    raise HarnessError("NOTE_CONFLICT", "Observation is from another pack version.",
                                       "Recheck the art and supply a fresh description.")
                note["interpretation"] = interpretation
            elif (not clear_interpretation and "interpretation" in old and recorded == old.get("pack_version")
                  and note["description"] == old["description"]):
                note["interpretation"] = old["interpretation"]
            pack[emoji_id] = note
    return note
