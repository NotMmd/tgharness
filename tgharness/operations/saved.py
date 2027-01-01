"""Account-local Saved Messages. 'me' is fixed by the session, never by a caller."""
from ..core.errors import HarnessError
from ..core.refs import parse_ref
from .pages import INCOMPLETE, message_page, offset_pages, search_window
from .threads import checked_id


def mismatch():
    return HarnessError("TARGET_MISMATCH", "Cannot verify Saved Messages for this account.",
                        "Check the signed-in user and the saved message address.")


async def identity(app):
    from pyrogram.raw.types import InputPeerSelf
    user = await app.get_me()
    uid = getattr(user, "id", None)
    if (type(uid) is not int or not 0 < uid < 2**63 or getattr(user, "is_bot", False)
            or not isinstance(await app.resolve_peer("me"), InputPeerSelf)):
        raise mismatch()
    return uid


def check_message(msg, uid, mid=None):
    if not msg or getattr(msg, "empty", False):
        raise HarnessError("NOT_FOUND", "Saved message unavailable.", "Check the saved ID in this account.")
    # messages.getMessages looks up non-channel IDs across the entire account.
    if (getattr(getattr(msg, "chat", None), "id", None) != uid
            or (mid is not None and msg.id != mid) or getattr(msg, "is_topic_message", False)):
        raise mismatch()
    return uid, checked_id(msg.id)


def validate_address(args):
    if args.get("message_id") is not None:
        checked_id(args["message_id"])
    if args.get("ref") is not None:
        return parse_ref(args["ref"])


async def saved(app, command, args, account):
    from pyrogram.enums import MessagesFilter
    query, ref, mid = (args.get(k) for k in ("query", "ref", "message_id"))
    if (args.keys() - {"query", "ref", "message_id", "view", "limit", "cursor"}
            or (query is not None and (not isinstance(query, str) or not query.strip() or len(query) > 512))
            or sum(v is not None for v in (query, ref, mid)) > 1
            or (args.get("cursor") is not None and (ref is not None or mid is not None))):
        raise HarnessError("INVALID_ARGUMENT", "Conflicting or invalid Saved Messages filters.",
                           "Use saved [QUERY], --ref ADDRESS or --message-id ID. Page only lists and searches.")
    args = {k: v for k, v in args.items() if v is not None}
    args.setdefault("view", "brief")
    offset, size = search_window(command, args)
    positions = [] if offset is not None else None
    address = validate_address(args)
    uid = await identity(app)
    if ref is not None:
        owner, chat, mid, thread = address
        if owner != uid or chat != uid or thread is not None:
            raise mismatch()
    items = {}
    scanned = 0
    partial = False
    if mid is not None:
        msg = await app.get_messages("me", message_ids=mid, replies=0)
        items[check_message(msg, uid, mid)] = msg
    else:
        if query is not None:
            stream = offset_pages(app.search_messages, "me", offset or 0, size, query=query,
                                  filter=MessagesFilter.EMPTY)
        else:
            stream = offset_pages(app.get_chat_history, "me", offset or 0, size, min_id=0, max_id=0,
                                  reverse=False, is_scheduled=False)
        async for msg in stream:
            if msg is INCOMPLETE:
                partial = True
                continue
            scanned += 1
            if getattr(msg, "empty", False):
                if getattr(msg, "chat", None) is not None and msg.chat.id != uid:
                    raise mismatch()
                partial = True
                continue
            key = check_message(msg, uid)
            if positions is not None and key not in items:
                positions.append(offset + scanned)
            items[key] = msg
            if scanned >= size:
                break
    partial |= (offset or 0) + scanned >= 1000 or scanned > len(items)
    return message_page(command, args, account, items, owner=uid, partial=partial, positions=positions)


async def prepare(app, name, args):
    from ..core.policy import invalid
    from . import transfer
    if args.keys() - {"operation", "chat_id", "message_id", "execute"}:
        raise invalid()
    uid = await identity(app)
    inputs = dict(chat_id=uid, from_chat_id=args["chat_id"], message_id=args.get("message_id"))
    transfer.validate(inputs)
    if inputs["from_chat_id"] in (uid, "me", "self"):
        raise invalid()
    effect = dict(operation="save_message", account=name, sender_id=str(uid), target="self", chat_id=str(uid),
                  reply_to=None, topic=None, silent=False, parse_mode="disabled")
    return await transfer.prepare(app, effect, inputs, None)
