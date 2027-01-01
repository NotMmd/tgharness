"""Allowlisted message views. Never serialize a whole user, file or peer here."""
from datetime import datetime

from .buttons import layout, markup_for
from .errors import HarnessError
from .rich import add_rich

BRIEF = {"id", "sender_id", "date", "text", "caption", "reply_to", "topic_id", "media",
         "is_rich", "rich_text", "rich_partial", "more", "buttons_partial"}
DETAIL = BRIEF | {"buttons", "quote", "rich_message", "edited_at", "entities", "file", "link", "album_id", "reactions", "forward"}


# A distinct immutable plan, not a magic field. An explicit subset always wins.
AUTO = frozenset(DETAIL)
VIEWS = {"brief": BRIEF, "detail": DETAIL, "auto": AUTO}


def fields_for(view, fields):
    if not isinstance(view, str) or view not in VIEWS:
        raise HarnessError("INVALID_ARGUMENT", "Unsupported message view.", "Use --view auto, brief or detail.")
    allowed = VIEWS[view]
    if fields is None:
        return allowed
    chosen = {f.strip() for f in fields.split(",")}
    if not chosen <= allowed:
        raise HarnessError("INVALID_FIELDS", "Field unavailable in this view.",
                           "Choose from: " + ", ".join(sorted(allowed)))
    return chosen


def present(**values):
    return {key: val for key, val in values.items() if val is not None}


def sid(value):
    return str(value) if isinstance(value, (int, str)) else None


def timestamp(value):
    if isinstance(value, datetime) and value.utcoffset() is not None:
        return value.isoformat()
    return None


def peer(obj):
    name = getattr(obj, "title", None) or " ".join(
        v for v in (getattr(obj, "first_name", None), getattr(obj, "last_name", None)) if v)
    return present(id=sid(getattr(obj, "id", None)), name=name or None, username=getattr(obj, "username", None))


def sender(msg):
    return peer(getattr(msg, "sender_chat", None) or getattr(msg, "from_user", None))


def reply_kind(msg):
    header = getattr(getattr(msg, "_raw", None), "reply_to", None)
    if getattr(header, "reply_to_scheduled", False):
        return "scheduled"
    if getattr(msg, "external_reply", None) or getattr(header, "reply_to_peer_id", None):
        return "external"
    # The fork also sets reply_to_message_id for topic routing headers.
    if getattr(header, "forum_topic", False) and not getattr(header, "reply_to_top_id", None):
        return "topic"
    return None


def topic(msg):
    thread = getattr(msg, "message_thread_id", None)
    if getattr(msg, "is_topic_message", False):
        return thread
    if getattr(getattr(msg, "chat", None), "is_forum", False):
        return msg.id if getattr(msg, "forum_topic_created", None) else 1
    return None


def _origin(origin):
    if not origin:
        return None
    source = (getattr(origin, "sender_user", None) or getattr(origin, "sender_chat", None)
              or getattr(origin, "chat", None))
    return present(sender=peer(source) or None, name=getattr(origin, "sender_user_name", None),
                   date=timestamp(getattr(origin, "date", None)), message_id=sid(getattr(origin, "message_id", None)))


def _reaction(item):
    kind = getattr(item, "type", None)
    if getattr(kind, "type", None) == "paid":
        return {"type": "paid", "count": item.count}
    return present(emoji=getattr(kind, "emoji", None), custom_emoji_id=sid(getattr(kind, "custom_emoji_id", None)),
                   count=item.count)


def _entity(item):
    return present(type=item.type.name.lower(), offset=item.offset, length=item.length,
                   url=getattr(item, "url", None), language=getattr(item, "language", None),
                   user_id=sid(getattr(getattr(item, "user", None), "id", None)),
                   custom_emoji_id=sid(getattr(item, "custom_emoji_id", None)))


def message_quote(msg, fields):
    quote = getattr(msg, "quote", None)
    header = getattr(getattr(msg, "_raw", None), "reply_to", None)
    text = getattr(quote, "text", None) or getattr(header, "quote_text", None)
    if text:
        position = getattr(quote, "position", getattr(header, "quote_offset", None))
        manual = getattr(quote, "is_manual", getattr(header, "quote", None))
        entities = getattr(quote, "entities", None) if "entities" in fields else None
        return present(text=text, position_utf16=position, is_manual=manual,
                       entities=[_entity(e) for e in entities] if entities else None)
    return None


def _keyboard(row, msg, fields, hints):
    buttons = []
    for source, line, col, label, icon in layout(markup_for(msg)):
        if len(buttons) >= 64:
            row["buttons_partial"] = True
            break
        if not isinstance(label, str) or len(label) > 128:
            row["buttons_partial"] = True
        if icon:
            hints.add("custom_emoji")
        buttons.append(present(source=source, row=line, column=col,
                               label=label[:128] if isinstance(label, str) else None,
                               custom_emoji_id=sid(icon) if icon else None))
    if buttons:
        hints.add("buttons")
        if "buttons" in fields:
            row["buttons"] = buttons


