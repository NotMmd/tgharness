"""Stateless message addresses. A reference selects a message, never authorizes it."""
import re

from .errors import HarnessError
from .views import fields_for, peer, project, sender, topic

SEARCH_OPS = {"search", "search_global", "mentions", "pinned"}
AUTO_OPS = SEARCH_OPS | {"history", "context", "inspect", "changes", "saved", "album", "thread", "replies", "messages"}
ADDRESS_OPS = {"reactions", "emoji", "media_preview", "inspect", "replies", "media_info", "download", "album", "download_album"}


def uses_refs(command, args):
    if command == "mcp_read":
        command, args = args.get("op"), args.get("inputs", {})
    return (command == "inspect" or ((command == "history" or command in SEARCH_OPS) and args.get("refs"))
            or (command in ADDRESS_OPS and "ref" in args))


_PATTERN = re.compile(r"m1:([1-9][0-9]{0,18}):(-?[1-9][0-9]{0,18}):([1-9][0-9]{0,9})(?::([1-9][0-9]{0,9}))?")


def invalid():
    return HarnessError("INVALID_REF", "Missing or invalid message address.",
                        "Pass CHAT MESSAGE_ID, a t.me message link or a complete m1 reference.")


def format_ref(owner, chat, mid, thread):
    if (type(owner) is not int or not 0 < owner < 2**63 or type(chat) is not int or not 0 < abs(chat) < 2**63
            or type(mid) is not int or not 0 < mid < 2**31
            or (thread is not None and (type(thread) is not int or not 0 < thread < 2**31))):
        raise invalid()
    return f"m1:{owner}:{chat}:{mid}" + (f":{thread}" if thread is not None else "")


def parse_ref(value):
    if isinstance(value, str) and value.startswith("msg_"):
        raise HarnessError("REF_EXPIRED", "No portable address for this shortcut.",
                           "Use history with refs enabled or inspect the original link.")
    match = _PATTERN.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise invalid()
    parts = tuple(int(part) if part else None for part in match.groups())
    format_ref(*parts)  # same range checks for received and generated references
    return parts


async def target(app, args, *, identify=False, user=None, full=False):
    """Resolve exactly once; keep the checked chat for its media protections."""
    from .mcp_scope import check_chat
    from ..operations.context import linked_message, _fetch
    from ..operations.threads import checked_chat, checked_id

    allowed = args.get("_allowed")
    value = args.get("ref")
    owner = thread = None
    if value is not None:
        if "chat_id" in args or "message_id" in args:
            raise invalid()
        if isinstance(value, str) and value.startswith(("https://", "t.me/")):
            chat, msg = await linked_message(app, value, allowed=allowed, full=full)
            return chat, msg, (await app.get_me()).id if identify else None
        owner, chat_id, mid, thread = parse_ref(value)
    else:
        chat_id = args.get("chat_id")
        mid = checked_id(args.get("message_id"))
        if not chat_id or (isinstance(chat_id, str) and (":" in chat_id or "/" in chat_id)):
            raise invalid()
    if isinstance(chat_id, int):
        check_chat(chat_id, allowed)
    if owner is not None or identify:
        current = (user if user is not None else await app.get_me()).id
        if owner is not None and current != owner:
            raise HarnessError("REF_ACCOUNT_MISMATCH", "Reference belongs to another account.",
                               "Verify the selected identity. Do not switch accounts automatically.")
        owner = current
    chat = await checked_chat(app, chat_id, full=full)
    check_chat(chat.id, allowed)
    msg = await _fetch(app, chat.id, mid)
    if thread is not None and topic(msg) != thread:
        raise HarnessError("TOPIC_MISMATCH", "Reference topic does not match.", "Check the original topic.")
    return chat, msg, owner


async def inspect_message(app, command, args, account):
    view = args.get("view", "brief")
    chat, msg, owner = await target(app, args, identify=True)
    fields = fields_for(view, None)
    data = project(msg, fields)
    data["ref"] = format_ref(owner, chat.id, msg.id, topic(msg))
    if args.get("with_version"):
        from .views import observed_version
        data["target_version"] = observed_version(msg, owner, fields=fields, row=data)
    meta = {"view": view, "chat": peer(chat)}
    if "sender_id" in data:
        meta["senders"] = {data["sender_id"]: sender(msg)}
    return data, meta
