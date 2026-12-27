"""Validate and submit one immutable outbox snapshot. Never probe a user path."""
from ..core.errors import HarnessError


KINDS = ("photo", "video", "voice", "sticker")
FORMATS = {
    ("photo", "png"): ("png_pipe", "png"),
    ("photo", "jpg"): ("jpeg_pipe", "mjpeg"),
    ("photo", "jpeg"): ("jpeg_pipe", "mjpeg"),
    ("video", "mp4"): ("mov", "h264"),
    ("voice", "ogg"): ("ogg", "opus"),
    ("sticker", "webp"): ("webp_pipe", "webp"),
}


def _header(fmt, data):
    if fmt == "png_pipe":
        return data.startswith(b"\x89PNG\r\n\x1a\n") and data.endswith(b"IEND\xaeB`\x82") and b"acTL" not in data.partition(b"IDAT")[0]
    if fmt == "jpeg_pipe":
        return data.startswith(b"\xff\xd8\xff") and data.endswith(b"\xff\xd9")
    if fmt == "webp_pipe":
        return (data.startswith(b"RIFF") and int.from_bytes(data[4:8], "little") + 8 == len(data)
                and data[8:12] == b"WEBP" and data[12:16] in (b"VP8 ", b"VP8L", b"VP8X")
                and not (data[12:16] == b"VP8X" and data[20:21] and data[20] & 2))
    if fmt == "mov":
        return data[4:8] == b"ftyp" and data[8:12] in (b"isom", b"iso2", b"mp41", b"mp42", b"avc1")
    return fmt == "ogg" and data.startswith(b"OggS\x00")


def _probe(fmt, data):
    import json
    import os
    import subprocess
    import tempfile

    # A seekable anonymous file handles MP4 with trailing moov and Ogg duration.
    # No filename, URL protocols, automatic playlist detection or inherited secrets.
    with tempfile.TemporaryFile() as stream:
        stream.write(data)
        stream.seek(0)
        result = subprocess.run([
            "ffprobe", "-v", "error", "-protocol_whitelist", "fd", "-max_alloc", "67108864",
            "-threads", "1", "-max_streams", "2", "-f", fmt, "-i", "fd:", "-count_packets",
            "-show_entries", "stream=codec_type,codec_name,width,height,nb_read_packets,duration:stream_disposition=attached_pic",
            "-of", "json"], stdin=stream, capture_output=True, timeout=4, env={"PATH": os.defpath})
    if b"Protocol not found" in result.stderr or b"Option not found" in result.stderr:
        raise FileNotFoundError
    if result.returncode or result.stderr:
        raise ValueError
    return json.loads(result.stdout)["streams"]


def inspect_file(kind, filename, data):
    import math
    from subprocess import TimeoutExpired

    invalid = HarnessError("INVALID_FILE", "Unsupported or mismatched media.",
                           "Use JPEG/PNG, H.264 MP4 (optional AAC), Ogg Opus or static 512px WebP, matching the extension.")
    fmt, codec = FORMATS.get((kind, filename.rpartition(".")[2].lower()), (None, None))
    if not fmt or not _header(fmt, data) or (kind == "sticker" and len(data) > 512 * 1024):
        raise invalid
    try:
        streams = _probe(fmt, data)
        if kind == "video" and len(streams) == 2:
            streams = [s for s in streams if s["codec_name"] != "aac"]
        track, = streams
        if (track["codec_name"] != codec or track["disposition"]["attached_pic"]
                or int(track["nb_read_packets"]) < 1):
            raise invalid
        if kind in ("photo", "sticker") and int(track["nb_read_packets"]) != 1:
            raise invalid
        info = {"codec": codec}
        if kind != "voice":
            w, h = track["width"], track["height"]
            if min(w, h) <= 0 or (kind == "sticker" and max(w, h) != 512):
                raise invalid
            if kind == "photo" and (len(data) > 10 * 1024**2 or w + h > 10000 or max(w, h) > 20 * min(w, h)):
                raise invalid
            info.update(width=w, height=h)
        if kind in ("video", "voice"):
            seconds = float(track["duration"])
            if not 0 < seconds < 2**31 - 1:
                raise invalid
            info["duration"] = math.ceil(seconds)
        return info
    except FileNotFoundError:
        raise HarnessError("MEDIA_PROBE_UNAVAILABLE", "ffprobe is required for reviewed media.",
                           "Install FFmpeg with fd protocol support on the executing host.") from None
    except (ValueError, KeyError, TypeError, OSError, TimeoutExpired):
        raise invalid from None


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
        return await type(app).send_sticker(guard, sticker=stream, **options)
    options["caption"] = effect["caption"]
    if kind == "photo":
        return await type(app).send_photo(guard, photo=stream, **options)
    media = effect["media"]
    if kind == "voice":
        return await type(app).send_voice(guard, voice=stream, duration=media["duration"], **options)
    if kind == "video":
        return await type(app).send_video(guard, video=stream, duration=media["duration"], width=media["width"],
                                          height=media["height"], supports_streaming=False, **options)
    raise ValueError("Invalid reviewed media kind")


def matches(message, effect, sent):
    from pyrogram.enums import MessageMediaType
    kind = effect["media_type"]
    expected = MessageMediaType[kind.upper()]
    if getattr(message, "media", None) != expected or getattr(sent, "media", None) != expected:
        return False
    uid = getattr(getattr(sent, kind, None), "file_unique_id", None)
    return bool(uid and uid == getattr(getattr(message, kind, None), "file_unique_id", None)
                and (message.caption or "") == effect["caption"])
