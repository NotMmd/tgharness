"""Resolve a bounded, read-only message context with explicit provenance."""
from ..core.errors import HarnessError, public_error
from ..core.links import parse_target
from ..core.views import fields_for, message_quote, peer, present, project, sender, sid, topic


async def _fetch(app, chat_id, mid):
    msg = await app.get_messages(chat_id, message_ids=mid, replies=0)
    if not msg or getattr(msg, "empty", False):
        raise HarnessError("NOT_FOUND", "Message is unavailable to this account.",
                           "Check the link and access. Do not assume deletion.")
    if msg.id != mid or getattr(msg.chat, "id", None) != chat_id:
        raise HarnessError("TARGET_MISMATCH", "Message or chat ID did not match.", "Check the original link.")
    return msg


async def discussion_root(app, chat, mid):
    try:
        root = await app.get_discussion_message(chat.id, mid)
    except IndexError:  # PyroTGFork indexes the first result even for an empty response.
        root = None
    group_id = getattr(getattr(root, "chat", None), "id", None)
    if not group_id or group_id == chat.id or root.empty or not root.id:
        raise HarnessError("NO_DISCUSSION", "No linked discussion is visible.", "Check access to the group.")
    return root


async def _comment(app, chat, mid, comment, allowed, full):
    from ..core.mcp_scope import check_chat
    from .threads import checked_chat, reference

    if chat.type.name != "CHANNEL":
        raise HarnessError("INVALID_LINK", "Comments require a channel post.", "Check the original link.")
    root = await discussion_root(app, chat, mid)
    group_id = root.chat.id
    check_chat(group_id, allowed)
    group = await checked_chat(app, group_id, full=full)
    if group.type.name != "SUPERGROUP":
        raise HarnessError("TARGET_MISMATCH", "Unexpected discussion peer.", "Check the original link.")
    msg = await _fetch(app, group.id, comment)
    header = getattr(getattr(msg, "_raw", None), "reply_to", None)
    top = getattr(header, "reply_to_top_id", None)
    parent = getattr(header, "reply_to_msg_id", None) or getattr(msg, "reply_to_message_id", None)
    if msg.id == root.id or _reply_kind(msg) or (top or parent) != root.id:
        raise HarnessError("COMMENT_MISMATCH", "Cannot verify this comment belongs to the post.",
                           "Check the comment link. Do not substitute the original post.")
    return group, msg, {"source": reference(chat.id, mid), "root": reference(group.id, root.id)}


async def chat_metadata(app, ref, *, full):
    if full:
        from pyrogram.client import Client
        if getattr(app.get_chat, "__func__", None) is Client.get_chat:
            # Chat._parse_full eagerly downloads the pin. Only suppress that
            # nested lookup; the scoped target still uses the original client.
            class MetadataOnly:
                def __getattr__(self, name):
                    return getattr(app, name)

                async def get_messages(self, chat_id, message_ids):
                    return None

            return await Client.get_chat(MetadataOnly(), ref, force_full=True)
    return await app.get_chat(ref, force_full=full)


async def _locate(app, link, *, allowed=None, full=False):
    from ..core.mcp_scope import check_chat
    ref, thread, mid, comment = parse_target(link)
    if isinstance(ref, int):
        check_chat(ref, allowed)
    chat = await chat_metadata(app, ref, full=full and comment is None)
    if chat:
        check_chat(chat.id, allowed)
    if (not chat or getattr(getattr(chat, "type", None), "name", "") not in {"SUPERGROUP", "CHANNEL"}
            or (isinstance(ref, int) and chat.id != ref)):
        raise HarnessError("TARGET_MISMATCH", "Unexpected peer for this link.", "Check the chat and account.")
    if comment is not None:
        return await _comment(app, chat, mid, comment, allowed, full)
    msg = await _fetch(app, chat.id, mid)
    if thread is not None and thread != topic(msg):
        raise HarnessError("TOPIC_MISMATCH", "Topic ID does not match the message.", "Check the original topic link.")
    return chat, msg, None


async def linked_message(app, link, *, allowed=None, full=False):
    chat, msg, _ = await _locate(app, link, allowed=allowed, full=full)
    return chat, msg


def _actions(chat, msg, allowed, discussion):
    from .media import KINDS
    address = {"chat_id": sid(chat.id), "message_id": msg.id}
    actions = [{"op": "inspect", "args": address}]
    if chat.type.name != "CHANNEL" or allowed is None or "*" in allowed:
        root_id = int(discussion["root"]["message_id"]) if discussion else msg.id
        actions.append({"op": "replies", "args": dict(address, message_id=root_id)})
    if getattr(chat, "is_forum", False) and topic(msg):
        actions.append({"op": "thread", "args": {"chat_id": sid(chat.id), "topic_id": topic(msg)}})
    if any(getattr(msg, name, None) for name in KINDS):
        actions.append({"op": "media_info", "args": address})
        if getattr(msg, "media_group_id", None):
            actions.append({"op": "album", "args": address})
    return actions


async def resolve(app, link, *, allowed=None):
    chat, msg, discussion = await _locate(app, link, allowed=allowed)
    kind = "comment" if discussion else ("topic_message" if topic(msg) else "message")
    access = "private_link" if link.removeprefix("https://").startswith("t.me/c/") else "public_link"
    target = present(chat=peer(chat), message_id=sid(msg.id), topic_id=sid(topic(msg)),
                     link=getattr(msg, "link", None), kind=kind, access=access,
                     actions=_actions(chat, msg, allowed, discussion), **(discussion or {}))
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
    # Preserve the adaptive plan and its entity labels when it already covers both.
    row = project(msg, fields if {"file", "album_id"} <= fields else fields | {"file", "album_id"})
    if "quote" not in fields:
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


