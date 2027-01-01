from ..core.errors import HarnessError
from ..core.views import DETAIL, peer, present, project, sid
from .pages import bounds, page, position


def scan_window(command, args):
    limit = bounds(args)
    cap = args.get("scan_limit")
    cap = 200 if cap is None else cap
    if type(cap) is not int or not 1 <= cap <= 2000:
        raise HarnessError("INVALID_ARGUMENT", "Invalid scan budget.", "Use --scan-limit 1..2000.")
    folder = args.get("folder") or "main"
    if folder not in ("main", "archive", "all"):
        raise HarnessError("INVALID_ARGUMENT", "Unknown folder.", "Use main, archive or all.")
    start = position(args, cap * (2 if folder == "all" else 1))
    # Filtered pages need the full scan. Otherwise only replay the cursor prefix
    # and fetch one extra dialog to prove the next page exists.
    need = cap + 1
    if (command == "dialogs" and folder != "all" and "_allowed" not in args
            and not args.get("pinned_only") and not args.get("chat_type")):
        need = min(need, start + limit + 1)
    return folder, cap, need


async def _dialogs(app, limit, folder, include_pinned, found, parse_top):
    from pyrogram import raw, types, utils
    from pyrogram.client import Client
    if getattr(app.get_dialogs, "__func__", None) is not Client.get_dialogs:
        async for dialog in app.get_dialogs(limit=limit, pinned_only=include_pinned, chat_list=folder):
            found.setdefault(dialog.chat.id, dialog)
            if len(found) >= limit:
                break
        return
    # The SDK drops a whole page if the last dialog has no visible top message.
    peer = raw.types.InputPeerEmpty()
    date = mid = 0
    seen = set()
    reported = 0
    while len(seen) < limit:
        result = await app.invoke(raw.functions.messages.GetDialogs(
            offset_date=date, offset_id=mid, offset_peer=peer, limit=min(100, limit - len(seen)),
            hash=0, exclude_pinned=not include_pinned, folder_id=folder), retries=0, sleep_threshold=0)
        users = {u.id: u for u in result.users}
        chats = {c.id: c for c in result.chats}
        tops = {(utils.get_peer_id(m.peer_id), m.id): m for m in result.messages
                if not isinstance(m, raw.types.MessageEmpty)}
        last = None
        for item in result.dialogs:
            if not isinstance(item, raw.types.Dialog):
                continue
            cid = utils.get_peer_id(item.peer)
            if cid in seen:
                continue
            dialog = types.Dialog._parse(app, item, {}, users, chats)
            if not dialog or not dialog.chat:
                continue
            top = tops.get((cid, item.top_message))
            parse = parse_top and cid not in found and parse_top(dialog, len(found))
            if top:
                # Brief projections only read the ID. Use the raw date/peer
                # for pagination in every view, even if message IDs collide.
                dialog.top_message = top
                if parse:
                    dialog.top_message = await types.Message._parse(app, top, users, chats, replies=0)
                if top.date:
                    last = (top.id, top.date, cid)
            seen.add(cid)
            found.setdefault(cid, dialog)
            if len(found) >= limit:
                break
        if isinstance(result, raw.types.messages.Dialogs):
            # Only an unoffset, inclusive response counts the whole folder.
            return len(result.dialogs) if not mid and include_pinned else None
        if include_pinned and isinstance(result, raw.types.messages.DialogsSlice):
            reported = max(reported, result.count)
            if len(seen) == reported == result.count:
                return reported
        if last is None or len(found) >= limit:
            return
        mid, date, cid = last
        peer = await app.resolve_peer(cid)


async def list_dialogs(app, command, args, account):
    folder, cap, need = scan_window(command, args)
    legacy = command == "dialogs" and not any(args.get(k) for k in (
        "view", "folder", "pinned_only", "chat_type", "scan_limit"))

    def eligible(dialog):
        return (("_allowed" not in args or str(dialog.chat.id) in args["_allowed"])
                and (not args.get("pinned_only") or dialog.is_pinned)
                and (not args.get("chat_type") or dialog.chat.type.name.lower() == args["chat_type"])
                and (command != "unread" or dialog.unread_messages_count or dialog.unread_mark))

    start = position(args)
    end = start + bounds(args)
    selected = set()

    def on_page(dialog, index):
        if index >= cap or dialog.chat.id in selected or not eligible(dialog):
            return False
        selected.add(dialog.chat.id)
        return start < len(selected) <= end

    parse_top = on_page if legacy or args.get("view") == "detail" else None
    folders = {"main": 0, "archive": 1}
    items, stats = {}, {}
    partial = False
    for name, number in folders.items():
        if folder not in (name, "all"):
            continue
        found = {}
        # Fork 2.2.24.1 maps pinned_only to NOT exclude_pinned. True can
        # return both kinds. Check the actual flag, never trust the name.
        reported = await _dialogs(app, need, number, True, found, parse_top)
        if reported is None and (len(found) < need or need > cap):
            reported = await app.get_dialogs_count(chat_list=number)
        if reported is not None and len(found) < min(reported, need, cap):
            await _dialogs(app, min(need, cap), number, False, found, parse_top)
        scanned = min(len(found), cap)
        stats[name] = {"reported": reported, "scanned": scanned}
        partial |= len(found) > cap or (reported is not None and scanned != reported)
        for dialog in list(found.values())[:cap]:
            if not eligible(dialog):
                continue
            if dialog.chat.id in items:
                partial = True
            items.setdefault(dialog.chat.id, (dialog, name))

    def render(entry):
        dialog, source = entry
        if legacy:
            return dialog
        top = dialog.top_message
        return dict(**peer(dialog.chat), **present(
            folder=source, type=dialog.chat.type.name.lower(), pinned=bool(dialog.is_pinned),
            unread=dialog.unread_messages_count, mentions=dialog.unread_mentions_count,
            marked_unread=bool(dialog.unread_mark), top_message_id=sid(top.id) if top else None,
            top_message=project(top, DETAIL) if top and args.get("view") == "detail" else None))

    data, meta = page(command, args, account, items, render, partial=partial)
    if "_allowed" not in args:
        meta["folders"] = stats
    meta.update(scan_limit=cap, view="legacy" if legacy else args.get("view", "brief"))
    return data, meta
