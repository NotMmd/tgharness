import asyncio
import getpass
import os
import stat
import sys
from pathlib import Path
from typing import Any

import yaml

from .client import get_client
from .errors import HarnessError
from .config import Config, DATA_HOME, DEFAULT_CONFIG_PATH, validate_account_name


def _require_terminal() -> None:
    try:
        if sys.stdin.isatty() is True:
            return
    except (AttributeError, OSError, TypeError, ValueError):
        pass
    raise HarnessError("LOCAL_TERMINAL_REQUIRED", "Interactive setup and login need a TTY.",
                       "Run this command in a local terminal.")


def _style(text: str, code: str) -> str:
    if not sys.stdout.isatty() or os.environ.get("NO_COLOR"):
        return text
    return f"\033[{code}m{text}\033[0m"


def _title(text: str) -> None:
    print()
    print(_style(text, "1;36"))
    print(_style("─" * len(text), "2"))


def _ok(text: str) -> None:
    print(_style(f"✓ {text}", "1;32"))


def _prompt(label: str, default: str | None = None) -> str:
    suffix = f" [{default}]" if default else ""
    value = input(f"{label}{suffix}: ").strip()
    return value or (default or "")


def _secret(label: str) -> str:
    return getpass.getpass(f"{label}: ").strip()


def _setup_default(telegram: dict[str, Any], requested: str | None) -> str:
    # Inspect the file, not Config.default_account: it may already be a fallback.
    accounts = telegram.get("accounts")
    if accounts is not None and not isinstance(accounts, dict):
        raise HarnessError("INVALID_CONFIG", "Invalid accounts mapping.",
                           "Check telegram.accounts locally.")
    if "default_account" in telegram:
        name = telegram["default_account"]
    elif accounts and len(accounts) > 1:
        raise HarnessError("ACCOUNT_REQUIRED", "Setup needs a configured default account.",
                           "Set telegram.default_account locally before running setup.")
    elif accounts:
        name = next(iter(accounts))
    else:
        name = requested if requested is not None else "default"

    candidates = (name,) if requested is None else (name, requested)
    try:
        for candidate in candidates:
            if not isinstance(candidate, str) or validate_account_name(candidate) != candidate:
                raise ValueError
            if accounts and candidate not in accounts:
                raise ValueError
    except ValueError:
        raise HarnessError("INVALID_CONFIG", "Invalid default account.",
                           "Check telegram.default_account and the configured accounts locally.") from None
    return name


def write_config(
    *,
    api_id: int | None,
    api_hash: str | None,
    session_name: str = "tgharness",
    workdir: str | Path | None = None,
    config_path: str | Path | None = None,
    default_account: str | None = None,
    initial_route: dict | None = None,
) -> Path:
    path = Path(config_path).expanduser() if config_path else DEFAULT_CONFIG_PATH
    data_dir = Path(workdir).expanduser() if workdir else DATA_HOME

    existing: dict[str, Any] = {}
    if path.exists():
        with path.open("r", encoding="utf-8") as handle:
            loaded = yaml.safe_load(handle) or {}
        if isinstance(loaded, dict):
            existing = loaded

    payload = dict(existing)
    telegram = payload.setdefault("telegram", {})
    if not isinstance(telegram, dict):
        telegram = {}
        payload["telegram"] = telegram
    telegram.update(
        {
            "api_id": int(api_id) if api_id is not None else None,
            "api_hash": api_hash,
            "workdir": str(data_dir),
            "bot_token": telegram.get("bot_token"),
            "proxy": telegram.get("proxy"),
            "in_memory": bool(telegram.get("in_memory", False)),
            "no_updates": bool(telegram.get("no_updates", False)),
            "sleep_threshold": int(telegram.get("sleep_threshold", 10)),
        }
    )

    accounts = telegram.get("accounts")
    account_name = _setup_default(telegram, default_account)
    telegram["default_account"] = account_name
    if not accounts:
        accounts = {
            account_name: {
                "session_name": session_name,
                "enabled": True,
                **(initial_route or {}),
            }
        }
        telegram["accounts"] = accounts
    elif session_name:
        entry = accounts[account_name]
        if not isinstance(entry, dict):
            entry = {}
            accounts[account_name] = entry
        entry.setdefault("session_name", session_name)
        entry.setdefault("enabled", True)

    # Kept for compatibility with older tgharness configs/tools.
    telegram["session_name"] = accounts[account_name].get("session_name", session_name)

    harness = payload.setdefault("harness", {})
    if not isinstance(harness, dict):
        harness = {}
        payload["harness"] = harness
    harness.setdefault("ipc_socket", None)
    harness.setdefault("ipc_timeout", 60)
    harness.setdefault("collect_limit", 100)
    harness.setdefault("download_dir", None)
    harness.setdefault("pretty_json", True)

    path.parent.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        yaml.safe_dump(payload, handle, sort_keys=False, allow_unicode=True)
    os.chmod(path, 0o600)
    return path


