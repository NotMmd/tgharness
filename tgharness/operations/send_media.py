"""Pass open media directly to the selected PyroTGFork method."""

KINDS = ("photo", "video", "audio", "animation", "video_note", "voice", "sticker")


class _SingleSend:
    """Bind the fork method to one call-local guard; never patch the shared client."""
    fetch_replies = 0

    def __init__(self, client, receipt):
        self._receipt = receipt
        self._client = client
        self._submitted = False

    def __getattr__(self, name):
        return getattr(self._client, name)

    async def invoke(self, request, **kwargs):
        from pyrogram.raw.functions.messages import SendMedia
        if isinstance(request, SendMedia):
            # PyroTGFork 2.2.24.1 loops if updates contain no recognized Message.
            if self._submitted:
                raise RuntimeError("No unambiguous media receipt; refusing another submission")
            self._submitted = True
            if self._receipt is not None:
                self._receipt["status"] = "outcome_unknown"
            kwargs.update(retries=0, sleep_threshold=0)
        return await self._client.invoke(request, **kwargs)


async def send_once(app, kind, options, receipt=None):
    from pyrogram.client import Client
    method = getattr(app, "send_" + kind)
    fork = getattr(Client, "send_" + kind)
    # Only the fork method is known to submit through invoke(SendMedia).
    # Unknown adapters keep the conservative receipt on failure.
    if getattr(method, "__func__", None) is not fork:
        if receipt is not None:
            receipt["status"] = "outcome_unknown"
        return await method(**options)
    return await fork(_SingleSend(app, receipt), **options)


async def submit(app, effect, stream, options, receipt=None):
    kind = "document" if effect["operation"] == "upload" else effect["media_type"]
    if kind == "document":
        options["file_name"] = stream.name
    if kind == "sticker":
        options.pop("parse_mode")
    else:
        options["caption"] = effect["caption"]
    options[kind] = stream
    return await send_once(app, kind, options, receipt)


def matches(message, effect, sent):
    from pyrogram.enums import MessageMediaType
    kind = effect["media_type"]
    expected = MessageMediaType[kind.upper()]
    if getattr(message, "media", None) != expected or getattr(sent, "media", None) != expected:
        return False
    uid = getattr(getattr(sent, kind, None), "file_unique_id", None)
    return bool(uid and uid == getattr(getattr(message, kind, None), "file_unique_id", None)
                and (message.caption or "") == effect["caption"])
