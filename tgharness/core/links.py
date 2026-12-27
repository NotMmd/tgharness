"""Accept only unambiguous Telegram message URLs; never fetch or follow URLs."""
import re

from .errors import HarnessError

_LINK = re.compile(
    r"(?:https://)?t\.me/(?:c/(?P<channel>[1-9][0-9]{0,11})|(?P<name>[A-Za-z][A-Za-z0-9_]{2,31}))/"
    r"(?:(?P<topic>[1-9][0-9]{0,9})/)?(?P<message>[1-9][0-9]{0,9})/?"
    r"(?:\?(?:single|thread=(?P<thread>[1-9][0-9]{0,9})|comment=(?P<comment>[1-9][0-9]{0,9})))?"
)
_RESERVED = {"redirect", "joinchat", "share", "proxy", "socks", "login", "addstickers", "addemoji", "boost", "invoice",
             "addlist", "giftcode", "contact", "nft", "confirmphone", "setlanguage", "iv", "user", "addtheme"}


def parse_target(link):
    match = _LINK.fullmatch(link) if isinstance(link, str) else None
    invalid = HarnessError("INVALID_LINK", "Expected a Telegram message link.",
                           "Use t.me/username/42 or t.me/c/1234567890/7/42. Do not search private links online.")
    if not match or (match["name"] or "").lower() in _RESERVED:
        raise invalid
    mid = int(match["message"])
    comment = int(match["comment"] or 0) or None
    if match["topic"] and (match["thread"] or comment):
        raise invalid
    thread = int(match["topic"] or match["thread"] or 0) or None
    if max(mid, thread or 0, comment or 0) >= 2**31:
        raise invalid
    from pyrogram import utils
    chat = utils.get_channel_id(int(match["channel"])) if match["channel"] else "@" + match["name"]
    return chat, thread, mid, comment


def parse_link(link):
    # Legacy callers cannot represent a second peer. Never return the wrong message.
    chat, thread, mid, comment = parse_target(link)
    if comment is not None:
        raise HarnessError("INVALID_LINK", "Comment needs discussion resolution.", "Use resolve with the original link.")
    return chat, thread, mid
