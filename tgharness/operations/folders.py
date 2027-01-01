"""Account-level custom Telegram dialog filters. No chat mutation RPCs."""
from ..core.errors import HarnessError

CATEGORIES = ("contacts", "non_contacts", "groups", "broadcasts", "bots")
RULES = CATEGORIES + ("exclude_muted", "exclude_read", "exclude_archived")
LISTS = ("pinned", "include", "exclude")


def invalid():
    return HarnessError("INVALID_ARGUMENT", "Invalid folder selection or change.",
                        "Check folders and examples manage-folder. Use a numeric custom folder ID.")


def mismatch():
    return HarnessError("TARGET_MISMATCH", "Cannot verify custom folders or peer.",
                        "Check the selected account and inspect folders again.")


def peer_id(peer, uid):
    from pyrogram import raw, utils
    r = raw.types
    if isinstance(peer, r.InputPeerSelf):
        return str(uid)
    if isinstance(peer, r.InputPeerUser):
        return str(peer.user_id)
    if isinstance(peer, r.InputPeerChat):
        return str(-peer.chat_id)
    if isinstance(peer, r.InputPeerChannel):
        return str(utils.get_peer_id(r.PeerChannel(channel_id=peer.channel_id)))
    raise mismatch()


async def identity(app):
    uid = getattr(await app.get_me(), "id", None)
    if type(uid) is not int or uid <= 0:
        raise mismatch()
    return uid


async def resolved_id(app, peer):
    from pyrogram.raw.types import InputPeerSelf
    if isinstance(peer, InputPeerSelf) or peer in ("me", "self"):
        return getattr(getattr(app, "me", None), "id", None) or await identity(app)
    return int(peer_id(peer, None))


async def snapshot(app):
    from pyrogram import raw
    r = raw.types
    response = await app.invoke(raw.functions.messages.GetDialogFilters(), retries=0, sleep_threshold=0)
    if not isinstance(response, r.messages.DialogFilters) or not isinstance(response.filters, list):
        raise mismatch()
    rows = {}
    for row in response.filters:
        if isinstance(row, r.DialogFilterDefault):
            continue
        if not isinstance(row, (r.DialogFilter, r.DialogFilterChatlist)) or row.id < 2 or row.id in rows:
            raise mismatch()
        rows[row.id] = row
    return rows


def describe(row, uid, detail=True):
    from pyrogram import raw
    rules = [key for key in RULES if getattr(row, key, False)]
    result = dict(folder_id=row.id, title=row.title.text, shared=isinstance(row, raw.types.DialogFilterChatlist),
                  rules=rules, explicit_count=len(row.pinned_peers) + len(row.include_peers))
    if detail:
        for name in LISTS:
            result[name] = [peer_id(p, uid) for p in getattr(row, name + "_peers", [])]
        result.update(color=row.color, emoticon=row.emoticon, title_noanimate=bool(row.title_noanimate))
    return result


async def folders(app, command, args, account):
    fid, query = args.get("folder_id"), args.get("query")
    if fid is not None and (type(fid) is not int or not 2 <= fid < 2**31):
        raise invalid()
    if query is not None and (not isinstance(query, str) or not query.strip() or len(query) > 128):
        raise invalid()
    uid = await identity(app)
    rows = await snapshot(app)
    data = [describe(row, uid, args.get("view") == "detail") for row in rows.values()
            if (fid is None or row.id == fid) and (not query or query.casefold() in row.title.text.casefold())]
    return data, {"count": len(data), "membership": "explicit_overrides_and_rules"}


def state(row, uid):
    if row is None:
        return None
    import hashlib
    # Covers entity-only title edits without exposing raw TL objects or peer access hashes.
    return dict(describe(row, uid), title_revision=hashlib.sha256(row.title.write()).hexdigest())


