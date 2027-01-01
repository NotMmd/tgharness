"""Policy for the restricted agent entry point; the local OS and operator are trusted."""
import os
import stat

from .errors import HarnessError, READ_ONLY
from .operations import OPERATIONS


def check_command(command, *, interactive=False, agent=False):
    if interactive and not agent:
        return
    spec = OPERATIONS.get(command)
    if command in READ_ONLY | {"methods", "describe", "account_list", "wallet", "miniapp"} or (spec and spec.effect == "read"):
        return
    if not agent and command in {"serve", "emoji_art", "emoji_save", "emoji_note", "emoji", "media_preview", "download", "download_album", "account_info", "account_photos"}:
        return
    raise HarnessError("READ_ONLY", "This operation is not enabled for agents.",
                       "Use commands --effect reviewed_write and --dry-run for review. Do not bypass the policy.")


def check_legacy_send(cfg, command):
    # A legacy fan-out can submit to one sender before another alias fails.
    # Stop the whole operation before selecting a default or starting any client.
    if command in {"send", "send_media", "upload"} and any(
            cfg.account(name, allow_disabled=True).kind == "bot" for name in cfg.account_names()):
        raise HarnessError("REVIEW_REQUIRED", "Bot configurations require an explicit reviewed sender.",
                           "Use --account NAME and --dry-run. Confirm the sender before local approval.")


def single_account(cfg, names, all_accounts):
    if (all_accounts or not isinstance(names, list) or len(names) != 1 or not names[0]
            or not isinstance(names[0], str) or names[0] != names[0].strip()):
        raise HarnessError("ACCOUNT_REQUIRED", "Exactly one explicit sender is required.",
                           "Specify --account NAME. Review each sender separately.")
    return cfg.account(names[0]).name


def require_delegation(cfg, name, *, login=False, local=False, snapshot=None):
    """Both the running process and current owner configuration must opt in."""
    from .config import Config
    route = cfg.account(name)
    granted = route.local_cli if local else (route.agent_login if login else route.agent_writes)
    if granted and route.expected_id is not None:
        try:
            current = snapshot.current_config(cfg.config_path) if local and snapshot is not None else Config(cfg.config_path)
            if current.account(name) == route:
                return route
        except Exception:
            pass  # A removed or malformed config revokes access as well.
    raise HarnessError("READ_ONLY", "Delegation is not enabled for this account.",
                       "Ask the owner to check the account ID and grants, then restart the daemon.")


def invalid():
    return HarnessError("INVALID_ARGUMENT", "Invalid write parameters.", "Review the destination, text and reply scope.")


