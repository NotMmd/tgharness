"""Private, bounded transfer cache. No Telegram identifiers, titles or filenames on disk."""
import asyncio
from contextlib import ExitStack, asynccontextmanager, contextmanager
import fcntl
import hashlib
import inspect
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time

from .errors import HarnessError

CHUNK = 1024**2
MAX_ENTRIES = 256
ENTRY = re.compile(r"([a-f0-9]{64})\.([a-f0-9]{64})\.(full|part)")


def identity(account, owner, chat, topic, kind, asset):
    uid = getattr(asset, "file_unique_id", None)
    if not account or not owner or not isinstance(uid, str) or not uid:
        return None
    from pyrogram.file_id import FileId
    try:
        fid = FileId.decode(asset.file_id)
    except Exception:
        return None
    if not fid.media_id:
        return None
    # File references expire. A media ID and a concrete rendition must not change.
    data = [account, owner, chat, topic, kind, uid, asset.file_size, fid.media_id,
            int(fid.file_type), fid.thumbnail_size, getattr(asset, "width", None), getattr(asset, "height", None)]
    return hashlib.sha256(json.dumps(data, separators=(",", ":")).encode()).hexdigest()


def unsafe():
    return HarnessError("UNSAFE_CACHE", "Unsafe media cache path.", "Check ownership and permissions. Do not follow links.")


def private(path, info=None):
    if info is None:
        info = path.lstat()
    return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid()
            and not info.st_mode & 0o077)


async def digest(path, size, out=None):
    """Verify local bytes, optionally copying them without sharing a writable inode."""
    h = hashlib.sha256()
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as inp:
        info = os.fstat(inp.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size != size:
            raise unsafe()
        remaining = size
        while remaining:
            block = inp.read(min(CHUNK, remaining))
            if not block:
                raise unsafe()
            remaining -= len(block)
            h.update(block)
            if out is not None:
                out.write(block)
            await asyncio.sleep(0)
        if inp.read(1):
            raise unsafe()
    return h


class Cache:
    def __init__(self, cfg):
        self.root = cfg.workdir / ".media-cache-v1"
        self.cap = cfg.media_cache_mib * CHUNK
        self.ttl = cfg.media_cache_ttl

    @contextmanager
    def locked(self):
        if self.root.is_symlink():
            raise unsafe()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.root.resolve() != self.root:
            raise unsafe()
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise unsafe()
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise HarnessError("BUSY", "Media cache in use.", "Retry after the active download.") from None
            yield self
        finally:
            os.close(fd)

    @asynccontextmanager
    async def transaction(self):
        # Local copies yield between chunks. Let a concurrent read or commit
        # finish without blocking the event loop or waiting on a stuck lock.
        with ExitStack() as stack:
            deadline = time.monotonic() + 1
            while True:
                try:
                    stack.enter_context(self.locked())
                    break
                except HarnessError as exc:
                    if exc.code != "BUSY" or time.monotonic() >= deadline:
                        raise
                    await asyncio.sleep(0.01)
            yield

    def manage(self, action):
        entries = []
        removed = 0
        if os.path.lexists(self.root):
            with self.locked():
                entries = self.prune()
                if action == "purge":
                    removed = len(entries)
                    for _, path, _ in entries:
                        path.unlink()
                    entries.clear()
        return dict(enabled=bool(self.cap), max_bytes=self.cap, ttl_seconds=self.ttl,
                    entries=len(entries), bytes=sum(row[2] for row in entries),
                    partials=sum(row[1].suffix == ".part" for row in entries), removed=removed)

    def prune(self, staging=()):
        cap = self.cap or 512 * CHUNK  # disabling new writes is not an implicit purge
        now = time.time()
        entries = []
        for path in self.root.iterdir():
            if path in staging:
                continue
            match = ENTRY.fullmatch(path.name)
            if not match and not re.fullmatch(r"\.stage-[a-z0-9_]{8}", path.name):
                continue
            info = path.lstat()
            if not private(path, info):
                raise unsafe()
            if (not match or not 0 <= now - info.st_mtime < self.ttl
                    or not 0 < info.st_size <= cap):
                path.unlink()
            else:
                entries.append((info.st_mtime_ns, path, info.st_size))
        # A commit trims once, after merging its staged replacements.
        return entries if staging else self._trim(entries, cap)

    @staticmethod
    def _trim(entries, cap):
        entries.sort(reverse=True)
        used = sum(row[2] for row in entries)
        while entries and (used > cap or len(entries) > MAX_ENTRIES):
            _, path, size = entries.pop()
            path.unlink()
            used -= size
        return entries

    @asynccontextmanager
    async def index(self, allow_partial):
        # The paths are valid only while locked. Copy any hits and prefixes
        # into private download staging before returning to the network.
        async with self.transaction():
            by_key = {}
            for _, path, length in self.prune():
                if allow_partial or path.suffix == ".full":
                    key = ENTRY.fullmatch(path.name)[1]
                    by_key.setdefault(key, []).append((path, length))
            yield by_key

    @staticmethod
    async def lookup(candidates, size, out):
        while candidates:
            path, length = candidates[0]
            match = ENTRY.fullmatch(path.name)
            valid = length == size if match[3] == "full" else length < size and length % CHUNK == 0
            if valid:
                h = await digest(path, length, out)
                if h.hexdigest() == match[2]:
                    if out is not None and out.tell() != length:
                        raise unsafe()
                    return h, length
                if out is not None:
                    out.seek(0)
                    out.truncate()
            path.unlink()
            candidates.pop(0)
        return None

    async def put_many(self, entries, suffix="full"):
        async with self.transaction():
            # Finish every cancellable copy before evicting anything, including
            # a verified prefix for an earlier member of the same album.
            staging = {}
            try:
                for key, path, size, checksum in entries:
                    with tempfile.NamedTemporaryFile(dir=self.root, prefix=".stage-", delete=False) as out:
                        temp = Path(out.name)
                        staging[temp] = key, size, checksum
                        actual = await digest(path, size, out)
                        out.flush()
                        if out.tell() != size or actual.hexdigest() != checksum:
                            raise HarnessError("INTEGRITY_ERROR", "Staged file changed.", "Check local storage.")
                self._commit(staging, suffix)
            finally:
                for temp in staging:
                    temp.unlink(missing_ok=True)

    def _commit(self, staging, suffix):
        # Refresh after the transfer and apply the quota to the entire batch.
        current = self.prune(staging)
        incoming = {key: size for key, size, _ in staging.values()}
        if suffix == "part":
            # Another transfer may already have completed or progressed further.
            for _, path, size in current:
                key = ENTRY.fullmatch(path.name)[1]
                if key in incoming and (path.suffix == ".full" or size >= incoming[key]):
                    del incoming[key]
        combined = [(temp.stat().st_mtime_ns, temp, size)
                    for temp, (key, size, _) in staging.items() if key in incoming]
        for row in current:
            path = row[1]
            if ENTRY.fullmatch(path.name)[1] in incoming:
                path.unlink()
            else:
                combined.append(row)
        for _, path, _ in self._trim(combined, self.cap):
            if path in staging:
                key, _, checksum = staging[path]
                os.replace(path, self.root / f"{key}.{checksum}.{suffix}")


def resumable(app):
    # Positive offsets in this fork count 1 MiB chunks, never bytes. Do not
    # guess units from an arbitrary backend that merely accepts **kwargs.
    from pyrogram import __version__
    try:
        return (__version__ == "2.2.24.1" and "offset" in inspect.signature(app.stream_media).parameters)
    except (TypeError, ValueError):
        return False
