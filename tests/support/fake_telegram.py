"""Offline entry point for subprocess tests; never imported by the package."""

import asyncio
import socket
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch


def deny_network(event, args):
    if event == "socket.__new__" and args[1] != socket.AF_UNIX:
        raise PermissionError("Only Unix sockets are allowed in offline tests")
    if event in {"socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"}:
        raise PermissionError("DNS is disabled in offline tests")


def rich_message(mid):
    from datetime import datetime, timezone
    from pyrogram import types as t, enums as e

    when = datetime(2025, 1, 2, 12, 30, tzinfo=timezone.utc)
    chat = t.Chat(id=-1001234567890, type=e.ChatType.SUPERGROUP, title="گروه پروژه",
                  username="example", is_forum=True)
    sender = t.User(id=12345678901234567, first_name="مینا", username="mina_test",
                    phone_number="PRIVATE_FIXTURE", is_bot=False)
    return t.Message(
        id=mid, chat=chat, from_user=sender, date=when, edit_date=when,
        message_thread_id=7, is_topic_message=True, reply_to_message_id=mid - 1,
        media=e.MessageMediaType.DOCUMENT, media_group_id="9999999999999999",
        document=t.Document(file_id="FILE_FIXTURE", file_unique_id="unique", file_name=f"file-{mid}.pdf",
                            mime_type="application/pdf", file_size=9000, date=when),
        caption="👋 می‌رسیم", caption_entities=[t.MessageEntity(type=e.MessageEntityType.BOLD, offset=3, length=7)],
        forward_origin=t.MessageOriginUser(date=when, sender_user=sender),
        reactions=t.MessageReactions(reactions=[t.Reaction(type=t.ReactionTypeEmoji(emoji="👌"), count=2)]),
    )


class OfflineClient:
    def __init__(self, *, name, **kwargs):
        self.name = name

    async def connect(self):
        return True

    async def get_me(self):
        return SimpleNamespace(username=self.name)

    async def get_chat(self, chat_id, *, force_full):
        assert chat_id in ("@example", -1001234567890) and not force_full
        return rich_message(42).chat

    async def get_messages(self, chat_id, message_ids, *, replies):
        assert chat_id == -1001234567890 and replies == 0
        if message_ids == 40:
            return SimpleNamespace(empty=True)
        return rich_message(42 if message_ids == 51 else message_ids)

    async def send_message(self, chat_id, text, **kwargs):
        with Path("writes").open("a") as log:
            print(self.name, chat_id, file=log)
        if text == "delayed":
            await asyncio.sleep(0.6)
        return SimpleNamespace(id=101)

    async def stop(self):
        pass

    async def get_chat_history(self, chat_id, *, limit, min_id, max_id, reverse, is_scheduled):
        if chat_id in ("@example", -1001234567890):
            ids = [i for i in range(30, 50) if i > min_id and (not max_id or i < max_id)]
            if max_id == 42:  # deleted and off-topic entries do not count as parents
                ids.remove(40)
            for mid in sorted(ids, reverse=not reverse)[:limit]:
                msg = rich_message(mid)
                if max_id == 42 and mid == 39:
                    msg.message_thread_id = 9
                yield msg
            return
        if chat_id in (70000, 2200000):
            yield SimpleNamespace(id=1, chat=SimpleNamespace(id=chat_id), text="A" * chat_id)
            return
        items = [(99, "scheduled")] if is_scheduled else [(42, "می‌رسیم 👋"), (41, "ساعت چند؟")]
        if reverse:
            items.reverse()
        matches = [(i, text) for i, text in items if i > min_id and (not max_id or i < max_id)]
        for i, text in matches[:limit]:
            yield SimpleNamespace(id=i, chat=SimpleNamespace(id=chat_id), text=text)


if __name__ == "__main__":
    sys.addaudithook(deny_network)
    from tgharness.cli import main

    with patch("tgharness.core.client.Client", OfflineClient):
        main()
