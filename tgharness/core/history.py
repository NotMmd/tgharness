"""Bounded history using PyroTGFork's exclusive min_id and max_id."""

import hashlib
import json
import re

from .errors import HarnessError
from .views import fields_for, peer, project, sender, topic
from .refs import SEARCH_OPS, format_ref


def _cursor(scope, last_id):
    # Scope prevents accidental reuse, not an authorization credential.
    key = hashlib.sha256(json.dumps([scope, last_id]).encode()).hexdigest()[:24]
    return f"h1.{last_id}.{key}"


def token_options(command, args):
    if command == "mcp_read":
        command, args = args.get("op"), args.get("inputs", {})
    if command != "history" and command not in SEARCH_OPS:
        return None
    if args.get("max_tokens") is not None or args.get("tokenizer") is not None:
        return args
    return None


def cursor_scope(account, args):
    return (account, args["chat_id"], args.get("min_id", 0), args.get("max_id", 0),
            args.get("reverse", False), args.get("is_scheduled", False))


def invalid_cursor():
    return HarnessError("INVALID_CURSOR", "History cursor does not match this request.",
                       "Reuse the original account, chat and filters or omit --cursor.")


async def _scope(app, account, args, owner, chat):
    # Bind both ends without a get_me RPC for ordinary file-backed sessions.
    if owner is None:
        storage = getattr(app, "storage", None)
        owner = await storage.user_id() if storage is not None else (await app.get_me()).id
    if isinstance(chat, str):
        from ..operations.folders import peer_id
        chat = int(peer_id(await app.resolve_peer(chat), owner))
    if type(owner) is not int or owner <= 0 or type(chat) is not int or not chat:
        raise invalid_cursor()
    return (*cursor_scope(account, args), owner, chat)


async def _forward(app, chat, count, low, high):
    from pyrogram.methods.messages.get_chat_history import get_chunk
    # Position just *above* the exclusive lower ID, not on the anchor itself.
    # Move min_id too: a short last page may overlap when Telegram clamps the offset.
    while count and low < 2**31 - 1:
        size = min(count, 100)
        rows = await get_chunk(client=app, chat_id=chat, limit=size, min_id=low, max_id=high,
                               offset_id=low + 1, offset=-size, reverse=True)
        if not rows:
            return
        advanced = False
        for msg in rows:
            if msg.id <= low:
                continue
            if high and msg.id >= high:
                return
            yield msg
            advanced = True
            low = msg.id
            count -= 1
            if not count:
                return
        # A short window may be a server-side cap, not the end of history.
        if not advanced or (high and low + 1 >= high):
            return


async def _messages(app, chat, count, low, high, reverse, scheduled):
    if reverse and not scheduled:
        from pyrogram.client import Client
        if getattr(app.get_chat_history, "__func__", None) is Client.get_chat_history:
            async for msg in _forward(app, chat, count, low, high):
                yield msg
            return
    # The fork repeats the first RPC's limit on every page. Split off the
    # short final page, not scheduled history (one unpaged Telegram RPC).
    tail = count % 100 if count > 100 and not scheduled else 0
    seen = 0
    peer = chat
    async for msg in app.get_chat_history(chat, limit=count - tail, min_id=low, max_id=high,
                                          reverse=reverse, is_scheduled=scheduled):
        yield msg
        seen += 1
        if tail and isinstance(peer, str) and getattr(msg, "chat", None):
            peer = msg.chat.id
    if tail and seen == count - tail:
        if reverse:
            low = msg.id
            # The reverse offset may include the excluded boundary itself.
            tail = max(2, tail)
        else:
            high = msg.id
        async for msg in app.get_chat_history(peer, limit=tail, min_id=low, max_id=high,
                                              reverse=reverse, is_scheduled=False):
            yield msg


async def history_window(app, chat, count, low=0, high=0, reverse=False, scheduled=False):
    from pyrogram import raw
    from pyrogram.client import Client
    from ..operations.pages import raw_pages
    if not reverse and not scheduled and getattr(app.get_chat_history, "__func__", None) is Client.get_chat_history:
        stream = raw_pages(app, raw.functions.messages.GetHistory, 0, count, by_id=True,
                           peer=await app.resolve_peer(chat), offset_id=high, offset_date=0,
                           min_id=low, max_id=high, hash=0)
    else:
        stream = _messages(app, chat, count, low, high, reverse, scheduled)
    async for msg in stream:
        yield msg


