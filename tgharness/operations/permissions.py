"""Small allowlisted projections. Never serialize a raw peer or participant."""
import re
from datetime import datetime, timezone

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


async def _app_metadata(app, chat, name):
    from pyrogram import enums, raw

    if chat.type != enums.ChatType.BOT:
        raise HarnessError("NOT_BOT", "Mini App metadata requires a bot peer.", "Choose a bot ID.")
    peer = await app.resolve_peer(chat.id)
    mismatch = HarnessError("MINIAPP_UNAVAILABLE", "Could not confirm the requested bot or app.",
                            "Check the bot ID and app short name.")
    if not isinstance(peer, raw.types.InputPeerUser) or peer.user_id != chat.id:
        raise mismatch
    bot = raw.types.InputUser(user_id=peer.user_id, access_hash=peer.access_hash)
    if name == "@main":
        users = await app.invoke(raw.functions.users.GetUsers(id=[bot]), sleep_threshold=0, retries=0)
        if (len(users) != 1 or not isinstance(users[0], raw.types.User)
                or users[0].id != chat.id or not users[0].bot):
            raise mismatch
        return dict(kind="main", available=bool(users[0].bot_has_main_app))

    ref = raw.types.InputBotAppShortName(bot_id=bot, short_name=name)
    result = await app.invoke(raw.functions.messages.GetBotApp(app=ref, hash=0), sleep_threshold=0, retries=0)
    if (not isinstance(result, raw.types.messages.BotApp) or not isinstance(result.app, raw.types.BotApp)
            or result.app.short_name.lower() != name.lower()):
        raise mismatch
    return dict(kind="named", short_name=result.app.short_name, title=result.app.title[:128],
                requests_write_access=bool(result.request_write_access), inactive=bool(result.inactive),
                has_settings=bool(result.has_settings))


async def profile(app, command, args, account):
    from ..core.mcp_scope import check_chat
    from ..core.public_tools import APP_NAME

    name = args.get("miniapp")
    if name is not None and name != "@main" and (not isinstance(name, str) or not re.fullmatch(APP_NAME, name)):
        raise HarnessError("INVALID_ARGUMENT", "Expected @main or a Mini App short name.",
                           "Use the app name, not a URL.")
    chat = await _chat(app, args["chat_id"])
    check_chat(chat.id, args.get("_allowed"))
    data = profile_fields(chat)
    if name is not None:
        data["miniapp"] = await _app_metadata(app, chat, name)
    return data, {}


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


def _evidence(flag, reason):
    status = "allowed" if flag is True else "denied" if flag is False else "unknown"
    return {"status": status, "reason": reason}


def _member_rights(chat, member, role, channel):
    rights = {"read": _evidence(True, "active_member"),
              "delete": (_evidence(None, "channel_authorship_unverified") if channel else
                         _evidence(True, "own_outgoing"))}
    if role == "owner":
        for key in ("send", "pin", "delete", "manage_members"):
            rights[key] = _evidence(True, "owner")
    elif role == "administrator":
        flags = _flags(member.privileges, _ADMIN)
        rights["manage_members"] = _evidence(flags.get("can_restrict_members"), "restrict_members")
        if channel:
            rights["send"] = _evidence(flags.get("can_post_messages"), "post_messages")
            rights["pin"] = _evidence(flags.get("can_edit_messages"), "edit_messages")
            if flags.get("can_delete_messages"):
                rights["delete"] = _evidence(True, "delete_messages")
        else:
            rights["send"] = _evidence(True, "group_admin")
            rights["pin"] = _evidence(flags.get("can_pin_messages"), "pin_messages")
    elif channel:
        for key in ("send", "pin", "manage_members"):
            rights[key] = _evidence(False, "channel_subscriber")
    else:
        rights["manage_members"] = _evidence(False, "not_admin")
        restricted = role == "restricted"
        reason = "individual_permissions" if restricted else "group_defaults"
        flags = _flags(getattr(member if restricted else chat, "permissions", None), _MEMBER)
        rights["pin"] = _evidence(flags.get("can_pin_messages"), reason)
        # ChatPermissions._parse drops send_plain; ChatMember doesn't keep the raw ban.
        raw = getattr(chat, "_raw", None)
        bans = getattr(raw, "banned_rights" if restricted else "default_banned_rights", None)
        plain_ban = getattr(bans, "send_plain", None)
        send = flags.get("can_send_messages")
        if plain_ban is True:
            rights["send"] = _evidence(False, "plain_text_banned")
        elif restricted and send is True and plain_ban is not False:
            rights["send"] = _evidence(None, "plain_text_unverified")
        else:
            rights["send"] = _evidence(send, reason)
    return rights


