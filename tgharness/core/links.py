"""Accept only unambiguous Telegram message URLs; never fetch or follow URLs."""
import re

from .errors import HarnessError

_LINK = re.compile(
    r"(?:https://)?t\.me/(?:c/(?P<channel>[1-9][0-9]{0,11})|(?P<name>[A-Za-z][A-Za-z0-9_]{2,31}))/"
    r"(?:(?P<topic>[1-9][0-9]{0,9})/)?(?P<message>[1-9][0-9]{0,9})/?"
)
_RESERVED = {"joinchat", "share", "proxy", "socks", "login", "addstickers", "addemoji", "boost", "invoice",
             "addlist", "giftcode", "contact", "nft", "confirmphone", "setlanguage", "iv", "user", "addtheme"}


def parse_link(link):
    match = _LINK.fullmatch(link) if isinstance(link, str) else None
    invalid = HarnessError("INVALID_LINK", "Expected a Telegram message link.",
                           "Use https://t.me/username/42 or https://t.me/c/1234567890/7/42 without query parameters.")
    if not match or (match["name"] or "").lower() in _RESERVED:
        raise invalid
    mid = int(match["message"])
    thread = int(match["topic"]) if match["topic"] else None
    if mid >= 2**31 or (thread and thread >= 2**31):
        raise invalid
    from pyrogram import utils
    chat = utils.get_channel_id(int(match["channel"])) if match["channel"] else "@" + match["name"]
    return chat, thread, mid
