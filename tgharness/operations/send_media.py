"""Pass open media directly to the selected PyroTGFork method."""

KINDS = ("photo", "video", "audio", "animation", "video_note", "voice", "sticker")


class _SingleSend:
    """Bind the fork method to one call-local guard; never patch the shared client."""
    fetch_replies = 0

    def __init__(self, client):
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
            kwargs.update(retries=0, sleep_threshold=0)
        return await self._client.invoke(request, **kwargs)


async def submit(app, effect, stream, options):
    guard = _SingleSend(app)
    kind = effect["media_type"]
    if kind == "sticker":
        options.pop("parse_mode")
    else:
        options["caption"] = effect["caption"]
    return await getattr(type(app), "send_" + kind)(guard, **{kind: stream}, **options)


def matches(message, effect, sent):
    from pyrogram.enums import MessageMediaType
    kind = effect["media_type"]
    expected = MessageMediaType[kind.upper()]
    if getattr(message, "media", None) != expected or getattr(sent, "media", None) != expected:
        return False
    uid = getattr(getattr(sent, kind, None), "file_unique_id", None)
    return bool(uid and uid == getattr(getattr(message, kind, None), "file_unique_id", None)
                and (message.caption or "") == effect["caption"])
