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


def search_window(command, args):
    cursor = args.get("cursor")
    if (command == "search_global" or args.get("local")
            or (isinstance(cursor, str) and cursor.startswith("p1."))):
        return None, window(args)
    start = position(args, 1000, kind="s1")
    offset = max(0, start - 1)
    return offset, min(1000, start + bounds(args) + 1) - offset


async def offset_pages(method, chat, offset, count, **filters):
    from pyrogram.client import Client
    if getattr(method, "__func__", None) is Client.get_chat_history:
        # The fork combines a moving offset_id with the original add_offset
        # after short replies. Advance only the absolute offset instead.
        from pyrogram.methods.messages.get_chat_history import get_chunk
        while count > 0:
            rows = await get_chunk(client=method.__self__, chat_id=chat, offset=offset,
                                   limit=min(100, count), **filters)
            if not rows:
                return
            for msg in rows:
                yield msg
            offset += len(rows)
            count -= len(rows)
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
