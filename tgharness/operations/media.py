"""Visible album members and size-verified, no-clobber local downloads."""
import asyncio
import hashlib
import os
from contextlib import ExitStack, aclosing, nullcontext
import re
import tempfile
from pathlib import Path

from ..core.config import config
from ..core.errors import HarnessError
from ..core.progress import reporter
from ..core.views import present, project, sid, topic
from ..core.refs import target as resolve_target
from .pages import message_page
from .threads import reference

KINDS = ("audio", "document", "photo", "sticker", "animation", "video", "voice", "video_note", "new_chat_photo")


def _file(msg):
    for name in KINDS:
        obj = getattr(msg, name, None)
        if obj is not None:
            return obj
    raise HarnessError("NO_MEDIA", "No downloadable attachment.", "Choose a message with a file.")


def _restricted(msg, chat):
    _file(msg)  # Preserve NO_MEDIA before returning a protection flag.
    return protected(chat, msg)


def protected(chat, msg):
    raw = getattr(msg, "_raw", None)
    return (any(getattr(obj, "has_protected_content", False) for obj in (chat, msg, msg.chat))
            or bool(getattr(raw, "noforwards", False) or getattr(raw, "ttl_period", None)
                    or getattr(msg, "ttl_period", None))
            or any(getattr(getattr(msg, k, None), attr, None) for k in KINDS for attr in ("ttl_seconds", "view_once"))
            or bool(getattr(getattr(raw, "media", None), "ttl_seconds", None)))


def save_asset(name, data):
    root = config.download_dir
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.resolve() != root:
        raise HarnessError("INVALID_PATH", "Download root changed.", "Verify the configured folder.")
    dst = root / name
    with tempfile.TemporaryDirectory(dir=root, prefix=".tg-") as tmp:
        staged = Path(tmp) / name
        with staged.open("xb") as out:
            os.fchmod(out.fileno(), 0o600)
            out.write(data)
        try:
            os.link(staged, dst)
        except FileExistsError:
            raise _collision() from None
    return str(dst)


async def _members(app, target):
    if not target.media_group_id:
        raise HarnessError("NOT_ALBUM", "Message has no album ID.", "Use media-info or download instead.")
    # The fork's get_media_group assumes positional results. Deleted or hidden
    # messages can shift that index. Match by chat, group and actual message ID.
    candidates = await app.get_messages(target.chat.id, message_ids=list(album_window(target)), replies=0)
    return album_members(target, candidates)


def album_window(target):
    return range(max(1, target.id - 9), min(2**31, target.id + 10))


def album_members(target, candidates):
    ids = album_window(target)
    found = {m.id: m for m in candidates if m and not m.empty and m.chat and m.chat.id == target.chat.id
             and m.id in ids and m.media_group_id == target.media_group_id}
    if target.id not in found or len(found) > 10:
        raise HarnessError("ALBUM_CHANGED", "The album could not be verified.", "Check the original message again.")
    return [found[mid] for mid in sorted(found)]


def _destination(root, msg, requested):
    if requested is None:
        # Never let a Telegram-provided file name choose a destination.
        suffix = Path(getattr(_file(msg), "file_name", None) or "").suffix
        ext = suffix.lower() if re.fullmatch(r"\.[A-Za-z0-9]{1,10}", suffix) else ".bin"
        return root / f"{msg.chat.id}_{msg.id}{ext}"
    path = Path(requested)
    if not path.is_absolute():
        path = root / path
    if (path.parent != root or not path.name or path.name.startswith(".") or "\\" in requested
            or len(path.name.encode()) > 240 or not path.name.isprintable()):
        raise HarnessError("INVALID_PATH", "Destination outside the permitted directory or invalid name.",
                           "Use a single non-hidden file name, not a subdirectory.")
    return path


def _collision():
    return HarnessError("FILE_EXISTS", "Destination already exists.", "Check the existing file; never overwrite it.")


def _incomplete():
    return HarnessError("INCOMPLETE_DOWNLOAD", "Stream length did not match the Telegram file size.",
                        "Check media-info and retry only after verifying the source.")


def _download_client(app):
    # PyroTGFork 2.2.24.1 catches even FloodWait and only calls log.exception.
    # Keep that hook local to get_file; never patch the shared logger or session.
    from copy import copy
    from types import FunctionType, SimpleNamespace
    from pyrogram import errors

    fn = app.get_file.__func__

    def report(exc):
        if isinstance(exc, (errors.FloodWait, errors.FloodPremiumWait)):
            raise exc
        fn.__globals__["log"].exception(exc)

    scope = dict(fn.__globals__, log=SimpleNamespace(exception=report))
    local = copy(app)
    local.get_file = FunctionType(fn.__code__, scope, fn.__name__, fn.__defaults__, fn.__closure__).__get__(app)
    return local


