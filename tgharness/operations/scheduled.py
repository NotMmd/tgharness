"""Review a Telegram queue operation. Queue evidence never proves delivery."""
from datetime import datetime, timezone
from io import BytesIO
import re
import time

from ..core.errors import HarnessError
from ..core.policy import invalid, verified_peer

AT = (r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
      r"(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])$")


def check_time(stamp):
    # Telegram may deliver nearly-due requests immediately. Leave a local margin.
    if not (0 < stamp < 2147483646 and 60 <= stamp - time.time() <= 365 * 86400):
        raise HarnessError("INVALID_SCHEDULE", "Time outside the supported schedule window.",
                           "Choose a time 60 seconds to 365 days ahead and review again.")


def parse_time(at):
    try:
        if not isinstance(at, str) or not re.fullmatch(AT, at) or at.endswith("-00:00"):
            raise ValueError
        stamp = int(datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp())
    except (ValueError, OverflowError, OSError):
        raise HarnessError("INVALID_SCHEDULE", "Expected a date with explicit UTC offset.",
                           "Use YYYY-MM-DDTHH:MM:SSZ or YYYY-MM-DDTHH:MM:SS+03:30.") from None
    check_time(stamp)
    return stamp


async def prepare(app, effect, args, chat):
    from pyrogram import raw, enums
    from pyrogram.raw.core import TLObject
    topic = effect["topic"]
    if (bool(chat.is_forum) != (topic is not None) or (topic or 0) >= 2**31
            or chat.type == enums.ChatType.CHANNEL):
        raise HarnessError("SCHEDULE_SCOPE", "Use a personal chat or group, with an explicit topic for forums.",
                           "Check the chat and topic. Channel identities are not supported.")
    op = effect["operation"]
    allowed = {"operation", "execute", "chat_id", "topic"}
    allowed.update(("text", "disable_notification") if op == "schedule" else ("scheduled_id",))
    stamp = None
    if op != "cancel_scheduled":
        allowed.add("at")
        stamp = parse_time(args.get("at"))
        effect.update(at=args["at"], scheduled_at=stamp, at_utc=datetime.fromtimestamp(stamp, timezone.utc).isoformat())
    if args.keys() - allowed:
        raise invalid()
    peer = await verified_peer(app, effect)
    f = raw.functions.messages
    if op == "schedule":
        text = args.get("text")
        if (not isinstance(text, str) or not text.strip() or len(text) > 4096
                or "\x00" in text or any(0xD800 <= ord(c) <= 0xDFFF for c in text)):
            raise invalid()
        effect.update(text=text, link_preview=False)
        route = raw.types.InputReplyToMessage(reply_to_msg_id=topic, top_msg_id=topic) if topic else None
        query = f.SendMessage(peer=peer, message=text, random_id=app.rnd_id(), no_webpage=True,
                              silent=effect["silent"], reply_to=route, schedule_date=stamp)
    else:
        mid = args.get("scheduled_id")
        if type(mid) is not int or not 0 < mid < 2**31:
            raise invalid()
        before = await queued(app, peer, mid, effect)
        check_time(before["date"])
        effect.update(scheduled_id=mid, before=before, silent=before["silent"])
        if op == "cancel_scheduled":
            query = f.DeleteScheduledMessages(peer=peer, id=[mid])
        else:
            if stamp == before["date"]:
                raise HarnessError("NO_CHANGE", "Time already matches.", "No change needed.")
            # Omit the body: only move the existing queue entry, never send a replacement.
            query = f.EditMessage(peer=peer, id=mid, schedule_date=stamp)
    buf = BytesIO(query.write())
    decoded = TLObject.read(buf)
    if buf.read() or not isinstance(decoded, type(query)) or decoded.peer.write() != peer.write():
        raise invalid()
    if op == "schedule" and (decoded.message != text or decoded.random_id != query.random_id
                             or bool(decoded.silent) != effect["silent"] or decoded.clear_draft or not decoded.no_webpage
                             or getattr(decoded.reply_to, "top_msg_id", None) != topic
                             or getattr(decoded.reply_to, "reply_to_msg_id", None) != topic):
        raise invalid()
    if stamp is not None and decoded.schedule_date != stamp:
        raise invalid()
    if op != "schedule" and decoded.id != query.id:
        raise invalid()
    return effect, query