async def _capability_member(app, chat, me):
    from pyrogram.errors import ChatAdminRequired, UserNotParticipant

    try:
        member = await app.get_chat_member(chat.id, me.id)
    except (ChatAdminRequired, UserNotParticipant):
        # This can also be a hidden basic-group roster. Never infer a ban.
        return None, None
    uid = getattr(getattr(member, "user", None), "id", None)
    if type(uid) is not int or uid != me.id:
        raise HarnessError("TARGET_MISMATCH", "Unexpected member identity.", "Verify the account and chat.")
    role = getattr(getattr(member, "status", None), "name", "").lower()
    if role not in {"member", "owner", "administrator", "restricted", "left", "banned"}:
        return None, None
    return member, role


def _check_subject(chat, me, ref):
    if (type(getattr(me, "id", None)) is not int or not 0 < me.id < 2**63 or
            type(chat.id) is not int or not 0 < abs(chat.id) < 2**63 or
            (ref in ("me", "self") and chat.id != me.id)):
        raise HarnessError("TARGET_MISMATCH", "Unexpected peer identity.", "Verify the account and chat.")
    if isinstance(ref, str) and ref.startswith("@"):
        aliases = getattr(chat, "active_usernames", None) or ()
        names = [getattr(chat, "username", None), *(a.username for a in aliases if a.is_active is True)]
        if not any(name and name.lower() == ref[1:].lower() for name in names):
            raise HarnessError("TARGET_MISMATCH", "Unexpected chat username.", "Verify the chat and account.")


async def capability_evidence(app, ref):
    """Project metadata for the selected account, never probe an action."""
    chat = await _chat(app, ref)
    me = await app.get_me()
    _check_subject(chat, me, ref)
    kind = getattr(getattr(chat, "type", None), "name", "").lower()
    group = kind in {"group", "supergroup", "channel"}
    reason = "membership_unverified" if group else "private_access_unverified"
    if not group and kind not in {"private", "bot"}:
        kind, reason = "unknown", "unknown_chat_type"
    rights = {key: _evidence(None, reason) for key in
              ("read", "send", "pin", "delete", "download", "manage_members")}
    data = dict(chat_id=str(chat.id), chat_type=kind, user_id=str(me.id), telegram=rights, runtime={})

    if group and getattr(chat, "is_banned", None) is True:
        data["telegram"] = {key: _evidence(False, "chat_forbidden") for key in rights}
        return data
    if group:
        member, role = await _capability_member(app, chat, me)
        active = getattr(member, "is_member", None)
        if role:
            data["role"] = role
        if role == "banned":
            for key in rights:
                rights[key] = _evidence(False, "view_banned")
        elif role == "left":
            rights["manage_members"] = _evidence(False, "not_admin")
        elif role and (active is True or (role != "restricted" and active is None)):
            rights.update(_member_rights(chat, member, role, kind == "channel"))
    elif kind != "unknown":
        rights["manage_members"] = _evidence(False, "not_group_or_channel")

    if getattr(chat, "is_restricted", None) is True:
        for key, entry in rights.items():
            if entry["status"] == "allowed":
                rights[key] = _evidence(None, "chat_restricted")
    if getattr(me, "is_bot", None) is True:
        rights["read"] = _evidence(False, "bot_history_unavailable")
    if (getattr(chat, "paid_message_star_count", None) and data.get("role") not in {"owner", "administrator"}
            and rights["send"]["status"] == "allowed"):
        rights["send"] = _evidence(None, "paid_messages")

    until = getattr(chat, "slowmode_next_send_date", None)
    if isinstance(until, datetime) and until.tzinfo is not None and until > datetime.now(timezone.utc):
        data["runtime"]["send"] = _evidence(False, "slow_mode")

    protection = getattr(chat, "has_protected_content", None)
    if protection is True:
        rights["download"] = _evidence(False, "protected_content")
    elif rights["read"]["status"] == "allowed":
        rights["download"] = (_evidence(True, "per_file_check") if protection is False else
                              _evidence(None, "protection_unknown"))
    return data


