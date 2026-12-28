"""Visible album members and size-verified, no-clobber local downloads."""
import os
import re
import tempfile
from pathlib import Path

from ..core.config import config
from ..core.errors import HarnessError
from ..core.views import DETAIL, present, project, sid
from ..core.refs import target as resolve_target
from .pages import message_page
from .threads import reference

DEFAULT_BYTES = 64 * 1024**2
MAX_BYTES = 512 * 1024**2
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
    return (any(getattr(obj, "has_protected_content", False) for obj in (chat, msg, msg.chat))
            or any(getattr(getattr(msg, k, None), attr, None) for k in KINDS for attr in ("ttl_seconds", "view_once"))
            or bool(getattr(getattr(getattr(msg, "_raw", None), "media", None), "ttl_seconds", None)))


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


async def _stage(app, msg, path, size):
    written = 0
    with path.open("xb") as out:
        os.fchmod(out.fileno(), 0o600)
        async for block in app.stream_media(msg):
            if not block or written + len(block) > size:
                raise _incomplete()
            written += out.write(block)
    if written != size or path.stat().st_size != size:
        raise _incomplete()


async def _save(app, chat, messages, args):
    budget = args.get("max_bytes")
    budget = DEFAULT_BYTES if budget is None else budget
    if type(budget) is not int or not 0 < budget <= MAX_BYTES:
        raise HarnessError("INVALID_ARGUMENT", "Invalid byte budget.", "Use --max-bytes 1..536870912.")
    root = config.download_dir
    jobs, total = [], 0
    for msg in messages:
        if _restricted(msg, chat):
            raise HarnessError("PROTECTED_MEDIA", "Restricted or ephemeral media.", "Do not download this file.")
        size = getattr(_file(msg), "file_size", None)
        if type(size) is not int or size <= 0:
            raise HarnessError("SIZE_UNKNOWN", "Cannot verify the file size.", "Inspect media-info first.")
        total += size
        if total > budget:
            raise HarnessError("SIZE_LIMIT", "Total exceeds the download budget.", "Check sizes or choose fewer files.")
        dst = _destination(root, msg, args.get("file_name"))
        if os.path.lexists(dst):
            raise _collision()
        jobs.append((msg, dst, size))
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.resolve() != root:
        raise HarnessError("INVALID_PATH", "Download root changed.", "Verify the configured folder.")
    with tempfile.TemporaryDirectory(dir=root, prefix=".tg-") as tmp:
        staging = Path(tmp)
        for msg, dst, size in jobs:
            await _stage(app, msg, staging / dst.name, size)
        published = []
        try:
            for _, dst, _ in jobs:
                os.link(staging / dst.name, dst)  # atomic failure on existing file or symlink
                published.append(dst)
        except OSError as exc:
            for dst in published:
                if dst.exists() and not dst.is_symlink() and dst.samefile(staging / dst.name):
                    dst.unlink()
            if isinstance(exc, FileExistsError):
                raise _collision() from None
            raise
        return [dict(reference(chat.id, msg.id), path=str(dst), name=dst.name, size=dst.stat().st_size)
                for msg, dst, _ in jobs]


async def media_operation(app, command, args, account):
    chat, target, _ = await resolve_target(app, args)
    mid = target.id
    if command == "media_info":
        restricted = _restricted(target, chat)
        info = project(target, DETAIL)
        return dict(reference(chat.id, mid), protected=restricted,
                    **present(media=info.get("media"), album_id=sid(target.media_group_id),
                              file=info.get("file"), link=info.get("link"))), {}
    if command == "download":
        receipt, = await _save(app, chat, [target], args)
        return receipt, {}
    members = await _members(app, target)
    meta = {"album_id": sid(target.media_group_id), "coverage": "visible_members_only"}
    if command == "album":
        items = {(chat.id, msg.id): msg for msg in members}
        data, page_meta = message_page(command, args, account, items, partial=len(items) < 2)
        return data, {**page_meta, **meta}
    if command != "download_album" or len(members) < 2:
        raise HarnessError("ALBUM_INCOMPLETE", "Only one member visible.", "Check album before downloading.")
    receipts = await _save(app, chat, members, args)
    return {"files": receipts, "total_bytes": sum(row["size"] for row in receipts)}, meta
