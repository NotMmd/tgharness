"""Scoped live message subscriptions, local to an opted-in daemon account."""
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


_KINDS = {"new", "edits", "reactions", "deletes"}
_CONTENT = {"mentions", "replies", "files"}
_FLAGS = _KINDS | _CONTENT | {"private"}
_FILES = {"audio", "document", "photo", "sticker", "video", "animation", "voice", "video_note"}


def validate_watch(args, *, streaming):
    limit, seconds = args.get("limit"), args.get("timeout")
    if (args.keys() - _FLAGS - {"chat_id", "timeout", "limit", "_allowed"}
            or any(type(args[k]) is not bool for k in _FLAGS & args.keys())
            or (seconds is not None and (type(seconds) is not int or not 1 <= seconds <= 300))
            or (limit is not None and (not streaming or type(limit) is not int or not 1 <= limit <= 100))):
        raise HarnessError("INVALID_ARGUMENT", "Invalid watch options.", "Use --timeout 1–300 and --limit 1–100 or omit them.")
    if (args.get("deletes") and args.get("private")) or (
            (args.get("deletes") or args.get("reactions")) and any(args.get(k) for k in _CONTENT)):
        raise HarnessError("INVALID_ARGUMENT", "Incompatible event filters.",
                           "Use content filters with new messages or edits; deletions require a channel or supergroup.")
    if args.get("chat_id") is not None:
        validate({"chat_id": args["chat_id"], "_allowed": args.get("_allowed")})
    elif not streaming or "_allowed" in args or not (args.get("private") or args.get("mentions")):
        raise HarnessError("INVALID_ARGUMENT", "Missing watch scope.", "Specify --chat or explicitly select private chats or mentions.")
    return seconds if streaming else args.get("timeout") or 30


def _message(owner, chat_id, msg):
    row = project(msg, BRIEF)
    row["ref"] = format_ref(owner, chat_id, msg.id, topic(msg))
    row["outgoing"] = bool(getattr(msg, "outgoing", False))
    return {"status": "message", "chat_id": str(chat_id), "message": row}


def _reaction_counts(update):
    from pyrogram.raw import types as r
    if isinstance(update, r.UpdateBotMessageReaction):
        return {}  # Actor-specific change, not a chat-wide snapshot.
    snapshot = update.reactions
    if getattr(snapshot, "reactions_as_tags", False):
        return None
    counts = {}
    partial = bool(getattr(snapshot, "min", False))
    for item in getattr(snapshot, "results", snapshot):
        reaction = item.reaction
        if isinstance(reaction, r.ReactionEmoji):
            key = reaction.emoticon
        elif isinstance(reaction, r.ReactionCustomEmoji):
            key = f"custom:{reaction.document_id}"
        elif isinstance(reaction, r.ReactionPaid):
            key = "paid"
        else:
            partial = True
            continue
        if key in counts or item.count < 0:
            partial = True
            continue
        counts[key] = item.count
    return {"counts": counts, "partial": partial}


class Subscription:
    def __init__(self, chat_id, args, limit):
        self.remaining = limit
        self.chat_id = chat_id
        self.args = args
        self.kinds = {kind for kind in _KINDS if args.get(kind)} or {"new"}
        self.queue = asyncio.Queue(maxsize=32)
        self.overflow = False

    def matches(self, kind, chat_id, private):
        return (kind in self.kinds and (self.chat_id is None or self.chat_id == chat_id)
                and (not self.args.get("private") or private))

    def push(self, data):
        if data is not None and self.remaining is not None:
            if not self.remaining:
                return
            self.remaining -= 1
        if self.queue.full():
            self.overflow = True
        else:
            self.queue.put_nowait(data)

    async def consume(self, emit):
        count = 0
        while True:
            if self.overflow:
                raise HarnessError("EVENT_GAP", "The live reader fell behind.",
                                   "Use changes or history to check for missed messages.")
            data = await self.queue.get()
            if data is None:
                raise unavailable()
            count += 1
            if emit is None or count == self.args.get("limit"):
                return data
            await emit(data)


def unavailable():
    return HarnessError("EVENTS_UNAVAILABLE", "The event account is not connected.",
                        "Check the daemon startup status. Use history or changes to check for gaps.")


