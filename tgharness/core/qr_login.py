"""Private, user-only QR authorization for the terminal. No clipboard or image files."""
import asyncio
import base64
from contextlib import contextmanager
import os
import shutil
import subprocess
import sys
import time

from .errors import HarnessError


def unavailable():
    return HarnessError("QR_UNAVAILABLE", "Cannot display a private QR code.",
                        "Install qrencode and use a UTF-8 terminal, or choose phone login.")


ENCODER_PATH = os.defpath + ":/usr/local/bin:/opt/homebrew/bin:/data/data/com.termux/files/usr/bin"


def render(token):
    # Never put the URL in argv, an exception message, a filename or a remote API.
    exe = shutil.which("qrencode", path=ENCODER_PATH)
    if not exe or not isinstance(token, bytes) or not 1 <= len(token) <= 512:
        raise unavailable()
    payload = b"tg://login?token=" + base64.urlsafe_b64encode(token).rstrip(b"=")
    try:
        result = subprocess.run([exe, "-t", "UTF8i", "-m", "4", "-s", "1", "-o", "-"],
                                input=payload, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=3, env={"LANG": "C.UTF-8"})
        rows = result.stdout.decode("utf-8").splitlines()
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        raise unavailable() from None
    if (result.returncode or not rows or len(rows[0]) != 2 * len(rows) - 1
            or any(len(row) != len(rows[0]) or set(row) - set(" ▄▀█") for row in rows)):
        raise unavailable()
    return rows


@contextmanager
def screen(token, attempt):
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise unavailable()
    rows = render(token)
    width, height = shutil.get_terminal_size()
    if width <= len(rows[0]) or height < len(rows) + 3:
        raise HarnessError("QR_TOO_SMALL", "Terminal too small for the QR code.",
                           f"Resize to at least {len(rows[0])+1} columns and {len(rows)+3} rows.")
    # Use an alternate screen so the normal scrollback does not retain old codes.
    try:
        print("\033[?1049h\033[2J\033[H\033[?25lTelegram > Devices > Link Desktop")
        print(f"Private QR {attempt}/3 | Ctrl+C to cancel")
        print("\033[30;107m" + "\n".join(rows) + "\033[0m", end="", flush=True)
        yield
    finally:
        print("\033[0m\033[2J\033[H\033[?25h\033[?1049l", end="", flush=True)


async def _migrate(app, redirect):
    """Move only the unauthenticated login session, as in the fork's send_code."""
    from pyrogram import raw
    from pyrogram.session import Auth, Session

    dc = redirect.dc_id
    test_mode = await app.storage.test_mode()
    key = await Auth(app, dc, test_mode).create()
    await app.session.stop()
    await app.storage.dc_id(dc)
    await app.storage.auth_key(key)
    app.session = Session(app, dc, key, test_mode)
    await app.session.start()
    return await app.invoke(raw.functions.auth.ImportLoginToken(token=redirect.token), retries=0, sleep_threshold=0)


async def authorize(app, account):
    from pyrogram import raw, types

    accepted = asyncio.Event()
    previous, quiet = app.handle_updates, app.no_updates

    async def receive(packet):
        # connect() starts Session but not Dispatcher; intercept the raw notification.
        updates = getattr(packet, "updates", None) or [getattr(packet, "update", packet)]
        if any(isinstance(update, raw.types.UpdateLoginToken) for update in updates):
            accepted.set()

    app.handle_updates, app.no_updates = receive, False
    try:
        for attempt in range(1, 5):
            accepted.clear()
            result = await app.invoke(raw.functions.auth.ExportLoginToken(
                api_id=app.api_id, api_hash=app.api_hash, except_ids=[]), retries=0, sleep_threshold=0)
            if isinstance(result, raw.types.auth.LoginTokenMigrateTo):
                result = await _migrate(app, result)
            if isinstance(result, raw.types.auth.LoginTokenSuccess):
                user = types.User._parse(app, result.authorization.user)
                account.verify_sender(getattr(user, "id", None), getattr(user, "is_bot", None))
                await app.storage.user_id(user.id)
                await app.storage.is_bot(False)
                return user
            if not isinstance(result, raw.types.auth.LoginToken) or attempt == 4:
                break
            timeout = min(60, result.expires - time.time())
            if timeout <= 0:
                continue
            with screen(result.token, attempt):
                try:
                    await asyncio.wait_for(accepted.wait(), timeout)
                except asyncio.TimeoutError:
                    pass
        raise HarnessError("QR_EXPIRED", "QR authorization not confirmed.",
                           "Check your devices and retry locally if needed.")
    finally:
        app.handle_updates, app.no_updates = previous, quiet
