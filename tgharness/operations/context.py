"""Resolve a bounded, read-only message context with explicit provenance."""
from ..core.errors import HarnessError, public_error
from ..core.links import parse_link
from ..core.views import fields_for, peer, present, project, sender, sid, topic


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


async def message_context(app, link, parents=2, around=2, view="brief", *, allowed=None):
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
        return project(msg, fields)

    def unavailable(role, exc, mid=None):
        error = public_error(exc, "context")
        missing.append(present(role=role, id=sid(mid), code=error["code"], retry_after=error.get("retry_after")))
        return error["code"] in {"FLOOD_WAIT", "FLOOD_PREMIUM_WAIT", "ACCESS_DENIED", "AUTH_REQUIRED", "NETWORK_ERROR"}

    data = {"chat": location["chat"], "target": render(target), "parents": [], "before": [], "after": [],
            "senders": people, "unavailable": missing}
    current, stop = target, False
    for _ in range(parents):
        parent = getattr(current, "reply_to_message_id", None)
        if getattr(current, "external_reply", None):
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
        data["parents"].append(render(current))

    for side in ("before", "after"):
        if not around:
            break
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
