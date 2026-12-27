"""Bounded pages for results without a reliable Telegram resume token."""
import hashlib
import json

from ..core.errors import HarnessError
from ..core.serialization import to_jsonable
from ..core.views import fields_for, peer, project, sender

PAGE_BYTES = 512 * 1024


def bounds(args):
    limit = args.get("limit", 20)
    if type(limit) is not int or not 1 <= limit <= 100:
        raise HarnessError("INVALID_ARGUMENT", "Invalid page size.", "Use --limit 1..100.")
    return limit


def _token(scope, keys, position):
    # Re-check the prefix when a live list gets reordered between reads.
    data = json.dumps([scope, keys[:position]], sort_keys=True).encode()
    return f"p1.{position}.{hashlib.sha256(data).hexdigest()[:24]}"


def page(command, args, account, items, render, *, partial=False):
    limit = bounds(args)
    keys = list(items)
    scope = [command, account, {k: v for k, v in args.items() if k not in ("cursor", "limit")}]
    cursor = args.get("cursor")
    start = 0
    if cursor is not None:
        parts = cursor.split(".") if isinstance(cursor, str) else []
        if len(parts) == 3 and len(parts[1]) <= 6 and parts[1].isdecimal():
            start = int(parts[1])
        if not 0 < start < len(keys) or cursor != _token(scope, keys, start):
            raise HarnessError("INVALID_CURSOR", "List changed or cursor scope differs.",
                               "Restart without --cursor using the original account and filters.")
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
                next_cursor=_token(scope, keys, end) if more else None)
    if partial:
        meta["warning"] = "Incomplete source or scan cap reached. Do not claim completeness."
    return data, meta


def window(args):
    # Use a single lookahead for a short first page. Bound even untrusted cursors.
    cursor = str(args.get("cursor") or "").split(".")
    offset = int(cursor[1]) if len(cursor) == 3 and len(cursor[1]) <= 4 and cursor[1].isdecimal() else 0
    return min(1000, bounds(args) + offset + 1)


def message_page(command, args, account, items, *, partial=False, legacy=False):
    fields = fields_for(args.get("view", "brief"), None)

    def render(msg):
        return msg if legacy else {"chat_id": str(msg.chat.id), **project(msg, fields)}

    data, meta = page(command, args, account, items, render, partial=partial)
    if not legacy:
        chats, senders = {}, {}
        for row in data:
            msg = items[(int(row["chat_id"]), int(row["id"]))]
            chats[row["chat_id"]] = peer(msg.chat)
            if row.get("sender_id"):
                senders[row["sender_id"]] = sender(msg)
        meta.update(chats=chats, senders=senders, view=args.get("view", "brief"))
    return data, meta
