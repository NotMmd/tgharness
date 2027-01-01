"""Submit a single reviewed action, then verify without retrying the write."""

from . import limits, review
from .errors import HarnessError, unknown_outcome
from .gateway import envelope, error_envelope


def matches_scope(message, effect, mid):
    if (not message or getattr(message, "empty", False) or message.id != mid
            or str(message.chat.id) != effect["chat_id"]
            or str(getattr(getattr(message, "from_user", None), "id", None)) != effect["sender_id"]):
        return False
    reply = getattr(message, "reply_to_message_id", None)
    topic = getattr(message, "message_thread_id", None)
    if effect["topic"] == 1 and not topic:
        from .views import topic as message_topic
        topic = message_topic(message)
    if effect["topic"] and topic != effect["topic"]:
        return False
    if reply != effect["reply_to"] and not (effect["reply_to"] is None and reply == effect["topic"]):
        return False
    return True


def matches(message, effect, mid, sent=None):
    if not matches_scope(message, effect, mid):
        return False
    if effect["operation"] == "send_rich":
        from ..operations import rich_send
        return rich_send.matches(message, effect["rich_message"])
    if effect["operation"] == "send_media":
        from ..operations import send_media
        return send_media.matches(message, effect, sent)
    if effect["operation"] == "upload":
        doc = getattr(message, "document", None)
        uid = getattr(getattr(sent, "document", None), "file_unique_id", None)
        if uid and getattr(doc, "file_unique_id", None) != uid:
            return False
        return bool(doc and doc.file_name == effect["file"]["name"] and doc.file_size == effect["file"]["size"]
                    and (message.caption or "") == effect["caption"])
    if effect.get("custom_emoji"):
        from ..operations.emoji import occurrences
        spans = [{k: row[k] for k in ("id", "offset", "length")} for row in occurrences(message) if row["source"] == "text"]
        return message.text == effect["text"] and spans == effect["custom_emoji"]
    return message.text == effect["text"]


async def submit(app, effect, content, receipt=None):
    from pyrogram import enums, types
    from ..operations import send_media
    options = dict(chat_id=int(effect["chat_id"]), parse_mode=enums.ParseMode.DISABLED,
                   disable_notification=effect["silent"], message_thread_id=effect["topic"],
                   reply_parameters=types.ReplyParameters(message_id=effect["reply_to"]) if effect["reply_to"] else None)
    if effect["operation"] in {"upload", "send_media"}:
        if receipt is not None:
            receipt["status"] = "not_applied"
        content.seek(0)
        return await send_media.submit(app, effect, content, options, receipt)
    if effect.get("custom_emoji"):
        options["entities"] = content
    options.update(text=effect["text"], link_preview_options=types.LinkPreviewOptions(is_disabled=True))
    return await send_media.send_once(app, "message", options, receipt, effect)


async def _final_target_check(app, effect):
    from ..operations.context import _fetch
    from .views import observed_version
    mid = int(effect.get("message_id") or effect["reply_to"])
    msg = await _fetch(app, int(effect["chat_id"]), mid)
    changed = observed_version(msg, int(effect["sender_id"])) != effect["expect_version"]
    if effect["operation"] == "react":
        from ..operations.reactions import state
        changed = changed or state(msg)[1] != effect["before"]
    if changed:
        raise HarnessError("TARGET_CHANGED", "Target changed before submission. No write attempted.",
                           "Read the message again and reconsider the action.")


def _reviewed_client(app):
    # Session.invoke takes max(per-call threshold, client threshold). Keep both
    # zero for this execution, without changing concurrent readers or transport.
    from copy import copy
    from pyrogram.client import Client
    from pyrogram.session import Session

    if not isinstance(app, Client) or not app.sleep_threshold or not app.session:
        return app
    session = app.session
    if getattr(session.invoke, "__func__", None) is not Session.invoke:
        return app

    class WriteSession:
        invoke = Session.invoke

        def __getattr__(self, name):
            return getattr(session, name)  # send stays bound to the actual session

    local = copy(app)
    local.sleep_threshold = 0
    local.session = WriteSession()
    local.session.client = local
    return local


