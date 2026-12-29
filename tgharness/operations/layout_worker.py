"""Bounded local approximation; preserve logical slots even for clipped or absent artwork."""
from itertools import groupby

from .layout_text import shape
from .preview_worker import emoji_item, icons

WIDTH, HEIGHT = 800, 1800
CANVAS, BUBBLE, INK = (222, 235, 245), (255, 255, 255), (23, 43, 64)
TINT, BLUE = (239, 248, 255), (13, 97, 168)


def paste(canvas, icon, x, y, side):
    from PIL import Image
    scale = side / max(icon.size)
    icon = icon.resize(tuple(max(1, round(n * scale)) for n in icon.size), Image.Resampling.LANCZOS)
    canvas.paste(icon, (x + (side - icon.width) // 2, y + (side - icon.height) // 2), icon)


def render(blocks, parts, codecs, count):
    from PIL import Image, ImageDraw, ImageStat
    assets = [emoji_item(raw, codec, count) for raw, codec in zip(parts, codecs)]
    art = [list(icons(frames)) for frames, _ in assets]
    # The middle frame can be blank. Keep original timing in the strip but
    # pick the nearest nonempty sample for placement in text and buttons.
    stills = []
    for i, frames in enumerate(art):
        visible = [j for j, frame in enumerate(frames) if frame.getbbox()]
        if frames and not visible:
            assets[i] = ([], 'NO_PREVIEW')
            art[i] = []
        stills.append(frames[min(visible, key=lambda j: abs(j - len(frames)//2))] if visible else None)
    canvas = Image.new('RGB', (WIDTH, HEIGHT), CANVAS)
    draw = ImageDraw.Draw(canvas)
    warnings, boxes = set(), []
    y = 24
    # Reserve a strip for each moving asset, with the same 1-based item index.
    moving = [i for i, frames in enumerate(art) if len(frames) > 1]
    bottom = HEIGHT - 64 - 118 * len(moving)

    def row_key(block):
        return block['kind'], block.get('row', id(block))

    for (kind, _), group in groupby(blocks, row_key):
        cells = list(group)
        button = 'row' in cells[0]
        bg, fg = (TINT, BLUE) if button or kind == 'quote' else (BUBBLE, INK)
        width = (WIDTH - 48 + 10) // len(cells) - 10
        if width < 74 or y + 82 > bottom:
            warnings.add('clipped')
            boxes.extend(None for cell in cells for _ in cell['spans'])
            continue
        pad = 10 if button else 24
        size = 24 if button or kind == 'reaction' else 30
        limit = min(bottom - y - 36, 120 if button else 1050)
        layers = [shape(cell, width - 2 * pad, limit, bg, fg, center=button, size=size) for cell in cells]
        height = max(layer.height for layer, *_ in layers) + 30
        for col, (layer, slots, cut, missing) in enumerate(layers):
            if cut:
                warnings.add('clipped')
            if missing:
                warnings.add('missing_glyphs')
            left = 24 + col * (width + 10)
            draw.rounded_rectangle((left, y, left + width, y + height), 16 if button else 22, bg)
            if kind == 'quote':
                draw.rounded_rectangle((left + 9, y + 14, left + 14, y + height - 14), 2, BLUE)
            top = y + (height - layer.height) // 2
            canvas.paste(layer, (left + pad, top))
            for index, dx, dy, side in slots:
                if dx < 0 or dy < 0 or dx + side > layer.width or dy + side > layer.height:
                    boxes.append(None)
                    warnings.add('clipped')
                    continue
                x, cy = left + pad + dx, top + dy
                icon = stills[index - 1] if index else None
                if icon is not None:
                    # Do not lose white artwork against light message bubbles.
                    if ImageStat.Stat(icon.convert('L'), icon.getchannel('A')).mean[0] >= 205:
                        draw.rectangle((x, cy, x + side - 1, cy + side - 1), fill=(76, 102, 126))
                    paste(canvas, icon, x, cy, side)
                else:
                    draw.rounded_rectangle((x, cy, x + side - 1, cy + side - 1), 6, (83, 103, 124))
                    draw.text((x + side//2, cy + side//2), '?' if index else '...', font_size=18, anchor='mm')
                boxes.append([x, cy, side])
        y += height + 10
    for index in moving:
        frames = art[index]
        times = assets[index][1]
        draw.rounded_rectangle((24, y, WIDTH - 24, y + 108), 16, (34, 53, 74))
        draw.text((42, y + 41), f'#{index + 1}', font_size=21, fill='white')
        for j, frame in enumerate(frames):
            x = 92 + (2*j+1) * 664 // (2 * len(frames))
            paste(canvas, frame, x - 36, y + 7, 72)
            draw.text((x, y + 92), f'{times[j]} ms', anchor='mm', font_size=16, fill='white')
        y += 118
    if 'clipped' in warnings:
        draw.text((WIDTH // 2, y + 15), '... partial layout ...', font_size=19, anchor='mm', fill=INK)
        y += 30
    return canvas.crop((0, 0, WIDTH, y + 14)), dict(items=[s for _, s in assets],
                                                  boxes=boxes, warnings=sorted(warnings))