def _hints(msg, file, entities, reactions):
    reasons = set()
    for flag, attr in (("edited", "edit_date"), ("forward", "forward_origin"), ("album", "media_group_id")):
        if getattr(msg, attr, None):
            reasons.add(flag)
    if getattr(file, "file_name", None):
        reasons.add("file")
    if reactions:
        reasons.add("reactions")
    for e in entities or ():
        kind = getattr(getattr(e, "type", None), "name", None)
        if getattr(e, "url", None) or kind == "TEXT_LINK":
            reasons.add("hidden_link")
        elif getattr(e, "custom_emoji_id", None) or kind == "CUSTOM_EMOJI":
            reasons.add("custom_emoji")
        else:
            reasons.add("entities")
    return reasons


def _adaptive(msg, file, entities, reactions):
    """Choose from the current message only. Never fetch a URL, peer, pack or asset."""
    fields = BRIEF - {"more"}
    raw = getattr(msg, "_raw", None)
    if getattr(raw, "rich_message", None) is not None:
        fields.add("rich_message")
    if markup_for(msg) is not None:
        fields.add("buttons")
    if getattr(msg, "quote", None) or getattr(getattr(raw, "reply_to", None), "quote_text", None):
        fields.update(("quote", "entities"))  # Quote entities need not occur in the body.
    for key, value in (("entities", entities), ("reactions", reactions), ("file", file),
                       ("edited_at", getattr(msg, "edit_date", None)),
                       ("album_id", getattr(msg, "media_group_id", None)),
                       ("forward", getattr(msg, "forward_origin", None))):
        if value:
            fields.add(key)
    return fields


def _label_spans(row, source):
    """Pair potentially misleading labels with destinations or IDs, in wire order."""
    data = (row.get("text" if source == "quote" else source) or "").encode("utf-16-le")
    for entity in row.get("entities", ()):
        if entity["type"] not in ("custom_emoji", "text_link"):
            continue
        entity["source"] = source
        start, size = entity["offset"], entity["length"]
        if (type(start) is int and type(size) is int and start >= 0 and size > 0
                and 2 * (start + size) <= len(data)):
            try:
                label = data[2 * start:2 * (start + size)].decode("utf-16-le")
                entity["display"] = label[:128]
                if len(label) <= 128:
                    continue
            except UnicodeDecodeError:
                pass
        entity["display_partial"] = True


def media_kind(msg):
    media = getattr(msg, "media", None)
    if media:
        return media.name.lower()
    if getattr(msg, "new_chat_photo", None) is not None:
        return "new_chat_photo"


def _file_asset(media):
    # PyroTGFork exposes photo metadata on the largest available size.
    sizes = getattr(media, "sizes", None)
    if sizes is None:
        return media
    return sizes[-1] if sizes else None


def project(msg, fields):
    kind = media_kind(msg)
    row = present(id=sid(msg.id), text=getattr(msg, "text", None), caption=getattr(msg, "caption", None), media=kind)
    if "sender_id" in fields:
        source = getattr(msg, "sender_chat", None) or getattr(msg, "from_user", None)
        row["sender_id"] = sid(getattr(source, "id", None))
    if "date" in fields:
        row["date"] = timestamp(getattr(msg, "date", None))
    if "reply_to" in fields and not reply_kind(msg):
        row["reply_to"] = sid(getattr(msg, "reply_to_message_id", None))
    if "topic_id" in fields:
        row["topic_id"] = sid(topic(msg))
    file = _file_asset(getattr(msg, kind, None)) if kind and ("more" in fields or "file" in fields) else None
    entities = reactions = None
    if "entities" in fields or "more" in fields:
        entities = getattr(msg, "entities", None) or getattr(msg, "caption_entities", None)
    if "reactions" in fields or "more" in fields:
        reactions = getattr(getattr(msg, "reactions", None), "reactions", None)
    adaptive = fields is AUTO
    if adaptive:
        fields = _adaptive(msg, file, entities, reactions)
    scan = "more" in fields and not DETAIL <= fields
    hints = _hints(msg, file, entities, reactions) if scan else set()
    if fields & {"text", "rich_message", "rich_text", "is_rich", "rich_partial", "more"}:
        add_rich(row, msg, detail="rich_message" in fields, hints=hints)
    if fields & {"buttons", "buttons_partial", "more"}:
        _keyboard(row, msg, fields, hints)
    if scan or "quote" in fields:
        quote = message_quote(msg, fields)
        if quote:
            hints.add("quote")
            if adaptive and quote.get("entities"):
                _label_spans(quote, "quote")
            row["quote"] = quote
    if scan and hints:
        row["more"] = sorted(hints)
    if "file" in fields and file is not None:
        # The fork invents a new filename on each parse of an animated group photo.
        name = None if kind == "new_chat_photo" else getattr(file, "file_name", None)
        row["file"] = present(name=name, size=getattr(file, "file_size", None),
                              mime_type=getattr(file, "mime_type", None)) or None
    if "edited_at" in fields:
        row["edited_at"] = timestamp(getattr(msg, "edit_date", None))
    if "album_id" in fields:
        row["album_id"] = sid(getattr(msg, "media_group_id", None))
    if "link" in fields:
        row["link"] = getattr(msg, "link", None)
    if "forward" in fields:
        row["forward"] = _origin(getattr(msg, "forward_origin", None))
    if "entities" in fields and entities:
        row["entities"] = [_entity(e) for e in entities]
    if "reactions" in fields and reactions:
        row["reactions"] = [_reaction(r) for r in reactions]
    if adaptive and entities:
        _label_spans(row, "text" if getattr(msg, "entities", None) else "caption")
    return {k: v for k, v in row.items() if k in fields and v is not None}


