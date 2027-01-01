import re
from datetime import datetime, timezone

from ..core.errors import HarnessError
from ..core.views import fields_for, project
from .pages import message_page, offset_pages, search_window

# Keep the CLI and IPC-only bridge free of the Telegram runtime. Tested against the installed fork.
FILTERS = ("animation", "audio", "chat-photo", "contact", "document", "location", "mention", "phone-call",
           "photo", "photo-video", "pinned", "poll", "url", "video", "video-note", "voice-note", "voice-video-note")


_FOLD = str.maketrans({"ي": "ی", "ك": "ک", "\u200c": None})


def _key(text):
    return text.translate(_FOLD).casefold()


def _match(row, query, needle):
    # Never project offsets from a length-changing comparison onto the source.
    fields = ("text", "caption", "rich_text")
    for field in fields:
        if query in row.get(field, ""):
            return {"field": field, "kind": "literal"}
    for field in fields:
        if needle in _key(row.get(field, "")):
            return {"field": field, "kind": "normalized"}
    return None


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


async def _nearby(app, args):
    from pyrogram import raw, utils
    from ..core.views import topic
    from .threads import checked_chat, checked_id

    mid = checked_id(args["near"])
    before, after = args.get("before", 10), args.get("after", 10)
    if not all(type(n) is int and 0 <= n <= 49 for n in (before, after)) or before + after == 0:
        raise HarnessError("INVALID_ARGUMENT", "Invalid neighborhood size.", "Use 0..49 on each side; request at least one message.")
    chat = args["chat_id"]
    if not isinstance(chat, int):
        chat = (await checked_chat(app, chat)).id
    # GetHistory offsets count visible messages, not contiguous IDs. Include the anchor
    # so a missing message never silently shifts the neighborhood to a different one.
    response = await app.invoke(raw.functions.messages.GetHistory(
        peer=await app.resolve_peer(chat), offset_id=mid, offset_date=0, add_offset=-(after + 1),
        limit=before + after + 1, max_id=0, min_id=0, hash=0), sleep_threshold=0, retries=0)
    rows = await utils.parse_messages(app, response, replies=0)
    visible = {}
    for msg in rows:
        if not msg or msg.empty:
            continue
        if not msg.chat or msg.chat.id != chat:
            raise HarnessError("TARGET_MISMATCH", "Unexpected history peer.", "Verify the destination.")
        visible[msg.id] = msg
    if mid not in visible:
        raise HarnessError("NOT_FOUND", "Anchor not visible in this chat.", "Check the search result and chat; do not assume deletion.")
    tid = args.get("topic")
    if tid is not None and topic(visible[mid]) != tid:
        raise HarnessError("TOPIC_MISMATCH", "Anchor is outside this topic.", "Check the topic of the original hit.")
    newer = sorted(i for i in visible if i > mid)[:after]
    older = sorted((i for i in visible if i < mid), reverse=True)[:before]
    ids = list(reversed(newer)) + older
    items = {(chat, i): visible[i] for i in ids if tid is None or topic(visible[i]) == tid}
    return items, dict(source="local_near", anchor_id=str(mid), scanned=len(ids), scan_limit=before + after,
                       before=len(older), after=len(newer), scan_incomplete=len(ids) < before + after)


async def _global(app, query, kind, folder, count):
    # The fork discards next_rate and dereferences the tail before yielding any hits.
    from pyrogram import raw, utils
    peer = raw.types.InputPeerEmpty()
    rate = mid = 0
    while count > 0:
        response = await app.invoke(raw.functions.messages.SearchGlobal(
            q=query, filter=kind.value(), min_date=0, max_date=0, folder_id=folder,
            offset_rate=rate, offset_peer=peer, offset_id=mid, limit=min(100, count)),
            sleep_threshold=0, retries=0)
        if getattr(response, "inexact", False):
            # Signal an incomplete source even on an empty slice. This marker
            # never counts against the Telegram result window below.
            yield None
        rows = (await utils.parse_messages(app, response, replies=0))[:count]
        for msg in rows:
            yield msg
        count -= len(rows)
        if not rows or count <= 0 or isinstance(response, raw.types.messages.Messages):
            return
        last = rows[-1]
        if not last or getattr(last, "empty", False) or not getattr(last, "chat", None):
            return  # Already marked partial by the caller. No trustworthy continuation.
        rate = getattr(response, "next_rate", None)
        if rate is None:
            rate = utils.datetime_to_timestamp(last.date)
        mid, peer = last.id, await app.resolve_peer(last.chat.id)