async def execute(cfg, app, effect, key, rid, content, *, skip_limit=False, automatic=False):
    app = _reviewed_client(app)
    meta = {"operation": effect["operation"], "account": effect["account"]}
    data = {field: effect[field] for field in ("account", "sender_id", "chat_id", "reply_to", "topic", "operation")}
    data.update(plan_id=key, request_id=rid, status="outcome_unknown")
    if effect.get("sender_kind") == "bot":
        data.update(sender_kind="bot", protocol=effect["protocol"])
    def check_destination():
        path = cfg.account(effect["account"]).session_file
        target = "folders" if effect["operation"] == "manage_folder" else effect["chat_id"]
        limits.charge_chat(path, target, skip=skip_limit)

    sent = None
    review.claim(cfg, key, effect, before_claim=check_destination, automatic=automatic)
    if "expect_version" in effect:
        try:
            await _final_target_check(app, effect)
        except Exception as exc:
            # The claim is consumed, but no upload or submission has started.
            data["status"] = "not_applied"
            result = error_envelope(exc, request_id=rid, operation=effect["operation"])
            if result["error"]["code"] != "TARGET_CHANGED":
                wait = result["error"].get("retry_after")
                result = error_envelope(HarnessError("TARGET_UNAVAILABLE", "Final check failed. No write attempted.",
                                                      "Check the receipt and read the original message again."),
                                        request_id=rid, operation=effect["operation"])
                if wait:
                    result["meta"]["telegram_wait_seconds"] = wait
            try:
                review.finish(cfg, key, data)
            except Exception:
                data["receipt_saved"] = False
            result["meta"].update(meta)
            result["data"] = data
            return result
    try:
        if effect.get("protocol") == "botapi":
            await app.submit_text(effect, data)
            mid = None
        elif effect["operation"] == "manage_folder":
            from ..operations import folders
            await folders.execute(app, effect, content, data, cfg.account(effect["account"]).session_file)
            mid = None
        elif effect["operation"] == "manage_topic":
            from ..operations import topics
            await topics.execute(app, effect, content, data)
            mid = None
        elif effect["operation"] in ("schedule", "reschedule", "cancel_scheduled"):
            from ..operations import scheduled
            await scheduled.execute(app, effect, content, data)
            mid = None
        elif effect["operation"] in ("save_draft", "clear_draft"):
            from ..operations import drafts
            await drafts.execute(app, effect, content, data, cfg.account(effect["account"]).session_file)
            mid = None
        elif effect["operation"] in ("send_poll", "close_poll"):
            from ..operations import polls
            await polls.execute(app, effect, content, data)
            mid = None
        elif effect["operation"] in ("forward_message", "copy_message", "save_message"):
            from ..operations import transfer
            await transfer.execute(app, effect, content, data)
            mid = None
        elif effect["operation"] in {"edit_message", "delete_message"}:
            from ..operations import mutations
            await mutations.execute(app, effect, content, data)
            mid = None
        elif effect["operation"] == "react":
            from ..operations import reactions
            await reactions.execute(app, effect, content, data)
            mid = None
        elif effect["operation"] == "send_album":
            from ..operations import send_album
            await send_album.execute(app, effect, content, data)
            mid = None  # The album records each ID independently.
        elif effect["operation"] == "send_rich":
            from ..operations import rich_send
            mid = await rich_send.submit(app, content)
            destination = effect["chat_id"]  # Request peer was verified before claim.
        else:
            sent = await submit(app, effect, content, data)
            mid = getattr(sent, "id", None)
            destination = str(getattr(getattr(sent, "chat", None), "id", None))
        if type(mid) is int and mid > 0:
            data.update(status="submitted_unverified", message_id=str(mid))
            if destination == effect["chat_id"]:
                fetched = await app.get_messages(int(effect["chat_id"]), message_ids=mid, replies=0)
                if matches(fetched, effect, mid, sent):
                    data["status"] = "verified"
                    if effect["operation"] == "upload":
                        data.update(verification="document_metadata", file={k: effect["file"][k] for k in ("name", "size")})
                    elif effect["operation"] == "send_media":
                        data.update(verification="media_metadata", media_type=effect["media_type"],
                                    file={k: effect["file"][k] for k in ("name", "size")})
                    elif effect["operation"] == "send_rich":
                        data.update(verification="native_rich_blocks")
                    else:
                        data.update(verification="custom_emoji" if effect.get("custom_emoji") else "text")
    except Exception as exc:
        # Keep the cooldown separate: an ambiguous submission must never become retryable.
        if (type(exc).__name__ in {"FloodWait", "FloodPremiumWait"}
                and type(getattr(exc, "value", None)) is int and exc.value > 0):
            meta.update(telegram_wait_seconds=exc.value, telegram_wait_type=type(exc).__name__)
    try:
        review.finish(cfg, key, data)
    except Exception:
        # A failed local receipt must not turn into a retryable database error.
        data["receipt_saved"] = False
    if data["status"] in ("verified", "accepted"):
        return envelope(data, request_id=rid, meta=meta)
    error = unknown_outcome() if data["status"] == "outcome_unknown" else HarnessError(
        "SUBMITTED_UNVERIFIED", "Telegram returned an ID but the readback did not match.",
        "Inspect the destination and message ID. Do not send again.")
    if effect.get("protocol") == "botapi" and data["status"] == "submitted_unverified":
        error = HarnessError(error.code, "Bot API returned an ID but the message could not be confirmed.",
                             "Inspect the destination and message ID. Do not send again.")
    if effect["operation"] == "manage_folder":
        error = HarnessError(error.code, "Folder change could not be verified.",
                             "Check the receipt and folders. Do not repeat automatically.")
        if data["status"] == "not_applied":
            error = HarnessError("FOLDER_CHANGED" if data.get("conflict") else "FOLDER_UNAVAILABLE",
                                 "Final folder check failed. No update attempted.", "Inspect folders and review again.")
    if effect["operation"] == "manage_topic":
        error = HarnessError(error.code, "Forum change could not be confirmed.",
                             "Check the receipt and topics in the original chat. Never repeat automatically.")
        if data["status"] == "not_applied":
            error = HarnessError("TOPIC_CHANGED", "Final topic check failed. No write attempted.",
                                 "Inspect the original forum and review a fresh plan.")
    if effect["operation"] in {"upload", "send_media"} and data["status"] == "not_applied":
        error = HarnessError("UPLOAD_PREPARATION_FAILED", "File preparation failed. No message was submitted.",
                             "Check the file and account upload limit before a fresh review.")
    if effect["operation"] == "send_album":
        error = HarnessError(error.code, "Album delivery could not be fully verified.",
                             "Check the saved receipt and each member at the destination. Do not resend the group.")
        if data["status"] == "not_applied":
            error = HarnessError("ALBUM_PREPARATION_FAILED", "Album preparation failed. No group was submitted.",
                                 "Check the uploads and MP4 metadata (PyAV or ffprobe) before a fresh review.")
    if effect["operation"] == "react":
        error = HarnessError(error.code, "Reaction change could not be verified.", "Check reactions.mine. Do not repeat.")
    if effect["operation"] in {"edit_message", "delete_message"}:
        error = HarnessError(error.code, "Message change could not be verified.",
                             "Check the receipt and original chat. Do not repeat the action.")
    if effect["operation"] in ("schedule", "reschedule", "cancel_scheduled"):
        error = HarnessError(error.code, "Could not confirm Telegram queue state.",
                             "Inspect history --scheduled and recent messages. Do not repeat automatically.")
        if data["status"] == "not_applied":
            error = HarnessError("SCHEDULE_CHANGED", "Queue or time check failed. No write attempted.",
                                 "Recheck the queue and time before reviewing a new plan.")
    if effect["operation"] in ("save_draft", "clear_draft"):
        error = HarnessError(error.code, "Draft change could not be verified. No message was sent.",
                             "Inspect the receipt and draft. Never repeat the write automatically.")
        if data["status"] == "not_applied":
            error = HarnessError("DRAFT_CHANGED" if data.get("conflict") else "DRAFT_UNAVAILABLE",
                                 "Draft changed or could not be checked. No write attempted.",
                                 "Inspect the current draft and review a new plan.")
    if effect["operation"] in ("send_poll", "close_poll"):
        error = HarnessError(error.code, "Poll change could not be verified.",
                             "Check the receipt and poll-results in the original chat. Do not repeat.")
    if effect["operation"] in ("forward_message", "copy_message", "save_message"):
        error = HarnessError(error.code, "Transfer or attribution could not be verified.",
                             "Inspect the receipt and destination. Do not repeat the transfer.")
    result = error_envelope(error, request_id=rid, operation=effect["operation"])
    result["meta"].update(meta)
    result["data"] = data
    return result
