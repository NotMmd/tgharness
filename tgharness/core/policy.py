"""Policy for the restricted agent entry point; the local OS and operator are trusted."""
from .errors import HarnessError, READ_ONLY
from .operations import OPERATIONS


def check_command(command, *, interactive=False, agent=False):
    if interactive and not agent:
        return
    spec = OPERATIONS.get(command)
    if command in READ_ONLY | {"methods", "describe", "account_list"} or (spec and spec.effect == "read"):
        return
    if not agent and command in {"serve", "download", "download_album", "account_info", "account_photos"}:
        return
    raise HarnessError("READ_ONLY", "This operation is not enabled for agents.",
                       "Use send or upload with --dry-run for review. Do not bypass the policy.")

def single_account(cfg, names, all_accounts):
    if (all_accounts or not isinstance(names, list) or len(names) != 1 or not names[0]
            or not isinstance(names[0], str) or names[0] != names[0].strip()):
        raise HarnessError("ACCOUNT_REQUIRED", "Exactly one explicit sender is required.",
                           "Specify --account NAME. Review each sender separately.")
    return cfg.account(names[0]).name


def invalid():
    return HarnessError("INVALID_ARGUMENT", "Invalid write parameters.", "Review the destination, text and reply scope.")


async def prepare(app, name, args):
    operation = args["operation"]
    target = args["chat_id"]
    reply, topic = args.get("reply_to_message_id"), args.get("topic")
    for value in (reply, topic):
        if value is not None and (type(value) is not int or value <= 0):
            raise invalid()
    if type(target) not in (str, int) or not target or type(args.get("disable_notification", False)) is not bool:
        raise invalid()
    text = args.get("text")
    if operation != "send" or not isinstance(text, str) or not text.strip() or len(text) > 4096:
        raise invalid()
    user = await app.get_me()
    chat = await app.get_chat(target, force_full=False)
    if not getattr(user, "id", None) or not getattr(chat, "id", None) or (type(target) is int and target != chat.id):
        raise HarnessError("TARGET_MISMATCH", "Could not confirm sender or destination.", "Check the account and chat.")
    if topic is not None and not getattr(chat, "is_forum", False):
        raise invalid()
    if reply is not None or topic is not None:
        mid = reply or topic
        parent = await app.get_messages(chat.id, message_ids=mid, replies=0)
        thread = getattr(parent, "message_thread_id", None)
        if (getattr(parent, "empty", False) or getattr(parent, "id", None) != mid
                or getattr(getattr(parent, "chat", None), "id", None) != chat.id
                or (topic and (thread or mid) != topic) or (not topic and thread and getattr(chat, "is_forum", False))):
            raise HarnessError("TARGET_MISMATCH", "Reply or topic cannot be confirmed.", "Check message and topic IDs.")
    return {"operation": operation, "account": name, "sender_id": str(user.id), "target": str(target),
            "chat_id": str(chat.id), "text": text, "reply_to": reply, "topic": topic,
            "silent": args.get("disable_notification", False), "parse_mode": "disabled", "link_preview": False}
