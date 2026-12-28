"""Read or review one unsent Telegram draft without enumerating other drafts."""
import hashlib
import json

from ..core.errors import HarnessError
from .threads import checked_chat, checked_id


def check_scope(chat, topic):
    if topic is not None:
        checked_id(topic)
    if bool(chat.is_forum) != (topic is not None):
        raise HarnessError("DRAFT_SCOPE", "Draft slot is ambiguous.",
                           "Use an explicit topic for a forum, no topic for an ordinary chat.")


def unavailable():
    return HarnessError("DRAFT_UNAVAILABLE", "Could not verify the exact draft slot.",
                        "Check the chat and topic. Do not assume the draft is empty.")


async def snapshot(app, peer, account, chat_id, topic):
    from pyrogram import raw, utils
    f, r = raw.functions.messages, raw.types
    if topic is None:
        result = await app.invoke(f.GetPeerDialogs(peers=[r.InputDialogPeer(peer=peer)]), retries=0, sleep_threshold=0)
        rows = result.dialogs
        if len(rows) != 1 or not isinstance(rows[0], r.Dialog):
            raise unavailable()
    else:
        result = await app.invoke(f.GetForumTopicsByID(peer=peer, topics=[topic]), retries=0, sleep_threshold=0)
        rows = result.topics
        if (len(rows) != 1 or not isinstance(rows[0], r.ForumTopic) or rows[0].short or rows[0].id != topic):
            raise unavailable()
    row = rows[0]
    if utils.get_peer_id(row.peer) != chat_id:
        raise unavailable()
    obj = row.draft
    if obj is not None and not isinstance(obj, (r.DraftMessageEmpty, r.DraftMessage)):
        raise unavailable()
    exists = isinstance(obj, r.DraftMessage)
    data = dict(chat_id=str(chat_id), topic=topic, exists=exists, date=getattr(obj, "date", None),
                text=obj.message if exists else None, editable=True)
    if exists:
        data["no_webpage"] = bool(obj.no_webpage)
        extra = [key for key in ("media", "rich_message", "suggested_post", "effect") if getattr(obj, key) is not None]
        if obj.entities:
            extra.append("entities")
        if obj.invert_media:
            extra.append("invert_media")
        route = obj.reply_to
        if route is not None:
            # A topic-only draft uses the thread, not a reply to a message.
            if (topic is None or not isinstance(route, r.InputReplyToMessage) or route.top_msg_id != topic
                    or route.reply_to_msg_id != 0 or route.reply_to_peer_id or route.monoforum_peer_id
                    or route.quote_text is not None or route.quote_entities or route.quote_offset is not None
                    or route.todo_item_id is not None or route.poll_option is not None):
                extra.append("reply_to")
        if extra:
            data.update(editable=False, protected_fields=extra)
    if topic is not None and (row.closed or row.hidden):
        data.update(editable=False, topic_unavailable=True)
    if data["editable"]:
        payload = json.dumps([account, data], sort_keys=True, separators=(",", ":")).encode()
        data["version"] = hashlib.sha256(payload).hexdigest()[:32]
    return data


async def draft(app, command, args, account):
    chat = await checked_chat(app, args["chat_id"])
    topic = args.get("topic")
    check_scope(chat, topic)
    peer = await app.resolve_peer(chat.id)
    return await snapshot(app, peer, account, chat.id, topic), {}


async def prepare(app, effect, args, chat):
    from pyrogram import raw
    from ..core.policy import invalid, verified_peer
    topic = effect["topic"]
    check_scope(chat, topic)
    clearing = effect["operation"] == "clear_draft"
    allowed = {"operation", "execute", "chat_id", "topic"}
    if not clearing:
        allowed.update(("text", "replace_version"))
    if args.keys() - allowed:
        raise invalid()
    text = "" if clearing else args.get("text")
    if not clearing and (not isinstance(text, str) or not text.strip() or len(text) > 4096 or "\x00" in text
                         or any(0xD800 <= ord(c) <= 0xDFFF for c in text)):
        raise invalid()
    peer = await verified_peer(app, effect)
    before = await snapshot(app, peer, effect["account"], chat.id, topic)
    if before.get("topic_unavailable"):
        raise HarnessError("TOPIC_UNAVAILABLE", "Draft topic closed or hidden.", "Review this topic in Telegram.")
    if not before["editable"]:
        raise HarnessError("DRAFT_PROTECTED", "Draft has non-text fields.", "Review it in Telegram; leave it intact.")
    version = args.get("replace_version")
    if clearing:
        if not before["exists"]:
            raise HarnessError("NO_DRAFT", "The draft is already empty.", "No change needed.")
    elif version is not None:
        if not before["exists"] or version != before["version"]:
            raise HarnessError("DRAFT_CHANGED", "Version no longer current.", "Read the draft and review again.")
    elif before["exists"]:
        raise HarnessError("DRAFT_EXISTS", "A draft already exists.", "Read the current draft before replacing it.")
    effect.update(before=before, text=text, sends_message=False, no_webpage=not clearing)
    route = raw.types.InputReplyToMessage(reply_to_msg_id=0, top_msg_id=topic) if topic is not None else None
    query = raw.functions.messages.SaveDraft(peer=peer, message=text, reply_to=route, no_webpage=not clearing)
    query.write()
    return effect, query


async def execute(app, effect, query, data, session_path):
    import fcntl
    import os
    # The rate ledger already checked this private directory. Serialize direct
    # processes as well as daemon writes, without opening the session file.
    key = hashlib.sha256(os.fsencode(session_path.name)).hexdigest()
    path = session_path.parent / ".tgharness-limits" / (key + ".draft")
    data["sends_message"] = False
    data["status"] = "not_applied"
    with os.fdopen(os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "r+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # SaveDraft has no conditional version parameter. Recheck *after* local
        # approval/ledger I/O; a remote edit can still race the actual RPC.
        current = await snapshot(app, query.peer, effect["account"], int(effect["chat_id"]), effect["topic"])
        if current != effect["before"]:
            data["conflict"] = True
            return
        await apply(app, effect, query, data)


async def apply(app, effect, query, data):
    data["status"] = "outcome_unknown"
    if await app.invoke(query, retries=0, sleep_threshold=0) is not True:
        return
    data["status"] = "submitted_unverified"
    after = await snapshot(app, query.peer, effect["account"], int(effect["chat_id"]), effect["topic"])
    if effect["operation"] == "clear_draft":
        if after["editable"] and not after["exists"]:
            data.update(status="verified", verification="draft_cleared", version=after["version"])
    elif after["editable"] and after["text"] == effect["text"] and after.get("no_webpage"):
        data.update(status="verified", verification="draft_saved", version=after["version"])