async def _expand_bundle(app, target, around, data, seen, render, unavailable, stop, *, focus, known):
    from .media import album_members, album_window
    from .threads import checked_topic

    mid, chat_id, tid = target.id, target.chat.id, topic(target)
    group = getattr(target, "media_group_id", None) if focus in (None, "album", "auto") else None
    wanted = set(range(max(1, mid - around), min(2**31, mid + around + 1))) - {mid}
    if group:
        wanted.update(album_window(target))
    # Keep the album anchor recheck, but never look up a parent twice.
    wanted.difference_update(known)
    window = None if wanted else {}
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
    if window is not None:
        window.update({i: m for i, m in known.items() if m and _same_source(target, m)})
    if not focus:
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

    if tid is not None and focus in (None, "topic", "auto"):
        data["topic"] = {"topic_id": sid(tid)}
        if stop:
            data["unavailable"].append({"role": "topic", "code": "SKIPPED"})
        elif getattr(target.chat, "is_forum", False):
            try:
                item = await checked_topic(app, chat_id, tid)
                data["topic"]["name"] = item.name
            except Exception as exc:
                unavailable("topic", exc)


async def message_context(app, link, parents=None, around=None, view="brief", *, allowed=None, bundle=False,
                          focus=None, with_version=False):
    if focus is not None:
        if (focus not in ("auto", "quote", "reply", "album", "topic") or bundle
                or parents is not None or around is not None):
            raise HarnessError("INVALID_ARGUMENT", "Incompatible context options.",
                               "Choose one focus without bundle, parents or around.")
        parents, around = int(focus in ("reply", "auto")), 0
    else:
        parents = 2 if parents is None else parents
        around = 2 if around is None else around
    if not 0 <= parents <= 8 or not 0 <= around <= 10:
        raise HarnessError("INVALID_ARGUMENT", "Context depth out of range.",
                           "Use --parents 0..8 and --around 0..10.")
    fields = fields_for(view, None)
    if focus and isinstance(link, str) and link.startswith("m1:"):
        from ..core.refs import target as resolve_ref
        chat, target, owner = await resolve_ref(app, {"ref": link, "_allowed": allowed})
    else:
        chat, target = await linked_message(app, link, allowed=allowed)
        owner = (await app.get_me()).id if with_version else None
    chat_id = target.chat.id
    people, missing = {}, []
    seen = set()

    def render(msg):
        seen.add(msg.id)
        author = sender(msg)
        if author.get("id"):
            people[author["id"]] = author
        row = _bundle_row(msg, fields) if bundle or focus else project(msg, fields)
        if with_version and msg is target:
            from ..core.views import observed_version
            row["target_version"] = observed_version(msg, owner, fields=fields, row=row)
        kind = _reply_kind(msg)
        if kind:
            row.pop("reply_to", None)
            row["reply_kind"] = kind
        if (bundle or focus) and row.get("rich_partial"):
            missing.append({"role": "rich_message", "id": sid(msg.id), "code": "RICH_PARTIAL"})
        return row

    def unavailable(role, exc, mid=None):
        error = public_error(exc, "context")
        missing.append(present(role=role, id=sid(mid), code=error["code"], retry_after=error.get("retry_after")))
        return error["code"] in {"FLOOD_WAIT", "FLOOD_PREMIUM_WAIT", "ACCESS_DENIED", "AUTH_REQUIRED", "NETWORK_ERROR"}

    data = {"chat": peer(chat), "target": render(target), "parents": [], "before": [], "after": [],
            "senders": people, "unavailable": missing}
    current, stop = target, False
    known = {}
    for _ in range(parents):
        parent = getattr(current, "reply_to_message_id", None)
        kind = _reply_kind(current)
        if kind == "topic":
            break
        if kind == "external":
            missing.append({"role": "parent", "code": "EXTERNAL_REPLY"})
            break
        if not parent:
            break
        if parent in seen:
            missing.append({"role": "parent", "id": str(parent), "code": "REPLY_CYCLE"})
            break
        if bundle or focus:
            known[parent] = None
        try:
            current = await _fetch(app, chat_id, parent)
        except Exception as exc:
            stop = unavailable("parent", exc, parent)
            break
        if topic(current) != topic(target):
            missing.append({"role": "parent", "id": str(parent), "code": "TOPIC_MISMATCH"})
            break
        if bundle or focus:
            known[parent] = current
        data["parents"].append(render(current))

    if bundle or focus in ("auto", "album", "topic"):
        await _expand_bundle(app, target, around, data, seen, render, unavailable, stop, focus=focus, known=known)
    sides = ("before", "after") if around and not bundle else ()
    for side in sides:
        if stop:
            missing.append({"role": side, "code": "SKIPPED"})
            continue
        newer = side == "after"
        try:
            from ..core.history import history_window
            from .pages import INCOMPLETE
            async for msg in history_window(app, chat_id, around, target.id if newer else 0,
                                            0 if newer else target.id, newer):
                if msg is INCOMPLETE:
                    missing.append({"role": side, "code": "HISTORY_GAP"})
                    continue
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
    if focus:
        meta["focus"] = focus
    for gap in missing:
        if gap["code"] in {"FLOOD_WAIT", "FLOOD_PREMIUM_WAIT"} and gap.get("retry_after"):
            meta["telegram_wait_seconds"] = gap["retry_after"]
    return data, meta
