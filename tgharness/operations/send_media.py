"""Guard single text and streaming media sends through PyroTGFork."""

KINDS = ("photo", "video", "audio", "animation", "video_note", "voice", "sticker")


async def save_checked(app, stream, **kwargs):
    """Keep the fork's streaming pool, but surface failed part acknowledgements."""
    from inspect import unwrap
    from types import FunctionType, SimpleNamespace
    from pyrogram import raw
    from pyrogram.client import Client
    from pyrogram.session import Session

    if stream is None or getattr(app.save_file, "__func__", None) is not Client.save_file:
        return await app.save_file(stream, **kwargs)
    fn = unwrap(Client.save_file)
    failure = None
    completed = 0

    # 2.2.24.1 workers discard False and log exceptions. Bind only this upload's
    # session factory; never change the SDK module or other concurrent uploads.
    def session(*args, **options):
        instance = fn.__globals__["Session"](*args, **options)
        invoke = instance.invoke

        async def checked(part, *a, **kw):
            nonlocal failure, completed
            if not isinstance(part, (raw.functions.upload.SaveFilePart, raw.functions.upload.SaveBigFilePart)):
                return await invoke(part, *a, **kw)
            if failure is not None:
                return False
            try:
                if getattr(invoke, "__func__", None) is Session.invoke:
                    kw.update(sleep_threshold=0, retries=0)
                if await invoke(part, *a, **kw) is not True:
                    raise RuntimeError("Upload part not acknowledged")
                completed += 1
                return True
            except Exception as exc:
                failure = exc
                return False

        return SimpleNamespace(start=instance.start, stop=instance.stop, invoke=checked)

    async def check_progress(*_):
        if failure is not None:
            from pyrogram import StopTransmission
            raise StopTransmission

    if not kwargs.get("progress"):
        kwargs["progress"] = check_progress
    upload = FunctionType(fn.__code__, dict(fn.__globals__, Session=session), fn.__name__, fn.__defaults__, fn.__closure__)
    try:
        result = await upload(app, stream, **kwargs)
    except Exception:
        if failure is None:
            raise
        raise failure
    if failure is not None:
        raise failure
    expected = 1 if kwargs.get("file_id") is not None else getattr(result, "parts", None)
    if completed != expected:
        raise RuntimeError("Incomplete upload")
    return result


