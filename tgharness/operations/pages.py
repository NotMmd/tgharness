"""Bounded pages for results without a reliable Telegram resume token."""
import hashlib
import json
import re

from ..core.errors import HarnessError
from ..core.serialization import to_jsonable
from ..core.refs import format_ref
from ..core.views import fields_for, peer, project, sender, topic

PAGE_BYTES = 512 * 1024


def bounds(args):
    limit = args.get("limit", 20)
    if type(limit) is not int or not 1 <= limit <= 100:
        raise HarnessError("INVALID_ARGUMENT", "Invalid page size.", "Use --limit 1..100.")
    return limit


def _token(scope, keys, position, positions=None):
    if positions is not None:
        # Offset-addressable reads can recheck one overlapping boundary row.
        index = positions[position - 1]
        data = json.dumps([scope, index, keys[position - 1]], sort_keys=True).encode()
        return f"s1.{index}.{hashlib.sha256(data).hexdigest()[:24]}"
    # Re-check the prefix when a live list gets reordered between reads.
    data = json.dumps([scope, keys[:position]], sort_keys=True).encode()
    return f"p1.{position}.{hashlib.sha256(data).hexdigest()[:24]}"


def page_scope(command, args, account):
    ignored = {"cursor", "limit", "max_tokens", "tokenizer", "_skip_local_limit"}
    return [command, account, {k: v for k, v in args.items() if k not in ignored}]


def page(command, args, account, items, render, *, partial=False, positions=None):
    limit = bounds(args)
    keys = list(items)
    scope = page_scope(command, args, account)
    start = position(args) if positions is None else int(args.get("cursor") is not None)
    if start and (start >= len(keys) or args["cursor"] != _token(scope, keys, start, positions)):
        raise invalid_cursor()
    data, size, cut = [], 2, False
    for key in keys[start:start + limit]:
        row = to_jsonable(render(items[key]))
        size += len(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode()) + bool(data)
        if size > PAGE_BYTES:
            if not data:
                raise HarnessError("ITEM_TOO_LARGE", "One item exceeds the page budget.", "Use --view brief.")
            cut = True
            break
        data.append(row)
    end = start + len(data)
    more = end < len(keys)
    meta = dict(collected=len(data), collect_limit=limit, truncated=cut, partial=partial,
                has_more=True if more else (None if partial else False),
                next_cursor=_token(scope, keys, end, positions) if more else None)
    if args.get("max_tokens") is not None:
        # Private continuation state consumed by budget.fit before serialization.
        meta["_page_resume"] = (account, keys[:end], positions)
    if partial:
        meta["warning"] = "Incomplete source or scan cap reached. Do not claim completeness."
    return data, meta


def invalid_cursor():
    return HarnessError("INVALID_CURSOR", "List changed or cursor scope differs.",
                        "Restart without --cursor using the original account and filters.")


def position(args, ceiling=4000, *, kind="p1"):
    cursor = args.get("cursor")
    if cursor is None:
        return 0
    pattern = kind + r"\.([1-9][0-9]{0,3})\.[a-f0-9]{24}"
    match = re.fullmatch(pattern, cursor) if isinstance(cursor, str) else None
    if not match or int(match[1]) >= ceiling:
        raise invalid_cursor()
    return int(match[1])


def window(args):
    # Global search can merge two folders; each stream is bounded separately.
    start = position(args, 2000 if args.get("scope") == "all" else 1000)
    return min(1000, bounds(args) + start + 1)


def track_position(positions, items, key, offset, scanned):
    if positions is None:
        return
    if key not in items:
        positions.append(offset + scanned)
    elif key == next(reversed(items)) and (not offset or len(positions) > 1):
        # Resume at the last consecutive occurrence, never move an incoming anchor.
        positions[-1] = offset + scanned


def search_window(command, args):
    if args.get("topic") is not None:
        from .threads import checked_id
        checked_id(args["topic"])
    cursor = args.get("cursor")
    if (command == "search_global" or args.get("local")
            or (isinstance(cursor, str) and cursor.startswith("p1."))):
        return None, window(args)
    start = position(args, 1000, kind="s1")
    offset = max(0, start - 1)
    return offset, min(1000, start + bounds(args) + 1) - offset


# Not a message or an offset: signal uncertainty even on an empty slice.
INCOMPLETE = object()


