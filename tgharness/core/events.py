"""Scoped live message subscriptions, local to an opted-in daemon account."""
import asyncio
import re
import secrets

from . import event_replay as replay
from .checkpoints import CONSUMER, digest
from .errors import HarnessError
from .mcp_scope import check_chat, denied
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
    if "cursor" in args or "consumer" in args:
        if (args.get("chat_id") is None or not isinstance(args.get("consumer"), str)
                or not re.fullmatch(CONSUMER, args["consumer"]) or not isinstance(args.get("cursor", ""), str)):
            raise HarnessError("INVALID_ARGUMENT", "Invalid watch scope.", "Use --chat and --consumer NAME for replay.")
    if (args.keys() - _FLAGS - {"chat_id", "timeout", "limit", "_allowed", "consumer", "cursor"}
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
        self.journal = None
        self.remaining = limit
        self.chat_id = chat_id
        self.args = {k: args[k] for k in (_FLAGS | {"limit"}) & args.keys()}
        self.kinds = {kind for kind in _KINDS if args.get(kind)} or {"new"}
        self.queue = asyncio.Queue(maxsize=32)
        self.overflow = False

    def matches(self, kind, chat_id, private):
        return (self.remaining != 0 and kind in self.kinds
                and (self.chat_id is None or self.chat_id == chat_id)
                and (not self.args.get("private") or private))

    def push(self, data):
        if self.journal:
            self.journal.append(data)
            return
        if self.remaining is not None:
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
            if isinstance(data, HarnessError):
                raise data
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
        self.owner = app.me.id
        self.streams = {}
        self.listeners = {}
        self.watchers = set()
        self.handlers = {}
        self.closed = False

    def _connected(self):
        if self.closed:
            return False
        if getattr(getattr(self.app, "me", None), "id", None) != self.owner:
            self.close()
            return False
        if not getattr(self.app, "is_connected", True):
            for sub in tuple(self.watchers):
                self._drop(sub, unavailable())
            self._sync_handlers()
            return False
        return True

    async def _edit(self, client, msg):
        await self._deliver(client, msg, kind="edits")

    async def _deliver(self, client, msg, *, kind="new"):
        chat_id = getattr(getattr(msg, "chat", None), "id", None)
        if (client is not self.app or not self._connected() or type(chat_id) is not int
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
        media = getattr(msg, "media", None)
        file = bool(media and media.name.lower() in _FILES)
        targets = [s for s in self.watchers if s.matches(kind, chat_id, private)
                   and (file or not s.args.get("files"))]
        if not targets:
            return
        raw = getattr(msg, "_raw", None)
        reply = _parent(raw)
        mention = bool(_mention(raw, self.app.me))
        data = None
        for sub in targets:
            if (sub.args.get("mentions") and not mention) or (sub.args.get("replies") and not reply):
                continue
            if data is None:
                data = _message(self.app.me.id, chat_id, msg)
                data["event_id"] = secrets.token_hex(12)
                data["status"] = "edit" if kind == "edits" else "message"
                if not reply:
                    data["message"].pop("reply_to", None)
                if mention:
                    data["message"]["mention"] = True
            sub.push(data)

    async def _raw(self, client, update, users, chats):
        from pyrogram import utils
        from pyrogram.raw import types as r
        if client is not self.app or not self._connected():
            return
        if isinstance(update, (r.UpdateChannel, r.UpdateChat)):
            for chat in (chats or {}).values():
                if isinstance(chat, r.ChannelForbidden):
                    self.invalidate(utils.get_peer_id(r.PeerChannel(channel_id=chat.id)))
                elif isinstance(chat, r.ChatForbidden):
                    self.invalidate(utils.get_peer_id(r.PeerChat(chat_id=chat.id)))
            return
        if isinstance(update, (r.UpdateChannelParticipant, r.UpdateChatParticipant,
                               r.UpdateChatParticipantAdmin, r.UpdateChatParticipantDelete)):
            if update.user_id == self.owner:
                peer = (r.PeerChannel(channel_id=update.channel_id) if isinstance(update, r.UpdateChannelParticipant)
                        else r.PeerChat(chat_id=update.chat_id))
                self.invalidate(utils.get_peer_id(peer))
            return
        if isinstance(update, r.UpdateChatDefaultBannedRights):
            self.invalidate(utils.get_peer_id(update.peer))
            return
        if isinstance(update, r.UpdateChannelTooLong):
            self.invalidate(utils.get_peer_id(r.PeerChannel(channel_id=update.channel_id)), replay.gap())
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
            if all(sub.remaining == 0 for sub in targets):
                break
            if type(mid) is not int or not 0 < mid < 2**31:
                continue
            data = {"event_id": secrets.token_hex(12), "status": "reaction" if kind == "reactions" else "delete",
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
            (2, bool(self.watchers), RawUpdateHandler, self._raw),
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
        for sub in tuple(self.watchers):
            self._drop(sub, unavailable())
        for future in self.listeners:
            if not future.done():
                future.set_result(None)

    def _drop(self, sub, error):
        self.watchers.discard(sub)
        if sub.journal:
            self.streams.pop(sub.journal.scope, None)
            sub.journal.stop(error)
        else:
            while not sub.queue.empty():
                sub.queue.get_nowait()
            sub.overflow = False
            sub.queue.put_nowait(error)

    def invalidate(self, chat_id, error=None):
        for sub in tuple(self.watchers):
            if sub.chat_id in (chat_id, None):
                self._drop(sub, error or denied())
        if not self.closed:
            self._sync_handlers()

    def _expire(self, sub):
        self._drop(sub, replay.gap())
        self._sync_handlers()

    async def _resume(self, chat_id, args, seconds, emit, account):
        sub = Subscription(chat_id, args, None)
        scope = digest("watch-v1", account, self.owner, chat_id, args["consumer"], args.get("_allowed"),
                       sorted(sub.kinds), sorted(k for k in _CONTENT | {"private"} if args.get(k)))
        saved = self.streams.get(scope)
        if "cursor" in args:
            epoch, offset = replay.position(scope, args["cursor"])
            if not saved or saved.journal.epoch != epoch:
                raise replay.gap()
        else:
            offset = saved.journal.tail if saved else 0
        self._check_capacity(existing=saved is not None)
        if saved:
            sub = saved
        else:
            if len(self.streams) >= replay.MAX_STREAMS:
                raise HarnessError("BUSY", "Too many named watches.", "Reuse a consumer or wait for idle windows to expire.")
            sub.journal = replay.Journal(scope)
            self.streams[scope] = sub
            self.watchers.add(sub)
            try:
                self._sync_handlers()
            except Exception:
                self._drop(sub, unavailable())
                self._sync_handlers()
                raise
        journal = sub.journal
        try:
            row = await journal.read(offset, args.get("limit"), seconds, emit)
            if journal.error:
                raise journal.error
            row.setdefault("chat_id", str(chat_id))
            return row
        finally:
            if not journal.active and not journal.error and not journal.timer:
                journal.timer = asyncio.get_running_loop().call_later(replay.IDLE_SECONDS, self._expire, sub)

    def _check_capacity(self, existing=False):
        if not self._connected():
            raise unavailable()
        if not existing and len(self.listeners) + len(self.watchers) >= 32:
            raise HarnessError("BUSY", "Too many active waits.", "Finish another wait for this account first.")

    async def watch(self, chat_id, args, seconds, emit, *, account=None):
        if "consumer" in args:
            return await self._resume(chat_id, args, seconds, emit, account)
        self._check_capacity()
        sub = Subscription(chat_id, args, args.get("limit") if emit else 1)
        self.watchers.add(sub)
        try:
            self._sync_handlers()
            return await asyncio.wait_for(sub.consume(emit), seconds)
        except asyncio.TimeoutError:
            return {"status": "timeout", **({"chat_id": str(chat_id)} if chat_id is not None else {})}
        finally:
            self.watchers.discard(sub)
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
