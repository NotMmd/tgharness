"""One-shot new-message subscriptions, local to an opted-in daemon account."""
import asyncio
import re

from .errors import HarnessError
from .mcp_scope import check_chat
from .refs import format_ref
from .views import BRIEF, project, topic

_GROUP = -101


def validate(args):
    chat, seconds = args.get("chat_id"), args.get("timeout", 30)
    if (args.keys() - {"chat_id", "timeout", "_allowed"} or type(seconds) is not int or not 1 <= seconds <= 300
            or not ((type(chat) is int and 0 < abs(chat) < 2**63)
                    or (isinstance(chat, str) and re.fullmatch(r"@[a-zA-Z][a-zA-Z0-9_]{0,31}", chat)))):
        raise HarnessError("INVALID_ARGUMENT", "Invalid wait arguments.",
                           "Use one numeric chat ID or @username and a timeout of 1–300 seconds.")
    check_chat(chat, args.get("_allowed"))
    return seconds


def unavailable():
    return HarnessError("EVENTS_UNAVAILABLE", "The event account is not connected.",
                        "Check the daemon startup status. Use history or changes to check for gaps.")


class EventHub:
    """A single handler per account while subscribed. No backlog or per-event tasks."""
    def __init__(self, app):
        self.app = app
        self.listeners = {}
        self.handler = None
        self.closed = False

    async def _deliver(self, client, msg):
        chat_id = getattr(getattr(msg, "chat", None), "id", None)
        if (client is not self.app or self.closed or type(chat_id) is not int
                or type(msg.id) is not int or msg.id <= 0
                or any(getattr(msg, key, None) for key in ("scheduled", "empty", "service",
                                                          "guest_query_id", "business_connection_id"))):
            return
        for future, target in self.listeners.items():
            if target == chat_id and not future.done():
                future.set_result(msg)

    def _detach(self):
        if self.handler is not None:
            self.app.remove_handler(self.handler, _GROUP)
            self.handler = None

    def close(self):
        self.closed = True
        self._detach()
        for future in self.listeners:
            if not future.done():
                future.set_result(None)

    async def wait(self, chat_id, seconds):
        if self.closed or not getattr(self.app, "is_connected", True):
            raise unavailable()
        if len(self.listeners) >= 32:
            raise HarnessError("BUSY", "Too many active waits.", "Finish another wait for this account first.")
        if self.handler is None:
            from pyrogram.handlers import MessageHandler
            handler = MessageHandler(self._deliver)
            self.app.add_handler(handler, _GROUP)
            self.handler = handler
        future = asyncio.get_running_loop().create_future()
        self.listeners[future] = chat_id
        try:
            msg = await asyncio.wait_for(future, seconds)
            if self.closed or msg is None:
                raise unavailable()
            row = project(msg, BRIEF)
            row["ref"] = format_ref(self.app.me.id, chat_id, msg.id, topic(msg))
            row["outgoing"] = bool(getattr(msg, "outgoing", False))
            return {"status": "message", "chat_id": str(chat_id), "message": row}
        except asyncio.TimeoutError:
            return {"status": "timeout", "chat_id": str(chat_id)}
        finally:
            del self.listeners[future]
            if not self.listeners:
                self._detach()
