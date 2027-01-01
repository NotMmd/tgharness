"""Narrow daemon adapter for MCP. No SDK imports or direct client creation."""
from .errors import HarnessError


# Deliberate allowlist, independent of CLI visibility and future registrations.
READS = ("identity", "dialogs", "inbox", "unread", "chat", "resolve", "inspect", "context", "history", "messages",
         "search", "search_global", "mentions", "pinned", "topics", "thread", "replies",
         "folders", "saved", "draft", "poll_results", "reactions", "media_info", "album", "probe_message", "profile", "permissions", "members")


# Explicit opt-in lists: future tools enter full, never a narrower profile by accident.
MINIMAL = frozenset({"resolve", "inspect", "context", "history"})
READER = MINIMAL | {"capabilities", "identity", "dialogs", "search", "search_global", "topics", "thread", "replies",
                    "pinned", "reactions", "media_info", "album", "batch"}
ASSISTANT = READER | {"limits", "inbox", "mentions", "changes", "saved", "draft", "wait", "watch",
                       "emoji_pack", "emoji_art", "emoji_note", "emoji_save",
                       "download", "emoji", "media_preview", "send", "react", "save_draft", "receipt"}
PROFILES = {"minimal": MINIMAL, "reader": READER, "assistant": ASSISTANT, "full": None}


def denied():
    return HarnessError("ACCESS_DENIED", "Account or chat outside this grant.",
                        "Use tg_accounts to check scope. Ask the operator before expanding access.")


def check_chat(chat_id, allowed):
    if allowed is not None and "*" not in allowed and str(chat_id) not in allowed:
        raise denied()


async def scoped_read(app, request, account):
    from ..operations.context import message_context, resolve

    op = request["op"]
    args, allowed = request["inputs"], request["allowed"]
    if not allowed or (op not in READS and op != "capabilities"):
        raise denied()
    if op == "reactions" and "recall_pack" in args:
        from ..operations.emoji_pack import normalize
        if normalize(args["recall_pack"]) != request.get("recall_grant"):
            raise denied()
    if op == "capabilities" and type(args.get("chat_id")) is not int:
        raise denied()
    if op == "resolve":
        target, _ = await resolve(app, args["link"], allowed=allowed)
        return target, {}
    if op == "context":
        return await message_context(app, **args, allowed=allowed)
    if op == "identity":
        from .doctor import live_identity
        return await live_identity(app), {}
    from .operations import OPERATIONS
    from .views import peer
    from ..operations.threads import checked_chat
    from ..operations.pages import message_page

    if op == "saved":
        if "self" not in allowed:
            raise denied()
        return await OPERATIONS[op].handler(app, op, args, account)
    if "ref" in args and op in {"inspect", "reactions", "media_info", "album", "replies"}:
        return await OPERATIONS[op].handler(app, op, dict(args, _allowed=allowed), account)
    if op in ("search_global", "folders") and "*" not in allowed:
        raise denied()
    if op not in {"dialogs", "inbox", "unread", "search_global", "folders"}:
        chat = args["chat_id"]
        check_chat(chat, allowed)
        if op == "chat":
            obj = await checked_chat(app, chat)
            check_chat(obj.id, allowed)
            return dict(peer(obj), type=obj.type.name.lower(), is_forum=bool(obj.is_forum)), {}
        if isinstance(chat, str):  # CLI batch @username under the operator scope
            if op in {"profile", "inspect", "media_info"}:
                # These handlers bind and check the resolved peer before further reads.
                return await OPERATIONS[op].handler(app, op, dict(args, _allowed=allowed), account)
            chat = (await checked_chat(app, chat)).id
            check_chat(chat, allowed)
            args = dict(args, chat_id=chat)
        if op == "messages":
            ids = args["message_ids"]
            rows = await app.get_messages(chat, message_ids=ids, replies=0)
            found = {msg.id: msg for msg in rows if msg and not msg.empty and msg.chat and msg.chat.id == chat}
            items = {(chat, mid): found[mid] for mid in ids if mid in found}
            missing = [str(mid) for mid in ids if mid not in found]
            data, meta = message_page(op, dict(args, limit=len(ids)), account, items, partial=bool(missing))
            if meta.get("truncated"):
                raise HarnessError("ITEM_TOO_LARGE", "Messages exceed the budget.", "Request fewer IDs.")
            return data, {**meta, "unavailable": missing}
    if op == "history":
        from .history import history_page
        return await history_page(app, dict(args, _strict_chat=True), account)
    if op in {"dialogs", "inbox", "unread", "replies"} and "*" not in allowed:
        args = dict(args, _allowed=allowed)
    return await OPERATIONS[op].handler(app, op, args, account)
