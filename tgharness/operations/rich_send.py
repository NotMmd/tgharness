"""Native MTProto blocks. No markup parsing, media fetches or plain-text fallback."""
import json
from io import BytesIO
from urllib.parse import urlsplit

from ..core.errors import HarnessError

MAX_BYTES = 256 * 1024
MAX_TEXT = 32768
MAX_BLOCKS = 500
STYLES = {"bold": "TextBold", "italic": "TextItalic", "code": "TextFixed",
          "underline": "TextUnderline", "strike": "TextStrike", "spoiler": "TextSpoiler"}


def parse(data):
    def unique(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError
        return dict(pairs)
    if len(data) > MAX_BYTES:
        raise ValueError
    return json.loads(data.decode("utf-8"), object_pairs_hook=unique)


def invalid(reason):
    return HarnessError("INVALID_ARGUMENT", reason, "Check examples send-rich. Use explicit blocks, not HTML or Markdown.")


def check(obj, keys, flag=None):
    if not isinstance(obj, dict) or obj.keys() - keys or (flag and type(obj.get(flag, False)) is not bool):
        raise invalid("Unexpected rich fields or flag type.")


def build(body, r):
    check(body, {"rtl", "blocks"}, "rtl")
    blocks = body.get("blocks")
    if not isinstance(blocks, list) or not 1 <= len(blocks) <= MAX_BLOCKS:
        raise invalid("Expected 1–500 rich blocks.")
    remaining = MAX_TEXT
    visible = False

    def plain(value):
        nonlocal remaining, visible
        if not isinstance(value, str) or not value or "\0" in value:
            raise invalid("Expected nonempty text without NUL.")
        visible = visible or bool(value.strip())
        remaining -= len(value)
        if remaining < 0:
            raise invalid("Rich text exceeds 32768 characters.")
        return r.TextPlain(text=value)

    def span(value):
        if isinstance(value, str):
            return plain(value)
        if not isinstance(value, dict) or not isinstance(value.get("type"), str):
            raise invalid("Expected a string or inline entity.")
        kind = value["type"]
        text = plain(value.get("text"))
        if kind == "link":
            check(value, {"type", "text", "url"})
            url = value.get("url")
            if (not isinstance(url, str) or not url.startswith("https://") or len(url) > 2048 or not url.isprintable()
                    or any(c.isspace() or c == "\\" for c in url)):
                raise invalid("Invalid link.")
            parts = urlsplit(url)
            if parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.port == 0:
                raise invalid("Use an absolute HTTPS link without credentials.")
            return r.TextUrl(text=text, url=url, webpage_id=0)
        check(value, {"type", "text"})
        if kind not in STYLES:
            raise invalid("Unsupported rich entity.")
        return getattr(r, STYLES[kind])(text=text)

    def inline(value):
        if not isinstance(value, list):
            return plain(value)
        if not 1 <= len(value) <= 128:
            raise invalid("Expected 1–128 inline spans.")
        items = [span(x) for x in value]
        return items[0] if len(items) == 1 else r.TextConcat(texts=items)

    def block(obj):
        if not isinstance(obj, dict):
            raise invalid("Expected a typed rich block.")
        kind = obj.get("type")
        if kind == "table":
            check(obj, {"type", "header", "rows"}, "header")
            rows = obj.get("rows")
            if not isinstance(rows, list) or not rows or not isinstance(rows[0], list) or not 1 <= len(rows[0]) <= 20:
                raise invalid("Expected a table with 1–20 columns.")
            result = []
            for i, row in enumerate(rows):
                if not isinstance(row, list) or len(row) != len(rows[0]):
                    raise invalid("Table rows must have the same width.")
                cells = [r.PageTableCell(text=inline(v), header=i == 0 and obj.get("header", False)) for v in row]
                result.append(r.PageTableRow(cells=cells))
            return r.PageBlockTable(title=r.TextEmpty(), rows=result)
        if kind == "quote":
            check(obj, {"type", "text", "caption"})
            caption = inline(obj["caption"]) if "caption" in obj else r.TextEmpty()
            return r.PageBlockBlockquote(text=inline(obj.get("text")), caption=caption)
        check(obj, {"type", "text"})
        if kind not in ("heading", "paragraph"):
            raise invalid("Unsupported rich block.")
        cls = r.PageBlockHeading2 if kind == "heading" else r.PageBlockParagraph
        return cls(text=inline(obj.get("text")))

    encoded = [block(b) for b in blocks]
    if not visible:
        raise invalid("Rich text cannot be blank.")
    return r.InputRichMessage(blocks=encoded, rtl=body.get("rtl", False), noautolink=True)


async def prepare(app, effect, body):
    try:
        from pyrogram import raw, utils
        r = raw.types
        if len(json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()) > MAX_BYTES:
            raise invalid("Rich JSON exceeds 256 KiB.")
        rich = build(body, r)
        reply, topic = effect["reply_to"], effect["topic"]
        if any(x and x >= 2**31 for x in (reply, topic)):
            raise invalid("Invalid reply or topic ID.")
        route = r.InputReplyToMessage(reply_to_msg_id=reply or topic, top_msg_id=topic) if reply or topic else None
    except (ValueError, RecursionError):
        raise invalid("Invalid rich text or URL.") from None
    except (AttributeError, ImportError, TypeError):
        raise unsupported() from None
    chat = int(effect["chat_id"])
    peer = await app.resolve_peer(chat)
    if isinstance(peer, r.InputPeerChannel):
        resolved = utils.get_channel_id(peer.channel_id)
    elif isinstance(peer, r.InputPeerChat):
        resolved = -peer.chat_id
    elif isinstance(peer, r.InputPeerUser):
        resolved = peer.user_id
    elif isinstance(peer, r.InputPeerSelf):
        resolved = int(effect["sender_id"])
    else:
        resolved = None
    if resolved != chat:
        raise HarnessError("TARGET_MISMATCH", "Unexpected rich destination.", "Check the chat and account.")
    try:
        from pyrogram.raw.core import TLObject
        request = raw.functions.messages.SendMessage(
            peer=peer, message="", random_id=app.rnd_id(), rich_message=rich,
            silent=effect["silent"], no_webpage=True, **({"reply_to": route} if route else {}))
        # A constructor accepting a keyword is not evidence the encoder preserved it.
        decoded = TLObject.read(BytesIO(request.write()))
        if (not isinstance(decoded.rich_message, r.InputRichMessage) or decoded.message != ""
                or not decoded.rich_message.noautolink or not same_blocks(decoded.rich_message, rich)):
            raise unsupported()
    except (AttributeError, TypeError, NotImplementedError, KeyError, ImportError):
        raise unsupported() from None
    return dict(effect, rich_message=body, link_preview=False), request


def unsupported():
    return HarnessError("RICH_UNSUPPORTED", "Native Rich Message encoding unavailable.",
                        "Check PyroTGFork support. Do not resend as plain text.")


async def submit(app, request):
    from pyrogram.raw import types as r

    result = await app.invoke(request, retries=0, sleep_threshold=0)
    if isinstance(result, r.UpdateShortSentMessage):
        return result.id
    # Other messages in Updates can belong to unrelated actions, even in the same chat.
    ids = [u.id for u in getattr(result, "updates", ())
           if isinstance(u, r.UpdateMessageID) and u.random_id == request.random_id]
    return ids[0] if len(ids) == 1 else None


def matches(message, body):
    from pyrogram.raw import types as r

    native = getattr(getattr(message, "_raw", None), "rich_message", None)
    if not isinstance(native, r.RichMessage) or native.part or native.photos or native.documents:
        return False
    return same_blocks(native, build(body, r))


def same_blocks(native, expected):
    # Absent top-level vectors decode as [] and re-encode differently. Compare block TL, not flattened text.
    return (bool(native.rtl) == bool(expected.rtl) and len(native.blocks) == len(expected.blocks)
            and all(a.write() == b.write() for a, b in zip(native.blocks, expected.blocks)))


def describe(inputs):
    """Advertise structured stdin to both CLI discovery and the optional MCP bridge."""
    def obj(required, **fields):
        return {"type": "object", "required": required, "additionalProperties": False, "properties": fields}

    def array(items, maximum):
        return {"type": "array", "items": items, "minItems": 1, "maxItems": maximum}

    text = {"type": "string", "minLength": 1, "maxLength": MAX_TEXT}
    flag = {"type": "boolean"}
    style = obj(["type", "text"], type={"enum": list(STYLES)}, text=text)
    link = obj(["type", "text", "url"], type={"const": "link"}, text=text,
               url={"type": "string", "pattern": "^https://", "maxLength": 2048})
    inputs["$defs"] = {"inline": {"oneOf": [text, array({"oneOf": [text, style, link]}, 128)]}}
    inline = {"$ref": "#/$defs/inline"}
    block = {"oneOf": [
        obj(["type", "text"], type={"enum": ["heading", "paragraph"]}, text=inline),
        obj(["type", "text"], type={"const": "quote"}, text=inline, caption=inline),
        obj(["type", "rows"], type={"const": "table"}, header=flag, rows=array(array(inline, 20), MAX_TEXT)),
    ]}
    body = obj(["blocks"], rtl=flag, blocks=array(block, MAX_BLOCKS))
    body.update(description="Native blocks, 32768 characters total, 256 KiB JSON. Rectangular tables; header styles row one.")
    body["x-cli-position"] = "stdin"
    inputs["properties"]["rich_message"] = body
    inputs["required"].append("rich_message")
