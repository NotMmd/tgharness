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


async def list_dialogs(app, command, args, account):
    folder, cap, need = scan_window(command, args)
    folders = {"main": 0, "archive": 1}
    items, stats = {}, {}
    partial = False
    for name, number in folders.items():
        if folder not in (name, "all"):
            continue
        found = {}
        # Fork 2.2.24.1 maps pinned_only to NOT exclude_pinned. True can
        # return both kinds. Check the actual flag, never trust the name.
        async for dialog in app.get_dialogs(limit=need, pinned_only=True, chat_list=number):
            found.setdefault(dialog.chat.id, dialog)
        reported = None
        if len(found) < need or need > cap:
            reported = await app.get_dialogs_count(chat_list=number)
        if reported is not None and len(found) < min(reported, need, cap):
            async for dialog in app.get_dialogs(limit=min(need, cap), pinned_only=False, chat_list=number):
                found.setdefault(dialog.chat.id, dialog)
                if len(found) >= min(need, cap):
                    break
        scanned = min(len(found), cap)
        stats[name] = {"reported": reported, "scanned": scanned}
        partial |= len(found) > cap or (reported is not None and scanned != reported)
        for dialog in list(found.values())[:cap]:
            if "_allowed" in args and str(dialog.chat.id) not in args["_allowed"]:
                continue
            if args.get("pinned_only") and not dialog.is_pinned:
                continue
            if args.get("chat_type") and dialog.chat.type.name.lower() != args["chat_type"]:
                continue
            if command == "unread" and not (dialog.unread_messages_count or dialog.unread_mark):
                continue
            if dialog.chat.id in items:
                partial = True
            items.setdefault(dialog.chat.id, (dialog, name))

    legacy = command == "dialogs" and not any(args.get(k) for k in (
        "view", "folder", "pinned_only", "chat_type", "scan_limit"))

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
