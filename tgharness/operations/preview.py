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
from .media import _collision, _incomplete, _members, protected, save_asset

MAX_INPUT = 8 * 1024**2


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


def _select(msg, allow):
    # Photo.thumbs can omit the only smaller size under a progressive original.
    # The fork sorts Photo.sizes by file size and exposes its last as the original.
    photo, doc = getattr(msg, "photo", None), getattr(msg, "document", None)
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
    if candidates:
        return max(candidates, key=lambda t: t.width * t.height), "thumbnail"
    if allow and original.file_id and original.file_size and original.file_size > 0:
        return original, "original"
    return None, None


async def _fetch(app, asset):
    data = bytearray()
    async for chunk in app.stream_media(asset.file_id):
        if not chunk or len(data) + len(chunk) > asset.file_size:
            raise _incomplete()
        data.extend(chunk)
    if len(data) != asset.file_size:
        raise _incomplete()
    return data


async def _render(parts):
    header = json.dumps(list(map(len, parts))).encode() + b"\n"
    pipe = asyncio.subprocess.PIPE
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-I", "-m", "tgharness.operations.preview_worker", env={},
        stdin=pipe, stdout=pipe, stderr=asyncio.subprocess.DEVNULL)
    try:
        out, _ = await asyncio.wait_for(process.communicate(b"".join([header, *parts])), 12)
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()
    if process.returncode or not out or len(out) > 256 * 1024 + 512:
        raise HarnessError("PREVIEW_FAILED", "Image worker stopped.", "Verify the preview extra and input limits.")
    statuses, image = out.split(b"\n", 1)
    return json.loads(statuses), image


async def _build(app, assets):
    parts = [await _fetch(app, asset) if asset else b"" for asset in assets]
    return await _render(parts)


async def preview(app, command, args, account):
    budget = args.get("max_bytes", MAX_INPUT)
    album, allow = args.get("album", False), args.get("allow_original", False)
    if (type(budget) is not int or not 1 <= budget <= MAX_INPUT
            or type(album) is not bool or type(allow) is not bool):
        raise HarnessError("INVALID_ARGUMENT", "Invalid preview options.", "Use boolean flags and --max-bytes 1..8388608.")
    chat, anchor, owner = await target(app, args, identify=True)
    if protected(chat, anchor):
        raise HarnessError("PROTECTED_MEDIA", "Restricted or ephemeral media.", "Do not download this file.")
    if importlib.util.find_spec("PIL") is None:
        raise HarnessError("PREVIEW_UNAVAILABLE", "Optional image library not installed.",
                           "Install tgharness[preview] on the session owner.")
    messages = await _members(app, anchor) if album else [anchor]
    if album and len(messages) < 2:
        raise HarnessError("ALBUM_INCOMPLETE", "Only one visible item.", "Preview the message without --album.")
    assets, items = [], []
    for index, msg in enumerate(messages, 1):
        if protected(chat, msg):
            raise HarnessError("PROTECTED_MEDIA", "Restricted or ephemeral member.", "Do not download this album.")
        asset, source = _select(msg, allow)
        assets.append(asset)
        items.append({"index": index, "ref": format_ref(owner, chat.id, msg.id, topic(msg)), "source": source})
    total = sum(asset.file_size for asset in assets if asset)
    if not total:
        raise HarnessError("NO_PREVIEW", "No usable thumbnail or still image.",
                           "Inspect media-info. Only allow original images with explicit permission.")
    if total > budget:
        raise HarnessError("SIZE_LIMIT", "Selected images exceed the total budget.", "Preview fewer images or omit originals.")
    kind = "sheet" if album else "preview"
    name = f"{chat.id}_{anchor.id}_{kind}{'_fallback' if allow else ''}.jpg"
    with _slot():
        if not args.get("_inline") and os.path.lexists(config.download_dir / name):
            raise _collision()
        try:
            errors, image = await asyncio.wait_for(_build(app, assets), 30)
        except asyncio.TimeoutError:
            raise HarnessError("PREVIEW_TIMEOUT", "Preview deadline reached.", "Try one smaller image.") from None
        if not image:
            raise HarnessError(errors[0], "No image could be decoded.", "Check image format and dimensions.")
        for item, error in zip(items, errors):
            if error:
                item["error"] = error
        meta = {"partial": any(errors)}
        if album:
            meta.update(coverage="visible_members_only", album_id=str(anchor.media_group_id))
        data = {"items": items, "size": len(image), "mime_type": "image/jpeg", "input_bytes": total}
        if args.get("_inline"):
            data["_image"] = base64.b64encode(image).decode("ascii")
        else:
            data["path"] = save_asset(name, image)
        return data, meta