def choose_bot_protocol():
    print("MTProto (recommended) · app credentials + bot token, persistent session, live events.")
    print("HTTP Bot API · bot token only, identity and reviewed text to a numeric chat. No history or events.")
    choice = _prompt("Bot protocol · mtproto / botapi", "mtproto").lower()
    if choice not in ("mtproto", "botapi"):
        raise ValueError("Unknown bot protocol")
    return choice


def setup_interactive(
    *,
    api_id: int | None = None,
    api_hash: str | None = None,
    session_name: str | None = None,
    workdir: str | Path | None = None,
    config_path: str | Path | None = None,
    qr: bool = False,
) -> Config:
    _require_terminal()
    path = Path(config_path).expanduser() if config_path else DEFAULT_CONFIG_PATH
    current = Config(path)
    _title("tgharness setup")
    route = None
    if not path.exists():
        from .config import proxy_settings, validate_sender
        kind = "user" if qr else _prompt("Account type · user / bot", "user").lower()
        route = {"kind": kind}
        if kind == "bot":
            route["protocol"] = choose_bot_protocol()
            route["expected_id"] = int(_prompt("Expected bot numeric ID"))
        protocol = route.get("protocol", "mtproto")
        schemes = "http" if protocol == "botapi" else "http/socks4/socks5"
        proxy = proxy_settings(_prompt(f"Proxy · {schemes}://host:port (Enter for direct)"))
        validate_sender(kind, route.get("expected_id"), protocol, proxy)
        if proxy:
            route["proxy"] = proxy
        if protocol == "botapi":
            saved = write_config(api_id=None, api_hash=None, session_name=session_name or current.session_name,
                                 workdir=workdir or current.workdir, config_path=path,
                                 default_account=current.default_account, initial_route=route)
            _ok(f"Config saved to {saved}")
            return Config(saved)
    print("Get API credentials from https://my.telegram.org/apps")

    if api_id is not None:
        chosen_api_id = api_id
    else:
        raw_api_id = _prompt("API ID", str(current.api_id) if current.api_id else None)
        if not raw_api_id.isdigit():
            raise ValueError("API ID must be an integer")
        chosen_api_id = int(raw_api_id)

    if api_hash is not None:
        chosen_api_hash = api_hash
    elif current.api_hash:
        entered_hash = getpass.getpass("API hash [press Enter to keep current]: ").strip()
        chosen_api_hash = entered_hash or current.api_hash
    else:
        chosen_api_hash = _secret("API hash")
    if not chosen_api_hash:
        raise ValueError("API hash is required")

    chosen_session = session_name or current.session_name or "tgharness"
    chosen_workdir = Path(workdir).expanduser() if workdir else current.workdir
    saved = write_config(
        api_id=int(chosen_api_id),
        api_hash=str(chosen_api_hash),
        session_name=chosen_session,
        workdir=chosen_workdir,
        config_path=path,
        default_account=current.default_account, initial_route=route,
    )
    _ok(f"Config saved to {saved}")
    print(f"Session data: {chosen_workdir}")
    return Config(saved)