class EventHub:
    """Shared handlers per account. Bounded queues, no per-event tasks."""
    def __init__(self, app):
        self.app = app
        self.listeners = {}
        self.watchers = set()
        self.handlers = {}
        self.closed = False

    async def _edit(self, client, msg):
        await self._deliver(client, msg, kind="edits")

    async def _deliver(self, client, msg, *, kind="new"):
        chat_id = getattr(getattr(msg, "chat", None), "id", None)
        if (client is not self.app or self.closed or type(chat_id) is not int
                or type(msg.id) is not int or msg.id <= 0
                or any(getattr(msg, key, None) for key in ("scheduled", "empty", "service",
                                                          "guest_query_id", "business_connection_id"))):
            return
        if kind == "new":
            for future, target in self.listeners.items():
                if target == chat_id and not future.done():
                    future.set_result(msg)
        if not self.watchers:
            return
        from ..operations.inbox import _mention, _parent
        private = msg.chat.type.name in {"PRIVATE", "BOT"} and chat_id != self.app.me.id
        targets = [s for s in self.watchers if s.matches(kind, chat_id, private)]
        if not targets:
            return
        raw = getattr(msg, "_raw", None)
        mention = bool(_mention(raw, self.app.me))
        reply = _parent(raw)
        file = bool(msg.media and msg.media.name.lower() in _FILES)
        data = _message(self.app.me.id, chat_id, msg)
        data["status"] = "edit" if kind == "edits" else "message"
        if not reply:
            data["message"].pop("reply_to", None)
        if mention:
            data["message"]["mention"] = True
        for sub in targets:
            if ((not sub.args.get("mentions") or mention) and (not sub.args.get("replies") or reply)
                    and (not sub.args.get("files") or file)):
                sub.push(data)

    async def _raw(self, client, update, users, chats):
        from pyrogram import utils
        from pyrogram.raw import types as r
        if client is not self.app or self.closed:
            return
        if isinstance(update, r.UpdateDeleteChannelMessages):
            if update.channel_id <= 0:
                return
            peer = r.PeerChannel(channel_id=update.channel_id)
            kind, ids = "deletes", update.messages
        elif isinstance(update, (r.UpdateMessageReactions, r.UpdateBotMessageReactions, r.UpdateBotMessageReaction)):
            if getattr(update, "saved_peer_id", None) is not None:
                return
            peer = update.peer
            kind, ids = "reactions", (update.msg_id,)
        else:
            # UpdateDeleteMessages has no peer; never infer one from message IDs.
            return
        chat_id = utils.get_peer_id(peer)
        private = isinstance(peer, r.PeerUser) and chat_id != self.app.me.id
        targets = [s for s in self.watchers if s.matches(kind, chat_id, private)]
        if not targets:
            return
        details = _reaction_counts(update) if kind == "reactions" else {}
        if details is None:
            return
        for mid in ids:
            if type(mid) is not int or not 0 < mid < 2**31:
                continue
            data = {"status": "reaction" if kind == "reactions" else "delete",
                    "chat_id": str(chat_id), "message_id": str(mid),
                    "ref": format_ref(self.app.me.id, chat_id, mid, None), **details}
            for sub in targets:
                sub.push(data)

    def _sync_handlers(self):
        from pyrogram.handlers import EditedMessageHandler, MessageHandler, RawUpdateHandler
        needed = {kind for sub in self.watchers for kind in sub.kinds}
        if self.listeners:
            needed.add("new")
        for offset, active, cls, callback in (
            (0, "new" in needed, MessageHandler, self._deliver),
            (1, "edits" in needed, EditedMessageHandler, self._edit),
            (2, needed & {"reactions", "deletes"}, RawUpdateHandler, self._raw),
        ):
            group = _GROUP + offset
            if active and group not in self.handlers:
                handler = cls(callback)
                self.app.add_handler(handler, group)
                self.handlers[group] = handler
            elif not active and group in self.handlers:
                self.app.remove_handler(self.handlers.pop(group), group)

    def close(self):
        self.closed = True
        for group, handler in self.handlers.items():
            self.app.remove_handler(handler, group)
        self.handlers.clear()
        for sub in self.watchers:
            while not sub.queue.empty():
                sub.queue.get_nowait()
            sub.push(None)
        for future in self.listeners:
            if not future.done():
                future.set_result(None)

    def _check_capacity(self):
        if self.closed or not getattr(self.app, "is_connected", True):
            raise unavailable()
        if len(self.listeners) + len(self.watchers) >= 32:
            raise HarnessError("BUSY", "Too many active waits.", "Finish another wait for this account first.")

    async def watch(self, chat_id, args, seconds, emit):
        self._check_capacity()
        sub = Subscription(chat_id, args, args.get("limit") if emit else 1)
        self.watchers.add(sub)
        try:
            self._sync_handlers()
            return await asyncio.wait_for(sub.consume(emit), seconds)
        except asyncio.TimeoutError:
            return {"status": "timeout", **({"chat_id": str(chat_id)} if chat_id is not None else {})}
        finally:
            self.watchers.remove(sub)
            if not self.closed:
                self._sync_handlers()

    async def wait(self, chat_id, seconds):
        self._check_capacity()
        future = asyncio.get_running_loop().create_future()
        self.listeners[future] = chat_id
        try:
            self._sync_handlers()
            msg = await asyncio.wait_for(future, seconds)
            if self.closed or msg is None:
                raise unavailable()
            return _message(self.app.me.id, chat_id, msg)
        except asyncio.TimeoutError:
            return {"status": "timeout", "chat_id": str(chat_id)}
        finally:
            del self.listeners[future]
            if not self.closed:
                self._sync_handlers()
