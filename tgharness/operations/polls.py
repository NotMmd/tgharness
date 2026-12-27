"""Reviewed native polls and aggregate snapshots. Never enumerate voters or vote."""
from ..core.errors import HarnessError
from .threads import checked_chat, checked_id, reference


def media_of(msg):
    from pyrogram.raw.types import MessageMediaPoll
    if not isinstance(msg.media, MessageMediaPoll):
        raise HarnessError("NOT_POLL", "This message is not a poll.", "Check the chat and message ID.")
    return msg.media


def definition(poll):
    return dict(question=poll.question.text, options=[a.text.text for a in poll.answers],
                anonymous=not poll.public_voters, multiple_choice=bool(poll.multiple_choice),
                open_period=poll.close_period)


async def results(app, command, args, account):
    from .transfer import read
    mid = checked_id(args["message_id"])
    chat = await checked_chat(app, args["chat_id"])
    msg = await read(app, await app.resolve_peer(chat.id), chat.id, mid)
    media = media_of(msg)
    poll, stats = media.poll, media.results
    snapshot = definition(poll)
    # This fork's high-level projection joins rows by position and defaults to zero.
    # Raw option bytes are opaque. Never infer counts from recent voter lists.
    hidden = bool(poll.hide_results_until_close and not poll.closed)
    rows = stats.results or []
    keys = {a.option for a in poll.answers}
    counts = {row.option: row.voters for row in rows}
    if hidden or stats.min or len(keys) != len(poll.answers) or len(counts) != len(rows) or not counts.keys() <= keys:
        counts = {}
    total = None if hidden else stats.total_voters
    complete = total is not None and all(counts.get(k) is not None for k in keys)
    snapshot.update(reference(chat.id, mid), poll_id=str(poll.id), closed=bool(poll.closed),
                    quiz=bool(poll.quiz), close_date=poll.close_date, total_voters=total,
                    counts="hidden" if hidden else "complete" if complete else "incomplete",
                    options=[dict(text=a.text.text, votes=counts.get(a.option)) for a in poll.answers])
    return snapshot, {}


def requested(args):
    def valid(text, limit):
        return (isinstance(text, str) and text.strip() and len(text) <= limit and "\x00" not in text
                and not any(0xD800 <= ord(c) <= 0xDFFF for c in text))

    question, options, period = args.get("question"), args.get("options"), args.get("open_period")
    public, multiple = args.get("public_voters", False), args.get("multiple_choice", False)
    if (args.keys() - {"operation", "execute", "chat_id", "topic", "disable_notification", "question", "options",
                       "open_period", "public_voters", "multiple_choice"}
            or not valid(question, 255) or not isinstance(options, list) or not 2 <= len(options) <= 12
            or not all(valid(label, 100) for label in options) or len({s.strip() for s in options}) != len(options)
            or type(public) is not bool or type(multiple) is not bool
            or (period is not None and (type(period) is not int or not 5 <= period <= 2628000))):
        raise HarnessError("INVALID_ARGUMENT", "Invalid poll.", "Check question, distinct options and open_period in schema send-poll.")
    return dict(question=question, options=options, anonymous=not public, multiple_choice=multiple, open_period=period)


def owned(msg, poll, effect):
    from pyrogram.raw import types as r
    if not msg.out or not poll.creator or msg.fwd_from or msg.via_bot_id or msg.via_business_bot_id:
        return False
    if isinstance(msg.from_id, r.PeerUser):
        return str(msg.from_id.user_id) == effect["sender_id"]
    return msg.post and msg.from_id is None


def plain_poll(msg, media):
    poll = media.poll
    return not (poll.quiz or poll.open_answers or poll.shuffle_answers or media.attached_media or msg.message
                or msg.reply_markup or msg.rich_message or poll.question.entities
                or any(a.media or a.text.entities for a in poll.answers))


