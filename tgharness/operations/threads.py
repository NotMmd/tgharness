"""Keep channel posts, discussion roots and forum topic IDs distinct."""
from ..core.errors import HarnessError
from ..core.views import DETAIL, peer, present, project, sid, topic
from .context import _fetch
from .pages import message_page, page, window


def checked_id(value):
    if type(value) is not int or not 0 < value < 2**31:
        raise HarnessError("INVALID_ARGUMENT", "Invalid message or topic ID.", "Use a positive Telegram message ID.")
    return value


async def checked_chat(app, ref):
    chat = await app.get_chat(ref, force_full=False)
    if not chat or not chat.id or (isinstance(ref, int) and chat.id != ref):
        raise HarnessError("TARGET_MISMATCH", "Unexpected chat.", "Verify the chat and account.")
    return chat


def reference(chat_id, mid):
    return {"chat_id": str(chat_id), "message_id": str(mid)}


async def probe_message(app, command, args, account):
    mid = checked_id(args["message_id"])
    chat = await checked_chat(app, args["chat_id"])
    info = reference(chat.id, mid)
    try:
        msg = await _fetch(app, chat.id, mid)
    except HarnessError as exc:
        if exc.code != "NOT_FOUND":
            raise
        return dict(info, status="unavailable", exists=None, empty=True), {}
    return dict(info, status="visible", exists=True, empty=False, **present(topic_id=sid(topic(msg)))), {}


async def checked_topic(app, chat_id, mid):
    obj = await app.get_forum_topic(chat_id, mid)
    if not obj or obj.is_deleted or obj.message_thread_id != mid:
        raise HarnessError("TOPIC_UNAVAILABLE", "Cannot verify this topic.", "Check topics in this chat.")
    return obj


def describe_topic(item, detail):
    last = item.last_message
    return present(topic_id=sid(item.message_thread_id), name=item.name, unread=item.unread_count,
                   pinned=item.is_pinned, closed=item.is_closed, hidden=item.is_hidden,
                   last_message_id=sid(last.id) if last else None,
                   last_message=project(last, DETAIL) if detail and last else None)


async def browse_thread(app, command, args, account):
    count = window(args)
    source = None
    if command == "replies" and "ref" in args:
        from ..core.refs import target
        chat, source, _ = await target(app, args)
    else:
        chat = await checked_chat(app, args["chat_id"])
    detail = args.get("view") == "detail"
    if command in ("topics", "thread") and not chat.is_forum:
        raise HarnessError("NOT_FORUM", "This chat is not a forum.", "Use replies for a message or channel post.")
    items, partial, scanned = {}, False, 0
    if command == "topics":
        async for obj in app.get_forum_topics(chat.id, query=args.get("query", ""), limit=count):
            scanned += 1
            if not obj or obj.is_deleted or obj.message_thread_id in items:
                partial = True
                continue
            items[obj.message_thread_id] = obj
        data, meta = page(command, args, account, items, lambda t: describe_topic(t, detail),
                          partial=partial or scanned >= 1000)
        meta["chat"] = peer(chat)
        return data, meta

    if command == "thread":
        mid = checked_id(args["topic_id"])
        obj = await checked_topic(app, chat.id, mid)
        root_chat, root_id = chat.id, mid
        extra = {"topic": describe_topic(obj, detail)}
    else:
        mid = source.id if source is not None else checked_id(args["message_id"])
        if chat.type.name == "CHANNEL":
            root = await app.get_discussion_message(chat.id, mid)
            if not root or root.empty or not root.chat or root.chat.id == chat.id:
                raise HarnessError("NO_DISCUSSION", "No linked discussion is visible.", "Check access to the group.")
        else:
            root = source if source is not None else await _fetch(app, chat.id, mid)
        from ..core.mcp_scope import check_chat
        check_chat(root.chat.id, args.get("_allowed"))
        root_chat, root_id = root.chat.id, root.id
        extra = {"source": reference(chat.id, mid), "root": reference(root_chat, root_id)}

    async for msg in app.get_discussion_replies(root_chat, root_id, limit=count):
        scanned += 1
        if (not msg or msg.empty or not msg.chat or msg.chat.id != root_chat or msg.id == root_id
                or (command == "thread" and topic(msg) != mid) or (root_chat, msg.id) in items):
            partial = True
            continue
        items[root_chat, msg.id] = msg
    data, meta = message_page(command, args, account, items, partial=partial or scanned >= 1000)
    return data, {**meta, **extra}
