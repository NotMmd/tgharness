"""Bounded thumbnail-first previews; no original files on disk."""
import asyncio
import base64
import importlib.util
import json
import os
import sys
from contextlib import contextmanager

from ..core.config import config
from ..core.errors import HarnessError
from ..core.refs import format_ref, target
from ..core.views import topic
from .media import _collision, _fetch_asset, _members, protected, save_asset


@contextmanager
def _slot():
    # One renderer per download root across direct clients and daemon processes.
    import fcntl
    root = config.download_dir
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.resolve() != root:
        raise HarnessError("INVALID_PATH", "Download root changed.", "Verify the configured folder.")
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise HarnessError("BUSY", "Renderer in use.", "Wait for the other preview to finish.") from None
        yield
    finally:
        os.close(fd)


def _select(msg, allow, budget=None, *, smallest=False):
    # Photo.thumbs can omit the only smaller size under a progressive original.
    # The fork sorts Photo.sizes by file size and exposes its last as the original.
    photo = getattr(msg, "photo", None) or getattr(msg, "new_chat_photo", None)
    doc = getattr(msg, "document", None)
    if photo and not getattr(photo, "sizes", None):
        # Animated avatar updates still carry their static sizes on the raw photo.
        from pyrogram import types
        action = getattr(getattr(msg, "_raw", None), "action", None)
        photo = types.Photo._parse(getattr(msg, "_client", None), getattr(action, "photo", None))
    if photo and photo.sizes:
        original, thumbs = photo.sizes[-1], photo.sizes[:-1]
    elif doc and doc.mime_type in ("image/jpeg", "image/png", "image/webp"):
        original, thumbs = doc, doc.thumbs or []
    else:
        return None, None
    candidates = [t for t in thumbs if t.file_id and t.file_id != original.file_id
                  and t.file_size and 0 < t.file_size <= 512 * 1024
                  and t.width and t.height and max(t.width, t.height) <= 640
                  and (not photo or (original.file_size and t.file_size < original.file_size
                                     and t.width * t.height < original.width * original.height))]
    allowed = allow and original.file_id and original.file_size and original.file_size > 0
    if smallest and candidates:
        thumb = min(candidates, key=lambda t: t.file_size)
        if not allowed or thumb.file_size <= original.file_size:
            return thumb, "thumbnail"
    elif candidates:
        fitting = [t for t in candidates if budget is None or t.file_size <= budget]
        if fitting:
            return max(fitting, key=lambda t: t.width * t.height), "thumbnail"
    if allowed:
        return original, "original"
    if candidates:
        raise HarnessError("SIZE_LIMIT", "No thumbnail fits.", "Check the preview budget.")
    return None, None


async def _exchange(process, header, parts):
    # Bound writes instead of joining the payload or buffering a full copy in the pipe.
    try:
        process.stdin.write(header)
        for part in parts:
            view = memoryview(part)
            for start in range(0, len(view), 65536):
                process.stdin.write(view[start:start + 65536])
                await process.stdin.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass  # The worker can reject a header before consuming the payload.
    finally:
        process.stdin.close()
    out = await process.stdout.read()
    await process.wait()
    return out


async def _render(parts, motion=None):
    header = json.dumps([list(map(len, parts)), motion]).encode() + b"\n"
    pipe = asyncio.subprocess.PIPE
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-I", "-m", "tgharness.operations.preview_worker",
        str(config.preview_input_bytes), str(config.preview_output_bytes), env={"MALLOC_ARENA_MAX": "2"},
        stdin=pipe, stdout=pipe, stderr=asyncio.subprocess.DEVNULL)
    try:
        out = await asyncio.wait_for(_exchange(process, header, parts), 12)
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            # A cancelled read may leave pipe reads paused. Waiting
            # for exit before draining that pipe can hang even after kill().
            await process.stdout.read()
            await process.wait()
    if process.returncode or not out or len(out) > config.preview_output_bytes + 2048:
        raise HarnessError("PREVIEW_FAILED", "Preview worker stopped.", "Verify decoder dependencies and input limits.")
    header, image = out.split(b"\n", 1)
    status = json.loads(header)
    if image and (not image.startswith(b"\xff\xd8") or not image.endswith(b"\xff\xd9")
                  or len(image) > config.preview_output_bytes):
        raise HarnessError("PREVIEW_FAILED", "Invalid JPEG output.", "Check the preview worker.")
    return status, image


async def _build(app, assets, motion):
    fetched, parts = {}, []
    for asset in assets:
        if not asset:
            parts.append(b"")
            continue
        key = (asset.file_id, asset.file_size)
        if key not in fetched:
            fetched[key] = await _fetch_asset(app, *key)
        parts.append(fetched[key])
    return await _render(parts, motion)


