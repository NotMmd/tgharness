"""Guard single text and streaming media sends through PyroTGFork."""

KINDS = ("photo", "video", "audio", "animation", "video_note", "voice", "sticker")


class _SingleSend:
    """Bind the fork method to one call-local guard; never patch the shared client."""
    fetch_replies = 0

    def __init__(self, client, receipt, effect):
        self._effect = effect
        self._receipt = receipt
        self._client = client
        self._submitted = False

    def __getattr__(self, name):
        return getattr(self._client, name)

    async def save_file(self, stream, **kwargs):
        handle = await self._client.save_file(stream, **kwargs)
        # The fork also calls save_file(None) for an omitted thumbnail.
        if stream is not None and handle is None:
            raise RuntimeError("Missing upload handle")
        return handle

    async def invoke(self, request, **kwargs):
        from pyrogram import raw
        f = raw.functions.messages
        if not isinstance(request, (f.SendMessage, f.SendMedia)):
            return await self._client.invoke(request, **kwargs)
        # The fork can loop when the response has no recognized message.
        if self._submitted:
            raise RuntimeError("No unambiguous receipt; refusing another submission")
        if self._effect is not None:
            # Even ParseMode.DISABLED strips whitespace. Keep the reviewed UTF-16 origin.
            request.message = self._effect["text" if isinstance(request, f.SendMessage) else "caption"]
        self._submitted = True
        if self._receipt is not None:
            self._receipt["status"] = "outcome_unknown"
        result = await self._client.invoke(request, retries=0, sleep_threshold=0)
        if self._effect is None or isinstance(result, raw.types.UpdateShortSentMessage):
            return result

        # The SDK parses the first new message, which may belong to another send.
        from types import SimpleNamespace
        from pyrogram import utils
        from .send_album import _mapped_ids
        updates = getattr(result, "updates", ())
        mid, = _mapped_ids([request], updates)
        selected = [u for u in updates if isinstance(u, (raw.types.UpdateNewMessage, raw.types.UpdateNewChannelMessage))
                    and u.message.id == mid and utils.get_peer_id(u.message.peer_id) == int(self._effect["chat_id"])]
        if not mid or len(selected) != 1:
            raise RuntimeError("Missing or ambiguous send acknowledgement")
        return SimpleNamespace(updates=selected, users=result.users, chats=result.chats)


async def send_once(app, kind, options, receipt=None, effect=None):
    from pyrogram.client import Client
    method = getattr(app, "send_" + kind)
    fork = getattr(Client, "send_" + kind)
    # Only the fork method is known to submit through invoke.
    # Unknown adapters keep the conservative receipt on failure.
    if getattr(method, "__func__", None) is not fork:
        if receipt is not None:
            receipt["status"] = "outcome_unknown"
        return await method(**options)
    if kind == "photo" and effect is not None:
        # send_photo only wraps paths and BytesIO. Stage the original open file
        # like an album photo instead of copying it or reopening it by name.
        from .send_album import _upload
        stream = options[kind]

        class OpenPhoto:
            async def write(self, client, chat_id, business_connection_id):
                media = await _upload(client, await client.resolve_peer(chat_id), effect, stream, {})
                return media, None

        options[kind] = OpenPhoto()
    return await fork(_SingleSend(app, receipt, effect), **options)


async def submit(app, effect, stream, options, receipt=None):
    kind = "document" if effect["operation"] == "upload" else effect["media_type"]
    if kind == "document":
        options["file_name"] = stream.name
    if kind == "sticker":
        options.pop("parse_mode")
    else:
        options["caption"] = effect["caption"]
    options[kind] = stream
    return await send_once(app, kind, options, receipt, effect)


def matches(message, effect, sent):
    from pyrogram.enums import MessageMediaType
    kind = effect["media_type"]
    expected = MessageMediaType[kind.upper()]
    if getattr(message, "media", None) != expected or getattr(sent, "media", None) != expected:
        return False

    def identity(msg):
        item = getattr(msg, kind, None)
        if kind == "photo" and getattr(item, "sizes", None):
            item = item.sizes[-1]
        return getattr(item, "file_unique_id", None)

    uid = identity(sent)
    return bool(uid and uid == identity(message) and (message.caption or "") == effect["caption"])
