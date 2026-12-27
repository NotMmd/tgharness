"""Resolve a bounded, read-only message context with explicit provenance."""
from ..core.errors import HarnessError, public_error
from ..core.links import parse_link
from ..core.views import fields_for, message_quote, peer, present, project, sender, sid, topic


async def _fetch(app, chat_id, mid):
    msg = await app.get_messages(chat_id, message_ids=mid, replies=0)
    if not msg or getattr(msg, "empty", False):
        raise HarnessError("NOT_FOUND", "Message is unavailable to this account.",
                           "Check the link and access. Do not assume deletion.")
    if msg.id != mid or getattr(msg.chat, "id", None) != chat_id:
        raise HarnessError("TARGET_MISMATCH", "Message or chat ID did not match.", "Check the original link.")
    return msg


async def linked_message(app, link, *, allowed=None):
    from ..core.mcp_scope import check_chat
    ref, thread, mid = parse_link(link)
    if isinstance(ref, int):
        check_chat(ref, allowed)
    chat = await app.get_chat(ref, force_full=False)
    if chat:
        check_chat(chat.id, allowed)
    if (not chat or getattr(getattr(chat, "type", None), "name", "") not in {"SUPERGROUP", "CHANNEL"}
            or (isinstance(ref, int) and chat.id != ref)):
        raise HarnessError("TARGET_MISMATCH", "Unexpected peer for this link.", "Check the chat and account.")
    msg = await _fetch(app, chat.id, mid)
    if thread is not None and thread != topic(msg):
        raise HarnessError("TOPIC_MISMATCH", "Topic ID does not match the message.", "Check the original topic link.")
    return chat, msg


async def resolve(app, link, *, allowed=None):
    chat, msg = await linked_message(app, link, allowed=allowed)
    target = present(chat=peer(chat), message_id=sid(msg.id), topic_id=sid(topic(msg)), link=msg.link)
    return target, msg


def _reply_kind(msg):
    header = getattr(getattr(msg, "_raw", None), "reply_to", None)
    if getattr(msg, "external_reply", None) or getattr(header, "reply_to_peer_id", None):
        return "external"
    # The fork also sets reply_to_message_id for topic routing headers.
    if getattr(header, "forum_topic", False) and not getattr(header, "reply_to_top_id", None):
        return "topic"
    return None


def _bundle_row(msg, fields):
    row = project(msg, fields | {"file", "album_id"})
    kind = _reply_kind(msg)
    if kind:
        row.pop("reply_to", None)
        row["reply_kind"] = kind
    quote = message_quote(msg, fields)
    if quote:
        row["quote"] = quote
    return row


def _same_source(target, msg):
    author = sender(target).get("id")
    return (author is not None and sender(msg).get("id") == author and topic(msg) == topic(target)
            and getattr(msg, "author_signature", None) == getattr(target, "author_signature", None))


def _adjacent(first, second):
    if getattr(first, "service", None) or getattr(second, "service", None):
        return False
    try:
        return 0 <= (second.date - first.date).total_seconds() <= 120
    except (AttributeError, TypeError):
        return False


def _sequence(target, window, around, data, seen, render):
    sequence = [target.id]
    for side, step in (("before", -1), ("after", 1)):
        prev = target
        for distance in range(1, around + 1):
            msg = window.get(target.id + step * distance)
            if not msg or not (_adjacent(prev, msg) if step == 1 else _adjacent(msg, prev)):
                break  # A hole, different speaker/topic or long pause ends this run.
            sequence.append(msg.id)
            if msg.id not in seen:
                data[side].append(render(msg))
            prev = msg
    data["before"].reverse()
    data["sequence_ids"] = [str(i) for i in sorted(sequence)]


