import re
from datetime import datetime, timezone

from ..core.errors import HarnessError
from .pages import message_page, window

# Keep the CLI and IPC-only bridge free of the Telegram runtime. Tested against the installed fork.
FILTERS = ("animation", "audio", "chat-photo", "contact", "document", "location", "mention", "phone-call",
           "photo", "photo-video", "pinned", "poll", "url", "video", "video-note", "voice-note", "voice-video-note")


def _date(value):
    try:
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            dt = datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
        else:
            dt = datetime.fromisoformat(value.removesuffix("Z") + ("+00:00" if value.endswith("Z") else ""))
        if dt.utcoffset() is None or not 0 < dt.timestamp() < 2**31:
            raise ValueError
        return dt.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise HarnessError("INVALID_DATE", "Invalid date or missing timezone.",
                           "Use YYYY-MM-DD (UTC) or 2025-01-02T03:30:00+03:30.") from None


async def search_messages(app, command, args, account):
    count = window(args)
    topic = args.get("topic")
    if topic is not None and topic < 1:
        raise HarnessError("INVALID_ARGUMENT", "Invalid topic.", "Provide a positive topic ID.")
    media = {"mentions": "mention", "pinned": "pinned"}.get(command, args.get("media"))
    from pyrogram.enums import MessagesFilter
    kind = MessagesFilter[media.upper().replace("-", "_")] if media else MessagesFilter.EMPTY
    query = args.get("query", "")
    streams = []
    if command == "search_global":
        scope = args.get("scope")
        if not query.strip() or scope not in ("main", "archive", "all"):
            raise HarnessError("INVALID_ARGUMENT", "Query and scope required.", "Provide text and --scope main|archive|all.")
        for folder in {"main": [0], "archive": [1], "all": [0, 1]}[scope]:
            streams.append(app.search_global(query, filter=kind, limit=count, chat_list=folder))
    else:
        dates = {field: _date(args[key]) for key, field in (("since", "min_date"), ("until", "max_date"))
                 if args.get(key) is not None}
        if len(dates) == 2 and dates["min_date"] >= dates["max_date"]:
            raise HarnessError("INVALID_DATE", "Empty or reversed date range.", "Use --since earlier than --until.")
        streams.append(app.search_messages(args["chat_id"], query=query, filter=kind, limit=count,
                                           from_user=args.get("from_user"), message_thread_id=topic, **dates))
    items, partial = {}, False
    for stream in streams:
        seen = 0
        async for msg in stream:
            seen += 1
            if getattr(msg, "empty", False) or not getattr(msg, "chat", None):
                partial = True
                continue
            if isinstance(args.get("chat_id"), int) and msg.chat.id != args["chat_id"]:
                raise HarnessError("TARGET_MISMATCH", "Unexpected search peer.", "Verify the destination.")
            key = (msg.chat.id, msg.id)
            if key in items:
                partial = True
            items[key] = msg
        partial |= seen == 1000
    if len(streams) > 1:
        items = dict(sorted(items.items(), key=lambda pair: pair[1].date, reverse=True))
    legacy = command == "search" and not any(args.get(k) for k in (
        "view", "media", "topic", "from_user", "since", "until"))
    data, meta = message_page(command, args, account, items, partial=partial, legacy=legacy)
    if command == "search_global":
        meta["scope"] = scope
    return data, meta
