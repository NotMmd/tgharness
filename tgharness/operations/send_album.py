"""Ordered visual albums: one reviewed manifest, one SendMultiMedia, one readback."""

from ..core.errors import HarnessError
from ..core.policy import open_upload

MAX_INPUT = 128 * 1024
KINDS = ("photo", "video")


def parse(data):
    from .rich_send import parse as strict_json
    if len(data) > MAX_INPUT:
        raise ValueError
    body = strict_json(data)
    if not isinstance(body, dict) or set(body) != {"items"}:
        raise ValueError
    return body["items"]


def schema():
    return {"type": "array", "minItems": 2, "maxItems": 10, "x-cli-position": "stdin",
            "description": "Ordered outbox photos and videos. Captions are literal.",
            "items": {"type": "object", "required": ["media_type", "file"], "additionalProperties": False,
                      "properties": {"media_type": {"type": "string", "enum": list(KINDS)},
                                     "file": {"type": "string", "minLength": 1, "maxLength": 240},
                                     "caption": {"type": "string", "maxLength": 1024}}}}


def stage(cfg, items, files):
    invalid = HarnessError("INVALID_ARGUMENT", "Invalid album manifest.",
                           "Use 2–10 ordered photo/video items with file, media_type and optional plain caption.")
    if not isinstance(items, list) or not 2 <= len(items) <= 10:
        raise invalid
    for item in items:
        if (not isinstance(item, dict) or item.keys() - {"media_type", "file", "caption"}
                or item.get("media_type") not in KINDS or not isinstance(item.get("file"), str)):
            raise invalid
        caption = item.get("caption", "")
        if not isinstance(caption, str) or len(caption) > 1024 or "\0" in caption:
            raise invalid
        try:
            caption.encode()
        except UnicodeError:
            raise invalid from None
    manifest, payloads = [], []
    total = 0
    for item in items:
        file, content = open_upload(cfg, item["file"], files)
        total += file["size"]
        kind = item["media_type"]
        manifest.append(dict(file=file, media_type=kind, caption=item.get("caption", "")))
        payloads.append(content)
    return {"items": manifest, "total_bytes": total}, payloads


def _video_info(stream):
    """Only the raw album RPC needs video dimensions. Never scan packets."""
    import json
    import math
    import os
    import subprocess
    result = subprocess.run([
        "ffprobe", "-v", "error", "-protocol_whitelist", "fd", "-threads", "1", "-f", "mov",
        "-i", "fd:", "-select_streams", "v:0", "-show_entries", "stream=width,height,duration",
        "-of", "json"], stdin=stream, capture_output=True, check=True, timeout=10, env={"PATH": os.defpath})
    video = json.loads(result.stdout)["streams"][0]
    return dict(width=video["width"], height=video["height"], duration=math.ceil(float(video["duration"])))


async def _upload(app, peer, item, content):
    import asyncio
    from pyrogram import raw
    r = raw.types
    photo = item["media_type"] == "photo"
    info = None if photo else await asyncio.to_thread(_video_info, content)
    content.seek(0)
    file = await app.save_file(content)
    if not file:
        raise RuntimeError("Upload unavailable")
    if photo:
        media = r.InputMediaUploadedPhoto(file=file)
    else:
        media = r.InputMediaUploadedDocument(file=file, mime_type="video/mp4", nosound_video=True,
            attributes=[r.DocumentAttributeVideo(duration=info["duration"], w=info["width"], h=info["height"]),
                        r.DocumentAttributeFilename(file_name=item["file"]["name"])])
    result = await app.invoke(raw.functions.messages.UploadMedia(peer=peer, media=media), retries=0, sleep_threshold=0)
    obj = result.photo if photo else result.document
    fields = dict(id=obj.id, access_hash=obj.access_hash, file_reference=obj.file_reference)
    return r.InputMediaPhoto(id=r.InputPhoto(**fields)) if photo else r.InputMediaDocument(id=r.InputDocument(**fields))


def _mapped_ids(parts, updates):
    from pyrogram.raw.types import UpdateMessageID
    # Never infer positional matches from update order, even for a complete-looking response.
    ids = []
    for part in parts:
        matches = [u.id for u in updates if isinstance(u, UpdateMessageID) and u.random_id == part.random_id]
        ids.append(matches[0] if len(matches) == 1 and type(matches[0]) is int and matches[0] > 0 else None)
    return [mid if ids.count(mid) == 1 else None for mid in ids]


def _verify(effect, data, parts, ids, messages):
    from pyrogram.enums import MessageMediaType
    from ..core.receipts import matches_scope
    groups = set()
    candidates = []
    for item, row, part, mid in zip(effect["items"], data["items"], parts, ids):
        if not mid:
            continue
        found = [m for m in messages if getattr(m, "id", None) == mid]
        if len(found) != 1 or not matches_scope(found[0], effect, mid):
            continue
        msg = found[0]
        group = getattr(msg, "media_group_id", None)
        if not group:
            continue
        groups.add(str(group))
        row["media_group_id"] = str(group)
        kind = item["media_type"]
        raw_media = getattr(getattr(msg, "_raw", None), "media", None)
        attachment = getattr(raw_media, "photo" if kind == "photo" else "document", None)
        if (getattr(msg, "media", None) == MessageMediaType[kind.upper()]
                and getattr(attachment, "id", None) == part.media.id.id
                and (getattr(msg, "caption", None) or "") == item["caption"]):
            candidates.append(row)
    known = [mid for mid in ids if mid]
    if len(groups) != 1 or known != sorted(known):
        return
    data["media_group_id"] = groups.pop()
    for row in candidates:
        row["status"] = "verified"
    data["verified_count"] = len(candidates)
    if len(candidates) == len(parts):
        data.update(status="verified", verification="album_metadata")


async def execute(app, effect, prepared, data):
    from pyrogram import raw
    peer, payloads = prepared
    items = effect["items"]
    rows = [dict(index=i, media_type=item["media_type"], status="outcome_unknown") for i, item in enumerate(items)]
    data.update(items=rows, verified_count=0)
    keys = [app.rnd_id() for _ in items]
    if len(set(keys)) != len(items) or len(payloads) != len(items):
        raise RuntimeError("Ambiguous album")
    parts = []
    for item, content, key in zip(items, payloads, keys):
        media = await _upload(app, peer, item, content)
        parts.append(raw.types.InputSingleMedia(media=media, message=item["caption"], random_id=key))
    reply, topic = effect["reply_to"], effect["topic"]
    route = raw.types.InputReplyToMessage(reply_to_msg_id=reply or topic, top_msg_id=topic) if reply or topic else None
    request = raw.functions.messages.SendMultiMedia(peer=peer, multi_media=parts, silent=effect["silent"],
                                                   **({"reply_to": route} if route else {}))
    response = await app.invoke(request, retries=0, sleep_threshold=0)
    ids = _mapped_ids(parts, response.updates)
    known = [mid for mid in ids if mid]
    if not known:
        return
    data["status"] = "submitted_unverified"
    for mid, row in zip(ids, rows):
        if mid:
            row.update(message_id=str(mid), status="submitted_unverified")
    messages = await app.get_messages(int(effect["chat_id"]), message_ids=known, replies=0)
    _verify(effect, data, parts, ids, messages)