def open_upload(cfg, filename, files):
    """Give the SDK the original open file. A preview never reads its contents."""
    error = HarnessError("INVALID_FILE", "File not eligible for upload.",
                         "Stage one nonempty ordinary file in outbox beside the config, then use its name.")
    if (not isinstance(filename, str) or not filename or filename.startswith(".") or not filename.isprintable()
            or "/" in filename or "\\" in filename or len(filename.encode()) > 240):
        raise error
    try:
        folder = os.open(cfg.config_path.parent / "outbox", os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
        try:
            def opener(name, flags):
                return os.open(name, flags | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=folder)
            stream = files.enter_context(open(filename, "rb", opener=opener))
        finally:
            os.close(folder)
        info = os.fstat(stream.fileno())
    except OSError:
        raise error from None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_size:
        raise error
    # Detect replacement and same-size edits between review and execution.
    version = f"{info.st_dev}:{info.st_ino}:{info.st_ctime_ns}"
    return {"name": filename, "size": info.st_size, "version": version}, stream


async def verified_peer(app, effect):
    from pyrogram import raw, utils
    r = raw.types
    chat = int(effect["chat_id"])
    peer = await app.resolve_peer(chat)
    if isinstance(peer, r.InputPeerChannel):
        resolved = utils.get_channel_id(peer.channel_id)
    elif isinstance(peer, r.InputPeerChat):
        resolved = -peer.chat_id
    elif isinstance(peer, r.InputPeerUser):
        resolved = peer.user_id
    elif isinstance(peer, r.InputPeerSelf):
        resolved = int(effect["sender_id"])
    else:
        resolved = None
    if resolved != chat:
        raise HarnessError("TARGET_MISMATCH", "Unexpected Telegram destination.", "Check the chat and account.")
    return peer


async def prepare(cfg, app, name, args, files):
    if "expect_version" not in args:
        return await _prepare(cfg, app, name, args, files)
    import re
    from .views import target_version
    expected = args["expect_version"]
    react = args["operation"] == "react"
    if (not isinstance(expected, str) or not re.fullmatch("[0-9a-f]{32}", expected)
            or (not react and (args["operation"] not in {"send", "upload", "send_media", "send_album", "send_rich"}
                               or args.get("reply_to_message_id") is None))
            or (react and args.get("reply_to_message_id") is not None)):
        raise invalid()
    effect, content = await _prepare(cfg, app, name, args, files)
    mid = int(effect["message_id"]) if react else effect["reply_to"]
    context = effect["target_context" if react else "reply_context"]
    if target_version(int(effect["sender_id"]), int(effect["chat_id"]), mid, context) != expected:
        raise HarnessError("TARGET_CHANGED", "The message no longer matches the original read.",
                           "Stop. Read the exact target again and reconsider before making a new plan.")
    effect["expect_version"] = expected
    return effect, content


async def _prepare(cfg, app, name, args, files):
    operation = args["operation"]
    account = cfg.account(name)
    if account.kind == "bot" and operation != "send":
        raise HarnessError("UNSUPPORTED_BOT_ACTION", "Only reviewed plain text sends are enabled for bots.",
                           "Stop. Never substitute a user account.")
    if account.protocol == "botapi" and (type(args.get("chat_id")) is not int or args.get("topic") is not None
            or args.get("reply_to_message_id") is not None or args.get("custom_emoji") or "expect_version" in args):
        from .bot_api import unsupported
        raise unsupported()
    if operation == "manage_folder":
        from ..operations import folders
        return await folders.prepare(app, name, args)
    if operation == "save_message":
        from ..operations import saved
        return await saved.prepare(app, name, args)
    target = args["chat_id"]
    reply, topic = args.get("reply_to_message_id"), args.get("topic")
    for value in (reply, topic):
        if value is not None and (type(value) is not int or value <= 0):
            raise invalid()
    if type(target) not in (str, int) or not target or type(args.get("disable_notification", False)) is not bool:
        raise invalid()
    # Links are read locators, never a destination for a reviewed action.
    if isinstance(target, str) and any(c in target for c in "/:?#\\"):
        raise invalid()
    if operation not in {"manage_topic", "schedule", "reschedule", "cancel_scheduled",
                          "save_draft", "clear_draft", "close_poll", "send_poll", "forward_message", "copy_message", "edit_message", "delete_message", "react", "send", "upload", "send_rich", "send_media", "send_album"}:
        raise invalid()
    text = args.get("text") if operation == "send" else args.get("caption") or ""
    if (not isinstance(text, str) or (operation == "send" and not text.strip())
            or len(text) > (4096 if operation == "send" else 2048)):
        raise invalid()
    user = await app.get_me()
    account.verify_sender(getattr(user, "id", None), getattr(user, "is_bot", None))
    caption_limit = 2048 if getattr(user, "is_premium", False) else 1024
    if operation != "send" and len(text) > caption_limit:
        raise invalid()
    if operation in {"upload", "send_media", "send_album"}:
        # PyroTGFork consults Client.me, not get_me(), for Premium upload limits.
        app.me = user
    if operation == "send_media":
        from ..operations import send_media
        kind = args.get("media_type")
        if (kind not in send_media.KINDS or (args.get("caption") is not None
                and (kind == "sticker" or not isinstance(args["caption"], str)))):
            raise invalid()
        file, content = open_upload(cfg, args.get("file"), files)
    if operation == "send_album":
        from ..operations import send_album
        if any(x and x >= 2**31 for x in (reply, topic)):
            raise invalid()
        manifest, payloads = send_album.stage(cfg, args.get("items"), files, caption_limit=caption_limit)
    if operation in ("forward_message", "copy_message"):
        from ..operations import transfer
        transfer.validate(args)
    from ..operations.context import chat_metadata
    need_policy = operation == "react" and args.get("mode") in ("set", "add")
    chat = (await app.chat_for_verified_sender(target) if account.protocol == "botapi"
            else await chat_metadata(app, target, full=need_policy))
    if not getattr(user, "id", None) or not getattr(chat, "id", None) or (type(target) is int and target != chat.id):
        raise HarnessError("TARGET_MISMATCH", "Could not confirm sender or destination.", "Check the account and chat.")
    if operation == "manage_topic":
        from ..operations import topics
        return await topics.prepare(app, name, user, chat, args)
    # Draft snapshots already validate the raw topic and its state in the same RPC.
    if topic is not None and operation not in ("save_draft", "clear_draft"):
        if not getattr(chat, "is_forum", False):
            raise invalid()
        forum = await app.get_forum_topic(chat.id, topic)
        if getattr(forum, "message_thread_id", None) != topic or getattr(forum, "is_closed", False):
            raise HarnessError("TARGET_MISMATCH", "Forum topic missing or closed.", "Check the topic ID.")
    if reply is not None:
        mid = reply
        parent = await app.get_messages(chat.id, message_ids=mid, replies=0)
        thread = getattr(parent, "message_thread_id", None)
        if topic == 1 and not thread:
            from .views import topic as message_topic
            thread = message_topic(parent)
        if (getattr(parent, "empty", False) or getattr(parent, "id", None) != mid
                or getattr(getattr(parent, "chat", None), "id", None) != chat.id
                or (topic and (thread or mid) != topic) or (not topic and thread and getattr(chat, "is_forum", False))):
            raise HarnessError("TARGET_MISMATCH", "Reply or topic cannot be confirmed.", "Check message and topic IDs.")
    effect = {"operation": operation, "account": name, "sender_id": str(user.id), "target": str(target),
              "chat_id": str(chat.id), "reply_to": reply, "topic": topic,
              "silent": args.get("disable_notification", False), "parse_mode": "disabled"}
    if account.kind == "bot":
        effect.update(sender_kind="bot", protocol=account.protocol)
    if reply is not None:
        from .views import review_context
        effect["reply_context"] = review_context(parent)
    if operation in ("schedule", "reschedule", "cancel_scheduled"):
        from ..operations import scheduled
        return await scheduled.prepare(app, effect, args, chat)
    if operation in ("save_draft", "clear_draft"):
        from ..operations import drafts
        return await drafts.prepare(app, effect, args, chat)
    if operation in ("send_poll", "close_poll"):
        from ..operations import polls
        return await polls.prepare(app, effect, args, chat)
    if operation in ("forward_message", "copy_message"):
        return await transfer.prepare(app, effect, args, chat)
    if operation in {"edit_message", "delete_message"}:
        from ..operations import mutations
        return await mutations.prepare(app, effect, args)
    if operation == "react":
        from ..operations import reactions
        return await reactions.prepare(app, effect, args, user, chat)
    if operation == "send" and args.get("custom_emoji"):
        from ..operations.emoji import expand
        text, spans, entities = await expand(app, text, getattr(user, "is_premium", False))
        return dict(effect, text=text, custom_emoji=spans, link_preview=False), entities
    if operation == "send_album":
        return dict(effect, **manifest), (await verified_peer(app, effect), payloads)
    if operation == "send_rich":
        from ..operations import rich_send
        return await rich_send.prepare(app, effect, args.get("rich_message"))
    if operation == "send_media":
        return dict(effect, caption=text, media_type=kind, file=file), content
    if operation == "upload":
        effect["caption"] = text
        effect["file"], content = open_upload(cfg, args.get("file"), files)
        return effect, content
    return dict(effect, text=text, link_preview=False), None
