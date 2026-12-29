"""Small HTTP Bot API transport. No redirects, automatic retries, or MTProto fallback."""
import asyncio
import http.client
import json
import os
import re
import stat
import tempfile
from types import SimpleNamespace

from .config import bot_id
from .errors import HarnessError

HOST = "api.telegram.org"
MAX_RESPONSE = 256 * 1024


def auth_required():
    return HarnessError("AUTH_REQUIRED", "Private Bot API credential missing or invalid.",
                        "Run account login NAME in a private terminal. Never share the token.")


def unsupported():
    return HarnessError("UNSUPPORTED_BOT_ACTION", "HTTP Bot API supports identity, numeric chat lookup and reviewed plain text.",
                        "Check this alias's protocol. Never retry on a different route automatically.")


def private_file(info):
    return (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
            and not info.st_mode & 0o077 and 0 < info.st_size <= 256)


def load(account):
    try:
        fd = os.open(account.bot_file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if private_file(os.fstat(fd)):
                return os.read(fd, 257).decode("ascii").rstrip("\n")
        finally:
            os.close(fd)
    except (OSError, UnicodeError):
        pass
    raise auth_required()


def store(account, token):
    account.workdir.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, path = tempfile.mkstemp(dir=account.workdir, suffix=".bot-token")
    try:
        with os.fdopen(fd, "w", encoding="ascii") as handle:
            handle.write(token)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(path, account.bot_file)
    finally:
        if os.path.exists(path):
            os.unlink(path)


class BotAPI:
    def __init__(self, account, token=None):
        self.account = account
        self._login = token is not None
        self._token = token if self._login else load(account)
        if not isinstance(self._token, str) or not re.fullmatch(r"[1-9][0-9]{0,18}:[A-Za-z0-9_-]{1,220}", self._token):
            raise auth_required()
        account.verify_sender(bot_id(self._token), True)

    def _post(self, method, payload):
        if not self._login and load(self.account) != self._token:
            raise HarnessError("SESSION_CHANGED", "Bot credential changed.", "Restart the local daemon before reviewing again.")
        proxy = self.account.proxy
        try:
            if proxy:
                conn = http.client.HTTPSConnection(proxy["hostname"], port=proxy["port"], timeout=10)
                conn.set_tunnel(HOST, 443)
            else:
                conn = http.client.HTTPSConnection(HOST, timeout=10)
            try:
                conn.request("POST", f"/bot{self._token}/{method}", body=json.dumps(payload).encode(),
                             headers={"Content-Type": "application/json"})
                response = conn.getresponse()
                raw = response.read(MAX_RESPONSE + 1)
                if len(raw) > MAX_RESPONSE:
                    raise ValueError
                data = json.loads(raw)
                status = response.status
            finally:
                conn.close()
            if not isinstance(data, dict):
                raise ValueError
        except Exception:
            # Transport exceptions may contain the request path or response body.
            raise HarnessError("BOT_API_UNAVAILABLE", "No valid Bot API response.", "Check connectivity locally.") from None
        if status == 429 and isinstance(data.get("parameters"), dict):
            delay = data["parameters"].get("retry_after")
            if type(delay) is int and 0 < delay < 2**31:
                from pyrogram.errors import FloodWait
                raise FloodWait(delay)
        if status == 401:
            raise auth_required()
        if status != 200 or data.get("ok") is not True or not isinstance(data.get("result"), dict):
            raise HarnessError("BOT_API_REJECTED", "Unexpected Bot API response.", "Review the bot and destination locally.")
        return data["result"]

    async def get_me(self):
        obj = await asyncio.to_thread(self._post, "getMe", {})
        self.account.verify_sender(obj.get("id"), obj.get("is_bot"))
        return SimpleNamespace(id=obj["id"], is_bot=True, username=obj.get("username"), first_name=obj.get("first_name"))
    async def get_chat(self, chat_id, *, force_full=False):
        await self.get_me()
        return await self.chat_for_verified_sender(chat_id)

    async def chat_for_verified_sender(self, chat_id):
        if type(chat_id) is not int or not 0 < abs(chat_id) < 2**63:
            raise unsupported()
        obj = await asyncio.to_thread(self._post, "getChat", {"chat_id": chat_id})
        if type(obj.get("id")) is not int or obj["id"] != chat_id or obj.get("type") not in (
                "private", "group", "supergroup", "channel"):
            raise HarnessError("TARGET_MISMATCH", "Unexpected Bot API chat.", "Check the exact chat ID.")
        return SimpleNamespace(id=chat_id, type=SimpleNamespace(name=obj["type"].upper()),
                               username=obj.get("username"), title=obj.get("title"),
                               first_name=obj.get("first_name"), last_name=obj.get("last_name"),
                               is_forum=obj.get("is_forum") is True)

    async def submit_text(self, effect, receipt):
        # sendMessage returns a Message. It is NOT a separate history readback.
        target = int(effect["chat_id"])
        payload = dict(chat_id=target, text=effect["text"], disable_notification=effect["silent"],
                       link_preview_options={"is_disabled": True})
        result = await asyncio.to_thread(self._post, "sendMessage", payload)
        mid = result.get("message_id")
        if type(mid) is not int or mid <= 0:
            return
        receipt.update(status="submitted_unverified", message_id=str(mid))
        chat, sender = result.get("chat"), result.get("from")
        if (isinstance(chat, dict) and type(chat.get("id")) is int and chat["id"] == target
                and isinstance(sender, dict) and sender.get("is_bot") is True and type(sender.get("id")) is int
                and str(sender["id"]) == effect["sender_id"] and result.get("text") == effect["text"]
                and not result.get("reply_to_message") and not result.get("message_thread_id")):
            receipt.update(status="accepted", verification="bot_api_response")
