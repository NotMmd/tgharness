"""One version-bound, reviewed plain-text change. Never widen a delete scope."""
from pyrogram import raw, utils

from ..core.errors import HarnessError
from ..core.policy import invalid, verified_peer

r, f = raw.types, raw.functions


def change(before, after):
    """One replacement span in Unicode code points, without copying either body."""
    start = end = 0
    size = min(len(before), len(after))
    while start < size and before[start] == after[start]:
        start += 1
    while end < size - start and before[-1-end] == after[-1-end]:
        end += 1
    return dict(start=start, removed=len(before)-start-end, inserted=len(after)-start-end)


async def fetch(app, query, chat, mid):
    # Inspect raw messages: the high-level parser can omit rich blocks. Non-channel
    # IDs are account-wide, so GetMessages alone cannot establish the destination.
    result = await app.invoke(query, retries=0, sleep_threshold=0)
    rows = getattr(result, "messages", None)
    if not rows or len(rows) != 1:
        raise HarnessError("NOT_FOUND", "No unambiguous message returned.", "Check access. Do not assume deletion.")
    msg = rows[0]
    peer = getattr(msg, "peer_id", None)
    if msg.id != mid or (peer is not None and utils.get_peer_id(peer) != chat):
        raise HarnessError("TARGET_MISMATCH", "Unexpected message or chat.", "Check the original chat and ID.")
    return msg


def snapshot(msg, effect):
    if isinstance(msg, r.MessageEmpty):
        raise HarnessError("NOT_FOUND", "Message unavailable.", "Check access. Do not assume deletion.")
    if (not isinstance(msg, r.Message) or not msg.peer_id or not msg.message or msg.entities
            or msg.media or msg.rich_message or msg.reply_markup or msg.fwd_from or msg.via_bot_id
            or msg.via_business_bot_id or msg.post or msg.grouped_id or msg.saved_peer_id
            or msg.quick_reply_shortcut_id or msg.suggested_post or msg.restriction_reason):
        raise HarnessError("UNSUPPORTED_MESSAGE", "Only ordinary plain text is supported.",
                           "Inspect the original message. Do not strip formatting or attachments.")
    author = msg.from_id
    if author is None and isinstance(msg.peer_id, r.PeerUser):
        author = r.PeerUser(user_id=int(effect["sender_id"])) if msg.out else msg.peer_id
    if not isinstance(author, r.PeerUser):
        raise HarnessError("TARGET_MISMATCH", "Cannot identify the author.", "Inspect the original message.")
    if effect.get("scope") != "self" and (str(author.user_id) != effect["sender_id"] or not msg.out):
        raise HarnessError("NOT_AUTHOR", "Only your own messages can be changed for others.",
                           "Check the sender. Never substitute another account.")
    reply = msg.reply_to
    parent = getattr(reply, "reply_to_msg_id", None)
    topic = (reply.reply_to_top_id or parent) if getattr(reply, "forum_topic", False) else None
    if effect["topic"] is not None and topic != effect["topic"]:
        raise HarnessError("TOPIC_MISMATCH", "Unexpected topic.", "Verify the message and topic.")
    return dict(author_id=str(author.user_id), date=msg.date, edit_date=msg.edit_date,
                topic=topic, reply_to=parent, before=msg.message)


async def prepare(app, effect, args):
    mid, chat = args.get("message_id"), int(effect["chat_id"])
    edit = effect["operation"] == "edit_message"
    allowed = {"operation", "chat_id", "message_id", "topic", "execute", "text" if edit else "scope"}
    if (args.keys() - allowed or type(mid) is not int or not 0 < mid < 2**31
            or (effect["topic"] or 0) >= 2**31):
        raise invalid()
    peer = await verified_peer(app, effect)
    channel = None
    if isinstance(peer, r.InputPeerChannel):
        channel = r.InputChannel(channel_id=peer.channel_id, access_hash=peer.access_hash)
    if edit:
        text = args.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > 4096 or "\x00" in text:
            raise invalid()
        query = f.messages.EditMessage(peer=peer, id=mid, message=text, no_webpage=True)
        effect.update(after=text, link_preview=False)
    else:
        scope = args.get("scope")
        if scope not in ("self", "everyone"):
            raise invalid()
        if channel is not None and scope == "self":
            # channels.deleteMessages has no revoke flag, including in supergroups.
            raise HarnessError("UNSUPPORTED_SCOPE", "This chat cannot delete for self only.",
                               "Stop. Do not switch to everyone without a new explicit decision.")
        query = (f.channels.DeleteMessages(channel=channel, id=[mid]) if channel is not None else
                 f.messages.DeleteMessages(id=[mid], revoke=scope == "everyone"))
        effect.update(scope=scope)
    query.write()  # Validate serialization before consuming an approval.
    ids = [r.InputMessageID(id=mid)]
    read = f.channels.GetMessages(channel=channel, id=ids) if channel is not None else f.messages.GetMessages(id=ids)
    msg = await fetch(app, read, chat, mid)
    effect.update(message_id=str(mid), **snapshot(msg, effect))
    if edit:
        if text == effect["before"]:
            raise HarnessError("NO_CHANGE", "Text already matches.", "No edit needed.")
        effect["change"] = change(effect["before"], text)
    return effect, (query, read)


async def execute(app, effect, content, data):
    query, read = content
    deleting = effect["operation"] == "delete_message"
    data.update(message_id=effect["message_id"])
    if deleting:
        data.update(scope=effect["scope"], remote_visibility="not_checked")
    response = await app.invoke(query, retries=0, sleep_threshold=0)
    data.update(status="submitted_unverified")
    if deleting:
        data["acknowledged"] = isinstance(response, r.messages.AffectedMessages) and response.pts_count == 1
    msg = await fetch(app, read, int(effect["chat_id"]), int(effect["message_id"]))
    if deleting:
        data["empty"] = isinstance(msg, r.MessageEmpty)
        if data["acknowledged"] and data["empty"]:
            data.update(status="verified", verification="delete_ack_and_empty")
    else:
        current = snapshot(msg, effect)
        if (current["before"] == effect["after"] and
                all(current[k] == effect[k] for k in ("author_id", "date", "reply_to", "topic"))):
            data.update(status="verified", verification="edited_text")