async def _expand_bundle(app, target, around, data, seen, render, unavailable, stop):
    from .media import album_members, album_window
    from .threads import checked_topic

    mid, chat_id, tid = target.id, target.chat.id, topic(target)
    group = getattr(target, "media_group_id", None)
    wanted = set(range(max(1, mid - around), min(2**31, mid + around + 1))) - {mid}
    if group:
        wanted.update(album_window(target))
    window = None
    if wanted and stop:
        data["unavailable"].append({"role": "window", "code": "SKIPPED"})
    elif wanted:
        try:
            # One ID lookup for both sides and album, never one call per file.
            rows = await app.get_messages(chat_id, message_ids=sorted(wanted), replies=0)
            window = {m.id: m for m in rows if m and not m.empty and m.chat and m.chat.id == chat_id
                      and m.id in wanted and _same_source(target, m)}
        except Exception as exc:
            stop = unavailable("window", exc)
    _sequence(target, window or {}, around, data, seen, render)

    if group:
        album = data["album"] = {"album_id": sid(group), "message_ids": [str(mid)], "members": [],
                                 "coverage": "visible_members_only"}
        if window is None:
            data["unavailable"].append({"role": "album", "code": "SKIPPED"})
        else:
            try:
                members = album_members(target, window.values())
                album["message_ids"] = [str(m.id) for m in members]
                album["members"] = [render(m) for m in members if m.id not in seen]
            except Exception as exc:
                stop = unavailable("album", exc)

    if tid is not None:
        data["topic"] = {"topic_id": sid(tid)}
        if stop:
            data["unavailable"].append({"role": "topic", "code": "SKIPPED"})
        elif getattr(target.chat, "is_forum", False):
            try:
                item = await checked_topic(app, chat_id, tid)
                data["topic"]["name"] = item.name
            except Exception as exc:
                unavailable("topic", exc)


async def message_context(app, link, parents=2, around=2, view="brief", *, allowed=None, bundle=False):
    if not 0 <= parents <= 8 or not 0 <= around <= 10:
        raise HarnessError("INVALID_ARGUMENT", "Context depth out of range.",
                           "Use --parents 0..8 and --around 0..10.")
    fields = fields_for(view, None)
    location, target = await resolve(app, link, allowed=allowed)
    chat_id = target.chat.id
    people, missing = {}, []
    seen = set()

    def render(msg):
        seen.add(msg.id)
        author = sender(msg)
        if author.get("id"):
            people[author["id"]] = author
        row = _bundle_row(msg, fields) if bundle else project(msg, fields)
        if bundle and row.get("rich_partial"):
            missing.append({"role": "rich_message", "id": sid(msg.id), "code": "RICH_PARTIAL"})
        return row

    def unavailable(role, exc, mid=None):
        error = public_error(exc, "context")
        missing.append(present(role=role, id=sid(mid), code=error["code"], retry_after=error.get("retry_after")))
        return error["code"] in {"FLOOD_WAIT", "FLOOD_PREMIUM_WAIT", "ACCESS_DENIED", "AUTH_REQUIRED", "NETWORK_ERROR"}

    data = {"chat": location["chat"], "target": render(target), "parents": [], "before": [], "after": [],
            "senders": people, "unavailable": missing}
    current, stop = target, False
    for _ in range(parents):
        parent = getattr(current, "reply_to_message_id", None)
        kind = _reply_kind(current) if bundle else None
        if kind == "topic":
            break
        if kind == "external" or getattr(current, "external_reply", None):
            missing.append({"role": "parent", "code": "EXTERNAL_REPLY"})
            break
        if not parent:
            break
        if parent in seen:
            missing.append({"role": "parent", "id": str(parent), "code": "REPLY_CYCLE"})
            break
        try:
            current = await _fetch(app, chat_id, parent)
        except Exception as exc:
            stop = unavailable("parent", exc, parent)
            break
        if bundle and topic(current) != topic(target):
            missing.append({"role": "parent", "id": str(parent), "code": "TOPIC_MISMATCH"})
            break
        data["parents"].append(render(current))

    if bundle:
        await _expand_bundle(app, target, around, data, seen, render, unavailable, stop)
    sides = ("before", "after") if around and not bundle else ()
    for side in sides:
        if stop:
            missing.append({"role": side, "code": "SKIPPED"})
            continue
        newer = side == "after"
        try:
            async for msg in app.get_chat_history(chat_id, limit=around, reverse=newer, is_scheduled=False,
                                                  min_id=target.id if newer else 0, max_id=0 if newer else target.id):
                if getattr(msg, "empty", False) or msg.id in seen or msg.chat.id != chat_id:
                    continue
                if (msg.id > target.id) != newer or topic(msg) != topic(target):
                    continue
                data[side].append(render(msg))
        except Exception as exc:
            stop = unavailable(side, exc)
        if not newer:
            data[side].reverse()
    meta = {"view": view, "partial": bool(missing)}
    for gap in missing:
        if gap["code"] in {"FLOOD_WAIT", "FLOOD_PREMIUM_WAIT"} and gap.get("retry_after"):
            meta["telegram_wait_seconds"] = gap["retry_after"]
    return data, meta