def _sent_code_label(sent: Any) -> str:
    value = getattr(sent, "type", None)
    if value is None:
        return "Telegram"
    name = getattr(value, "name", None)
    return str(name or value).replace("SentCodeType.", "")


def _verified_identity(user: Any) -> str:
    user_id = getattr(user, "id", None)
    if type(user_id) is not int or user_id <= 0:
        raise HarnessError("IDENTITY_UNAVAILABLE", "Could not confirm account identity.",
                           "Inspect the selected account locally before using it.")
    first = getattr(user, "first_name", None) or ""
    last = getattr(user, "last_name", None) or ""
    username = getattr(user, "username", None)
    name = " ".join(part for part in (first, last) if part).strip()
    identity = name or (f"@{username}" if username else "Telegram account")
    if username and name:
        identity += f" (@{username})"
    return f"{identity} · {user_id}"


async def _login_value(cfg, route, field, check):
    """Run only the owner's fixed helper. Neither caller nor model supplies secrets."""
    check()
    folder = cfg.config_path.resolve().parent
    helper = folder / "login-helper"
    try:
        parent, info = folder.stat(), helper.lstat()
        if (parent.st_uid != os.getuid() or parent.st_mode & 0o077 or info.st_uid != os.getuid()
                or not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or not info.st_mode & 0o100):
            raise ValueError
        proc = await asyncio.create_subprocess_exec(
            str(helper), route.name, field, cwd=folder, env={"PATH": "/usr/bin:/bin"},
            stdin=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, limit=4096, start_new_session=True)
        try:
            raw = await proc.stdout.readline()
            if len(raw) > 4096 or await proc.stdout.read(1) or await proc.wait() != 0:
                raise ValueError
            value = raw.decode().removesuffix("\n").removesuffix("\r")
            if not value or any(c in value for c in "\r\n\0"):
                raise ValueError
            check()
            return value
        finally:
            if proc.returncode is None:
                import signal
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await proc.communicate()
    except (ValueError, OSError):
        raise HarnessError("LOGIN_HELPER_REQUIRED", "Private login helper unavailable.",
                           "Ask the owner to check login-helper and directory permissions (0700).") from None


async def login_delegated(cfg, route):
    from .policy import require_delegation
    return await authorize_account(cfg, route, lambda: require_delegation(cfg, route.name, login=True))


async def authorize_account(cfg, route, check):
    """Shared noninteractive flow. Recheck authority at every private helper boundary."""
    if route.protocol == "botapi":
        from .bot_api import BotAPI, store, load
        try:
            token = load(route)
        except HarnessError as exc:
            if exc.code != "AUTH_REQUIRED":
                raise
            token = await _login_value(cfg, route, "bot_token", check)
            user = await BotAPI(route, token).get_me()
            check()
            store(route, token)
            return user
        return await BotAPI(route, token).get_me()
    from pyrogram.errors import SessionPasswordNeeded
    app = get_client(cfg=cfg, account=route.name, no_updates=True, sleep_threshold=0)
    authorized = await app.connect()
    try:
        if authorized:
            return await app.get_me()
        if route.kind == "bot":
            from .config import bot_id
            token = route.bot_token or await _login_value(cfg, route, "bot_token", check)
            route.verify_sender(bot_id(token), True)
            return await app.sign_in_bot(token)
        phone = await _login_value(cfg, route, "phone", check)
        sent = await app.send_code(phone)
        code = await _login_value(cfg, route, "code", check)
        try:
            return await app.sign_in(phone, sent.phone_code_hash, code)
        except SessionPasswordNeeded:
            return await app.check_password(await _login_value(cfg, route, "password", check))
    finally:
        await app.disconnect()