async def history_page(app, args, account):
    chat = args["chat_id"]
    limit = args.get("limit", 20)
    low, high = args.get("min_id", 0), args.get("max_id", 0)
    reverse = args.get("reverse", False)
    scheduled = args.get("is_scheduled", False)
    cursor = args.get("cursor")
    if cursor is not None:
        match = re.fullmatch(r"h1\.([1-9][0-9]{0,9})\.[a-f0-9]{24}", cursor) if isinstance(cursor, str) else None
        if scheduled or not match or int(match[1]) >= 2**31:
            raise invalid_cursor()
        last = int(match[1])
        if reverse:
            low = last
        else:
            high = last
    if limit <= 0 or limit > 1000:
        raise HarnessError("INVALID_ARGUMENT", "History limit must be 1 to 1000.", "Use --limit 20 and paginate.")
    view = args.get("view")
    budget = args.get("max_bytes")
    if not view and (args.get("fields") is not None or budget is not None):
        raise HarnessError("INVALID_ARGUMENT", "Projection options need a view.", "Set --view brief before history.")
    fields = fields_for(view, args.get("fields")) if view else None
    if budget is None:
        budget = 256 * 1024
    if not 2 <= budget <= 1024 * 1024:
        raise HarnessError("INVALID_ARGUMENT", "Invalid data budget.", "Use --max-bytes 262144.")
    owner = None
    if args.get("with_version") and args.get("fields") is not None:
        raise HarnessError("INVALID_ARGUMENT", "Message versions require a full view.", "Omit --fields.")
    if args.get("refs") or args.get("with_version"):
        if scheduled or not view:
            raise HarnessError("INVALID_ARGUMENT", "References require projected, non-scheduled history.",
                               "Use --view brief and omit --scheduled.")
        owner = (await app.get_me()).id
    scope = None
    if cursor is not None:
        scope = await _scope(app, account, args, owner, chat)
        if cursor != _cursor(scope, last):
            raise invalid_cursor()
        chat = scope[-1]  # Read the verified numeric peer, not a mutable username.
    resolved = chat if cursor is not None or args.get("_strict_chat") else None
    rows, senders = [], {}
    page_ids = [] if args.get("max_tokens") is not None else None
    used, last_id = 2, None  # array delimiters
    meta = {"collect_limit": limit, "truncated": False, "has_more": False, "next_cursor": None}
    if scheduled:
        meta["id_kind"] = "scheduled_id"
    if view:
        meta["view"] = view
        omitted = sorted({"text", "caption", "rich_text"} - fields)
        if omitted:
            meta["omitted_body"] = omitted
        meta["chat"] = {"id" if isinstance(chat, int) else "reference": str(chat)}
    from ..operations.pages import INCOMPLETE
    skipped = 0
    async for msg in history_window(app, chat, limit + 1, low, high, reverse, scheduled):
        if msg is INCOMPLETE:
            meta.update(partial=True, has_more=None, warning="Incomplete history. Do not claim completeness.")
            continue
        peer_id = getattr(getattr(msg, "chat", None), "id", None)
        empty = getattr(msg, "empty", False)
        if not empty or peer_id is not None:
            if resolved is None:
                resolved = peer_id
            if peer_id is None or peer_id != resolved or (empty and isinstance(chat, int) and peer_id != chat):
                raise HarnessError("TARGET_MISMATCH", "Unexpected history peer.", "Verify the destination.")
        if empty:
            # MessageEmpty may have no peer. Count its slot, not a visible row;
            # even an entirely empty page must advance within the requested range.
            mid = msg.id
            if (type(mid) is not int or not low < mid < (high or 2**31) or
                    (last_id is not None and (mid <= last_id if reverse else mid >= last_id))):
                raise HarnessError("HISTORY_GAP", "Cannot resume past an empty message.", "Check the chat.")
            skipped += 1
            last_id = mid
            continue
        if len(rows) == limit:
            meta["has_more"] = True
            break
        if fields is not None:
            row = project(msg, fields)
            if owner is not None or args.get("with_version"):
                if (isinstance(chat, int) and msg.chat.id != chat) or (rows and str(msg.chat.id) != meta["chat"]["id"]):
                    raise HarnessError("TARGET_MISMATCH", "Unexpected history peer.", "Verify the destination.")
                if args.get("refs"):
                    row["ref"] = format_ref(owner, msg.chat.id, msg.id, topic(msg))
                if args.get("with_version"):
                    from .views import observed_version
                    try:
                        row["target_version"] = observed_version(msg, owner, fields=fields, row=row)
                    except HarnessError as exc:
                        if exc.code != "UNSUPPORTED_MESSAGE":
                            raise
                        row["version_unavailable"] = exc.code
            used += len(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode()) + bool(rows)
            if used > budget:
                if not rows:
                    raise HarnessError("ITEM_TOO_LARGE", "The first item exceeds the data budget.",
                                       "Increase --max-bytes or select fewer --fields.")
                meta.update(truncated=True, has_more=True, warning="Data byte budget reached.")
                break
            if not rows and getattr(msg, "chat", None):
                meta["chat"] = peer(msg.chat)
            if "sender_id" in row:
                senders[row["sender_id"]] = sender(msg)
        else:
            row = msg
        rows.append(row)
        last_id = msg.id
        if page_ids is not None:
            page_ids.append(last_id)
    if skipped:
        meta["partial"] = True
        if len(rows) + skipped > limit:
            meta["has_more"] = True
    if scope is None and not scheduled and (meta["has_more"] or (page_ids and len(rows) > 1)):
        scope = await _scope(app, account, args, owner, resolved if resolved is not None else chat)
    if page_ids is not None:
        meta["_page_scope"] = scope
        # Even a text-only projection needs the last retained Telegram ID for paging.
        meta["_page_ids"] = page_ids
    if senders:
        meta["senders"] = senders
    meta["collected"] = len(rows)
    if meta["has_more"]:
        if scheduled:
            meta["warning"] = "Scheduled history cannot resume; increase the limit or budget."
        else:
            meta["next_cursor"] = _cursor(scope, last_id)
    return rows, meta
