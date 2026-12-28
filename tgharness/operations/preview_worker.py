"""Isolated JPEG preview renderer. Read only framed bytes, never a file name or URL."""
from io import BytesIO
import json
import sys

PIXELS = 16_000_000
MAX_OUTPUT = 256 * 1024


def tile(raw, edge):
    from PIL import Image, ImageOps
    try:
        with Image.open(BytesIO(raw), formats=("JPEG", "PNG", "WEBP")) as image:
            if image.width * image.height > PIXELS or max(image.size) > 16384:
                return None, "PIXEL_LIMIT"
            if getattr(image, "is_animated", False):
                return None, "UNSUPPORTED_MEDIA"
            image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
            rgba = ImageOps.exif_transpose(image).convert("RGBA")
            clean = Image.new("RGB", rgba.size, "white")
            clean.paste(rgba, mask=rgba.getchannel("A"))
            return clean, None
    except Image.DecompressionBombError:
        return None, "PIXEL_LIMIT"
    except (OSError, ValueError, SyntaxError, OverflowError):
        return None, "INVALID_IMAGE"


def render(parts):
    if len(parts) == 1:
        image, error = tile(parts[0], 640)
        return image, [error]
    tiles = [tile(part, 192) if part else (None, "NO_PREVIEW") for part in parts]
    errors = [error for _, error in tiles]
    return (None if all(errors) else grid([im for im, _ in tiles])), errors


def grid(parts, times=None):
    from PIL import Image, ImageDraw
    columns = min(len(parts), 3 if len(parts) <= 9 else 4)
    rows = (len(parts) + columns - 1) // columns
    sheet = Image.new("RGB", (224 * columns, 224 * rows), "#202124")
    draw = ImageDraw.Draw(sheet)
    for index, image in enumerate(parts):
        x, y = index % columns * 224, index // columns * 224
        if image:
            sheet.paste(image, (x + (224 - image.width) // 2, y + 28 + (192 - image.height) // 2))
        else:
            draw.rectangle((x + 12, y + 32, x + 211, y + 211), fill="#414347")
            draw.text((x + 103, y + 100), "?", font_size=30, fill="white")
        draw.text((x + 8, y + 2), str(index + 1), font_size=20, fill="white")
        if times is not None:
            draw.text((x + 51, y + 3), f"{times[index] / 1000:.3f} s", font_size=17, fill="white")
    return sheet


def main():
    if sys.platform.startswith("linux"):
        import os
        import resource
        if hasattr(os, "sched_getaffinity"):
            allowed = sorted(os.sched_getaffinity(0))
            if len(allowed) > 2:
                os.sched_setaffinity(0, allowed[:2])
        for key, cap in ((resource.RLIMIT_CORE, 0), (resource.RLIMIT_AS, 512 * 1024**2), (resource.RLIMIT_CPU, 8)):
            _, hard = resource.getrlimit(key)
            bound = cap if hard == resource.RLIM_INFINITY else min(hard, cap)
            resource.setrlimit(key, (bound, bound))
    stream = sys.stdin.buffer
    lengths, motion = json.loads(stream.readline(256))
    if not 1 <= len(lengths) <= 10 or min(lengths) < 0 or sum(lengths) > 8 * 1024**2:
        return 1
    if motion:
        from .frames import decode
        if len(lengths) != 1 or motion[0] not in ("mov", "matroska", "tgs") or not 2 <= motion[1] <= 6:
            return 1
        tiles, status = decode(stream.read(lengths[0]), *motion)
        image = grid(tiles, status) if tiles else None
    else:
        image, status = render([stream.read(n) for n in lengths])
    data = b""
    if image:
        for quality in (84, 66, 48, 32):
            out = BytesIO()
            image.save(out, format="JPEG", quality=quality)
            if out.tell() <= MAX_OUTPUT:
                data = out.getvalue()
                break
        if not data:
            return 1
    sys.stdout.buffer.write(json.dumps(status).encode() + b"\n" + data)


if __name__ == "__main__":
    sys.exit(main())
