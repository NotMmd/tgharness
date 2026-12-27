"""Bounded history using PyroTGFork's exclusive min_id and max_id."""

import hashlib
import json

from .errors import HarnessError


def _cursor(scope, last_id):
    # Scope prevents accidental reuse, not an authorization credential.
    key = hashlib.sha256(json.dumps([scope, last_id]).encode()).hexdigest()[:24]
    return f"h1.{last_id}.{key}"


async def history_page(app, args, account):
    chat = args["chat_id"]
    limit = args.get("limit", 20)
    low, high = args.get("min_id", 0), args.get("max_id", 0)
    reverse = args.get("reverse", False)
    scheduled = args.get("is_scheduled", False)
    scope = (account, chat, low, high, reverse, scheduled)
    cursor = args.get("cursor")
    if cursor is not None:
        parts = cursor.split(".") if isinstance(cursor, str) else []
        last = int(parts[1]) if len(parts) == 3 and len(parts[1]) <= 10 and parts[1].isdecimal() else 0
        if scheduled or not 0 < last < 2**31 or cursor != _cursor(scope, last):
            raise HarnessError("INVALID_CURSOR", "History cursor does not match this request.",
                               "Reuse the original account, chat and filters or omit --cursor.")
        if reverse:
            low = last
        else:
            high = last
    if limit <= 0 or limit > 1000:
        raise HarnessError("INVALID_ARGUMENT", "History limit must be 1 to 1000.", "Use --limit 20 and paginate.")
    rows = []
    async for msg in app.get_chat_history(chat, limit=limit + 1, min_id=low, max_id=high,
                                          reverse=reverse, is_scheduled=scheduled):
        if len(rows) == limit:
            break
        rows.append(msg)
    else:
        return rows, _meta(rows, limit, False, scheduled, scope)
    return rows, _meta(rows, limit, True, scheduled, scope)


def _meta(rows, limit, more, scheduled, scope):
    # GetScheduledHistory has no offset support.
    cursor = _cursor(scope, rows[-1].id) if more and not scheduled else None
    return {"collected": len(rows), "collect_limit": limit, "truncated": False,
            "has_more": more, "next_cursor": cursor}