async def search_messages(app, command, args, account):
    offset, count = search_window(command, args)
    positions = [] if offset is not None else None
    topic = args.get("topic")
    if topic is not None and topic < 1:
        raise HarnessError("INVALID_ARGUMENT", "Invalid topic.", "Provide a positive topic ID.")
    media = {"mentions": "mention", "pinned": "pinned"}.get(command, args.get("media"))
    from pyrogram.enums import MessagesFilter
    kind = MessagesFilter[media.upper().replace("-", "_")] if media else MessagesFilter.EMPTY
    query = args.get("query", "")
    needle = _key(query)
    local = args.get("local", False)
    scan = args.get("scan_limit")
    if local:
        count = 50 if scan is None else scan
        if command != "search" or not needle.strip() or type(count) is not int or not 1 <= count <= 100:
            raise HarnessError("INVALID_ARGUMENT", "Local search needs text and a bounded sample.",
                               "Use search CHAT QUERY --local --scan-limit 1..100.")
    elif scan is not None:
        raise HarnessError("INVALID_ARGUMENT", "Scan limit requires local search.", "Add --local or omit --scan-limit.")
    streams = []
    items, partial, neighborhood = {}, False, None
    if args.get("near") is not None:
        if not local or any(args.get(k) is not None for k in ("scan_limit", "from_user", "media", "since", "until")):
            raise HarnessError("INVALID_ARGUMENT", "Near requires local history only.",
                               "Use search CHAT QUERY --local --near ID [--before N] [--after N] [--topic ID].")
        items, neighborhood = await _nearby(app, args)
        partial = neighborhood["scan_incomplete"]
    elif args.get("before") is not None or args.get("after") is not None:
        raise HarnessError("INVALID_ARGUMENT", "Missing anchor.", "Use --local --near ID with --before or --after.")
    elif command == "search_global":
        scope = args.get("scope")
        if not query.strip() or scope not in ("main", "archive", "all"):
            raise HarnessError("INVALID_ARGUMENT", "Query and scope required.", "Provide text and --scope main|archive|all.")
        for folder in {"main": [0], "archive": [1], "all": [0, 1]}[scope]:
            streams.append(_global(app, query, kind, folder, count))
    else:
        dates = {field: _date(args[key]) for key, field in (("since", "min_date"), ("until", "max_date"))
                 if args.get(key) is not None}
        if len(dates) == 2 and dates["min_date"] >= dates["max_date"]:
            raise HarnessError("INVALID_DATE", "Empty or reversed date range.", "Use --since earlier than --until.")
        if local and not (dates or media or topic or args.get("from_user")):
            streams.append(app.get_chat_history(args["chat_id"], limit=count, min_id=0, max_id=0,
                                                reverse=False, is_scheduled=False))
        else:
            streams.append(offset_pages(app.search_messages, args["chat_id"], offset or 0, count,
                                        query="" if local else query, filter=kind, from_user=args.get("from_user"),
                                        message_thread_id=topic, **dates))
    owner = (await app.get_me()).id if args.get("refs") else None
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
            elif positions is not None:
                positions.append(offset + seen)
            items[key] = msg
        partial |= (offset or 0) + seen >= 1000 or (local and seen >= count)
    matches = projected = None
    if local or args.get("explain"):
        matches, projected = {}, {}
        fields = fields_for(args.get("view", "brief"), None)
        for key, msg in items.items():
            row = project(msg, fields)
            partial |= bool(row.get("rich_partial"))
            hit = _match(row, query, needle) if needle.strip() else None
            if not hit and not local:
                hit = {"kind": "telegram"}
            if hit:
                if media and hit["kind"] == "telegram":
                    hit["filter"] = media
                matches[key] = hit
                projected[key] = row
        if local:
            items = {key: items[key] for key in matches}
    if len(streams) > 1:
        items = dict(sorted(items.items(), key=lambda pair: pair[1].date, reverse=True))
    legacy = command == "search" and matches is None and owner is None and not any(args.get(k) for k in (
        "view", "media", "topic", "from_user", "since", "until"))
    data, meta = message_page(command, args, account, items, partial=partial, legacy=legacy,
                              matches=matches, owner=owner, positions=positions, projected=projected)
    if neighborhood is not None:
        meta.update(neighborhood)
    elif local:
        meta.update(source="local_window", scanned=seen, scan_limit=count, scan_incomplete=seen >= count)
    elif not legacy:
        meta["source"] = "telegram_global" if command == "search_global" else "telegram_chat"
    if command == "search_global":
        meta["scope"] = scope
    return data, meta