class _SingleWrite:
    """Bind the fork method to one call-local guard; never patch the shared client."""
    fetch_replies = 0

    def __init__(self, client, receipt, effect, body):
        self._body = body
        self._effect = effect
        self._receipt = receipt
        from ..core.receipts import _reviewed_client
        self._client = _reviewed_client(client) if effect is None else client
        self._submitted = False
        self._repair = None

    def __getattr__(self, name):
        return getattr(self._client, name)

    async def save_file(self, stream, **kwargs):
        handle = await save_checked(self._client, stream, **kwargs)
        if kwargs.get("file_id") is not None:
            # A successful repair returns None, not another upload handle.
            if self._repair is None or self._repair.media.file.id != kwargs["file_id"]:
                raise RuntimeError("Unexpected upload repair")
            self._submitted = False
        elif stream is not None and handle is None:
            raise RuntimeError("Missing upload handle")
        return handle

    async def invoke(self, request, **kwargs):
        from pyrogram import raw
        f = raw.functions.messages
        deleting = isinstance(request, (f.DeleteMessages, f.DeleteScheduledMessages, raw.functions.channels.DeleteMessages))
        if not deleting and not isinstance(request, (f.SendMessage, f.SendMedia, f.EditMessage, f.ForwardMessages)):
            return await self._client.invoke(request, **kwargs)
        # The fork can loop when the response has no recognized message.
        if self._submitted or (self._repair is not None and self._repair is not request):
            raise RuntimeError("No unambiguous receipt; refusing another submission")
        if self._effect is not None:
            # Even ParseMode.DISABLED strips whitespace. Keep the reviewed UTF-16 origin.
            request.message = self._effect["text" if isinstance(request, f.SendMessage) else "caption"]
        elif self._body and self._repair is None:
            # Local sends keep SDK markup. Restore only padding stripped by the parser,
            # once per request (a missing-part repair resubmits the same object).
            trimmed = self._body.lstrip()
            prefix = self._body[:len(self._body) - len(trimmed)]
            suffix = trimmed[len(trimmed.rstrip()):]
            request.message = prefix + request.message + suffix
            for entity in request.entities or ():
                entity.offset += len(prefix)  # All Unicode whitespace fits one UTF-16 unit.
        from .folders import resolved_id
        if not deleting:
            peer = request.to_peer if isinstance(request, f.ForwardMessages) else request.peer
            target = (int(self._effect["chat_id"]) if self._effect is not None
                      else await resolved_id(self._client, peer))
        self._submitted = True
        if self._receipt is not None:
            self._receipt["status"] = "outcome_unknown"
        from pyrogram.errors import FilePartMissing
        try:
            result = await self._client.invoke(request, retries=0, sleep_threshold=0)
        except FilePartMissing as exc:
            # Only a definitive rejection permits the fork's one-part repair.
            if self._receipt is not None:
                self._receipt["status"] = "not_applied"
            file = getattr(getattr(request, "media", None), "file", None)
            if self._repair is not None or file is None or not 0 <= exc.value < file.parts:
                raise RuntimeError("Cannot repair upload") from exc
            self._repair = request
            raise
        if deleting or (isinstance(request, (f.SendMessage, f.SendMedia))
                        and isinstance(result, raw.types.UpdateShortSentMessage)):
            return result
        answer = _acknowledged(request, result, target)
        if answer is None:
            if self._effect is not None:
                # The receipt layer owns the status of reviewed submissions.
                raise RuntimeError("Missing or ambiguous send acknowledgement")
            from ..core.errors import unknown_outcome
            raise unknown_outcome()
        return answer


def _acknowledged(request, result, target):
    # The SDK would parse the first edit or every new message in the batch.
    from types import SimpleNamespace
    from pyrogram import raw, utils
    from .send_album import _map_random_ids
    r, f = raw.types, raw.functions.messages
    updates = getattr(result, "updates", ()) or ()
    if isinstance(request, f.EditMessage):
        kinds = (r.UpdateEditMessage, r.UpdateEditChannelMessage)
        ids = [request.id]
    else:
        kinds = (r.UpdateNewMessage, r.UpdateNewChannelMessage)
        keys = request.random_id if isinstance(request, f.ForwardMessages) else [request.random_id]
        ids = _map_random_ids(keys, updates)
    wanted = set(ids)
    if not wanted or not all(wanted):
        return None
    selected = {}
    for update in updates:
        if not isinstance(update, kinds):
            continue
        msg = update.message
        if not isinstance(msg, r.Message) or msg.id not in wanted or utils.get_peer_id(msg.peer_id) != target:
            continue
        if msg.id in selected:
            return None
        selected[msg.id] = update
    if len(selected) != len(ids):
        return None
    return SimpleNamespace(updates=[selected[mid] for mid in ids], users=result.users, chats=result.chats)


async def operator_once(app, name, *args, **kwargs):
    from pyrogram.client import Client
    method = getattr(app, name)
    fork = getattr(Client, name)
    if getattr(method, "__func__", None) is not fork:
        return await method(*args, **kwargs)
    body = args[2] if name == "edit_message_text" else None
    return await fork(_SingleWrite(app, None, None, body), *args, **kwargs)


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
    body = options.get("text" if kind == "message" else "caption")
    if effect is None and options["chat_id"] in ("me", "self"):
        # Short acknowledgements in the fork require a peer with a numeric ID.
        from .folders import resolved_id
        options = dict(options, chat_id=await resolved_id(app, options["chat_id"]))
    return await fork(_SingleWrite(app, receipt, effect, body), **options)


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
