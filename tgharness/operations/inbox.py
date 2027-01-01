"""One bounded dialog sample, then targeted reads for evidence (never receipts)."""
from datetime import datetime, timezone
from types import SimpleNamespace

from ..core.errors import HarnessError
from ..core.refs import format_ref
from ..core.rich import add_rich
from ..core.views import fields_for, peer, present
from .pages import bounds, page, position


def _mention(msg, me):
    from pyrogram.raw import types as t
    text = None
    for entity in getattr(msg, "entities", None) or ():
        if isinstance(entity, t.MessageEntityMentionName) and entity.user_id == me.id:
            return "entity.user_id"
        if isinstance(entity, t.MessageEntityMention):
            if text is None:
                # The fork includes inactive aliases and may use the first as username.
                aliases = getattr(me, "active_usernames", None) or ()
                primary = getattr(me, "username", None)
                tags = {"@" + a.username.lower(): a.is_active is True for a in aliases}
                if primary:
                    tags.setdefault("@" + primary.lower(), True)
                # Telegram entity coordinates count UTF-16 units, not Python characters.
                text = msg.message.encode("utf-16-le")
            start, end = entity.offset * 2, (entity.offset + entity.length) * 2
            if 0 <= start < end <= len(text):
                tag = text[start:end].decode("utf-16-le", errors="replace")
                if tags.get(tag.lower()):
                    return "entity.username"
    return None


def _source(msg, chat, owner):
    from pyrogram import utils
    author = getattr(msg, "from_id", None)
    if author is not None:
        return utils.get_peer_id(author)
    if chat > 0 and getattr(msg, "out", False):
        return owner
    # Anonymous channel posts use the channel identity. Do not invent a
    # group sender when a service message lacks an author.
    return chat if chat > 0 or getattr(msg, "post", False) else None


def _parent(msg):
    reply = getattr(msg, "reply_to", None)
    target = getattr(reply, "reply_to_msg_id", None)
    if target and not (reply.reply_to_peer_id or reply.reply_to_scheduled or
                       (reply.forum_topic and not reply.reply_to_top_id)):
        return target
    return None


def _reasons(msg, chat, me, messages, gaps):
    if getattr(msg, "out", False) or _source(msg, chat, me.id) == me.id:
        return {}
    reasons = present(mention=_mention(msg, me))
    target = _parent(msg)
    if target:
        parent = messages.get(target)
        if parent is None or _source(parent, chat, me.id) is None:
            gaps.add("parent_unchecked")
        elif _source(parent, chat, me.id) == me.id:
            reasons["reply"] = "parent.from_id" if getattr(parent, "from_id", None) else "parent.out"
    if not reasons and getattr(msg, "mentioned", False):
        # Telegram may set this flag for replies, not only explicit @mentions.
        reasons["attention"] = "message.mentioned"
    return reasons


def _identity(obj, ident):
    return {**peer(obj), "id": str(ident)}


def _message(msg, chat, me, peers, reasons, detail):
    header = getattr(msg, "reply_to", None)
    topic = None
    if getattr(header, "forum_topic", False):
        topic = header.reply_to_top_id or header.reply_to_msg_id
    author = _source(msg, chat, me.id)
    row = present(id=str(msg.id), ref=format_ref(me.id, chat, msg.id, topic),
                  sender=_identity(peers.get(author), author) if author is not None else None,
                  reasons=reasons or None,
                  date=datetime.fromtimestamp(msg.date, timezone.utc).isoformat(),
                  text=getattr(msg, "message", None) or None)
    if getattr(msg, "media", None):
        row["media"] = type(msg.media).__name__.removeprefix("MessageMedia").lower()
    add_rich(row, SimpleNamespace(_raw=msg), detail=detail)
    if detail and _parent(msg):
        row["reply_to"] = str(header.reply_to_msg_id)
    return row


def _input(peer_id, obj):
    from pyrogram.raw import types as t
    if isinstance(peer_id, t.PeerChat):
        return t.InputPeerChat(chat_id=peer_id.chat_id)
    access = getattr(obj, "access_hash", None)
    if access is None or getattr(obj, "min", False):
        return None
    if isinstance(peer_id, t.PeerUser):
        return t.InputPeerUser(user_id=peer_id.user_id, access_hash=access)
    return t.InputPeerChannel(channel_id=peer_id.channel_id, access_hash=access)


def _peers(result):
    from pyrogram import utils, raw
    peers = {user.id: user for user in result.users}
    for obj in result.chats:
        if isinstance(obj, (raw.types.Channel, raw.types.ChannelForbidden)):
            peers[utils.get_peer_id(raw.types.PeerChannel(channel_id=obj.id))] = obj
        else:
            peers[-obj.id] = obj
    return peers


def _relevant(dialog):
    return present(unread="dialog.unread_count" if dialog.unread_count else None,
                   mentions="dialog.unread_mentions_count" if dialog.unread_mentions_count else None,
                   marked="dialog.unread_mark" if dialog.unread_mark else None)


