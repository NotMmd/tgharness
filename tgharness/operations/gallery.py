"""Browse an explicitly named set. Notes are local and never Telegram instructions."""
import asyncio
import base64
import hashlib
import importlib.util
import os

from ..core.config import config
from ..core.errors import HarnessError
from . import emoji


def invalid():
    return HarnessError("INVALID_ARGUMENT", "Invalid emoji pack selection.",
                        "Use the pack name and either one ID, a text filter or unknown. Continue with after and pack_version.")


def note_state(note, version):
    if not note:
        return "unknown"
    if "pack_version" not in note:
        return "unversioned"
    return "current" if note["pack_version"] == version else "stale"


def page_limit(command, args):
    cap = 6 if command == "emoji_art" else 48
    limit = args.get("limit", min(24, cap))
    if type(limit) is not int or not 1 <= limit <= cap:
        raise invalid()
    query = args.get("query")
    unknown = args.get("unknown", False)
    eid = args.get("emoji_id")
    after = args.get("after")
    if (type(unknown) is not bool or (query is not None and
            (not isinstance(query, str) or not query.strip() or len(query) > 128))
            or (after is not None and (type(after) is not int or after < 1
                                      or not args.get("pack_version") or eid is not None))
            or sum([unknown, query is not None, eid is not None]) > 1):
        raise invalid()
    return limit


def select(docs, notes, args, limit, version=None):
    from ..core.emoji_library import matches
    query, unknown = args.get("query"), args.get("unknown", False)
    eid, after = args.get("emoji_id"), args.get("after")
    if after is not None and after > len(docs):
        raise invalid()
    items = []
    for position, (key, (doc, attr)) in enumerate(docs.items(), 1):
        if position <= (after or 0) or (eid is not None and key != eid):
            continue
        note = notes.get(key)
        if (unknown and note) or (query and not (note and matches(note, query))):
            continue
        if len(items) == limit:
            return items, dict(has_more=True, next_after=items[-1]["position"])
        item = dict(position=position, emoji_id=key, fallback=(attr.alt or "")[:64],
                    format=emoji.FORMATS.get(doc.mime_type, "unknown"))
        if note:
            item["note"] = note
            item["note_state"] = note_state(note, version)
        items.append(item)
    return items, dict(has_more=False)


async def recall(app, account, owner, name, occurrences):
    """Join fresh pack membership to message IDs, never to Unicode fallback text."""
    from ..core import emoji_library
    from .emoji_pack import fetch
    ids = dict.fromkeys(row["id"] for row in occurrences if emoji.valid(row["id"]))
    if len(ids) > 48:
        raise HarnessError("SIZE_LIMIT", "Too many distinct emoji for recall.",
                           "Read reactions without recall_pack and look up specific IDs in the granted pack.")
    info, docs = await fetch(app, name)
    root = emoji_library.owner_root(config.workdir)
    notes = await asyncio.to_thread(emoji_library.notes, root, account, owner, info["id"])
    items = []
    for eid in ids:
        note = notes.get(eid) if eid in docs else None
        state = note_state(note, info["version"]) if eid in docs else "not_member"
        item = dict(emoji_id=eid, state=state)
        if state == "current":
            item["note"] = note
        items.append(item)
    return dict(pack=info, items=items)


