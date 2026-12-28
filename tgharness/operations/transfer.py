"""One reviewed Telegram-native transfer. No re-upload, re-send or copy fallback."""
import re

from pyrogram import raw, utils

from ..core.errors import HarnessError
from ..core.policy import invalid, verified_peer
from .mutations import fetch
from .threads import checked_chat, checked_id

r, f = raw.types, raw.functions


def validate(args):
    if args.keys() - {"chat_id", "from_chat_id", "message_id", "topic", "disable_notification", "execute", "operation"}:
        raise invalid()
    for name in ("chat_id", "from_chat_id"):
        value = args.get(name)
        if not ((type(value) is int and 0 < abs(value) < 2**63) or
                (isinstance(value, str) and re.fullmatch(r"@[A-Za-z][A-Za-z0-9_]{2,31}|me|self", value))):
            raise invalid()
    checked_id(args.get("message_id"))
    if args.get("topic") is not None:
        checked_id(args["topic"])


def denied():
    return HarnessError("ACCESS_DENIED", "Cannot confirm access for this transfer.",
                        "Check both peers and the account's posting rights. Do not change the destination.")


def protected():
    return HarnessError("PROTECTED_CONTENT", "This source does not permit sharing.",
                        "Stop. Do not copy, download or reconstruct the message.")


async def private_access(app, peer, uid, *, source):
    target = (r.InputUserSelf() if isinstance(peer, r.InputPeerSelf) else
              r.InputUser(user_id=peer.user_id, access_hash=peer.access_hash))
    result = await app.invoke(f.users.GetFullUser(id=target), retries=0, sleep_threshold=0)
    full = result.full_user
    users = [u for u in result.users if isinstance(u, r.User) and u.id == uid]
    if full.id != uid or len(users) != 1 or users[0].deleted or full.blocked:
        raise denied()
    if source:
        # Lightweight private Chat projections omit both sides' protection flags.
        if full.noforwards_my_enabled is not False or full.noforwards_peer_enabled is not False:
            raise protected()
    elif full.send_paid_messages_stars or getattr(full.settings, "charge_paid_message_stars", None):
        raise denied()


async def destination(app, chat, peer, sender):
    if chat.is_restricted or chat.paid_message_star_count:
        raise denied()
    if isinstance(peer, (r.InputPeerUser, r.InputPeerSelf)):
        await private_access(app, peer, chat.id, source=False)
        return None
    member = await app.get_chat_member(chat.id, sender)
    if not member or not member.user or member.user.id != sender:
        raise denied()
    role = member.status.name
    if role == "OWNER":
        return None
    if role == "ADMINISTRATOR":
        if chat.type.name == "CHANNEL" and not getattr(member.privileges, "can_post_messages", False):
            raise denied()
        return None
    if chat.type.name == "CHANNEL" or role not in ("MEMBER", "RESTRICTED"):
        raise denied()
    if role == "RESTRICTED" and member.is_member is not True:
        raise denied()
    rights = member.permissions if role == "RESTRICTED" else chat.permissions
    if not rights or rights.can_send_messages is not True:
        raise denied()
    return rights


async def read(app, peer, chat, mid):
    ids = [r.InputMessageID(id=mid)]
    if isinstance(peer, r.InputPeerChannel):
        channel = r.InputChannel(channel_id=peer.channel_id, access_hash=peer.access_hash)
        query = f.channels.GetMessages(channel=channel, id=ids)
    else:
        query = f.messages.GetMessages(id=ids)
    msg = await fetch(app, query, chat, mid)
    if not isinstance(msg, r.Message) or msg.peer_id is None:
        raise HarnessError("NOT_FOUND", "No accessible ordinary message.", "Check the source and exact ID.")
    return msg


def body(msg):
    if (msg.rich_message or msg.grouped_id or msg.reply_markup or msg.via_bot_id
            or msg.restriction_reason or msg.suggested_post or msg.paid_message_stars or not (msg.message or msg.media)):
        raise HarnessError("UNSUPPORTED_MESSAGE", "Cannot safely preview this message.", "Do not recreate it manually.")
    entities = []
    for entity in msg.entities or []:
        item = dict(type=type(entity).__name__, offset=entity.offset, length=entity.length)
        for field in ("url", "language", "document_id", "user_id", "collapsed", "old_text", "date",
                      "relative", "short_time", "long_time", "short_date", "long_date", "day_of_week"):
            value = getattr(entity, field, None)
            if value is not None:
                item[field] = str(value) if field.endswith("_id") else value
        entities.append(item)
    content = {"text": msg.message, "entities": entities}
    media = msg.media
    if media is not None:
        if isinstance(media, r.MessageMediaPhoto) and isinstance(media.photo, r.Photo):
            details = dict(kind="photos", id=str(media.photo.id))
        elif isinstance(media, r.MessageMediaDocument) and isinstance(media.document, r.Document):
            doc = media.document
            kind = "documents"
            for attr in doc.attributes:
                if isinstance(attr, r.DocumentAttributeVideo):
                    kind = "video_notes" if attr.round_message else "videos"
                elif isinstance(attr, r.DocumentAttributeAudio):
                    kind = "voice_notes" if attr.voice else "audios"
            if any(isinstance(a, (r.DocumentAttributeAnimated, r.DocumentAttributeSticker)) for a in doc.attributes):
                kind = "other_messages"
            details = dict(kind=kind, id=str(doc.id), mime_type=doc.mime_type, size=doc.size)
            for attr in doc.attributes:
                if isinstance(attr, r.DocumentAttributeFilename):
                    details["name"] = attr.file_name
        else:
            raise HarnessError("UNSUPPORTED_MESSAGE", "Unsupported attachment.", "Inspect the original. Do not re-upload.")
        content["media"] = dict(details, spoiler=bool(media.spoiler))
    return content


