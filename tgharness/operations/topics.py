"""Review and verify a single Telegram forum administration action."""
from pyrogram import raw, utils

from ..core.errors import HarnessError
from ..core.policy import verified_peer

f, r = raw.functions.messages, raw.types


def invalid():
    return HarnessError("INVALID_ARGUMENT", "Invalid forum action, title or topic ID.",
                        "Check examples manage-topic. Never use General or substitute another topic.")


def mismatch():
    return HarnessError("TARGET_MISMATCH", "Could not verify this forum topic.",
                        "Inspect topics for the original group. Never fall back to General.")


async def authorize(app, chat_id, uid):
    member = await app.get_chat_member(chat_id, uid)
    role = getattr(getattr(member, "status", None), "name", None)
    rights = getattr(member, "privileges", None)
    if (getattr(getattr(member, "user", None), "id", None) != uid or not (
            role == "OWNER" or (role == "ADMINISTRATOR" and getattr(rights, "can_manage_topics", False) is True))):
        raise HarnessError("ACCESS_DENIED", "Topic management rights not confirmed.",
                           "Use the owner or an administrator with Manage Topics in this group.")


async def snapshot(app, peer, topic):
    result = await app.invoke(f.GetForumTopicsByID(peer=peer, topics=[topic]), retries=0, sleep_threshold=0)
    rows = getattr(result, "topics", None)
    if not rows or len(rows) != 1:
        raise mismatch()
    row = rows[0]
    if (not isinstance(row, r.ForumTopic) or row.id != topic or row.short or row.hidden or row.title_missing
            or not isinstance(row.peer, r.PeerChannel) or row.peer.channel_id != peer.channel_id):
        raise mismatch()
    return dict(title=row.title, closed=bool(row.closed), created_at=row.date,
                creator_id=str(utils.get_peer_id(row.from_id)))


async def prepare(app, name, user, chat, args):
    action, title, topic = args.get("action"), args.get("title"), args.get("topic")
    if args.keys() - {"operation", "chat_id", "action", "title", "topic", "execute"}:
        raise invalid()
    if action not in ("create", "rename", "close", "reopen"):
        raise invalid()
    if action == "create":
        if topic is not None:
            raise invalid()
    elif type(topic) is not int or not 1 < topic < 2**31:
        raise invalid()
    if action in ("create", "rename"):
        if (not isinstance(title, str) or not title.strip() or len(title) > 128
                or any(ord(c) < 32 or ord(c) == 127 for c in title)):
            raise invalid()
    elif title is not None:
        raise invalid()
    if getattr(chat, "is_forum", False) is not True or chat.type.name != "SUPERGROUP":
        raise HarnessError("NOT_FORUM", "Not a forum supergroup.", "Check the original group and its topics.")
    effect = dict(operation="manage_topic", action=action, account=name, sender_id=str(user.id),
                  target=str(args["chat_id"]), chat_id=str(chat.id), topic=topic, reply_to=None)
    peer = await verified_peer(app, effect)
    if not isinstance(peer, r.InputPeerChannel):
        raise mismatch()
    await authorize(app, chat.id, user.id)
    if action == "create":
        effect.update(before=None, after=dict(title=title, closed=False))
        query = f.CreateForumTopic(peer=peer, title=title, random_id=app.rnd_id())
    else:
        before = await snapshot(app, peer, topic)
        change = {"title": title} if action == "rename" else {"closed": action == "close"}
        if all(before[k] == v for k, v in change.items()):
            raise HarnessError("NO_CHANGE", "Topic already has this state.", "No change is necessary.")
        effect.update(before=before, after={"title": before["title"], "closed": before["closed"], **change})
        query = f.EditForumTopic(peer=peer, topic_id=topic, **change)
    query.write()
    return effect, query


def created_id(response, query, effect):
    updates = getattr(response, "updates", ())
    ids = [u.id for u in updates if isinstance(u, r.UpdateMessageID) and u.random_id == query.random_id]
    matches = []
    for update in updates:
        if not isinstance(update, (r.UpdateNewChannelMessage, r.UpdateNewMessage)):
            continue
        msg = update.message
        if (isinstance(msg, r.MessageService) and isinstance(msg.action, r.MessageActionTopicCreate)
                and msg.out and isinstance(msg.peer_id, r.PeerChannel) and msg.peer_id.channel_id == query.peer.channel_id
                and isinstance(msg.from_id, r.PeerUser) and str(msg.from_id.user_id) == effect["sender_id"]
                and msg.action.title == query.title and 1 < msg.id < 2**31):
            matches.append(msg.id)
    if len(matches) == 1 and ids == matches:
        return matches[0]
    return None


async def execute(app, effect, query, data):
    topic, before = effect["topic"], effect["before"]
    data.update(action=effect["action"], status="not_applied")
    # Check again after the local claim. Telegram has no conditional topic edit.
    if before is not None and await snapshot(app, query.peer, topic) != before:
        return
    data["status"] = "outcome_unknown"
    result = await app.invoke(query, retries=0, sleep_threshold=0)
    if before is None:
        topic = created_id(result, query, effect)
        if topic is None:
            return
    elif not isinstance(result, (r.Updates, r.UpdatesCombined, r.UpdateShort)):
        return
    data.update(status="submitted_unverified", topic=topic)
    current = await snapshot(app, query.peer, topic)
    if before is None:
        if current["creator_id"] != effect["sender_id"]:
            return
    elif current != {**before, **effect["after"]}:
        return
    if all(current[k] == v for k, v in effect["after"].items()):
        data.update(status="verified", verification="forum_topic_readback")