def menu_digest(msg, row):
    from .checkpoints import digest
    raw = getattr(getattr(msg, "_raw", None), "reply_markup", None)
    if raw is not None and callable(getattr(raw, "write", None)):
        return digest(raw.write().hex())
    return digest(row["buttons"]) if row.get("buttons") else None


def target_version(owner, chat, mid, context):
    """A consistency check, not authority to address this peer or write to it."""
    from .checkpoints import digest
    if (type(owner) is not int or not 0 < owner < 2**63 or type(chat) is not int or not 0 < abs(chat) < 2**63
            or type(mid) is not int or not 0 < mid < 2**31):
        raise HarnessError("TARGET_MISMATCH", "Cannot bind the target.", "Verify the account and message.")
    return digest("observed-v1", owner, chat, mid, context)


def observed_version(msg, owner, *, fields=None, row=None):
    # AUTO compares equal to DETAIL but omits fields and labels spans.
    context = review_context(msg, detail=row if fields is DETAIL else None)
    return target_version(owner, msg.chat.id, msg.id, context)


def content_identity(msg, media):
    """Compare structured content without returning personal data or volatile handles."""
    from .checkpoints import digest
    raw = getattr(msg, "_raw", None)
    obj = getattr(raw, "media", None)
    uid = getattr(_file_asset(media), "file_unique_id", None)
    if obj is not None and not uid:
        from pyrogram.raw import types as r
        if isinstance(obj, r.MessageMediaPhoto) and getattr(obj.photo, "id", None):
            # Match the fork's existing photo UID even for PhotoSizeEmpty.
            from pyrogram.file_id import FileUniqueId, FileUniqueType
            uid = FileUniqueId(file_unique_type=FileUniqueType.DOCUMENT, media_id=obj.photo.id).encode()
        elif isinstance(obj, r.MessageMediaPoll):
            poll = obj.poll
            uid = digest(poll.id, poll.question.text, [a.text.text for a in poll.answers], poll.closed)
        elif isinstance(obj, (r.MessageMediaGeo, r.MessageMediaGeoLive, r.MessageMediaVenue)):
            uid = digest(getattr(obj.geo, "lat", None), getattr(obj.geo, "long", None),
                         getattr(obj, "title", None), getattr(obj, "address", None))
        elif isinstance(obj, r.MessageMediaContact):
            uid = digest(obj.user_id, obj.first_name, obj.last_name, obj.phone_number, obj.vcard)
    spoiler = bool(getattr(msg, "has_media_spoiler", False))
    above = bool(getattr(msg, "show_caption_above_media", False))
    if spoiler or above:
        uid = digest(uid, spoiler, above)
    kind = reply_kind(msg)
    if kind:
        header = getattr(raw, "reply_to", None)
        peer = getattr(header, "reply_to_peer_id", None)
        from pyrogram import utils
        return digest(uid, kind, getattr(header, "reply_to_msg_id", None), utils.get_peer_id(peer) if peer else None)
    return uid


def review_context(msg, *, detail=None):
    """Pin the observed target, not expiring handles, peer names or reaction counts."""
    from .checkpoints import digest
    row = detail if detail is not None else project(msg, DETAIL)
    if row.get("buttons_partial") or row.get("rich_partial"):
        raise HarnessError("UNSUPPORTED_MESSAGE", "The target is only partially visible.",
                           "Stop and review the original message in Telegram.")
    media = getattr(msg, row.get("media", ""), None)
    keys = ("sender_id", "edited_at", "text", "caption", "entities", "rich_message", "media",
            "file", "album_id", "reply_to", "quote", "topic_id")
    # A different set of available photo sizes is not a different photograph.
    if row.get("media") == "photo" and getattr(media, "sizes", None) is not None:
        row = dict(row, file=None)
    return digest("target-v1", *(row.get(k) for k in keys), content_identity(msg, media),
                  menu_digest(msg, row))