async def login_interactive(
    *,
    cfg: Config | None = None,
    phone: str | None = None,
    qr: bool = False,
    account: str | None = None,
) -> Any:
    _require_terminal()
    active = cfg or Config()
    if ((account is None and isinstance(active.accounts, dict) and len(active.accounts) != 1)
            or (account is not None and not account.strip())):
        raise HarnessError("ACCOUNT_REQUIRED", "One explicit account is required.",
                           "Run tgharness account login NAME in a local terminal.")
    account_cfg = active.account(account, allow_disabled=True)
    if qr and (account_cfg.kind != "user" or phone is not None or not sys.stdout.isatty()):
        raise HarnessError("INVALID_ARGUMENT", "QR login is for personal accounts in a private terminal.",
                           "Check the account alias and omit --phone.")
    if account_cfg.protocol == "botapi":
        if phone is not None:
            raise HarnessError("INVALID_ARGUMENT", "Bots cannot use phone login.", "Omit --phone.")
        from .bot_api import BotAPI, store
        token = _secret("Bot API token (saved locally, owner only)")
        user = await BotAPI(account_cfg, token).get_me()
        store(account_cfg, token)
        _ok(f"Bot API · verified bot {user.id}")
        return user
    app = get_client(cfg=active, account=account_cfg.name, allow_disabled=True)
    connected = False
    _title(f"Telegram login · {account_cfg.name}")
    try:
        authorized = await app.connect()
        connected = True
        if authorized:
            user = await app.get_me()
            label = _verified_identity(user)
            account_cfg.verify_sender(user.id, getattr(user, "is_bot", None))
            _ok(f"Already logged in as {label}")
            return user

        if account_cfg.kind == "bot":
            from .config import bot_id
            if phone is not None:
                raise HarnessError("INVALID_ARGUMENT", "Phone login cannot authorize a bot.", "Omit --phone.")
            token = account_cfg.bot_token or _secret("Bot token (not saved)")
            try:
                uid = bot_id(token)
            except ValueError:
                uid = None
            account_cfg.verify_sender(uid, True)
            user = await app.sign_in_bot(token)
            account_cfg.verify_sender(getattr(user, "id", None), getattr(user, "is_bot", None))
            _ok(f"Logged in as bot · {_verified_identity(user)}")
            return user

        from pyrogram.errors import SessionPasswordNeeded
        if phone is None and not qr and sys.stdout.isatty():
            method = _prompt("Sign in · phone / qr", "phone").lower()
            if method not in ("phone", "qr"):
                raise HarnessError("INVALID_ARGUMENT", "Unknown login method.", "Choose phone or qr.")
            qr = method == "qr"
        try:
            if qr:
                from .qr_login import authorize
                user = await authorize(app, account_cfg)
            else:
                chosen_phone = phone or _prompt("Phone", "+")
                sent = await app.send_code(chosen_phone)
                delivery = _sent_code_label(sent)
                timeout = getattr(sent, "timeout", None)
                timeout_text = f" · resend in {timeout}s" if timeout else ""
                print(f"Code sent: {delivery}{timeout_text}")
                code = getpass.getpass("Login code: ").strip().replace(" ", "").replace("-", "")
                if not code:
                    raise ValueError("Login code is required")

                user = await app.sign_in(chosen_phone, sent.phone_code_hash, code)
        except SessionPasswordNeeded:
            print(_style("Two-Step Verification required", "1;33"))
            password = getpass.getpass("2FA password: ")
            if not password:
                raise ValueError("2FA password is required")
            user = await app.check_password(password)

        if user is False or type(user).__name__ == "TermsOfService":
            raise RuntimeError(
                "This number is not ready for user authorization. Create/finish the account in an official Telegram app first."
            )

        label = _verified_identity(user)
        account_cfg.verify_sender(user.id, getattr(user, "is_bot", None))
        _ok(f"Logged in as {label}")
        return user
    except (EOFError, KeyboardInterrupt) as exc:
        raise HarnessError("LOGIN_CANCELLED", "Login cancelled.",
                           "Restart login locally only when requested.") from exc
    finally:
        if connected:
            await app.disconnect()