async def _review(app, me, peers, chat, dialog, top, can_read):
    from pyrogram import errors, raw, utils
    messages = {top.id: top} if top else {}
    gaps = set()
    extra = 0
    incoming = bool(top and not getattr(top, "out", False) and top.id > dialog.read_inbox_max_id)
    if (dialog.unread_count > int(incoming) or (incoming and _parent(top)) or
            dialog.unread_mentions_count > int(incoming and bool(_mention(top, me)))):
        target = _input(dialog.peer, peers.get(chat))
        if not can_read or target is None:
            gaps.add("rpc_limit" if not can_read else "peer_unavailable")
        else:
            extra = 1
            try:
                result = await app.invoke(raw.functions.messages.GetHistory(
                    peer=target, offset_id=0, offset_date=0, add_offset=0, limit=12,
                    min_id=0, max_id=0, hash=0), retries=0, sleep_threshold=0)
            except (errors.Forbidden, errors.ChannelPrivate, errors.PeerIdInvalid):
                # Only local visibility failures are recoverable. Propagate
                # flood/auth errors to the account-wide limiter and caller.
                gaps.add("history_unavailable")
            else:
                peers.update(_peers(result))
                for msg in result.messages[:12]:
                    if isinstance(msg, raw.types.MessageEmpty) or utils.get_peer_id(msg.peer_id) != chat:
                        gaps.add("message_unavailable")
                    elif msg.id <= dialog.top_message:
                        messages.setdefault(msg.id, msg)
    if dialog.top_message not in messages:
        gaps.add("latest_unavailable")
    elif _source(messages[dialog.top_message], chat, me.id) is None:
        gaps.add("sender_unavailable")
    proofs = {mid: _reasons(msg, chat, me, messages, gaps) for mid, msg in messages.items()
              if mid > dialog.read_inbox_max_id and not getattr(msg, "out", False)}
    if len(proofs) != dialog.unread_count:
        gaps.add("unread_unchecked")
    if sum(bool(p) for p in proofs.values()) < dialog.unread_mentions_count:
        gaps.add("mentions_unresolved")
    return messages, proofs, sorted(gaps), extra


async def inbox(app, command, args, account):
    # The fork's high-level get_dialogs iterator can issue unbounded follow-up
    # pages and fetch replies while parsing. Only use explicit single-page reads.
    from pyrogram import raw, utils
    bounds(args)
    position(args, 100)
    view = args.get("view", "brief")
    fields_for(view, None)
    cap, budget = args.get("scan_limit", 30), args.get("rpc_limit", 5)
    folder = args.get("folder", "main")
    folders = {"main": [0], "archive": [1], "all": [0, 1]}.get(folder)
    if (not folders or type(cap) is not int or not len(folders) <= cap <= 100 or
            type(budget) is not int or not 1 + len(folders) <= budget <= 8):
        raise HarnessError("INVALID_ARGUMENT", "Invalid inbox budget.",
                           "Use scan-limit 1..100 and rpc-limit 2..8 (all: at least 2 and 3).")
    me = await app.get_me()
    used = 1
    allowed = args.get("_allowed")
    candidates, peers = {}, {}
    scan_incomplete = False
    for number in folders:
        size = cap if len(folders) == 1 else (cap + 1 - number) // 2
        response = await app.invoke(raw.functions.messages.GetDialogs(
            offset_date=0, offset_id=0, offset_peer=raw.types.InputPeerEmpty(), hash=0,
            exclude_pinned=False, folder_id=number, limit=size), retries=0, sleep_threshold=0)
        used += 1
        peers.update(_peers(response))
        count = len(response.dialogs)
        scan_incomplete |= count > size or getattr(response, "count", count) != count
        tops = {(utils.get_peer_id(m.peer_id), m.id): m for m in response.messages
                if not isinstance(m, raw.types.MessageEmpty)}
        for dialog in response.dialogs[:size]:
            if not isinstance(dialog, raw.types.Dialog):
                scan_incomplete = True
                continue
            chat = utils.get_peer_id(dialog.peer)
            if allowed is not None and str(chat) not in allowed:
                continue
            if _relevant(dialog):
                top = tops.get((chat, dialog.top_message))
                candidates.setdefault(chat, (dialog, top, "archive" if number else "main"))

    def priority(chat):
        dialog, top, _ = candidates[chat]
        return (-bool(dialog.unread_mentions_count), -getattr(top, "date", 0), chat)

    partial = scan_incomplete
    ranked = []
    for chat in sorted(candidates, key=priority):
        dialog, top, source = candidates[chat]
        messages, proofs, gaps, extra = await _review(app, me, peers, chat, dialog, top, used < budget)
        used += extra
        partial |= bool(gaps)
        personal = any("mention" in p or "reply" in p for p in proofs.values())
        rank = (not personal, not bool(dialog.unread_mentions_count), not bool(dialog.unread_count),
                -getattr(top, "date", 0), chat)
        ranked.append((rank, chat, dialog, source, messages, proofs, gaps))

    def render(entry):
        _, chat, dialog, source, messages, proofs, gaps = entry

        def project(mid):
            return _message(messages[mid], chat, me, peers, proofs.get(mid), view == "detail")

        earlier = [project(mid) for mid in sorted(proofs, reverse=True) if mid != dialog.top_message and proofs[mid]]
        return present(chat=_identity(peers.get(chat), chat), folder=source, reasons=_relevant(dialog),
                       unread=dialog.unread_count, mentions=dialog.unread_mentions_count,
                       latest=project(dialog.top_message) if dialog.top_message in messages else None,
                       earlier=earlier or None, gaps=gaps or None)

    items = {(entry[1], entry[2].top_message): entry for entry in sorted(ranked)}
    scope = dict(args, _owner=str(me.id))
    data, meta = page(command, scope, account, items, render, partial=partial)
    meta.update(view=view, rpc_used=used, rpc_limit=budget, scan_limit=cap, scan_incomplete=scan_incomplete)
    return data, meta