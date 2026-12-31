"""Isolated JPEG preview renderer. Read only framed bytes, never a file name or URL."""
from io import BytesIO
import json
import sys

PIXELS = 16_000_000
MAX_OUTPUT = 256 * 1024


def tile(raw, edge, *, emoji=False):
    from PIL import Image, ImageOps
    try:
        formats = ("JPEG", "WEBP") if emoji else ("JPEG", "PNG", "WEBP")
        with Image.open(BytesIO(raw), formats=formats) as image:
            if image.width * image.height > PIXELS or max(image.size) > 16384:
                return None, "PIXEL_LIMIT"
            if getattr(image, "is_animated", False):
                return None, "UNSUPPORTED_MEDIA"
            if emoji and image.mode == "RGBA":
                box = image.getbbox()
                if box and box != (0, 0, *image.size):
                    image = image.crop(box)
            image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
            rgba = ImageOps.exif_transpose(image).convert("RGBA")
            if emoji:
                return rgba, None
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


def emoji_item(raw, codec, count):
    if not raw:
        return [], "NO_PREVIEW"
    if codec == "still":
        image, error = tile(raw, 192, emoji=True)
        return ([], error) if error else ([image], [])
    from .frames import decode
    images, status = decode(raw, codec, count, alpha=True)
    return (images, status) if images else ([], status[0])


def icons(images):
    from PIL import Image, ImageChops
    # Trim transparent margins once per row. Per-frame cropping would erase motion.
    box = None
    if len({im.size for im in images}) == 1:
        mask = images[0].getchannel("A")
        for im in images[1:]:
            mask = ImageChops.lighter(mask, im.getchannel("A"))
        box = mask.getbbox()
    for image in images:
        icon = image.crop(box) if box else image
        scale = 128 / max(icon.size)
        yield icon.resize(tuple(max(1, round(n * scale)) for n in icon.size), Image.Resampling.LANCZOS)


def emoji_sheet(parts, codecs, count):
    from PIL import Image, ImageDraw
    items = [emoji_item(raw, codec, count) for raw, codec in zip(parts, codecs)]
    status = [result for _, result in items]
    if not any(images for images, _ in items):
        return None, status
    motion = any(len(images) > 1 for images, _ in items)
    if motion:
        columns, rows = max(len(images) for images, _ in items), len(parts)
    else:
        columns = 2 if len(parts) == 4 else min(len(parts), 3)
        rows = (len(parts) + columns - 1) // columns
    sheet = Image.new("RGB", (144 * columns, 160 * rows), "#202124")
    draw = ImageDraw.Draw(sheet)
    for i, (images, times) in enumerate(items):
        row, col = (i, 0) if motion else divmod(i, columns)
        x, y = col * 144, row * 160
        draw.text((x + 8, y), str(i + 1), font_size=19, fill="white")
        if not images:
            draw.text((x + 72, y + 88), "?", font_size=30, anchor="mm", fill="white")
            continue
        for j, icon in enumerate(icons(images)):
            if len(images) > 1:
                draw.text((x + 40, y + 2), f"{times[j] / 1000:.3f} s", font_size=16, fill="white")
            draw.rectangle((x + 8, y + 24, x + 135, y + 151), fill="#767676")
            sheet.paste(icon, (x + 72 - icon.width // 2, y + 88 - icon.height // 2), icon)
            x += 144
    return sheet, status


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
    return process(sys.stdin.buffer, sys.stdout.buffer, *map(int, sys.argv[1:]))


def process(stream, output, max_input=8 * 1024**2, max_output=MAX_OUTPUT):
    lengths, motion = json.loads(stream.readline(256))
    if (not isinstance(lengths, list) or not 1 <= len(lengths) <= 10
            or any(type(n) is not int or n < 0 for n in lengths)):
        return 1
    emoji = motion and motion[0] == "emoji"
    layout = motion and motion[0] == "layout"
    if sum(lengths[1:] if layout else lengths) > max_input:
        return 1
    if layout or emoji:
        if layout:
            if lengths[0] > 128 * 1024:
                return 1
            scene = json.loads(stream.read(lengths.pop(0)))
            if not isinstance(scene, list) or not 1 <= len(scene) <= 72:
                return 1
        if len(motion) != 3 or len(lengths) > 6:
            return 1
        _, codecs, count = motion
        if (not isinstance(codecs, list) or len(codecs) != len(lengths)
                or type(count) is not int or not 2 <= count <= 6
                or any(c not in ("still", "tgs", "matroska", "missing") or (c == "missing" and n)
                       for c, n in zip(codecs, lengths))):
            return 1
        parts = [stream.read(n) for n in lengths]
        if list(map(len, parts)) != lengths:
            return 1
        if layout:
            try:
                from .layout_worker import render as render_layout
                image, status = render_layout(scene, parts, codecs, count)
            except (OSError, AttributeError):
                image, status = None, {"error": "LAYOUT_UNAVAILABLE"}
        else:
            image, status = emoji_sheet(parts, codecs, count)
    elif motion:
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
            if emoji and quality == 48:
                # Keep text legible on noisy six-by-six sheets instead of
                # pushing JPEG quantization to extremes.
                image.thumbnail((648, 720))
            out = BytesIO()
            image.save(out, format="JPEG", quality=quality)
            if out.tell() <= max_output:
                data = out.getvalue()
                break
        if not data:
            return 1
    output.write(json.dumps(status).encode() + b"\n" + data)


if __name__ == "__main__":
    sys.exit(main())
