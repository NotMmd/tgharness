"""Allowlisted message views. Never serialize a whole user, file or peer here."""
from datetime import datetime

from .errors import HarnessError
from .rich import add_rich

BRIEF = {"id", "sender_id", "date", "text", "caption", "reply_to", "topic_id", "media",
         "is_rich", "rich_text", "rich_partial"}
DETAIL = BRIEF | {"rich_message", "edited_at", "entities", "file", "link", "album_id", "reactions", "forward"}


def fields_for(view, fields):
    if view not in ("brief", "detail"):
        raise HarnessError("INVALID_ARGUMENT", "Unsupported message view.", "Use --view brief or --view detail.")
    allowed = BRIEF if view == "brief" else DETAIL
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


def project(msg, fields):
    media = getattr(msg, "media", None)
    kind = media.name.lower() if media else None
    row = present(id=sid(msg.id), sender_id=sender(msg).get("id"), date=timestamp(getattr(msg, "date", None)),
                  text=getattr(msg, "text", None), caption=getattr(msg, "caption", None), media=kind,
                  reply_to=sid(getattr(msg, "reply_to_message_id", None)), topic_id=sid(topic(msg)))
    if fields & {"text", "rich_message", "rich_text", "is_rich", "rich_partial"}:
        add_rich(row, msg, detail="rich_message" in fields)
    if fields - BRIEF:
        file = getattr(msg, kind, None) if kind else None
        info = present(name=getattr(file, "file_name", None), size=getattr(file, "file_size", None),
                       mime_type=getattr(file, "mime_type", None))
        entities = getattr(msg, "entities", None) or getattr(msg, "caption_entities", None)
        reactions = getattr(getattr(msg, "reactions", None), "reactions", None)
        row.update(present(edited_at=timestamp(getattr(msg, "edit_date", None)), file=info or None,
                           album_id=sid(getattr(msg, "media_group_id", None)), link=getattr(msg, "link", None),
                           forward=_origin(getattr(msg, "forward_origin", None)),
                           entities=[_entity(e) for e in entities] if entities else None,
                           reactions=[_reaction(r) for r in reactions] if reactions else None))
    return {k: v for k, v in row.items() if k in fields}
