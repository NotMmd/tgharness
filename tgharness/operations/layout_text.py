"""Pango/Cairo shaping inside the short-lived preview worker only.

Use the same layout for glyphs, wrapping and object rectangles. Input is always
plain UTF-8, never Pango markup, a font name, a path or a Cairo command.
"""
from ctypes import CDLL, Structure, byref, c_char_p, c_double, c_int, c_uint, c_void_p
from functools import lru_cache

SCALE = 1024


class Rect(Structure):
    _fields_ = [(name, c_int) for name in ('x', 'y', 'width', 'height')]


class Attribute(Structure):
    # Public PangoAttribute prefix. Pango indices are bytes, not UTF-16 units.
    _fields_ = [('klass', c_void_p), ('start_index', c_uint), ('end_index', c_uint)]


@lru_cache(maxsize=1)
def library():
    lib = CDLL('libpangocairo-1.0.so.0')
    ptr, num, real = c_void_p, c_int, c_double
    signatures = {
        'cairo_image_surface_create_for_data': (ptr, ptr, num, num, num, num),
        'cairo_surface_flush': (None, ptr), 'cairo_surface_destroy': (None, ptr),
        'cairo_create': (ptr, ptr), 'cairo_destroy': (None, ptr),
        'cairo_set_source_rgb': (None, ptr, real, real, real), 'cairo_paint': (None, ptr),
        'pango_cairo_create_layout': (ptr, ptr), 'pango_cairo_show_layout': (None, ptr, ptr),
        'pango_font_description_from_string': (ptr, c_char_p),
        'pango_layout_set_font_description': (None, ptr, ptr), 'pango_font_description_free': (None, ptr),
        'pango_layout_set_text': (None, ptr, c_char_p, num), 'pango_layout_set_width': (None, ptr, num),
        'pango_layout_set_wrap': (None, ptr, num), 'pango_layout_set_alignment': (None, ptr, num),
        'pango_attr_list_new': (ptr,), 'pango_attr_list_unref': (None, ptr),
        'pango_attr_foreground_new': (ptr, c_uint, c_uint, c_uint),
        'pango_attr_weight_new': (ptr, num), 'pango_attr_style_new': (ptr, num),
        'pango_attr_strikethrough_new': (ptr, num), 'pango_attr_underline_new': (ptr, num),
        'pango_attr_list_insert': (None, ptr, ptr), 'pango_attr_shape_new': (ptr, ptr, ptr),
        'pango_layout_set_attributes': (None, ptr, ptr), 'pango_layout_get_pixel_size': (None, ptr, ptr, ptr),
        'pango_layout_index_to_pos': (None, ptr, num, ptr),
        'pango_layout_get_unknown_glyphs_count': (num, ptr), 'g_object_unref': (None, ptr),
    }
    for name, (result, *args) in signatures.items():
        fn = getattr(lib, name)
        fn.argtypes, fn.restype = args, result
    return lib


def shape(block, width, height, background, color, *, center=False, size=30):
    from PIL import Image
    import sys
    lib = library()
    text = block['text']
    side = size + 6
    buf = bytearray(width * height * 4)
    surface = lib.cairo_image_surface_create_for_data(byref(c_int.from_buffer(buf)), 1, width, height, width * 4)
    ctx = lib.cairo_create(surface)
    layout = lib.pango_cairo_create_layout(ctx)
    attrs = lib.pango_attr_list_new()
    font = lib.pango_font_description_from_string(f'Vazirmatn,Noto Sans Arabic,DejaVu Sans {size}px'.encode())
    try:
        lib.pango_layout_set_font_description(layout, font)
        lib.pango_layout_set_width(layout, width * SCALE)
        lib.pango_layout_set_wrap(layout, 2)  # WORD_CHAR
        lib.pango_layout_set_alignment(layout, int(center))
        raw = bytearray()
        offsets = []
        cursor = 0
        for start, end, index in block['spans']:
            raw.extend(text[cursor:start].encode())
            offsets.append((len(raw), index))
            slot = Rect(0, -(size - 1) * SCALE, side * SCALE, side * SCALE)
            attr = lib.pango_attr_shape_new(byref(slot), byref(slot))
            bounds = Attribute.from_address(attr)
            bounds.start_index = len(raw)
            raw.extend('\ufffc'.encode())  # U+FFFC: one neutral inline object
            bounds.end_index = len(raw)
            lib.pango_attr_list_insert(attrs, attr)
            cursor = end
        raw.extend(text[cursor:].encode())
        # Resolve style boundaries after replacing each fallback with one object.
        # Never interpolate untrusted text into a formatting language.
        if block.get('styles'):
            ends = {a: b for a, b, _ in block['spans']}
            indices = {0: 0}
            pos = byte = 0
            while pos < len(text):
                byte += 3 if pos in ends else len(text[pos].encode())
                pos = ends.get(pos, pos + 1)
                indices[pos] = byte
            styles = {
                'link': lambda: lib.pango_attr_foreground_new(0, 29000, 53000),
                'bold': lambda: lib.pango_attr_weight_new(700),
                'italic': lambda: lib.pango_attr_style_new(2),
                'strikethrough': lambda: lib.pango_attr_strikethrough_new(1),
                'underline': lambda: lib.pango_attr_underline_new(1),
            }
            for start, end, tag in block['styles']:
                if start in indices and end in indices:
                    attr = styles[tag]()
                    bounds = Attribute.from_address(attr)
                    bounds.start_index, bounds.end_index = indices[start], indices[end]
                    lib.pango_attr_list_insert(attrs, attr)
        lib.pango_layout_set_text(layout, bytes(raw), len(raw))
        lib.pango_layout_set_attributes(layout, attrs)
        h = c_int()
        lib.pango_layout_get_pixel_size(layout, None, byref(h))
        boxes = []
        for offset, index in offsets:
            r = Rect()
            lib.pango_layout_index_to_pos(layout, offset, byref(r))
            # RTL runs have negative width, with x at the leading (right) edge.
            x = (r.x + min(0, r.width)) // SCALE
            y = (r.y + r.height // 2) // SCALE - side // 2
            boxes.append((index, x, y, side))
        lib.cairo_set_source_rgb(ctx, *(c / 255 for c in background))
        lib.cairo_paint(ctx)
        lib.cairo_set_source_rgb(ctx, *(c / 255 for c in color))
        lib.pango_cairo_show_layout(ctx, layout)
        lib.cairo_surface_flush(surface)
        mode = 'BGRX' if sys.byteorder == 'little' else 'XRGB'
        image = Image.frombytes('RGB', (width, min(height, max(1, h.value))), bytes(buf), 'raw', mode)
        return image, boxes, h.value > height, bool(lib.pango_layout_get_unknown_glyphs_count(layout))
    finally:
        lib.pango_font_description_free(font)
        lib.pango_attr_list_unref(attrs)
        lib.g_object_unref(layout)
        lib.cairo_destroy(ctx)
        lib.cairo_surface_destroy(surface)
