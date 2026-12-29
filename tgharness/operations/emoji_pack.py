"""Read custom emoji pack metadata without installing the set or fetching media."""
import hashlib
import json
import re

from ..core.errors import HarnessError

_PACK = re.compile(r"(?:(?:https://)?t\.me/addemoji/)?([A-Za-z0-9_]{1,64})")


def normalize(value: str) -> str:
    match = _PACK.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise HarnessError("INVALID_ARGUMENT", "Invalid custom emoji pack.",
                           "Use a short name or https://t.me/addemoji/Name without extra parameters.")
    return match[1].lower()


def _invalid():
    return HarnessError("EMOJI_PACK_INVALID", "Expected a complete, matching custom emoji pack.",
                        "Check the pack name. Do not substitute another pack or document.")


def _positive_long(value):
    return type(value) is int and 0 < value < 2**63


def _member(doc, set_id):
    from pyrogram.raw import types as r

    if (not isinstance(doc, r.Document) or not _positive_long(doc.id) or not _positive_long(doc.size)
            or type(doc.dc_id) is not int or not 0 < doc.dc_id < 2**31
            or type(doc.access_hash) is not int or not -(2**63) <= doc.access_hash < 2**63
            or not isinstance(doc.file_reference, bytes) or not isinstance(doc.attributes, list)
            or doc.mime_type not in ("image/webp", "video/webm", "application/x-tgsticker")):
        raise _invalid()
    attrs = [a for a in doc.attributes if isinstance(a, r.DocumentAttributeCustomEmoji)]
    if len(attrs) != 1:
        raise _invalid()
    attr = attrs[0]
    owner = attr.stickerset
    if (not isinstance(owner, r.InputStickerSetID) or type(owner.id) is not int or owner.id != set_id
            or not isinstance(attr.alt, str) or not attr.alt.strip() or len(attr.alt) > 64):
        raise _invalid()
    return attr


async def fetch(app, pack: str) -> tuple[dict, dict[str, tuple]]:
    """Return public metadata and a private, Telegram-ordered document map for emoji._asset."""
    name = normalize(pack)
    from pyrogram import raw
    from pyrogram.errors import StickersetInvalid

    selector = raw.types.InputStickerSetShortName(short_name=name)
    try:
        result = await app.invoke(raw.functions.messages.GetStickerSet(stickerset=selector, hash=0),
                                  retries=0, sleep_threshold=0)
    except StickersetInvalid:
        raise _invalid() from None
    if not isinstance(result, raw.types.messages.StickerSet) or not isinstance(result.set, raw.types.StickerSet):
        raise _invalid()
    header = result.set
    if (header.emojis is not True or header.masks or not _positive_long(header.id)
            or not isinstance(header.short_name, str) or not header.short_name.isascii()
            or header.short_name.lower() != name or not isinstance(header.title, str) or not header.title.strip()
            or type(header.hash) is not int or not -(2**31) <= header.hash < 2**31
            or type(header.count) is not int or not isinstance(result.documents, list)
            or not result.documents or header.count != len(result.documents) or not isinstance(result.packs, list)):
        raise _invalid()
    docs = {}
    for doc in result.documents:
        attr = _member(doc, header.id)
        if str(doc.id) in docs:
            raise _invalid()
        docs[str(doc.id)] = doc, attr
    # Emoticon groups can overlap or be absent. Never infer display order from them.
    for group in result.packs:
        if (not isinstance(group, raw.types.StickerPack) or not isinstance(group.documents, list)
                or any(not _positive_long(eid) or str(eid) not in docs for eid in group.documents)):
            raise _invalid()
    revision = json.dumps([header.id, name, header.title, header.hash, list(docs)], separators=(",", ":"))
    version = hashlib.sha256(revision.encode()).hexdigest()[:32]
    info = dict(id=str(header.id), short_name=name, title=header.title, count=header.count, version=version)
    return info, docs
