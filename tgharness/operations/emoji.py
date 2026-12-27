"""Message-bound emoji assets. Never fetch the sticker set or the parent attachment."""
import base64
import os
import re
import tempfile
from pathlib import Path

from ..core.config import config
from ..core.errors import HarnessError
from ..core.refs import target
from ..core.rich import add_rich
from .media import _collision, _incomplete, KINDS
from .threads import reference

MAX_PREVIEW = 256 * 1024
MAX_ORIGINAL = 1024 * 1024
FORMATS = {"image/webp": "webp", "image/jpeg": "jpg", "video/webm": "webm", "application/x-tgsticker": "tgs"}
MARKER = re.compile(r"\{emoji:([1-9][0-9]{0,18})\}")


def valid(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[1-9][0-9]{0,18}", value)) and int(value) < 2**63


def occurrences(msg):
    rows = []
    for name, field in (("text", "entities"), ("caption", "caption_entities")):
        encoded = (getattr(msg, name, None) or "").encode("utf-16-le")
        for ent in getattr(msg, field, None) or ():
            eid = getattr(ent, "custom_emoji_id", None)
            if not valid(eid):
                continue
            start, length = ent.offset, ent.length
            if start < 0 or length <= 0 or 2 * (start + length) > len(encoded):
                continue
            try:
                alt = encoded[2 * start:2 * (start + length)].decode("utf-16-le")
            except UnicodeError:
                continue
            rows.append(dict(id=eid, source=name, offset=start, length=length, fallback=alt))
    # Use the same bounded traversal as detail. Ignore unrelated rich media documents.
    add_rich({}, msg, detail=False, custom_emoji=rows)
    for item in getattr(getattr(msg, "reactions", None), "reactions", None) or ():
        eid = getattr(item.type, "custom_emoji_id", None)
        if valid(eid):
            rows.append(dict(id=eid, source="reaction"))
    return rows


def missing():
    return HarnessError("EMOJI_NOT_FOUND", "Custom emoji not available for this selection.",
                        "Check reactions for a visible custom emoji ID. Do not substitute another file.")


async def documents(app, ids):
    from pyrogram import raw
    if not 1 <= len(ids) <= 32 or not all(map(valid, ids)):
        raise HarnessError("INVALID_ARGUMENT", "Invalid custom emoji selection.", "Use 1–32 decimal Telegram document IDs.")
    result = await app.invoke(raw.functions.messages.GetCustomEmojiDocuments(document_id=list(map(int, ids))),
                              retries=0, sleep_threshold=0)
    found = {}
    for doc in result:
        if not isinstance(doc, raw.types.Document) or str(doc.id) not in ids or str(doc.id) in found:
            raise missing()
        attrs = [a for a in doc.attributes if isinstance(a, raw.types.DocumentAttributeCustomEmoji)]
        if len(attrs) != 1:
            raise missing()
        found[str(doc.id)] = doc, attrs[0]
    if found.keys() != set(ids):
        raise missing()
    return found


def protected(chat, msg):
    return (any(getattr(obj, "has_protected_content", False) for obj in (chat, msg, msg.chat))
            or any(getattr(getattr(msg, k, None), attr, None) for k in KINDS for attr in ("ttl_seconds", "view_once"))
            or bool(getattr(getattr(getattr(msg, "_raw", None), "media", None), "ttl_seconds", None)))


def _asset(doc, original):
    from pyrogram import types
    from pyrogram.file_id import FileId, FileType
    if not original and (doc.mime_type != "image/webp" or doc.size > MAX_PREVIEW):
        thumbs = [t for t in (types.Thumbnail._parse(None, doc) if doc.thumbs else []) or [] if 0 < t.file_size <= MAX_PREVIEW]
        if not thumbs:
            raise HarnessError("NO_PREVIEW", "No static thumbnail available.", "Request the original explicitly instead.")
        thumb = max(thumbs, key=lambda t: t.width * t.height)
        return thumb.file_id, thumb.file_size, True
    if doc.mime_type not in {"image/webp", "video/webm", "application/x-tgsticker"}:
        raise missing()
    return FileId(file_type=FileType.STICKER, dc_id=doc.dc_id, media_id=doc.id, access_hash=doc.access_hash,
                  file_reference=doc.file_reference).encode(), doc.size, False


def _save(name, data):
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


async def download(app, command, args, account):
    eid, original = args.get("emoji_id"), args.get("original", False)
    budget = args.get("max_bytes", MAX_ORIGINAL)
    if not valid(eid) or type(original) is not bool or type(budget) is not int or not 0 < budget <= MAX_ORIGINAL:
        raise HarnessError("INVALID_ARGUMENT", "Invalid selection or size.", "Use --id ID and at most 1048576 bytes.")
    chat, msg, _ = await target(app, args)
    if protected(chat, msg):
        raise HarnessError("PROTECTED_MEDIA", "Restricted or ephemeral message.", "Do not download its assets.")
    if not any(row["id"] == eid for row in occurrences(msg)):
        raise missing()
    stem = f"{chat.id}_{msg.id}_{eid}_{'original' if original else 'preview'}"
    inline = args.get("_inline") and not original
    if not inline and any(os.path.lexists(config.download_dir / f"{stem}.{ext}") for ext in FORMATS.values()):
        raise _collision()
    doc, attr = (await documents(app, [eid]))[eid]
    file_id, size, thumb = _asset(doc, original)
    if not 0 < size <= min(budget, MAX_ORIGINAL if original else MAX_PREVIEW):
        raise HarnessError("SIZE_LIMIT", "Emoji exceeds the file budget.", "Check the size limit.")
    data = bytearray()
    async for chunk in app.stream_media(file_id):
        if not chunk or len(data) + len(chunk) > size:
            raise _incomplete()
        data.extend(chunk)
    if len(data) != size:
        raise _incomplete()
    mime = doc.mime_type
    if not original:
        if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
            mime = "image/webp"
        elif data.startswith(b"\xff\xd8\xff") and thumb:
            mime = "image/jpeg"
        else:
            raise HarnessError("NO_PREVIEW", "Unsupported thumbnail format.", "Request the original explicitly instead.")
    info = dict(reference(chat.id, msg.id), emoji_id=eid, fallback=attr.alt, mime_type=mime,
                size=size, thumbnail=thumb, original_mime_type=doc.mime_type)
    if inline:
        info["_image"] = base64.b64encode(data).decode("ascii")
    else:
        name = f"{stem}.{FORMATS[mime]}"
        info.update(name=name, path=_save(name, data))
    return info, {}


async def expand(app, text, premium):
    from pyrogram import enums, types
    matches = list(MARKER.finditer(text))
    if not 1 <= len(matches) <= 32 or "{emoji:" in MARKER.sub("", text):
        raise HarnessError("INVALID_ARGUMENT", "Invalid custom emoji markers.", "Use 1–32 {emoji:ID} markers.")
    docs = await documents(app, list(dict.fromkeys(m[1] for m in matches)))
    out, spans, entities = "", [], []
    pos = 0
    for match in matches:
        eid = match[1]
        _, attr = docs[eid]
        if not premium and not attr.free:
            raise HarnessError("PREMIUM_REQUIRED", "Custom emoji is not marked free.", "Choose a free or Unicode emoji.")
        if not attr.alt or len(attr.alt) > 64:
            raise missing()
        out += text[pos:match.start()]
        offset, length = (len(part.encode("utf-16-le")) // 2 for part in (out, attr.alt))
        spans.append(dict(id=eid, offset=offset, length=length))
        entities.append(types.MessageEntity(type=enums.MessageEntityType.CUSTOM_EMOJI, offset=offset,
                                            length=length, custom_emoji_id=eid))
        out += attr.alt
        pos = match.end()
    out += text[pos:]
    if len(out) > 4096:
        raise HarnessError("INVALID_ARGUMENT", "Expanded text is too long.", "Shorten the message.")
    return out, spans, entities
