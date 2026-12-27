from pyrogram.enums import MessagesFilter

from ..core.errors import HarnessError
from .pages import message_page, window


async def search_messages(app, command, args, account):
    count = window(args)
    topic = args.get("topic")
    if topic is not None and topic < 1:
        raise HarnessError("INVALID_ARGUMENT", "Invalid topic.", "Provide a positive topic ID.")
    kind = MessagesFilter.MENTION if command == "mentions" else MessagesFilter.PINNED
    items = {}
    async for msg in app.search_messages(args["chat_id"], query="", filter=kind,
                                         message_thread_id=topic, limit=count):
        items[(msg.chat.id, msg.id)] = msg
    return message_page(command, args, account, items, partial=len(items) == 1000)