def membership(row, uid, action, peer, before):
    from copy import copy
    target = peer_id(peer, uid)
    explicit = target in before["pinned"] or target in before["include"]
    dynamic = any(key in before["rules"] for key in CATEGORIES)
    if ((action == "add" and explicit) or (action == "remove" and
            (target in before["exclude"] or not (explicit or dynamic)))):
        raise HarnessError("NO_CHANGE", "Folder already has this override.", "No change is necessary.")
    updated = copy(row)
    for key in LISTS:
        field = key + "_peers"
        setattr(updated, field, [p for p in getattr(row, field) if peer_id(p, uid) != target])
    if action == "add":
        updated.include_peers.append(peer)
    elif dynamic:
        # Removing an explicit inclusion alone could let a category add it back.
        updated.exclude_peers.append(peer)
    elif not (updated.include_peers or updated.pinned_peers):
        raise HarnessError("EMPTY_FOLDER", "Cannot remove the last chat from a static folder.",
                           "Add another chat first, or separately review deleting just the folder.")
    return updated


async def prepare(app, name, args):
    import re
    from pyrogram import raw
    r = raw.types
    action, fid = args.get("action"), args.get("folder_id")
    title, target = args.get("title"), args.get("peer_id")
    if args.keys() - {"operation", "action", "folder_id", "title", "peer_id", "execute"}:
        raise invalid()
    if action not in ("create", "add", "remove", "delete"):
        raise invalid()
    if action == "create":
        if (fid is not None or not isinstance(title, str) or not title.strip() or len(title.encode("utf-16-le")) > 24
                or any(ord(c) < 32 or ord(c) == 127 for c in title)):
            raise invalid()
    elif title is not None or type(fid) is not int or not 2 <= fid <= 255:
        raise invalid()
    if action == "delete":
        if target is not None:
            raise invalid()
    elif not isinstance(target, str) or not re.fullmatch(r"-?[1-9][0-9]{0,18}", target) or abs(int(target)) >= 2**63:
        raise invalid()
    uid = await identity(app)
    rows = await snapshot(app)
    if action == "create":
        fid = next((i for i in range(2, 256) if i not in rows), None)
        if fid is None:
            raise mismatch()
    elif not isinstance(rows.get(fid), r.DialogFilter):
        raise HarnessError("ACCESS_DENIED", "Folder missing or shared.", "Select an existing private custom folder.")
    before = state(rows.get(fid), uid)
    updated = None
    if target is not None:
        peer = await app.resolve_peer(int(target))
        if peer_id(peer, uid) != target:
            raise mismatch()
        if action == "create":
            updated = r.DialogFilter(id=fid, title=r.TextWithEntities(text=title, entities=[]),
                                     pinned_peers=[], include_peers=[peer], exclude_peers=[])
        else:
            updated = membership(rows[fid], uid, action, peer, before)
    query = raw.functions.messages.UpdateDialogFilter(id=fid, filter=updated)
    query.write()
    effect = dict(operation="manage_folder", action=action, account=name, sender_id=str(uid),
                  chat_id=None, reply_to=None, topic=None, folder_id=fid, peer_id=target,
                  before=before, after=state(updated, uid), changes_chats=False)
    return effect, query


async def execute(app, effect, query, data, session_path):
    import fcntl
    import hashlib
    import os
    uid = int(effect["sender_id"])
    data.update(action=effect["action"], folder_id=query.id, status="not_applied", changes_chats=False)
    key = hashlib.sha256(os.fsencode(session_path.name)).hexdigest()
    path = session_path.parent / ".tgharness-limits" / (key + ".folders")
    with os.fdopen(os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "r+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Serialize local writers. Telegram has no compare-and-swap for filters.
        current = await snapshot(app)
        if state(current.get(query.id), uid) != effect["before"]:
            data["conflict"] = True
            return
        data["status"] = "outcome_unknown"
        if await app.invoke(query, retries=0, sleep_threshold=0) is not True:
            return
        data["status"] = "submitted_unverified"
        after = await snapshot(app)
        if state(after.get(query.id), uid) == effect["after"]:
            data.update(status="verified", verification="dialog_filter_readback")