def _denied():
    return HarnessError("ACCESS_DENIED", "The member list is not visible to this account.",
                        "Check permissions. Do not infer that the group is empty.")


async def _roster(app, chat, count, offset):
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
        # The full list is already local. Count visible members, not raw rows.
        return group.participants[:1000], result.users, len(group.participants), False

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
    seen = set()
    need = count
    while len(rows) < need:
        # Start with an exact lookahead, then grow in proportion to missing
        # users rather than fetching a long gap one or two rows at a time.
        size = min(200, 1000 - offset - len(rows), max(need - len(rows), 2 * (need - count)))
        result = await read(f.channels.GetParticipants(channel=channel, offset=offset + len(rows),
                            filter=r.ChannelParticipantsRecent(), limit=size, hash=0))
        if not isinstance(result, r.channels.ChannelParticipants):
            raise _denied()
        if total is not None and total != result.count:
            limited = True
        total = result.count
        chunk = result.participants[:size]
        ids = {getattr(p, "user_id", None) or getattr(getattr(p, "peer", None), "user_id", None)
               for p in chunk}
        if not ids - seen:
            # The count check below distinguishes an empty roster from a stalled page.
            break
        seen.update(ids)
        rows.extend(chunk)
        users.extend(result.users)
        # A missing user consumes a server offset, not the visible lookahead.
        visible = {u.id for u in result.users if isinstance(u, r.User)}
        need = min(1000 - offset, need + len(ids - visible))
        if offset + len(rows) >= total:
            break
    reported = getattr(full, "participants_count", None)
    if len(rows) != min(total - offset, need) or (reported is not None and total != reported):
        limited = True
    return rows, users, total, limited


async def members(app, command, args, account):
    from pyrogram.raw import types as r
    from .pages import invalid_cursor, page, search_window

    offset, count = search_window(command, args)
    chat = await _group(app, args["chat_id"])
    if chat.type.name == "GROUP":
        # Basic groups return the whole roster; keep checking the prefix.
        if offset is not None and args.get("cursor") is not None:
            raise invalid_cursor()
        offset = None
    positions = [] if offset is not None else None
    rows, users, total, limited = await _roster(app, chat, count, offset or 0)
    people = {user.id: user for user in users if isinstance(user, r.User)}
    roles = {r.ChatParticipantCreator: "owner", r.ChannelParticipantCreator: "owner",
             r.ChatParticipantAdmin: "administrator", r.ChannelParticipantAdmin: "administrator",
             r.ChatParticipant: "member", r.ChannelParticipant: "member", r.ChannelParticipantSelf: "member"}
    items = {}
    scanned = 0
    for scanned, row in enumerate(rows, 1):
        uid = getattr(row, "user_id", None)
        role = roles.get(type(row))
        if isinstance(row, r.ChannelParticipantBanned) and isinstance(row.peer, r.PeerUser):
            if not row.left and not row.banned_rights.view_messages:
                uid, role = row.peer.user_id, "restricted"
        if not role or uid not in people or uid in items:
            limited = True
            continue
        items[uid] = dict(peer(people[uid]), role=role)
        if positions is not None:
            positions.append(offset + scanned)
        if len(items) == count:
            break
    if positions is not None:
        # The lookahead is already available. Check both sides of the page
        # boundary so a reorder around an unchanged last ID is still caught.
        ids = list(items)
        items = {(uid, following): items[uid] for uid, following in zip(ids, ids[1:] + [None])}
        storage = getattr(app, "storage", None)
        if storage is not None:
            account = (account, await storage.user_id())
    partial = limited or ((offset or 0) + len(rows) >= 1000 and total > 1000)
    scope = dict(args, chat_id=chat.id)
    data, meta = page(command, scope, account, items, lambda item: item, partial=partial, positions=positions)
    meta.update(chat_id=str(chat.id), visibility="limited" if limited else "visible", scanned=scanned)
    return data, meta