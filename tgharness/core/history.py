"""Bounded history using PyroTGFork's exclusive min_id and max_id."""

import hashlib
import json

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


async def history_page(app, args, account):
    chat = args["chat_id"]
    limit = args.get("limit", 20)
    low, high = args.get("min_id", 0), args.get("max_id", 0)
    reverse = args.get("reverse", False)
    scheduled = args.get("is_scheduled", False)
    scope = cursor_scope(account, args)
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
    async for msg in app.get_chat_history(chat, limit=limit + 1, min_id=low, max_id=high,
                                          reverse=reverse, is_scheduled=scheduled):
        if args.get("_strict_chat") and getattr(getattr(msg, "chat", None), "id", None) != chat:
            raise HarnessError("TARGET_MISMATCH", "Unexpected history peer.", "Verify the destination.")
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
                        row["target_version"] = observed_version(msg, owner)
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
    if page_ids is not None:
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