async def closing(app, effect, args, peer):
    from pyrogram import raw
    from ..core.policy import invalid
    from .transfer import read, topic
    if args.keys() - {"operation", "execute", "chat_id", "message_id", "topic"}:
        raise invalid()
    mid = checked_id(args.get("message_id"))
    msg = await read(app, peer, int(effect["chat_id"]), mid)
    media = media_of(msg)
    poll = media.poll
    if effect["topic"] is not None and topic(msg) != effect["topic"]:
        raise HarnessError("TOPIC_MISMATCH", "Different poll topic.", "Check the original topic.")
    if not owned(msg, poll, effect):
        raise HarnessError("NOT_AUTHOR", "Only your original polls can be closed.", "Check the sender and poll creator.")
    if poll.closed:
        raise HarnessError("POLL_CLOSED", "Poll already closed.", "Use poll-results instead.")
    if not plain_poll(msg, media):
        raise HarnessError("UNSUPPORTED_MESSAGE", "Expected a plain regular poll.", "Use poll-results to read it.")
    effect.update(message_id=str(mid), poll_id=str(poll.id), poll=definition(poll), topic=topic(msg),
                  close_date=poll.close_date, date=msg.date, hide_results_until_close=bool(poll.hide_results_until_close),
                  irreversible=True)
    r = raw.types
    closed = r.Poll(id=poll.id, hash=poll.hash, closed=True, question=r.TextWithEntities(text="", entities=[]), answers=[])
    query = raw.functions.messages.EditMessage(peer=peer, id=mid, media=r.InputMediaPoll(poll=closed))
    query.write()
    return effect, query


async def prepare(app, effect, args, chat):
    from pyrogram import raw
    from ..core.policy import verified_peer
    from .transfer import destination
    r, f = raw.types, raw.functions.messages
    peer = await verified_peer(app, effect)
    thread = effect["topic"]
    if thread is not None:
        checked_id(thread)
    if effect["operation"] == "close_poll":
        return await closing(app, effect, args, peer)
    spec = requested(args)
    if chat.type.name not in {"GROUP", "SUPERGROUP", "CHANNEL"} or (not spec["anonymous"] and chat.type.name == "CHANNEL"):
        raise HarnessError("UNSUPPORTED_SCOPE", "Use a group or an anonymous channel poll.", "Check the chat type and privacy.")
    rights = await destination(app, chat, peer, int(effect["sender_id"]))
    if rights is not None and rights.can_send_polls is not True:
        raise HarnessError("ACCESS_DENIED", "Poll posting is not allowed.", "Check poll permissions.")

    def plain(text):
        return r.TextWithEntities(text=text, entities=[])

    poll = r.Poll(id=app.rnd_id(), hash=0, question=plain(spec["question"]),
                  answers=[r.InputPollAnswer(text=plain(label)) for label in spec["options"]],
                  multiple_choice=spec["multiple_choice"], public_voters=not spec["anonymous"],
                  close_period=spec["open_period"])
    query = f.SendMedia(peer=peer, media=r.InputMediaPoll(poll=poll), message="", random_id=app.rnd_id(),
                        silent=effect["silent"], reply_to=r.InputReplyToMessage(reply_to_msg_id=thread) if thread else None)
    query.write()
    return dict(effect, poll=spec), query


async def execute(app, effect, query, data):
    from pyrogram.raw import types as r
    from .transfer import read, topic
    closing_poll = effect["operation"] == "close_poll"
    if closing_poll:
        data.update(message_id=effect["message_id"], poll_id=effect["poll_id"])
    response = await app.invoke(query, retries=0, sleep_threshold=0)
    if closing_poll:
        if not any(isinstance(u, r.UpdateMessagePoll) and str(u.poll_id) == effect["poll_id"]
                   for u in getattr(response, "updates", ())):
            return
        data["status"] = "submitted_unverified"
        msg = await read(app, query.peer, int(effect["chat_id"]), query.id)
        poll = media_of(msg).poll
        if (poll.closed and str(poll.id) == effect["poll_id"] and topic(msg) == effect["topic"]
                and definition(poll) == effect["poll"] and msg.date == effect["date"]):
            data.update(status="verified", verification="poll_closed")
        return
    ids = [u.id for u in getattr(response, "updates", ()) if isinstance(u, r.UpdateMessageID)
           and u.random_id == query.random_id]
    if len(ids) != 1 or not 0 < ids[0] < 2**31:
        return
    mid = ids[0]
    data.update(status="submitted_unverified", message_id=str(mid))
    msg = await read(app, query.peer, int(effect["chat_id"]), mid)
    media = media_of(msg)
    poll = media.poll
    if (not owned(msg, poll, effect) or topic(msg) != effect["topic"] or not plain_poll(msg, media)
            or poll.closed or poll.hide_results_until_close or poll.revoting_disabled or poll.subscribers_only
            or poll.countries_iso2 or definition(poll) != effect["poll"]
            or (poll.close_date is not None and poll.close_date != msg.date + (poll.close_period or 0))):
        return
    data.update(status="verified", verification="poll_definition", poll_id=str(poll.id), close_date=poll.close_date)