async def preview(app, command, args, account):
    budget = args.get("max_bytes", config.preview_input_bytes)
    album, allow = args.get("album", False), args.get("allow_original", False)
    if (type(budget) is not int or not 1 <= budget <= config.preview_input_bytes
            or type(album) is not bool or type(allow) is not bool):
        raise HarnessError("INVALID_ARGUMENT", "Invalid preview options.",
                           f"Use boolean flags and --max-bytes 1..{config.preview_input_bytes}.")
    count = args.get("frames")
    eid = args.get("emoji_id")
    sheet = args.get("emojis", False)
    page = args.get("emoji_page")
    layout = args.get("layout", False)
    if (type(sheet) is not bool or type(layout) is not bool or (layout and sheet)
            or ((sheet or layout) and (album or eid is not None))
            or (page is not None and (not (sheet or layout) or type(page) is not int or not 1 <= page <= 1024))):
        raise HarnessError("INVALID_ARGUMENT", "Invalid emoji sheet selection.",
                           "Use --emojis or --layout with an optional positive --emoji-page, without --album or --emoji-id.")
    if eid is not None and count is None:
        raise HarnessError("INVALID_ARGUMENT", "Emoji selection needs frames.", "Use emoji for a static preview.")
    if count is not None and (type(count) is not int or not 2 <= count <= 6 or album or not allow):
        raise HarnessError("INVALID_ARGUMENT", "Frames require one approved original.",
                           "Use --frames 2..6 with --allow-original and no --album.")
    chat, anchor, owner = await target(app, args, identify=True)
    if protected(chat, anchor):
        raise HarnessError("PROTECTED_MEDIA", "Restricted or ephemeral media.", "Do not download this file.")
    if importlib.util.find_spec("PIL") is None:
        if count is not None:
            from .frames import failure
            raise failure("CODEC_UNAVAILABLE")
        raise HarnessError("PREVIEW_UNAVAILABLE", "Optional image library not installed.",
                           "Install tgharness[preview] on the session owner.")
    if sheet or layout:
        from .emoji_sheet import render_sheet
        return await render_sheet(app, args, chat, anchor, owner, page or 1, budget, allow, count or 3)
    messages = await _members(app, anchor) if album else [anchor]
    if album and len(messages) < 2:
        raise HarnessError("ALBUM_INCOMPLETE", "Only one visible item.", "Preview the message without --album.")
    assets, items, motion = [], [], None
    for index, msg in enumerate(messages, 1):
        if protected(chat, msg):
            raise HarnessError("PROTECTED_MEDIA", "Restricted or ephemeral member.", "Do not download this album.")
        if count is not None:
            from .frames import select_asset
            asset, codec = await select_asset(app, msg, args)
            source, motion = "original", (codec, count)
        else:
            asset, source = _select(msg, allow, budget)
        assets.append(asset)
        items.append({"index": index, "ref": format_ref(owner, chat.id, msg.id, topic(msg)), "source": source})
    total = sum(asset.file_size for asset in assets if asset)
    if not total:
        raise HarnessError("NO_PREVIEW", "No usable thumbnail or still image.",
                           "Inspect media-info. Only allow original images with explicit permission.")
    if album and total > budget:
        # Reserve the smallest available rendition for every other tile before upgrades.
        smallest = [_select(msg, allow, smallest=True) for msg in messages]
        assets = [a for a, _ in smallest]
        total = sum(a.file_size for a in assets if a)
        if total <= budget:
            for i, asset in enumerate(assets):
                if asset and items[i]["source"] == "thumbnail":
                    total -= asset.file_size
                    assets[i], items[i]["source"] = _select(messages[i], allow, budget - total)
                    total += assets[i].file_size
    if total > budget:
        raise HarnessError("SIZE_LIMIT", "Media exceeds the total budget.", "Check media-info and the download grant.")
    kind = "sheet" if album else "preview"
    name = f"{chat.id}_{anchor.id}_{kind}{'_fallback' if allow else ''}.jpg"
    if motion:
        name = f"{chat.id}_{anchor.id}_frames_{count}{'_' + eid if eid else ''}.jpg"
    with _slot():
        if not args.get("_inline") and os.path.lexists(config.download_dir / name):
            raise _collision()
        try:
            status, image = await asyncio.wait_for(_build(app, assets, motion), 30)
        except asyncio.TimeoutError:
            raise HarnessError("PREVIEW_TIMEOUT", "Preview deadline reached.", "Try one smaller image.") from None
        if not image:
            if motion:
                from .frames import failure
                raise failure(status[0])
            raise HarnessError(status[0], "No image could be decoded.", "Check image format and dimensions.")
        if motion:
            items = [dict(items[0], index=i, time_ms=ms) for i, ms in enumerate(status, 1)]
            meta = {"partial": len(items) < count, "requested_frames": count}
        else:
            for item, error in zip(items, status):
                if error:
                    item["error"] = error
            meta = {"partial": any(status)}
        if album:
            meta.update(coverage="visible_members_only", album_id=str(anchor.media_group_id))
        data = {"items": items, "size": len(image), "mime_type": "image/jpeg", "input_bytes": total}
        if eid:
            data["emoji_id"] = eid
        if args.get("_inline"):
            data["_image"] = base64.b64encode(image).decode("ascii")
        else:
            data["path"] = save_asset(name, image)
        return data, meta