async def queued(app, peer, mid, effect):
    from pyrogram import raw
    from .mutations import fetch, snapshot
    query = raw.functions.messages.GetScheduledMessages(peer=peer, id=[mid])
    msg = await fetch(app, query, int(effect["chat_id"]), mid)
    info = snapshot(msg, effect)
    header = msg.reply_to
    extra_reply = header is not None and (
        not isinstance(header, raw.types.MessageReplyHeader) or not header.forum_topic or header.reply_to_peer_id
        or header.reply_to_scheduled or header.reply_from or header.reply_media or header.quote or header.quote_entities
        or header.quote_text is not None or header.quote_offset is not None or header.todo_item_id is not None
        or header.poll_option is not None)
    if (extra_reply or msg.from_scheduled or msg.schedule_repeat_period or msg.effect or msg.paid_message_stars
            or info["topic"] != effect["topic"] or info["reply_to"] != effect["topic"]):
        raise HarnessError("UNSUPPORTED_MESSAGE", "Expected one ordinary queued text, not a reply or repeat.",
                           "Inspect history --scheduled. Do not switch to a regular message ID.")
    info["text"] = info.pop("before")
    return dict(info, silent=bool(msg.silent))


async def execute(app, effect, query, data):
    from pyrogram import raw, utils
    r = raw.types
    op = effect["operation"]
    mid = effect.get("scheduled_id")
    data.update(status="not_applied", delivery="unconfirmed")
    if mid is not None:
        data.update(scheduled_id=mid, previous_at=effect["before"]["date"])
        if await queued(app, query.peer, mid, effect) != effect["before"]:
            return
        check_time(data["previous_at"])
    if op != "cancel_scheduled":
        data["scheduled_at"] = effect["scheduled_at"]
        check_time(data["scheduled_at"])
    data["status"] = "outcome_unknown"
    result = await app.invoke(query, retries=0, sleep_threshold=0)
    updates = getattr(result, "updates", ())
    chat = int(effect["chat_id"])
    if op == "cancel_scheduled":
        # A queue removal can also mean Telegram just sent the message.
        removals = [u for u in updates if isinstance(u, r.UpdateDeleteScheduledMessages)
                    and utils.get_peer_id(u.peer) == chat and mid in u.messages]
        if len(removals) != 1 or removals[0].messages != [mid] or removals[0].sent_messages:
            return
        data["status"] = "submitted_unverified"
        history = raw.functions.messages.GetScheduledHistory(peer=query.peer, hash=0)
        page = await app.invoke(history, retries=0, sleep_threshold=0)
        if isinstance(page, r.messages.Messages) and all(
                isinstance(m, r.Message) and utils.get_peer_id(m.peer_id) == chat and m.id != mid for m in page.messages):
            data.update(status="verified", verification="cancelled")
        return
    if op == "schedule":
        ids = [u.id for u in updates if isinstance(u, r.UpdateMessageID) and u.random_id == query.random_id]
        if len(ids) != 1 or not 0 < ids[0] < 2**31:
            return
        mid = ids[0]
        text = effect["text"]
    else:
        text = effect["before"]["text"]
    rows = [u.message for u in updates if isinstance(u, r.UpdateNewScheduledMessage)
            and isinstance(u.message, r.Message) and u.message.id == mid and utils.get_peer_id(u.message.peer_id) == chat]
    if len(rows) != 1 or rows[0].date != effect["scheduled_at"] or rows[0].message != text:
        return
    data.update(status="submitted_unverified", scheduled_id=mid)
    after = await queued(app, query.peer, mid, effect)
    if (after["text"] == text and after["date"] == effect["scheduled_at"] and after["silent"] == effect["silent"]):
        data.update(status="verified", verification="scheduled" if op == "schedule" else "rescheduled")