def _stream(app, source, size, start=0):
    from pyrogram.client import Client
    from ..core.media_cache import CHUNK
    opts = {"offset": start // CHUNK} if start else {}
    if getattr(app.stream_media, "__func__", None) is Client.stream_media:
        # Avoid one extra GetFile at EOF for exact MiB multiples.
        opts["limit"] = (size - start + CHUNK - 1) // CHUNK
        if getattr(app.get_file, "__func__", None) is Client.get_file:
            app = _download_client(app)
    return app.stream_media(source, **opts)


async def _fetch_asset(app, file_id, size):
    """Read a bounded emoji or preview input; only count accepted stream chunks."""
    data = bytearray()
    report = reporter.get()
    async with aclosing(_stream(app, file_id, size)) as stream:
        async for chunk in stream:
            if not chunk and len(data) == size:
                break  # PyroTGFork emits an empty terminal chunk on exact MiB boundaries.
            if not chunk or len(data) + len(chunk) > size:
                raise _incomplete()
            data.extend(chunk)
            if report is not None:
                await report(len(chunk))
    if len(data) != size:
        raise _incomplete()
    return data


async def _stage(app, msg, out, size, cache=None, key=None, prefix=None, can_resume=False):
    if can_resume:
        from ..core.media_cache import CHUNK
    with out:
        h, written = prefix or (hashlib.sha256() if key else None, 0)
        path = Path(out.name)
        report = reporter.get()
        start = written
        stream = _stream(app, msg, size, start)
        try:
            async for block in stream:
                if not block and written == size:
                    break  # the fork may return an empty terminal chunk on exact multiples
                if not block or written + len(block) > size:
                    can_resume = False
                    raise _incomplete()
                written += out.write(block)
                if key:
                    h.update(block)
                if can_resume and written < size and len(block) != CHUNK:
                    can_resume = False
                if report is not None:
                    await report(len(block))
        except asyncio.CancelledError:
            # A cancelled request must not replace a verified resume prefix.
            can_resume = False
            await stream.aclose()
            raise
        finally:
            if can_resume and start < written < size and written % CHUNK == 0:
                out.flush()
                await cache.put_many([(key, path, written, h.hexdigest())], "part")
    if written != size or path.stat().st_size != size:
        raise _incomplete()
    return (h.hexdigest() if key else None), start


def _key(account, owner, msg):
    from ..core.media_cache import identity
    asset = _file(msg)
    kind = next(name for name in KINDS if getattr(msg, name, None) is asset)
    return identity(account, owner, msg.chat.id, topic(msg), kind, asset)


async def _cache_access(app, chat, owner):
    if not owner or getattr(chat, "is_banned", False):
        raise HarnessError("ACCESS_DENIED", "Unverified account or chat access.", "Verify chat access.")
    if chat.id > 0 and chat.id != owner:
        # A lightweight private Chat omits both users' forwarding restrictions.
        from .transfer import private_access
        await private_access(app, await app.resolve_peer(chat.id), chat.id, source=True)


async def _recheck(app, args, account, owner, jobs):
    chat, target, current = await resolve_target(app, args, identify=True)
    await _cache_access(app, chat, current)
    if protected(chat, target):
        raise HarnessError("PROTECTED_MEDIA", "Restricted or ephemeral media.", "Do not download this file.")
    messages = await _members(app, target) if len(jobs) > 1 else [target]
    if current == owner and len(jobs) == len(messages):
        for msg, (original, _, _, key) in zip(messages, jobs):
            if (msg.id != original.id or msg.chat.id != original.chat.id or _restricted(msg, chat)
                    or msg.media_group_id != original.media_group_id or _file(msg).file_size != _file(original).file_size
                    or (key and _key(account, current, msg) != key)):
                break
        else:
            return
    raise HarnessError("MEDIA_CHANGED", "Media or access changed during download.", "Inspect the source again.")


async def _save(app, chat, messages, args, account, owner):
    budget = args.get("max_bytes")
    if budget is not None and (type(budget) is not int or budget <= 0):
        raise HarnessError("INVALID_ARGUMENT", "Invalid byte budget.", "Use a positive --max-bytes or omit it.")
    root = config.download_dir
    jobs, total = [], 0
    cache = None
    if config.media_cache_mib:
        from ..core.media_cache import Cache, digest, private, resumable
        cache = Cache(config)
        await _cache_access(app, chat, owner)
    for msg in messages:
        if _restricted(msg, chat):
            raise HarnessError("PROTECTED_MEDIA", "Restricted or ephemeral media.", "Do not download this file.")
        size = getattr(_file(msg), "file_size", None)
        if type(size) is not int or size <= 0:
            raise HarnessError("SIZE_UNKNOWN", "Cannot verify the file size.", "Inspect media-info first.")
        total += size
        if budget is not None and total > budget:
            raise HarnessError("SIZE_LIMIT", "Total exceeds the download budget.", "Check sizes or choose fewer files.")
        dst = _destination(root, msg, args.get("file_name"))
        key = _key(account, owner, msg) if cache and size <= cache.cap else None
        if not key and os.path.lexists(dst):
            raise _collision()
        jobs.append((msg, dst, size, key))
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.resolve() != root:
        raise HarnessError("INVALID_PATH", "Download root changed.", "Verify the configured folder.")
    with tempfile.TemporaryDirectory(dir=root, prefix=".tg-") as tmp, ExitStack() as files:
        staging = Path(tmp)
        receipts, pending, stores = [], [], {}
        can_resume = bool(cache and any(job[3] for job in jobs) and resumable(app))
        # Check every existing destination before starting any transfer.
        async with cache.index(can_resume) if cache else nullcontext({}) as index:
            for msg, dst, size, key in jobs:
                receipt = dict(reference(chat.id, msg.id), path=str(dst), name=dst.name, size=size)
                receipts.append(receipt)
                out = None
                if not os.path.lexists(dst):
                    out = files.enter_context((staging / dst.name).open("xb"))
                    os.fchmod(out.fileno(), 0o600)
                hit = await cache.lookup(index.get(key), size, out) if key else None
                if out is None:
                    if (not hit or hit[1] != size or not private(dst) or dst.stat().st_size != size
                            or (await digest(dst, size)).digest() != hit[0].digest()):
                        raise _collision()
                    receipt.update(cache="hit", sha256=hit[0].hexdigest(), transferred_bytes=0)
                    continue
                if hit and hit[1] < size:
                    del index[key]  # Later duplicates copy the completed file, not its prefix.
                pending.append((msg, dst, size, key, receipt, out, hit))
        for msg, dst, size, key, receipt, out, hit in pending:
            if not key:
                await _stage(app, msg, out, size)
                if cache:
                    receipt.update(cache="bypass", transferred_bytes=size)
                continue
            if hit and hit[1] == size:
                out.close()
                receipt.update(cache="hit", sha256=hit[0].hexdigest(), transferred_bytes=0)
            elif key in stores:
                src, checksum = stores[key]
                with out:
                    if (await digest(src, size, out)).hexdigest() != checksum:
                        raise _incomplete()
                receipt.update(cache="hit", sha256=checksum, transferred_bytes=0)
            else:
                checksum, start = await _stage(app, msg, out, size, cache, key, hit, can_resume)
                stores[key] = Path(out.name), checksum
                receipt.update(cache="resumed" if start else "miss", sha256=checksum, transferred_bytes=size - start)
        if stores:
            await _recheck(app, args, account, owner, jobs)
            await cache.put_many((key, path, path.stat().st_size, checksum)
                                 for key, (path, checksum) in stores.items())
        published = []
        try:
            for _, dst, *_ in pending:
                os.link(staging / dst.name, dst)  # atomic failure on existing file or symlink
                published.append(dst)
        except OSError as exc:
            for dst in published:
                if dst.exists() and not dst.is_symlink() and dst.samefile(staging / dst.name):
                    dst.unlink()
            if isinstance(exc, FileExistsError):
                raise _collision() from None
            raise
        return receipts


async def media_operation(app, command, args, account):
    caching = bool(config.media_cache_mib and command in ("download", "download_album"))
    chat, target, owner = await resolve_target(app, args, identify=caching)
    mid = target.id
    if command == "media_info":
        restricted = _restricted(target, chat)
        info = project(target, {"media", "file", "link"})
        return dict(reference(chat.id, mid), protected=restricted,
                    **present(media=info.get("media"), album_id=sid(target.media_group_id),
                              file=info.get("file"), link=info.get("link"))), {}
    if command == "download":
        receipt, = await _save(app, chat, [target], args, account, owner)
        return receipt, {}
    if command == "download_album" and protected(chat, target):
        raise HarnessError("PROTECTED_MEDIA", "Restricted or ephemeral media.", "Do not download this file.")
    members = await _members(app, target)
    meta = {"album_id": sid(target.media_group_id), "coverage": "visible_members_only"}
    if command == "album":
        items = {(chat.id, msg.id): msg for msg in members}
        data, page_meta = message_page(command, args, account, items, partial=len(items) < 2)
        return data, {**page_meta, **meta}
    if command != "download_album" or len(members) < 2:
        raise HarnessError("ALBUM_INCOMPLETE", "Only one member visible.", "Check album before downloading.")
    receipts = await _save(app, chat, members, args, account, owner)
    return {"files": receipts, "total_bytes": sum(row["size"] for row in receipts)}, meta
