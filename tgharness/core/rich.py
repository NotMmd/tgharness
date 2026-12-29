"""Project native Telegram RichMessage blocks, never the raw peer or media objects."""

# Child order is also reading order. Inline spans concatenate, unlike page blocks.
_CHILDREN = ("title", "author", "text", "texts", "source", "alt", "cover", "blocks",
             "items", "rows", "cells", "caption", "credit")
_ATTRS = frozenset("""rtl part url name email phone language document_id photo_id video_id
    audio_id user_id webpage_id poster_photo_id author_photo_id published_date date
    w h open checked checkbox num value start reversed type header colspan rowspan
    align_center align_right valign_middle valign_bottom bordered striped spoiler autoplay
    loop relative short_time long_time short_date long_date day_of_week""".split())


def add_rich(row, msg, *, detail, custom_emoji=None, hints=None):
    body = getattr(getattr(msg, "_raw", None), "rich_message", None)
    if body is None:
        return
    remaining = 4096
    partial = bool(getattr(body, "part", False))

    def visit(obj, depth=0):
        nonlocal remaining, partial
        if depth > 32 or remaining <= 0:
            partial = True
            return None, ""
        remaining -= 1
        if isinstance(obj, str):
            return str(obj), str(obj)
        kind = type(obj).__name__
        if not (kind in ("RichMessage", "PageCaption") or
                kind.startswith(("Text", "PageBlock", "PageTable", "PageList"))):
            partial = True
            return None, ""
        if hints is not None:
            if kind == "TextCustomEmoji":
                hints.add("custom_emoji")
            if getattr(obj, "url", None):
                hints.add("hidden_link")
        if kind == "TextCustomEmoji" and custom_emoji is not None:
            custom_emoji.append(dict(id=str(obj.document_id), source="rich", fallback=obj.alt))
        node = {"type": kind}
        if kind == "PageBlockUnsupported":
            partial = True
        for key in getattr(obj, "__slots__", ()):
            val = getattr(obj, key, None)
            if key in _CHILDREN or key in ("photos", "documents") or val is None or val is False:
                continue
            if key in _ATTRS and isinstance(val, (int, str)):
                node["list_type" if key == "type" else key] = str(val) if key.endswith("_id") else val
            else:
                partial = True
        parts = []
        for key in _CHILDREN:
            val = getattr(obj, key, None)
            if val is None:
                continue
            if isinstance(val, (list, tuple)):
                children, lines = [], []
                for child in val:
                    if remaining <= 0:
                        partial = True
                        break
                    item, line = visit(child, depth + 1)
                    if item is not None:
                        children.append(item)
                    if line or key == "cells":
                        lines.append(line)
                node[key] = children
                text = {"texts": "", "cells": "\t"}.get(key, "\n").join(lines)
            else:
                node[key], text = visit(val, depth + 1)
            if text:
                parts.append(text)
        return node, "\n".join(parts)

    tree, text = visit(body)
    row["is_rich"] = True
    if text and text not in (row.get("text"), row.get("caption")):
        row["rich_text" if row.get("text") or row.get("caption") else "text"] = text
    if partial:
        row["rich_partial"] = True
    if detail:
        row["rich_message"] = tree
