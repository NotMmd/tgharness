"""Motion previews. Native decoders are imported only by the bounded worker."""
import importlib.util
from io import BytesIO

from ..core.errors import HarnessError

FORMATS = {"video/mp4": "mov", "video/webm": "matroska", "application/x-tgsticker": "tgs"}


def failure(code):
    if code == "CODEC_UNAVAILABLE":
        return HarnessError(code, "Motion decoder unavailable.", "Install tgharness[frames] on the session owner.")
    if code == "FRAME_LIMIT":
        return HarnessError(code, "Clip exceeds decoder limits.", "Use a shorter or smaller clip.")
    if code == "UNSUPPORTED_MEDIA":
        return HarnessError(code, "No supported clip found.", "Select an MP4, WebM or TGS file with a known size.")
    return HarnessError(code, "No reliable timed frames.", "Check the format and timestamps or use a thumbnail.")


async def select_asset(app, msg, args):
    eid = args.get("emoji_id")
    if eid is not None:
        from types import SimpleNamespace
        from . import emoji
        if not emoji.valid(eid) or not any(row["id"] == eid for row in emoji.occurrences(msg)):
            raise emoji.missing()
        doc, _ = (await emoji.documents(app, [eid]))[eid]
        file_id, size, _ = emoji._asset(doc, original=True)
        if not 0 < size <= emoji.MAX_ORIGINAL:
            raise HarnessError("SIZE_LIMIT", "Emoji exceeds the file budget.", "Check the size limit.")
        asset = SimpleNamespace(file_id=file_id, file_size=size, mime_type=doc.mime_type)
    else:
        asset = next((getattr(msg, k) for k in ("video", "video_note", "animation", "sticker", "document")
                      if getattr(msg, k, None)), None)
    codec = FORMATS.get(getattr(asset, "mime_type", None))
    if not codec or not asset.file_id or not asset.file_size or asset.file_size < 0:
        raise failure("UNSUPPORTED_MEDIA")
    if not importlib.util.find_spec("rlottie_python" if codec == "tgs" else "av"):
        raise failure("CODEC_UNAVAILABLE")
    return asset, codec


class Limit(Exception):
    pass


def _video_frames(container, stream, alpha):
    import av
    # Native VP8/9 decoders ignore WebM BlockAdditional alpha packets.
    vpx = {"vp8": "libvpx", "vp9": "libvpx-vp9"}.get(stream.codec_context.name)
    if alpha and stream.metadata.get("alpha_mode") == "1" and vpx in av.codecs_available:
        decoder = av.CodecContext.create(vpx, "r")
        decoder.thread_count = 1
        for packet in container.demux(stream):
            yield from decoder.decode(packet)
    else:
        yield from container.decode(stream)


def video(raw, codec, count, *, alpha=False):
    import av
    # Force a container and deny nested I/O. No CLI, filesystem path or URL input.
    with av.open(BytesIO(raw), format=codec, options={"protocol_whitelist": "none"}) as container:
        stream = container.streams.video[0]
        stream.codec_context.thread_count = 1
        if stream.codec_context.width * stream.codec_context.height > 4096 * 2160:
            raise Limit
        # Retain a thinning set of small samples, plus the true last frame. Use
        # presentation times, not the Telegram duration or an assumed frame rate.
        samples = []
        step = 1
        last = first = None
        for n, frame in enumerate(_video_frames(container, stream, alpha)):
            if n >= 1200 or frame.width * frame.height > 4096 * 2160:
                raise Limit
            if frame.pts is None or not frame.time_base:
                raise ValueError
            stamp = frame.pts * frame.time_base
            if first is None:
                first = stamp
            ms = round((stamp - first) * 1000)
            if ms > 60000:
                raise Limit
            if last is not None and ms <= last[0]:
                raise ValueError
            last = ms, frame
            if n == 0 or (count > 2 and n % step == 0):
                samples.append((ms, small(frame, alpha=alpha)))
                if len(samples) == 48:
                    samples = samples[::2]
                    step *= 2
        if last and last[0] != samples[-1][0]:
            samples.append((last[0], small(last[1], alpha=alpha)))
    if len(samples) <= count:
        return samples
    result = [samples[0]]
    start = 1
    for i in range(1, count - 1):
        goal = samples[-1][0] * i / (count - 1)
        pos = min(range(start, len(samples) - (count - i - 1)), key=lambda j: abs(samples[j][0] - goal))
        result.append(samples[pos])
        start = pos + 1
    return result + [samples[-1]]