def topic(msg):
    reply = msg.reply_to
    if getattr(reply, "forum_topic", False):
        return reply.reply_to_top_id or reply.reply_to_msg_id
    return None


async def prepare(app, effect, args, chat):
    sender = int(effect["sender_id"])
    saving = effect["operation"] == "save_message"
    if saving:
        dest, rights = r.InputPeerSelf(), None
    else:
        dest = await verified_peer(app, effect)
        rights = await destination(app, chat, dest, sender)
    source = await checked_chat(app, args["from_chat_id"])
    if saving and source.id == sender:
        raise invalid()
    origin = await verified_peer(app, dict(effect, chat_id=str(source.id)))
    if source.has_protected_content or source.is_restricted:
        raise protected()
    if isinstance(origin, (r.InputPeerUser, r.InputPeerSelf)):
        await private_access(app, origin, source.id, source=True)
    elif source.has_protected_content is not False:
        raise denied()
    mid = args["message_id"]
    msg = await read(app, origin, source.id, mid)
    if msg.noforwards is not False or msg.ttl_period or getattr(msg.media, "ttl_seconds", None):
        raise protected()
    if msg.fwd_from:
        raise HarnessError("UNSUPPORTED_MESSAGE", "Nested forwarding has a different origin.",
                           "Review the original message separately.")
    author = utils.get_peer_id(msg.from_id) if msg.from_id else (sender if msg.out else source.id)
    copy = effect["operation"] == "copy_message"
    effect.update(from_chat_id=str(source.id), from_target=str(args["from_chat_id"]), source_message_id=str(mid),
                  source_topic=topic(msg), source_author_id=str(author), source_date=msg.date, edited_at=msg.edit_date,
                  attribution="remove" if copy else "preserve", content=body(msg))
    media = effect["content"].get("media")
    if rights is not None and media and getattr(rights, "can_send_" + media["kind"], None) is not True:
        raise denied()
    query = f.messages.ForwardMessages(from_peer=origin, to_peer=dest, id=[mid], random_id=[app.rnd_id()],
                                       silent=effect["silent"], drop_author=copy, top_msg_id=effect["topic"])
    query.write()
    return effect, query


async def execute(app, effect, query, data):
    data.update({k: effect[k] for k in ("from_chat_id", "source_message_id", "attribution")})
    response = await app.invoke(query, retries=0, sleep_threshold=0)
    ids = [u.id for u in getattr(response, "updates", ()) if isinstance(u, r.UpdateMessageID)
           and u.random_id == query.random_id[0]]
    if len(ids) != 1 or not 0 < ids[0] < 2**31:
        return  # No trustworthy destination ID: keep outcome_unknown.
    mid = ids[0]
    data.update(status="submitted_unverified", message_id=str(mid))
    msg = await read(app, query.to_peer, int(effect["chat_id"]), mid)
    if msg.from_id and str(utils.get_peer_id(msg.from_id)) != effect["sender_id"]:
        return
    if not msg.out or topic(msg) != effect["topic"] or body(msg) != effect["content"]:
        return
    header = msg.fwd_from
    if effect["attribution"] == "remove":
        if header is not None:
            return
    else:
        if not header or not (header.from_id or header.from_name) or header.date != effect["source_date"]:
            return
        if header.from_id and str(utils.get_peer_id(header.from_id)) != effect["source_author_id"]:
            return
        if header.channel_post and str(header.channel_post) != effect["source_message_id"]:
            return
    if effect["operation"] == "save_message":
        from ..core.refs import format_ref
        if (not header.saved_from_peer or str(utils.get_peer_id(header.saved_from_peer)) != effect["from_chat_id"]
                or str(header.saved_from_msg_id) != effect["source_message_id"]):
            return
        uid = int(effect["sender_id"])
        data.update(status="verified", verification="saved_message", ref=format_ref(uid, uid, mid, None))
    else:
        data.update(status="verified", verification="transfer_content_and_header")