async def raw_pages(app, request, offset, count, *, by_id=False, reverse=False, fill_empty=False,
                    collected=None, **params):
    from pyrogram import raw, utils
    global_search = request is raw.functions.messages.SearchGlobal
    anchors = set()
    # A chat-wide count cannot prove completion within a bounded ID range.
    bounded = by_id and (params["min_id"] or params["max_id"])
    expected = 0
    extra = 0
    irregular = False
    retry_size = None
    while count > 0:
        size = min(100, count + extra, 1000 - offset) if fill_empty else min(100, count)
        if reverse:
            # Anchor just above the exclusive lower ID, even for sparse histories.
            if params["min_id"] + 1 >= (params["max_id"] or 2**31):
                return
            params.update(offset_id=params["min_id"] + 1, add_offset=-size)
        elif not global_search:
            params["add_offset"] = 0 if by_id else offset
        if retry_size is not None:
            size = retry_size
        response = await app.invoke(request(limit=size, **params), retries=0, sleep_threshold=0)
        reported = getattr(response, "count", None)
        if getattr(response, "inexact", False):
            yield INCOMPLETE
        elif not bounded and type(reported) is int:
            expected = max(expected, reported)
        # SearchGlobal needs a peer, ID and rate from the same boundary.
        # Widen past a deleted tail or ask for the prefix's own rate at the
        # server cap. Inspect raw IDs before paying to parse the whole slice.
        if global_search and retry_size is None:
            batch = response.messages
            if (batch and isinstance(batch[-1], raw.types.MessageEmpty)
                    and (offset + len(batch) < expected or getattr(response, "inexact", False))):
                yield INCOMPLETE
                if len(batch) == size and size < min(100, 1000 - offset):
                    extra = 2 * size - count
                    continue
                retry_size = next((i for i in range(len(batch) - 1, 0, -1)
                                   if not isinstance(batch[i - 1], raw.types.MessageEmpty)), None)
                if retry_size:
                    continue
        retry_size = None
        rows = (await utils.parse_messages(app, response, replies=0))[:size]
        offsets = not by_id and not global_search
        if offsets and rows and all(msg.id in anchors for msg in rows):
            # A singleton lookahead may just repeat the boundary. Allow one
            # wider read if the slice reports more; stop on a stalled page.
            if not (fill_empty and size == 1 and expected > offset + 1):
                yield INCOMPLETE
                return
        advanced = 0
        for msg in reversed(rows) if reverse else rows:
            if reverse:
                if msg.id <= params["min_id"]:  # Clamped window can repeat the boundary.
                    continue
                if params["max_id"] and msg.id >= params["max_id"]:
                    return
                params["min_id"] = msg.id
            elif by_id:
                if not params["min_id"] < msg.id < (params["offset_id"] or 2**31):
                    yield INCOMPLETE
                    continue
                params["offset_id"] = msg.id
            advanced += 1
            # Thread and global collectors filter by topic/peer and deduplicate
            # before requesting the next row. Only new results fill the page.
            if collected is not None:
                before = len(collected)
            yield msg
            # Empty rows consume offset slots, not visible lookahead. Grow the
            # next request on an empty run rather than fetching one row at a time.
            skip = offsets and (msg.id in anchors or msg.id == params.get("msg_id"))
            if offsets:
                anchors.add(msg.id)
            irregular |= skip
            if collected is not None:
                skip = len(collected) == before
            if fill_empty and (skip or getattr(msg, "empty", False)):
                extra += 1
            else:
                extra = 0
                count -= 1
                if not count:
                    return
        offset += advanced
        if fill_empty and offset >= 1000:
            return
        if not advanced or isinstance(response, raw.types.messages.Messages):
            if offset < expected:
                yield INCOMPLETE
            return
        if not irregular and offset == expected and not getattr(response, "inexact", False):
            return
        if global_search:
            last = rows[-1]
            if not last or getattr(last, "empty", False) or not getattr(last, "chat", None):
                return  # Caller already marked the missing anchor partial.
            rate = getattr(response, "next_rate", None)
            if rate is None:
                rate = utils.datetime_to_timestamp(last.date)
            anchor = (last.chat.id, last.id, rate)
            if anchor in anchors:
                yield INCOMPLETE
                return
            anchors.add(anchor)
            params.update(offset_rate=rate, offset_id=last.id, offset_peer=await app.resolve_peer(last.chat.id))


async def offset_pages(method, chat, offset, count, *, fill_empty=True, **filters):
    from pyrogram import raw, utils
    from pyrogram.client import Client
    # SDK iterators drop slice metadata. Advance by actual rows, not the requested size.
    native = getattr(method, "__func__", None)
    if native in (Client.search_messages, Client.get_chat_history):
        app = method.__self__
        params = dict(peer=await app.resolve_peer(chat), offset_id=0, min_id=0, max_id=0, hash=0)
        if native is Client.search_messages:
            request = raw.functions.messages.Search
            sender = filters.get("from_user")
            params.update(q=filters["query"], filter=filters["filter"].value(),
                          from_id=await app.resolve_peer(sender) if sender else None,
                          top_msg_id=filters.get("message_thread_id"),
                          min_date=utils.datetime_to_timestamp(filters.get("min_date")) or 0,
                          max_date=utils.datetime_to_timestamp(filters.get("max_date")) or 0)
        else:  # Saved history is always newest first, without ID or date filters.
            request = raw.functions.messages.GetHistory
            params.update(offset_date=0)
        async for msg in raw_pages(app, request, offset, count, fill_empty=fill_empty, **params):
            yield msg
        return
    # The SDK repeats the initial limit on the last RPC, even for a one-row tail.
    while count > 0:
        size = min(100, count)
        end = offset + size
        async for msg in method(chat, offset=offset, limit=size, **filters):
            yield msg
            offset += 1
        if offset < end:
            break
        count -= size


def message_page(command, args, account, items, *, partial=False, legacy=False, matches=None, owner=None,
                 positions=None, projected=None):
    fields = fields_for(args.get("view", "brief"), None)

    def render(msg):
        if legacy:
            return msg
        body = projected[(msg.chat.id, msg.id)] if projected is not None else project(msg, fields)
        row = {"chat_id": str(msg.chat.id), **body}
        if owner is not None:
            row["ref"] = format_ref(owner, msg.chat.id, msg.id, topic(msg))
        if matches is not None:
            row["match"] = matches[(msg.chat.id, msg.id)]
        return row

    if owner is not None:
        account = (account, owner)
    data, meta = page(command, args, account, items, render, partial=partial, positions=positions)
    if not legacy:
        chats, senders = {}, {}
        for row in data:
            msg = items[(int(row["chat_id"]), int(row["id"]))]
            chats[row["chat_id"]] = peer(msg.chat)
            if row.get("sender_id"):
                senders[row["sender_id"]] = sender(msg)
        meta.update(chats=chats, senders=senders, view=args.get("view", "brief"))
    return data, meta
