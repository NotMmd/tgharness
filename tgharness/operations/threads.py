"""Keep channel posts, discussion roots and forum topic IDs distinct."""
from ..core.errors import HarnessError
from ..core.views import DETAIL, peer, present, project, sid, topic
from .context import _fetch, chat_metadata, discussion_root
from .pages import INCOMPLETE, track_position, message_page, page, raw_pages, search_window, window


def checked_id(value):
    if type(value) is not int or not 0 < value < 2**31:
        raise HarnessError("INVALID_ARGUMENT", "Invalid message or topic ID.", "Use a positive Telegram message ID.")
    return value


async def checked_chat(app, ref, *, full=False):
    chat = await chat_metadata(app, ref, full=full)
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


async def _topics(app, chat_id, query, count, detail):
    # The fork drops q and dereferences the last message even for deleted topics.
    from pyrogram import raw, types, utils
    peer = await app.resolve_peer(chat_id)
    items, partial, scanned = {}, False, 0
    date = mid = tid = expected = 0
    overlap = 0
    while len(items) < count and scanned < 1000:
        limit = min(100, 1000 - scanned, count - len(items) + overlap)
        result = await app.invoke(raw.functions.messages.GetForumTopics(
            peer=peer, q=query or None, offset_date=date, offset_id=mid, offset_topic=tid,
            limit=limit), sleep_threshold=0, retries=0)
        expected = max(expected, result.count)
        batch = result.topics[:limit]
        if not batch:
            partial |= scanned < expected
            break
        anchor = None
        messages = {m.id: m for m in result.messages if isinstance(m, (raw.types.Message, raw.types.MessageService))
                    and utils.get_peer_id(m.peer_id) == chat_id}
        if detail:
            users = {u.id: u for u in result.users}
            chats = {c.id: c for c in result.chats}
        for index, obj in enumerate(batch, 1):
            if (not isinstance(obj, raw.types.ForumTopic) or obj.id in items
                    or utils.get_peer_id(obj.peer) != chat_id):
                partial = True
                continue
            last = messages.get(obj.top_message)
            if last is None:
                partial = True
            elif detail:
                last = await types.Message._parse(app, last, users, chats, replies=0)
            items[obj.id] = (obj, last)
            if len(items) == count:
                break
            if last is not None:
                anchor = index, obj, messages[obj.top_message]
        if len(items) == count or scanned + len(batch) >= expected:
            scanned += len(batch)
            break
        # A deleted topic has no date/message anchor. Resume after the last
        # live topic, allowing space for the unusable tail on the next read.
        if anchor is None:
            if (len(batch) == limit < min(100, 1000 - scanned)
                    and all(isinstance(t, raw.types.ForumTopicDeleted) for t in batch)):
                overlap = 100  # One wider attempt at the same offset.
                continue
            partial = True
            break
        consumed, tail, last = anchor
        scanned += consumed
        overlap = len(batch) - consumed
        date = tail.date if result.order_by_create_date else last.date
        mid, tid = last.id, tail.id
    return items, partial or scanned >= 1000


def thread_id(command, args):
    if command == "thread":
        return checked_id(args.get("topic_id"))
    if command == "replies" and "ref" not in args:
        return checked_id(args.get("message_id"))


async def browse_thread(app, command, args, account):
    offset, count = (None, window(args)) if command == "topics" else search_window(command, args)
    positions = [] if offset is not None else None
    mid = thread_id(command, args)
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
        items, partial = await _topics(app, chat.id, args.get("query"), count, detail)

        def render(entry):
            obj, last = entry
            return present(topic_id=sid(obj.id), name=obj.title, unread=obj.unread_count,
                           pinned=obj.pinned, closed=obj.closed, hidden=obj.hidden,
                           last_message_id=sid(last.id) if last else None,
                           last_message=project(last, DETAIL) if detail and last else None)

        data, meta = page(command, args, account, items, render, partial=partial)
        meta["chat"] = peer(chat)
        return data, meta

    if command == "thread":
        obj = await checked_topic(app, chat.id, mid)
        root_chat, root_id = chat.id, mid
        extra = {"topic": describe_topic(obj, detail)}
    else:
        mid = source.id if source is not None else mid
        if chat.type.name == "CHANNEL":
            root = await discussion_root(app, chat, mid)
        else:
            root = source if source is not None else await _fetch(app, chat.id, mid)
        from ..core.mcp_scope import check_chat
        check_chat(root.chat.id, args.get("_allowed"))
        root_chat, root_id = root.chat.id, root.id
        extra = {"source": reference(chat.id, mid), "root": reference(root_chat, root_id)}

    from pyrogram import raw
    async for msg in raw_pages(app, raw.functions.messages.GetReplies, offset or 0, count,
                               fill_empty=True, collected=items, peer=await app.resolve_peer(root_chat),
                               msg_id=root_id, offset_id=0,
                               offset_date=0, max_id=0, min_id=0, hash=0):
        if msg is INCOMPLETE:
            partial = True
            continue
        scanned += 1
        if (not msg or msg.empty or not msg.chat or msg.chat.id != root_chat or msg.id == root_id
                or (command == "thread" and topic(msg) != mid)):
            partial = True
            continue
        key = (root_chat, msg.id)
        track_position(positions, items, key, offset, scanned)
        if key in items:
            partial = True
            continue
        items[key] = msg
    data, meta = message_page(command, args, account, items, positions=positions,
                              partial=partial or (offset or 0) + scanned >= 1000)
    return data, {**meta, **extra}