async def gallery(app, command, args, account):
    from ..core import emoji_library
    from .emoji_pack import fetch, normalize
    name = normalize(args.get("pack"))
    library = args.get("_library", "edit")
    if args.get("_grant", name) != name or (library == "off" and (args.get("query") or args.get("unknown"))):
        from ..core.mcp_scope import denied
        raise denied()
    eid = args.get("emoji_id")
    if eid is not None and not emoji.valid(eid):
        raise invalid()
    if command in ("emoji_pack", "emoji_art"):
        limit = page_limit(command, args)
    owner = getattr(await app.get_me(), "id", None)
    if type(owner) is not int or owner <= 0:
        raise HarnessError("IDENTITY_UNVERIFIED", "Cannot identify the account.", "Check account status.")
    info, docs = await fetch(app, name)
    version = args.get("pack_version")
    if version is not None and version != info["version"]:
        raise HarnessError("PACK_CHANGED", "The emoji pack changed.", "Read the first page again before continuing.")
    if eid is not None and eid not in docs:
        raise emoji.missing()
    root = emoji_library.owner_root(config.workdir) if library != "off" and command != "emoji_save" else None
    scope = (root, account, owner, info["id"])
    if command in ("emoji_note", "emoji_save"):
        if not version or not eid:
            raise invalid()
        if command == "emoji_save":
            return await save(app, info, docs[eid][0], args)
        tags = args.get("tags")
        if args.get("clear_tags"):
            if tags is not None:
                raise invalid()
            tags = []
        if library != "edit":
            from ..core.mcp_scope import denied
            raise denied()
        note = await asyncio.to_thread(emoji_library.edit, *scope, eid, description=args.get("description"),
                                       tags=tags, revision=args.get("revision"), delete=args.get("delete", False),
                                       pack_version=version, interpretation=args.get("interpretation"),
                                       clear_interpretation=args.get("clear_interpretation", False))
        return dict(pack=info, emoji_id=eid, note=note, deleted=note is None, local=True), {}
    notes = {} if library == "off" else await asyncio.to_thread(emoji_library.notes, *scope)
    items, meta = select(docs, notes, args, limit, info["version"])
    data = dict(pack=info, items=items)
    if library != "off":
        data["described"] = len(docs.keys() & notes.keys())
    if command == "emoji_art":
        await render(app, docs, data, meta, args)
    return data, meta

def budget(args, cap):
    size = args.get("max_bytes", cap)
    if type(size) is not int or not 1 <= size <= cap:
        raise invalid()
    return size


async def render(app, docs, data, meta, args):
    from .emoji_sheet import _build, _slot
    from .media import _collision, save_asset
    allow = args.get("allow_original", False)
    frames = args.get("frames")
    size = min(budget(args, 6 * emoji.MAX_ORIGINAL), config.preview_input_bytes)
    if type(allow) is not bool or (frames is not None and (not allow or type(frames) is not int or not 2 <= frames <= 6)):
        raise invalid()
    items = data["items"]
    if not items:
        return
    if not importlib.util.find_spec("PIL"):
        raise HarnessError("PREVIEW_UNAVAILABLE", "Missing preview support.", "Install the preview extra.")
    for index, item in enumerate(items, 1):
        item["index"] = index
    # Never put a search term, caption or Telegram title in a path.
    selected = ",".join(i["emoji_id"] for i in items)
    key = hashlib.sha256(selected.encode()).hexdigest()[:16]
    count = frames or 3
    name = f"pack_{data['pack']['id']}_{key}_{count if allow else 0}.jpg"
    with _slot():
        if not args.get("_inline") and os.path.lexists(config.download_dir / name):
            raise _collision()
        try:
            total, image = await asyncio.wait_for(_build(app, items, allow, count, size, docs=docs), 30)
        except asyncio.TimeoutError:
            raise HarnessError("PREVIEW_TIMEOUT", "Emoji preview deadline reached.", "Select fewer items.") from None
        meta["partial"] = any("error" in i or "motion_error" in i or
                              ("times_ms" in i and len(i["times_ms"]) < count) for i in items)
        data.update(input_bytes=total, mime_type="image/jpeg", size=len(image))
        if args.get("_inline"):
            data["_image"] = base64.b64encode(image).decode("ascii")
        else:
            data["path"] = save_asset(name, image)


async def save(app, info, doc, args):
    from .media import _collision, _fetch_asset, save_asset
    if doc.mime_type not in ("image/webp", "video/webm", "application/x-tgsticker"):
        raise emoji.missing()
    key, size, _ = emoji._asset(doc, True)
    if type(size) is not int or not 0 < size <= budget(args, emoji.MAX_ORIGINAL):
        raise HarnessError("SIZE_LIMIT", "Original exceeds budget.", "Check this pack member's size.")
    name = f"pack_{info['id']}_{doc.id}.{emoji.FORMATS[doc.mime_type]}"
    if os.path.lexists(config.download_dir / name):
        raise _collision()
    try:
        raw = await asyncio.wait_for(_fetch_asset(app, key, size), 30)
    except asyncio.TimeoutError:
        raise HarnessError("DOWNLOAD_TIMEOUT", "Transfer timed out.", "Check the connection.") from None
    path = save_asset(name, raw)
    return dict(pack=info, emoji_id=str(doc.id), mime_type=doc.mime_type, size=size, name=name, path=path), {}