def small(frame, *, alpha=False):
    ratio = min(192 / max(frame.width, frame.height), 1)
    width, height = max(1, round(frame.width * ratio)), max(1, round(frame.height * ratio))
    if alpha:
        from PIL import Image
        rgba = frame.reformat(width=width, height=height, format="rgba")
        plane = rgba.planes[0]
        image = Image.frombytes("RGBA", (width, height), plane, "raw", "RGBA", plane.line_size)
    else:
        image = frame.to_image(width=width, height=height)
    return image.rotate(frame.rotation, expand=True) if frame.rotation else image


def animated_sticker(raw, count, *, alpha=False):
    import json
    import zlib
    from PIL import Image
    from rlottie_python import LottieAnimation

    inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
    data = inflater.decompress(raw, 1024**2 + 1)
    if len(data) > 1024**2:
        raise Limit
    if not inflater.eof or inflater.unused_data:
        raise ValueError
    obj = json.loads(data.decode("utf-8"))
    # Only vector assets; no external or embedded images, fonts or audio.
    if (not obj.get("layers") or obj.get("fonts") or obj.get("chars")
            or any(not isinstance(a.get("layers"), list) or "p" in a or "u" in a for a in obj.get("assets", []))):
        raise ValueError
    # Telegram also ships clips cut from longer timelines (e.g. [120, 299)).
    # Bound absolute indices for the native decoder, and playable duration separately.
    if not (0 < obj["w"] <= 512 and 0 < obj["h"] <= 512 and 1 <= obj["fr"] <= 60
            and 0 <= obj["ip"] < obj["op"] <= 65535 and obj["op"] - obj["ip"] <= 240):
        raise Limit
    # Re-serialize the validated tree (no duplicate JSON keys or non-finite literals).
    try:
        animation = LottieAnimation.from_data(json.dumps(obj, allow_nan=False, separators=(",", ":")))
    except OSError as exc:
        raise ImportError from exc
    if not animation.animation_p:
        raise ValueError
    # Lottie op is exclusive. Some rlottie builds include that boundary.
    total = min(animation.lottie_animation_get_totalframe(), int(obj["op"] - obj["ip"]))
    rate = animation.lottie_animation_get_framerate()
    if not (1 <= total <= 240 and 0 < rate <= 60):
        raise Limit
    count = min(count, total)
    pairs = []
    for i in range(count):
        n = round(i * (total - 1) / max(1, count - 1))
        rgba = animation.render_pillow_frame(frame_num=n, width=192, height=192)
        if alpha:
            # rlottie renders premultiplied color, despite the RGBA mode.
            image = Image.frombytes("RGBa", rgba.size, rgba.tobytes()).convert("RGBA")
        else:
            image = Image.new("RGB", rgba.size, "white")
            image.paste(rgba, mask=rgba.getchannel("A"))
        pairs.append((round(n * 1000 / rate), image))
    return pairs


def decode(raw, codec, count, *, alpha=False):
    try:
        if codec == "tgs":
            pairs = animated_sticker(raw, count, alpha=alpha)
        else:
            import av
            try:
                pairs = video(raw, codec, count, alpha=alpha)
            except av.error.DecoderNotFoundError:
                return None, ["CODEC_UNAVAILABLE"]
        if not pairs:
            raise ValueError
        return [image for _, image in pairs], [ms for ms, _ in pairs]
    except (Limit, MemoryError):
        return None, ["FRAME_LIMIT"]
    except (ImportError, FileNotFoundError):
        return None, ["CODEC_UNAVAILABLE"]
    except Exception:
        return None, ["INVALID_ANIMATION"]
