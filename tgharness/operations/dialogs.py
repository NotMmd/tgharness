from ..core.errors import HarnessError
from ..core.views import DETAIL, peer, present, project, sid
from .pages import bounds, page


async def list_dialogs(app, command, args, account):
    bounds(args)
    cap = args.get("scan_limit")
    cap = 200 if cap is None else cap
    if type(cap) is not int or not 1 <= cap <= 2000:
        raise HarnessError("INVALID_ARGUMENT", "Invalid scan budget.", "Use --scan-limit 1..2000.")
    folder = args.get("folder") or "main"
    folders = {"main": 0, "archive": 1}
    if folder not in (*folders, "all"):
        raise HarnessError("INVALID_ARGUMENT", "Unknown folder.", "Use main, archive or all.")
    items, stats = {}, {}
    partial = False
    for name, number in folders.items():
        if folder not in (name, "all"):
            continue
        reported = await app.get_dialogs_count(chat_list=number)
        found = {}
        # Fork 2.2.24.1 maps pinned_only to NOT exclude_pinned. True can
        # return both kinds. Check the actual flag, never trust the name.
        async for dialog in app.get_dialogs(limit=cap + 1, pinned_only=True, chat_list=number):
            found.setdefault(dialog.chat.id, dialog)
        if len(found) < reported and len(found) < cap:
            async for dialog in app.get_dialogs(limit=cap, pinned_only=False, chat_list=number):
                found.setdefault(dialog.chat.id, dialog)
                if len(found) >= cap:
                    break
        scanned = min(len(found), cap)
        stats[name] = {"reported": reported, "scanned": scanned}
        partial |= scanned != reported or len(found) > cap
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
