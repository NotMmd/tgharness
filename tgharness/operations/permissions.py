"""Small allowlisted projections. Never serialize a raw peer or participant."""
import re

from ..core.errors import HarnessError
from ..core.views import peer, present
from .threads import checked_chat


def profile_fields(obj):
    kind = getattr(getattr(obj, "type", None), "name", "").lower()
    fields = present(**peer(obj), type=kind or None)
    for key in ("is_bot", "is_verified", "is_scam", "is_fake", "is_forum", "is_premium"):
        flag = getattr(obj, key, None)
        if type(flag) is bool:
            fields[key] = flag
    return fields


async def _chat(app, ref):
    if not ((type(ref) is int and 0 < abs(ref) < 2**63) or
            (isinstance(ref, str) and re.fullmatch(r"@[A-Za-z][A-Za-z0-9_]{2,31}|me|self", ref))):
        raise HarnessError("INVALID_ARGUMENT", "Expected a Telegram peer.", "Use a numeric peer ID or @username, not a phone or link.")
    return await checked_chat(app, ref)


async def profile(app, command, args, account):
    chat = await _chat(app, args["chat_id"])
    return profile_fields(chat), {}


_ADMIN = ("manage_chat", "delete_messages", "manage_video_chats", "restrict_members", "promote_members",
          "change_info", "invite_users", "post_messages", "edit_messages", "pin_messages", "post_stories",
          "edit_stories", "delete_stories", "manage_topics", "manage_direct_messages", "manage_tags")
_MEMBER = ("send_messages", "send_audios", "send_documents", "send_photos", "send_videos", "send_video_notes",
           "send_voice_notes", "send_polls", "send_other_messages", "add_web_page_previews", "change_info",
           "invite_users", "pin_messages", "manage_topics", "edit_tag", "react_to_messages")


def _flags(obj, fields):
    result = {}
    for name in fields:
        key = "can_" + name
        value = getattr(obj, key, None)
        if type(value) is bool:
            result[key] = value
    return result


async def _group(app, ref):
    chat = await _chat(app, ref)
    if chat.type.name not in {"GROUP", "SUPERGROUP", "CHANNEL"}:
        raise HarnessError("NOT_GROUP", "This peer is not a group or channel.", "Use profile for individual users.")
    return chat


async def permissions(app, command, args, account):
    from pyrogram.errors import UserNotParticipant

    chat = await _group(app, args["chat_id"])
    me = await app.get_me()
    try:
        member = await app.get_chat_member(chat.id, me.id)
    except UserNotParticipant:
        raise HarnessError("NOT_PARTICIPANT", "Cannot verify membership for this account.",
                           "Check the selected account. Do not join automatically.") from None
    if not member or not member.user or member.user.id != me.id:
        raise HarnessError("TARGET_MISMATCH", "Unexpected member identity.", "Verify the account and chat.")
    role = member.status.name.lower()
    data = present(chat_id=str(chat.id), user_id=str(me.id), role=role, is_member=member.is_member)
    if role in {"owner", "administrator"}:
        data["admin_rights"] = _flags(member.privileges, _ADMIN)
    elif role == "restricted":
        data["member_permissions"] = _flags(member.permissions, _MEMBER)
    elif role == "member" and chat.type.name != "CHANNEL":
        data["default_permissions"] = _flags(chat.permissions, _MEMBER)
    return data, {}


def _denied():
    return HarnessError("ACCESS_DENIED", "The member list is not visible to this account.",
                        "Check permissions. Do not infer that the group is empty.")


async def _roster(app, chat, count):
    # The high-level iterator collapses ChatParticipantsForbidden into an empty list
    # and ignores limit for basic groups. Inspect the actual visibility flags instead.
    from pyrogram import raw, utils
    r, f = raw.types, raw.functions
    target = await app.resolve_peer(chat.id)
    mismatch = HarnessError("TARGET_MISMATCH", "Unexpected participant source.", "Check the account and chat.")

    async def read(query):
        return await app.invoke(query, sleep_threshold=0, retries=0)

    if isinstance(target, r.InputPeerChat):
        if -target.chat_id != chat.id:
            raise mismatch
        result = await read(f.messages.GetFullChat(chat_id=target.chat_id))
        group = result.full_chat.participants
        if result.full_chat.id != target.chat_id or group.chat_id != target.chat_id:
            raise mismatch
        if not isinstance(group, r.ChatParticipants):
            raise _denied()
        return group.participants[:count], result.users, len(group.participants), False

    if not isinstance(target, r.InputPeerChannel) or utils.get_channel_id(target.channel_id) != chat.id:
        raise mismatch
    channel = r.InputChannel(channel_id=target.channel_id, access_hash=target.access_hash)
    full = (await read(f.channels.GetFullChannel(channel=channel))).full_chat
    if full.id != target.channel_id:
        raise mismatch
    if not full.can_view_participants:
        raise _denied()
    rows, users, total = [], [], None
    limited = bool(full.participants_hidden)
    while len(rows) < count:
        size = min(200, count - len(rows))
        result = await read(f.channels.GetParticipants(channel=channel, offset=len(rows),
                            filter=r.ChannelParticipantsRecent(), limit=size, hash=0))
        if not isinstance(result, r.channels.ChannelParticipants):
            raise _denied()
        if total is not None and total != result.count:
            limited = True
        total = result.count
        rows.extend(result.participants[:size])
        users.extend(result.users)
        if len(result.participants) != size or len(rows) >= total:
            break
    reported = getattr(full, "participants_count", None)
    if len(rows) != min(total, count) or (reported is not None and total != reported):
        limited = True
    return rows, users, total, limited


async def members(app, command, args, account):
    from pyrogram.raw import types as r
    from .pages import page, window

    count = window(args)
    chat = await _group(app, args["chat_id"])
    rows, users, total, limited = await _roster(app, chat, count)
    people = {user.id: user for user in users if isinstance(user, r.User)}
    roles = {r.ChatParticipantCreator: "owner", r.ChannelParticipantCreator: "owner",
             r.ChatParticipantAdmin: "administrator", r.ChannelParticipantAdmin: "administrator",
             r.ChatParticipant: "member", r.ChannelParticipant: "member", r.ChannelParticipantSelf: "member"}
    items = {}
    for row in rows:
        uid = getattr(row, "user_id", None)
        role = roles.get(type(row))
        if isinstance(row, r.ChannelParticipantBanned) and isinstance(row.peer, r.PeerUser):
            if not row.left and not row.banned_rights.view_messages:
                uid, role = row.peer.user_id, "restricted"
        if not role or uid not in people or uid in items:
            limited = True
            continue
        items[uid] = dict(peer(people[uid]), role=role)
    partial = limited or (count == 1000 and total > count)
    scope = dict(args, chat_id=chat.id)
    data, meta = page(command, scope, account, items, lambda item: item, partial=partial)
    meta.update(chat_id=str(chat.id), visibility="limited" if limited else "visible", scanned=len(rows))
    return data, meta