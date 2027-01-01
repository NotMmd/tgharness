"""Message-bound emoji assets. Never fetch the sticker set or the parent attachment."""
import base64
import os
import re
from types import SimpleNamespace

from ..core.config import config
from ..core.errors import HarnessError
from ..core.refs import target
from ..core.rich import add_rich
from .media import _collision, _fetch_asset, protected, save_asset
from .threads import reference

MAX_PREVIEW = 256 * 1024
MAX_ORIGINAL = 1024 * 1024
FORMATS = {"image/webp": "webp", "image/jpeg": "jpg", "video/webm": "webm", "application/x-tgsticker": "tgs"}
MARKER = re.compile(r"\{emoji:([1-9][0-9]{0,18})\}")


def valid(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[1-9][0-9]{0,18}", value)) and int(value) < 2**63


def _emoji_id(value):
    if type(value) is int:
        return str(value) if 0 < value < 2**63 else None
    return value if valid(value) else None


def _buttons(markup):
    from ..core.buttons import layout
    for source, row, column, text, icon in layout(markup):
        eid = _emoji_id(icon)
        if eid:
            label = text[:64] if isinstance(text, str) else ""
            yield dict(id=eid, source=source, row=row, column=column, label=label)


def _bodies(msg, wire):
    from pyrogram.raw import types as raw

    # MTProto has a single entity vector; PyroTGFork splits it by media type.
    header = getattr(wire, "reply_to", None)
    quote = getattr(msg, "quote", None)
    if getattr(header, "quote_text", None) and getattr(header, "quote_entities", None):
        yield "quote", header.quote_text, header.quote_entities
    elif getattr(quote, "text", None):
        yield "quote", quote.text, getattr(quote, "entities", None)
    if isinstance(wire, raw.Message) and wire.entities:
        caption = wire.media is not None and not isinstance(wire.media, raw.MessageMediaWebPage)
        yield "caption" if caption else "text", wire.message, wire.entities
    else:
        yield "text", getattr(msg, "text", None), getattr(msg, "entities", None)
        yield "caption", getattr(msg, "caption", None), getattr(msg, "caption_entities", None)


def _spans(msg, wire):
    from pyrogram import enums, types
    from pyrogram.raw import types as raw

    for name, text, entities in _bodies(msg, wire):
        encoded = (text or "").encode("utf-16-le")
        for ent in entities or ():
            if isinstance(ent, types.MessageEntity) and ent.type != enums.MessageEntityType.CUSTOM_EMOJI:
                continue
            if isinstance(ent, raw.MessageEntityCustomEmoji):
                eid = _emoji_id(ent.document_id)
            else:
                eid = _emoji_id(getattr(ent, "custom_emoji_id", None))
            start, length = getattr(ent, "offset", None), getattr(ent, "length", None)
            if not eid or type(start) is not int or type(length) is not int:
                continue
            if start < 0 or length <= 0 or 2 * (start + length) > len(encoded):
                continue
            try:
                alt = encoded[2 * start:2 * (start + length)].decode("utf-16-le")
            except UnicodeError:
                continue
            yield dict(id=eid, source=name, offset=start, length=length, fallback=alt)


def _reactions(msg, wire):
    from pyrogram.raw import types as raw

    counts = getattr(getattr(wire, "reactions", None), "results", None)
    if counts is None:
        counts = getattr(getattr(msg, "reactions", None), "reactions", None)
    for item in counts or ():
        reaction = getattr(item, "reaction", None)
        if isinstance(reaction, raw.ReactionCustomEmoji):
            eid = _emoji_id(reaction.document_id)
        else:
            eid = _emoji_id(getattr(getattr(item, "type", None), "custom_emoji_id", None))
        if eid:
            yield dict(id=eid, source="reaction")


def occurrences(msg):
    """Select one representation per source, preserving repeated positions and IDs."""
    wire = getattr(msg, "_raw", None) or msg
    rows = list(_spans(msg, wire))
    # Use the same bounded traversal as detail. Ignore unrelated rich media documents.
    rich = []
    add_rich({}, SimpleNamespace(_raw=wire), detail=False, custom_emoji=rich)
    rows.extend(row for row in rich if valid(row["id"]))
    rows.extend(_reactions(msg, wire))
    rows.extend(_buttons(getattr(wire, "reply_markup", None) or getattr(msg, "reply_markup", None)))
    return rows


def missing():
    return HarnessError("EMOJI_NOT_FOUND", "Custom emoji not available for this selection.",
                        "Check reactions for a visible custom emoji ID. Do not substitute another file.")


async def documents(app, ids, *, allow_missing=False):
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
    if not allow_missing and found.keys() != set(ids):
        raise missing()
    return found


def _asset(doc, original, budget=MAX_PREVIEW):
    from pyrogram import types
    from pyrogram.file_id import FileId, FileType
    static = doc.mime_type == "image/webp" and doc.size <= MAX_PREVIEW
    if not original and (not static or doc.size > budget):
        thumbs = types.Thumbnail._parse(None, doc) if doc.thumbs else []
        choices = [t for t in thumbs or [] if 0 < t.file_size <= MAX_PREVIEW]
        if choices:
            # If even the smallest exceeds this allowance, the sheet can
            # still shrink another item. Callers check totals before fetching.
            thumb = max((t for t in choices if t.file_size <= budget),
                        key=lambda t: (t.width * t.height, -t.file_size),
                        default=min(choices, key=lambda t: t.file_size))
            if not static or thumb.file_size < doc.size:
                return thumb.file_id, thumb.file_size, True
        if not static:
            raise HarnessError("NO_PREVIEW", "No static thumbnail available.", "Request the original explicitly instead.")
    if doc.mime_type not in {"image/webp", "video/webm", "application/x-tgsticker"}:
        raise missing()
    return FileId(file_type=FileType.STICKER, dc_id=doc.dc_id, media_id=doc.id, access_hash=doc.access_hash,
                  file_reference=doc.file_reference).encode(), doc.size, False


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
    file_id, size, thumb = _asset(doc, original, budget)
    if not 0 < size <= min(budget, MAX_ORIGINAL if original else MAX_PREVIEW):
        raise HarnessError("SIZE_LIMIT", "Emoji exceeds the file budget.", "Check the size limit.")
    data = await _fetch_asset(app, file_id, size)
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
        info.update(name=name, path=save_asset(name, data))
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
