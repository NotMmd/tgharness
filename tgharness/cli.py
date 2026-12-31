import argparse
import asyncio
import json
import re
import sys
import uuid
from typing import Any

from . import __version__
from .core.accounts import AccountPool
from .core.auth import login_interactive, setup_interactive
from .core.config import Config, config
from .core.errors import HarnessError, RECEIPT_ONLY
from .core.gateway import envelope, error_envelope
from .core.doctor import checked_status, diagnose, local_status, require_check, socket_info
from .core.policy import check_command, check_legacy_send
from .core import discovery, limits, review
from .core.ipc import HarnessIPCServer, send_ipc_command
from .core.operations import OPERATIONS, add_parsers
from .core.refs import ADDRESS_OPS, AUTO_OPS, SEARCH_OPS, invalid as invalid_ref
from .core.views import VIEWS
from .core.router import dispatch_request
from .core.serialization import dumps


def _json_object(value: str | None) -> dict:
    if not value:
        return {}
    parsed = json.loads(value)
    if not isinstance(parsed, dict):
        raise argparse.ArgumentTypeError("expected a JSON object")
    return parsed


def _chat_id(value: str) -> int | str:
    stripped = value.strip()
    if stripped.lstrip("-").isdigit():
        return int(stripped)
    return stripped


def _message_ids(value: str) -> int | list[int]:
    stripped = value.strip()
    if stripped.startswith("["):
        parsed = json.loads(stripped)
        if not isinstance(parsed, list) or not all(isinstance(item, int) for item in parsed):
            raise argparse.ArgumentTypeError("message IDs JSON must be an array of integers")
        return parsed
    if "," in stripped:
        return [int(item.strip()) for item in stripped.split(",") if item.strip()]
    return int(stripped)


def _account_list(value: str) -> list[str]:
    items = [item.strip() for item in value.split(",") if item.strip()]
    if not items:
        raise argparse.ArgumentTypeError("expected one or more comma-separated account names")
    return list(dict.fromkeys(items))


def _early_request_id():
    # Help, version and parse errors exit before argparse returns a namespace.
    for index, arg in enumerate(sys.argv[1:], 1):
        if arg == "--":
            break
        if arg == "--request-id" and index + 1 < len(sys.argv):
            return sys.argv[index + 1]
        if arg.startswith("--request-id="):
            return arg.partition("=")[2]
    return None


def _info(operation, data):
    print(dumps(envelope(data, request_id=_early_request_id(),
                         meta={"operation": operation, "transport": "local"}), pretty=False))


class VersionAction(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if "--json" in sys.argv[1:]:
            _info("version", {"name": "tgharness", "version": __version__})
        else:
            print(f"tgharness {__version__}")
        parser.exit()


def _overview(stream):
    import os
    import shutil

    color = stream.isatty() and 'NO_COLOR' not in os.environ and os.environ.get('TERM') != 'dumb'
    wide = shutil.get_terminal_size().columns >= 64

    def style(text, code):
        return f"\033[{code}m{text}\033[0m" if color else text

    print(style("TGHarness", "1;36"), style(__version__, "2"), " ·  Telegram CLI + MCP", file=stream)
    print("tgharness [options] COMMAND [args]", file=stream)
    for title, entries in (
        ("Get started", (("setup", "Connect a user or bot"), ("account list", "List configured accounts"),
                         ("doctor", "Check your local setup"))),
        ("Read and review", (("dialogs", "List chats"), ("history CHAT", "Read recent messages"),
                             ("help send", "See how to preview a send"))),
        ("Agents", (("commands WORD", "Find commands by purpose"), ("schema COMMAND", "Check inputs and output"),
                    ("examples COMMAND", "Get example calls"), ("mcp -h", "Set chat permissions"))),
    ):
        print("\n" + style(title, "1;36"), file=stream)
        for command, hint in entries:
            label = style(command.ljust(21) if wide else command, "1")
            print("  " + label + (hint if wide else ""), file=stream)
    print("\n" + style("--account NAME  ·  --agent --json", "1"), file=stream)
    print("help COMMAND  ·  help all  ·  --version", file=stream)


class CLIParser(argparse.ArgumentParser):
    def print_help(self, file=None, *, full=False):
        if "--json" not in sys.argv[1:]:
            if self.prog == "tgharness" and not full:
                return _overview(file or sys.stdout)
            super().print_help(file)
            name = self.prog.partition(" ")[2]
            if name in discovery.catalog():
                print(f"\nLocal help:\n  tgharness examples {name}\n  tgharness schema {name}", file=file)
            return
        _info("help", {"usage": self.format_help(), "discovery": "tgharness --agent --json commands"})

    def error(self, message):
        machine = "--json" in sys.argv[1:] or "--agent" in sys.argv[1:]
        if message.startswith("argument COMMAND: invalid choice:"):
            # Only suggest local documentation. Never dispatch a guessed command.
            from difflib import get_close_matches
            match = re.match(r"argument COMMAND: invalid choice: '([a-z][a-z-]{2,39})'", message)
            names = [name for name in discovery.catalog() if " " not in name]
            guesses = get_close_matches(match[1], names, n=1, cutoff=0.78) if match else []
            if not machine:
                topic = guesses[0] if guesses else "all"
                self.exit(2, f"Unknown command. Run tgharness help {topic}.\n")
        else:
            guesses = []
        if not machine:
            return super().error(message)
        option = re.match(r"argument (--[a-z0-9-]+):", message)
        label = option[1] if option else "command or arguments"
        name = guesses[0] if guesses else self.prog.partition(" ")[2]
        # Use only static parser names and fixed hints, never echo a rejected value.
        if label == "--text-stdin":
            name = next((n for n in ("schedule", "save-draft") if n in sys.argv[1:]), "send")
        hint = "Run tgharness --agent --json commands."
        if message.startswith("send-rich "):
            name = "send-rich"
        if message.startswith("send-album "):
            name = "send-album"
        if message.startswith("batch "):
            name = "batch"
        if name in discovery.catalog():
            hint = f"Run tgharness --agent --json examples {name}."
        if label == "--text-stdin":
            hint = "Pipe 1–4096 characters of nonblank UTF-8, without a text argument. " + hint
        reason = f"Invalid {label}."
        if guesses:
            reason = f"Unknown command. Did you mean {name}?"
        elif option and ": invalid int value:" in message:
            reason = f"{label} requires an integer."
        error = HarnessError("INVALID_ARGUMENT", reason, hint)
        print(dumps(error_envelope(error, request_id=_early_request_id(), operation="parse"), pretty=False))
        self.exit(2)


def build_parser() -> argparse.ArgumentParser:
    parser = CLIParser(
        prog="tgharness", allow_abbrev=False,
        description="Structured multi-account Telegram Agent Harness powered by PyroTGFork.",
    )
    parser.add_argument("--no-rate-limit", action="store_true",
                        help="Skip local limits for this request only. Never overrides Telegram waits or approvals.")
    parser.add_argument("--agent", action="store_true", help="use reads, approved actions or explicitly delegated account permissions")
    parser.add_argument("--direct", action="store_true", help="bypass the IPC server and open selected session(s) directly")
    parser.add_argument("--json", action="store_true", help="machine-readable argument errors on stdout")
    parser.add_argument("--view", choices=tuple(VIEWS), help="auto: adapt each message; brief: scan; detail: full projection")
    parser.add_argument("--compact", action="store_true", help="emit compact JSON")
    parser.add_argument("--request-id", help="request ID to echo in the response envelope")
    parser.add_argument("--version", nargs=0, action=VersionAction, default=argparse.SUPPRESS,
                        help="show the installed CLI version")
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--account", help="run the command as one configured tgharness account")
    target.add_argument("--accounts", type=_account_list, help="run as comma-separated configured accounts")
    target.add_argument("--all-accounts", action="store_true", help="run as every enabled configured account")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    sub.add_parser("help", help="show a command, a nested command or all options").add_argument(
        "topic", nargs="*", metavar="COMMAND")
    mcp = sub.add_parser("mcp", help="serve scoped MCP tools on stdio (Python 3.11+, optional extra)")
    mcp.add_argument("--allow", action="append", default=[], metavar="ACCOUNT:CHAT_ID",
                     help="repeat per chat; ACCOUNT:* grants all chats/global search; ACCOUNT:self enables Saved tools")
    mcp.add_argument("--download-mib", type=int, default=0, help="opt in to fixed-root downloads; positive MiB budget per call")
    mcp.add_argument("--allow-pack", action="append", default=[], metavar="ACCOUNT:NAME",
                     help="repeat for exact emoji pack names; does not grant chat access")
    mcp.add_argument("--emoji-library", choices=("off", "read", "edit"), default="off",
                     help="opt in to local descriptions for allowed packs (edit allows updates and deletion)")
    mcp.add_argument("--events", action="store_true", help="enable tg_wait and tg_watch for granted chats on an opted-in daemon")
    mcp.add_argument("--manage-folders", action="store_true", help="enable custom folder reads for NAME:*; edits also require --writes")
    mcp.add_argument("--manage-topics", action="store_true", help="opt in to forum administration with --writes")
    mcp.add_argument("--drafts", action="store_true", help="opt in to private unsent drafts within granted chats")
    mcp.add_argument("--checkpoints", action="store_true", help="allow local change-stream progress and ACKs")
    mcp.add_argument("--manage-limits", action="store_true", help="allow local rate tuning for granted accounts")
    from .core.mcp_scope import PROFILES
    mcp.add_argument("--profile", choices=tuple(PROFILES), default="full",
                     help="minimal for links, reader for search, assistant for daily tasks, full (default) for all granted tools")
    mcp.add_argument("--allow-app", action="append", default=[], metavar="ACCOUNT:BOT_ID:APP=ORIGIN",
                     help="pin a Mini App launch target; also requires chat grant and --writes")
    mcp.add_argument("--miniapps", action="store_true", help="allow offline Mini App link inspection")
    mcp.add_argument("--allow-wallet", action="append", default=[], metavar="NAME=ADDRESS",
                     help="grant public mainnet reads via toncenter.com for one address; repeatable")
    mcp.add_argument("--discovery", action="store_true",
                     help="list local tools first; search and describe granted tools to enable them on this connection")
    mcp.add_argument("--tools", help="further narrow the profile to comma-separated tg_ names plus local status/accounts")
    mcp.add_argument("--writes", choices=("off", "preview", "reviewed", "auto"), default="off",
                     help="allow previews, reviewed writes or immediate writes on delegated accounts")
    mcp.add_argument("--allow-login", action="append", default=[], metavar="ACCOUNT",
                     help="allow login via an owner-configured helper for one delegated account")

    for name, help_text in (("approve", "review one pending plan in a private terminal"),
                            ("receipt", "look up plan status locally without resending")):
        sub.add_parser(name, help=help_text).add_argument("plan_id")
    for name in ("schema", "examples"):
        sub.add_parser(name, help=discovery.LOCAL[name]).add_argument("target", nargs="+", metavar="COMMAND")
    commands = sub.add_parser("commands", help="find agent commands locally, without a Telegram session")
    commands.add_argument("query", nargs="?", default="", help="filter by words in command name or purpose")
    commands.add_argument("--effect", choices=("local", "read", "reviewed_write"))
    sub.add_parser("limits", help=discovery.LOCAL["limits"])
    tune = sub.add_parser("limits-set", allow_abbrev=False, help=discovery.LOCAL["limits-set"])
    tune.add_argument("--profile", choices=tuple(limits.PROFILES),
                      help="Temporarily cap this session's budgets. Pair only with --ttl; reapplying replaces the expiry.")
    tune.add_argument("--ttl", help="Duration with --profile: 1–59s, 1–59m or 1–24h, e.g. 30m.")
    tune.add_argument("--clear-profile", action="store_true", help="Remove only the temporary cap.")
    tune.add_argument("--reset", action="store_true", help="Clear the profile and restore defaults; keep usage and waits.")
    for key, (_, low, high, help_text) in limits.OPTIONS.items():
        tune.add_argument("--" + key.replace("_", "-"), type=int, help=f"{help_text} ({low}..{high})")
    cache = sub.add_parser("media-cache", help="inspect or purge the local download cache across accounts")
    cache.add_argument("action", choices=("status", "purge"))
    mini = sub.add_parser("miniapp", help="inspect a public Telegram Mini App link offline")
    mini.add_argument("link", help="t.me/BotName?startapp or t.me/BotName/AppName (never a WebView URL)")
    wallet = sub.add_parser("wallet", help="check a public TON address or request mainnet data")
    wallet.add_argument("address", help="public address only, not a Telegram account or recovery phrase")
    money = sub.add_parser("money", help="connect Telegram Money in a private terminal; optionally request a transfer")
    money.add_argument("address", help="expected mainnet sender address")
    money.add_argument("--manifest", required=True, help="your publicly hosted HTTPS TON Connect manifest URL")
    for tool in (wallet, money):
        tool.add_argument("--to", help="recipient friendly address; wallet drafts only, money asks for confirmation")
        tool.add_argument("--grams", help="positive decimal Gram amount, up to nine fractional places")
    wallet.add_argument("--lookup", choices=("balance", "transactions"),
                        help="send this public address to toncenter.com (default: validate offline)")
    doctor = sub.add_parser("doctor", help="inspect local configuration and sessions without Telegram")
    doctor.add_argument("--storage", action="store_true", help="measure local state without reading session data")
    for command in (doctor, mcp):
        command.add_argument("--check-updates", action="store_true",
                             help="include a GitHub stable release check in diagnostics (cached for 24h)")
    setup = sub.add_parser("setup", help="configure Telegram API credentials and optionally log in the default account")
    setup.add_argument("--api-id", type=int)
    setup.add_argument("--session", dest="session_name")
    setup.add_argument("--workdir")
    setup.add_argument("--no-login", action="store_true")
    setup.add_argument("--phone")

    login = sub.add_parser("login", help="log in to a configured Telegram account (legacy shortcut)")
    login.add_argument("--phone")
    login.add_argument("--account", dest="login_account", help="exact alias; required with multiple accounts")

    serve = sub.add_parser("serve", help="hold all enabled account sessions and serve commands over one Unix socket")
    serve.add_argument("--events", action="append", default=[], metavar="ACCOUNT",
                       help="opt in to live updates for one enabled account; repeat per account")
    watch = sub.add_parser("watch", help="stream matching live events as NDJSON until Ctrl+C")
    watch.add_argument("--chat", dest="chat_id", type=_chat_id, help="One chat ID or @username; omit only with --private or --mentions.")
    watch.add_argument("--private", action="store_true", help="User and bot DMs except Saved Messages.")
    watch.add_argument("--mentions", action="store_true", help="Explicit mentions of this account, not attention flags.")
    watch.add_argument("--replies", action="store_true", help="Direct same-chat replies to anyone, not topic routing.")
    watch.add_argument("--files", action="store_true", help="File attachments including photos and voice; no link previews.")
    watch.add_argument("--new", action="store_true", help="New messages (default if no event types selected).")
    watch.add_argument("--reactions", action="store_true", help="Reaction updates; no actor identities.")
    watch.add_argument("--deletes", action="store_true", help="Deletions explicitly attributed to this channel or supergroup.")
    watch.add_argument("--edits", action="store_true", help="Edited messages.")
    watch.add_argument("--consumer", help="With --chat, buffer matches in RAM for 120s after disconnect. Omit cursor to start now.")
    watch.add_argument("--cursor", help="Resume after this consumer's last processed meta.next_cursor.")
    watch.add_argument("--timeout", type=int, help="Stop after 1–300 seconds; default: no deadline.")
    watch.add_argument("--limit", type=int, help="Stop after 1–100 matches; default: continuous.")
    wait = sub.add_parser("wait", help="wait for one new message on the existing event daemon")
    wait.add_argument("--chat", dest="chat_id", type=_chat_id, required=True, help="One chat ID or @username.")
    wait.add_argument("--timeout", type=int, default=30, help="Seconds to listen after setup (1–300).")

    account = sub.add_parser("account", aliases=["accounts"], help="add, inspect, enable, disable, and manage account sessions")
    account_sub = account.add_subparsers(dest="account_command", required=True)
    permissions = account_sub.add_parser("permissions", allow_abbrev=False,
        help="inspect or set unattended access for one account",
        description="Trusted local setup. No flags: inspect access. --full grants immediate writes and helper login.")
    permissions.add_argument("name", help="exact account alias")
    mode = permissions.add_mutually_exclusive_group()
    mode.add_argument("--full", dest="access", action="store_const", const="full",
                      help="verify sender, enable automation and return all-chat MCP settings")
    mode.add_argument("--local-cli", dest="access", action="store_const", const="local",
                      help="trust local scripts with native MTProto, files and Python; no --agent or MCP grant")
    mode.add_argument("--off", dest="access", action="store_const", const="off",
                      help="revoke local script access, automated writes and helper login without signing out")
    permissions.add_argument("--expected-id", type=int, help="Telegram sender ID; required for new or unpinned first login")
    permissions.add_argument("--create", action="store_true", help="register a new local alias with --full")
    permissions.add_argument("--kind", choices=("user", "bot"), help="new account type (default: user)")
    permissions.add_argument("--protocol", choices=("mtproto", "botapi"), help="new account protocol (default: mtproto)")
    status = account_sub.add_parser("status", help="inspect one account locally")
    status.add_argument("name")
    status.add_argument("--check", action="store_true", help="connect to verify this account identity")
    account_sub.add_parser("list", help="list configured accounts and session/runtime state")

    account_add = account_sub.add_parser("add", help="register another Telegram account/session")
    account_add.add_argument("name")
    account_add.add_argument("--session", dest="session_name", help="PyroTGFork session file name; defaults to account name")
    account_add.add_argument("--disabled", action="store_true", help="register it disabled")
    account_add.add_argument("--default", dest="make_default", action="store_true", help="make it the default account")
    account_add.add_argument("--login", action="store_true", help="open the interactive Telegram login flow immediately")
    account_add.add_argument("--phone")
    account_add.add_argument("--proxy-endpoint", help="HTTP CONNECT or SOCKS4/5 URL with host:port only")
    account_add.add_argument("--kind", choices=("user", "bot"), help="sender type")
    account_add.add_argument("--protocol", choices=("mtproto", "botapi"), help="bot transport: MTProto (recommended) or HTTP Bot API")
    account_add.add_argument("--expected-id", type=int, help="pin Telegram numeric sender ID; required for bots")

    account_login = account_sub.add_parser("login", help="authorize a registered account (private terminal or delegated --agent login)")
    account_login.add_argument("name", nargs="?", help="exact alias; required with multiple accounts")
    account_login.add_argument("--phone")
    for entry in (account_login, login, account_add, setup):
        entry.add_argument("--qr", action="store_true", help="link a user from Telegram Devices (private terminal, qrencode)")

    for action in ("enable", "disable", "default"):
        p = account_sub.add_parser(action, help=f"{action} a configured account")
        p.add_argument("name")

    account_remove = account_sub.add_parser("remove", help="remove an account from tgharness")
    account_remove.add_argument("name")
    account_remove.add_argument(
        "--delete-session",
        action="store_true",
        help="also delete local session files or the HTTP bot credential; does not revoke the bot token",
    )

    account_info = account_sub.add_parser("info", help="get live identity/profile details for an account")
    account_info.add_argument("name", nargs="?", help="defaults to the configured default account")
    account_info.add_argument("--photos", type=int, default=0, help="include metadata for up to N profile photos")
    account_info.add_argument("--download-photos", action="store_true", help="download included profile photos for agent vision")

    account_photos = account_sub.add_parser("photos", help="list or download profile photos for an account")
    account_photos.add_argument("name", nargs="?", help="defaults to the configured default account")
    account_photos.add_argument("--limit", type=int, default=5)
    account_photos.add_argument("--download", action="store_true", help="download files and return local paths")

    methods = sub.add_parser("methods", help="list public PyroTGFork Client methods")
    methods.add_argument("query", nargs="?", help="optional name filter")

    describe = sub.add_parser("describe", help="inspect a PyroTGFork Client method at runtime")
    describe.add_argument("method")

    call = sub.add_parser("call", help="invoke any public PyroTGFork Client method")
    call.add_argument("method")
    call.add_argument("--params", type=_json_object, default={}, help="JSON object of keyword arguments")
    call.add_argument("--collect-limit", type=int, help="maximum items collected from a generator; -1 means unlimited")

    raw = sub.add_parser("raw", help="invoke a raw Telegram API function exposed by PyroTGFork")
    raw.add_argument("function", help="dotted raw function name, e.g. messages.GetHistory")
    raw.add_argument("--params", type=_json_object, default={}, help="JSON object used to construct the raw function")
    raw.add_argument("--retries", type=int, default=0)
    raw.add_argument("--timeout", type=float)
    raw.add_argument("--sleep-threshold", type=float)

    python_cmd = sub.add_parser("python", aliases=["exec"], help="execute a stateful async PyroTGFork Python snippet")
    python_cmd.add_argument("code")

    sub.add_parser("me", help="get the current Telegram identity")

    add_parsers(sub, _chat_id)

    resolve = sub.add_parser("resolve", help="verify a t.me message link using the selected account")
    resolve.add_argument("link", help="public or private t.me message, topic or comment link; returns read suggestions only")
    context = sub.add_parser("context", help="read a message, its parents and chronological neighbors")
    context.add_argument("link", help="t.me message link; with --focus also accepts a complete m1 reference")
    context.add_argument("--focus", choices=("auto", "quote", "reply", "album", "topic"),
                         help="no neighbors: auto follows one reply, album and forum metadata if present; quote reads only the target")
    context.add_argument("--bundle", action="store_true",
                         help="include quotes, topic, visible album and consecutive same-sender messages, not downloads")
    context.add_argument("--parents", type=int, help="reply depth (0-8, default 2; omit with --focus)")
    context.add_argument("--around", type=int, help="messages per side (0-10, default 2; omit with --focus)")

    batch = sub.add_parser("batch", help="pipe JSON reads or use --operations for trusted local scripts")
    batch.add_argument("--operations", type=json.loads, help="trusted CLI only: array of {command,args}")
    batch.add_argument("--continue-on-error", dest="stop_on_error", action="store_false")
    history = sub.add_parser("history", help="read chat history")
    history.add_argument("chat_id", type=_chat_id)
    history.add_argument("--limit", type=int, default=20)
    history.add_argument("--min-id", type=int, default=0)
    history.add_argument("--max-id", type=int, default=0)
    history.add_argument("--reverse", action="store_true")
    history.add_argument("--scheduled", action="store_true")
    history.add_argument("--fields", help="Comma-separated view fields. For message bodies use id,text,caption; "
                         "text alone excludes media captions. Omit for all fields in the view.")
    history.add_argument("--max-bytes", type=int, help="compact UTF-8 data budget for a projected page")
    for reader in (history, context):
        reader.add_argument("--with-version", action="store_true", help="include target_version for a reviewed reply or reaction")
    history.add_argument("--refs", action="store_true", help="include portable m1 message references (not scheduled)")
    history.add_argument("--max-tokens", type=int, help="compact response tokens incl. metadata (one account; CLI requires --view)")
    history.add_argument("--tokenizer", choices=("o200k_base", "cl100k_base"),
                         help="local encoding for --max-tokens (default: o200k_base)")
    history.add_argument("--cursor", help="resume with the same account, chat and filters")

    get_messages = sub.add_parser("get-messages", help="get one or more messages")
    get_messages.add_argument("message_ids", type=_message_ids)
    get_messages.add_argument("--chat", dest="chat_id", type=_chat_id)
    get_messages.add_argument("--replies", type=int, default=1)

    send = sub.add_parser("send", help="send a text message")
    send.add_argument("chat_id", type=_chat_id)
    source = send.add_mutually_exclusive_group(required=True)
    source.add_argument("text", nargs="?", help="plain text, or pipe UTF-8 with --text-stdin")
    source.add_argument("--text-stdin", action="store_true", help="read up to 4096 characters exactly, including final newline")
    send.add_argument("--custom-emoji", action="store_true", help="expand {emoji:ID} markers only in reviewed text")
    send.add_argument("--reply-to", dest="reply_to_message_id", type=int)
    send.add_argument("--silent", dest="disable_notification", action="store_true")

    media = sub.add_parser("send-media", help="send a Telegram attachment; use upload for reviewed documents")
    media.add_argument("media_type", choices=["photo", "audio", "document", "video", "animation", "voice", "video_note", "sticker"])
    media.add_argument("chat_id", type=_chat_id)
    media.add_argument("file")
    media.add_argument("--caption")
    media.add_argument("--silent", dest="disable_notification", action="store_true")
    media.add_argument("--reply-to", dest="reply_to_message_id", type=int)

    upload = sub.add_parser("upload", help="upload and send a generic file as a Telegram document")
    upload.add_argument("chat_id", type=_chat_id)
    upload.add_argument("file")
    upload.add_argument("--caption")
    upload.add_argument("--reply-to", dest="reply_to_message_id", type=int)
    upload.add_argument("--silent", dest="disable_notification", action="store_true")

    rich = sub.add_parser("send-rich", help="review native Rich Message JSON piped on stdin")
    rich.add_argument("chat_id", type=_chat_id)
    rich.add_argument("--reply-to", dest="reply_to_message_id", type=int)
    rich.add_argument("--silent", dest="disable_notification", action="store_true")

    send_album = sub.add_parser("send-album", help="review 2–10 outbox photos/videos as one JSON album on stdin")
    send_album.add_argument("chat_id", type=_chat_id)
    send_album.add_argument("--reply-to", dest="reply_to_message_id", type=int)
    send_album.add_argument("--silent", dest="disable_notification", action="store_true")

    react = sub.add_parser("react", help="review a change to your own non-paid reactions")
    react.add_argument("chat_id", type=_chat_id)
    react.add_argument("message_id", type=int)
    react.add_argument("mode", choices=("add", "set", "remove"), help="add one, replace all non-paid, or remove one")
    react.add_argument("reaction", help="Unicode emoji or custom:ID from reactions")

    change = sub.add_parser("edit-message", help="review replacing one of your plain text messages")
    remove = sub.add_parser("delete-message", help="review deleting one message with an explicit scope")
    for action in (change, remove):
        action.add_argument("chat_id", type=_chat_id)
        action.add_argument("message_id", type=int)
    change.add_argument("text", help="Exact replacement plain text; link previews disabled.")
    remove.add_argument("--scope", required=True, choices=("self", "everyone"),
                        help="self: private/basic chats only; everyone: your own message only.")

    folder = sub.add_parser("manage-folder", help="review a custom folder change; never leave or delete chats")
    folder.add_argument("action", choices=("create", "add", "remove", "delete"),
                        help="Create with one chat, change one membership or delete only the filter.")
    folder.add_argument("--folder-id", type=int, help="Existing custom folder ID; omit on create.")
    folder.add_argument("--title", help="Plain title for creation only, 1–12 UTF-16 units.")
    folder.add_argument("--peer-id", help="Numeric chat ID for create, add or remove; never a username.")

    manage = sub.add_parser("manage-topic", help="review one change in a forum supergroup, never General")
    manage.add_argument("chat_id", type=_chat_id)
    manage.add_argument("action", choices=("create", "rename", "close", "reopen"),
                        help="One change per approval. Create needs a title; edits need the exact topic ID.")
    manage.add_argument("--title", help="Exact new topic name (1–128 characters).")

    bookmark = sub.add_parser("save-message", help="review a native forward into your own Saved Messages")
    bookmark.add_argument("chat_id", type=_chat_id, metavar="SOURCE", help="Source chat ID or @username.")
    bookmark.add_argument("message_id", type=int, help="One message ID in SOURCE.")

    relay = sub.add_parser("forward-message", help="review forwarding one message with Telegram attribution")
    duplicate = sub.add_parser("copy-message", help="review sending one copy without the forward header")
    for action in (relay, duplicate):
        action.add_argument("chat_id", type=_chat_id, metavar="DEST", help="Destination chat ID or @username.")
        action.add_argument("from_chat_id", type=_chat_id, metavar="SOURCE", help="Source chat ID or @username.")
        action.add_argument("message_id", type=int, help="One message ID in SOURCE.")
        action.add_argument("--silent", dest="disable_notification", action="store_true")

    poll = sub.add_parser("send-poll", help="review one regular poll; anonymous by default")
    poll.add_argument("chat_id", type=_chat_id)
    poll.add_argument("question", help="Plain poll question (1–255 characters).")
    poll.add_argument("options", nargs="+", help="2–12 distinct options in display order, up to 100 characters each.")
    poll.add_argument("--multiple-choice", action="store_true", help="Allow more than one selection per voter.")
    poll.add_argument("--public-voters", action="store_true", help="Expose voter choices in Telegram; groups only.")
    poll.add_argument("--open-period", type=int, help="Auto-close after 5–2628000 seconds from sending.")
    poll.add_argument("--silent", dest="disable_notification", action="store_true")

    close_poll = sub.add_parser("close-poll", help="review permanently closing your own open poll")
    close_poll.add_argument("chat_id", type=_chat_id)
    close_poll.add_argument("message_id", type=int)

    schedule = sub.add_parser("schedule", help="review one plain message for the Telegram queue")
    schedule.add_argument("chat_id", type=_chat_id)
    source = schedule.add_mutually_exclusive_group(required=True)
    source.add_argument("text", nargs="?", help="plain text, or pipe with --text-stdin")
    source.add_argument("--text-stdin", action="store_true", help="pipe exact UTF-8, including final newline")
    schedule.add_argument("--silent", dest="disable_notification", action="store_true")
    move = sub.add_parser("reschedule", help="review changing only the time of one queued text")
    cancel = sub.add_parser("cancel-scheduled", help="review cancelling one queued text")
    for action in (move, cancel):
        action.add_argument("chat_id", type=_chat_id)
        action.add_argument("scheduled_id", type=int, help="queue ID from history --scheduled, not a delivered ID")
    for action in (schedule, move):
        action.add_argument("--at", required=True, help="YYYY-MM-DDTHH:MM:SS with Z or ±HH:MM, 60s to 365 days ahead")

    save = sub.add_parser("save-draft", help="review plain draft storage, never send; create only by default")
    save.add_argument("chat_id", type=_chat_id)
    source = save.add_mutually_exclusive_group(required=True)
    source.add_argument("text", nargs="?", help="unsent plain text, or pipe with --text-stdin")
    source.add_argument("--text-stdin", action="store_true", help="pipe exact UTF-8, including final newline")

    save.add_argument("--replace-version", help="replace only this version returned by draft; otherwise create only")
    clear = sub.add_parser("clear-draft", help="review clearing one existing plain draft; never send")
    clear.add_argument("chat_id", type=_chat_id)

    launch = sub.add_parser("miniapp-run", help="review a JavaScript Mini App launch and optional steps")
    launch.add_argument("chat_id", type=int, help="numeric bot ID")
    launch.add_argument("app", help="@main or exact app short name")
    launch.add_argument("origin", help="expected HTTPS origin, no path")
    launch.add_argument("--steps", help='JSON list of up to 5 actions: click, expect, or fill with value. No secrets.')
    for action in (launch, send, media, upload, rich, send_album, react, change, remove, relay, duplicate,
                   poll, close_poll, save, clear, schedule, move, cancel, bookmark, manage, folder):
        if action in (send, media, upload, rich, send_album, react):
            action.add_argument("--expect-version", help="target_version from the initial read; repeat on execution")
        if action not in (bookmark, folder, launch):
            action.add_argument("--topic", type=int, help="forum topic ID for a reviewed action")
        review_args = action.add_mutually_exclusive_group()
        review_args.add_argument("--dry-run", action="store_true", help="preview without sending; omit for immediate execution only with delegated --agent writes")
        review_args.add_argument("--execute", metavar="PLAN_ID", help="consume a reviewed plan once")

    edit = sub.add_parser("edit", help="edit message text")
    edit.add_argument("chat_id", type=_chat_id)
    edit.add_argument("message_id", type=int)
    edit.add_argument("text")

    delete = sub.add_parser("delete", help="delete one or more messages")
    delete.add_argument("chat_id", type=_chat_id)
    delete.add_argument("message_ids", type=_message_ids)
    delete.add_argument("--local-only", dest="revoke", action="store_false", default=True)
    delete.add_argument("--scheduled", dest="is_scheduled", action="store_true")

    forward = sub.add_parser("forward", help="forward one or more messages")
    forward.add_argument("chat_id", type=_chat_id)
    forward.add_argument("from_chat_id", type=_chat_id)
    forward.add_argument("message_ids", type=_message_ids)
    forward.add_argument("--silent", dest="disable_notification", action="store_true")

    copy = sub.add_parser("copy", help="copy a message without linking to the original")
    copy.add_argument("chat_id", type=_chat_id)
    copy.add_argument("from_chat_id", type=_chat_id)
    copy.add_argument("message_id", type=int)

    get_chat = sub.add_parser("get-chat", help="get up-to-date chat information")
    get_chat.add_argument("chat_id", type=_chat_id)

    join = sub.add_parser("join", help="join a group or channel")
    join.add_argument("chat_id", type=_chat_id)

    leave = sub.add_parser("leave", help="leave a group or channel")
    leave.add_argument("chat_id", type=_chat_id)
    leave.add_argument("--delete", action="store_true")

    return parser


def _command_args(namespace: argparse.Namespace) -> tuple[str, dict[str, Any]]:
    command = namespace.command
    if command == "exec":
        command = "python"
    raw = vars(namespace).copy()
    for key in {
        "command",
        "agent",
        "no_rate_limit",
        "text_stdin",
        "direct",
        "compact",
        "json",
        "request_id",
        "account",
        "accounts",
        "all_accounts",
        "account_command",
    }:
        raw.pop(key, None)
    if command == "media-preview" and raw.get("max_bytes") is None:
        raw.pop("max_bytes", None)
    if raw.get("expect_version") is None:
        raw.pop("expect_version", None)
    if not raw.get("with_version"):
        raw.pop("with_version", None)
    if command == "watch":
        for key in ("consumer", "cursor"):
            if raw.get(key) is None:
                raw.pop(key, None)
    if command == "send" and not raw.get("custom_emoji"):
        raw.pop("custom_emoji", None)
    if command == "context":
        for key in ("focus", "parents", "around"):
            if raw.get(key) is None:
                raw.pop(key, None)
        if not raw.get("bundle"):
            raw.pop("bundle", None)  # Keep plain context compatible with older daemons.
    if not raw.get("view"):
        raw.pop("view", None)
    if command == "methods":
        return command, {"query": raw.get("query")}
    if command == "describe":
        return command, {"method": raw["method"]}
    if command == "call":
        return command, {"method": raw["method"], "params": raw["params"], "collect_limit": raw.get("collect_limit")}
    if command == "raw":
        return command, raw
    if command == "python":
        return command, {"code": raw["code"]}
    if command.replace("-", "_") in ADDRESS_OPS:
        address = raw["chat_id"]
        if raw.get("message_id") is None:
            raw.pop("message_id", None)
            raw["ref"] = raw.pop("chat_id")
        elif isinstance(address, str) and (":" in address or "/" in address or address.startswith("msg_")):
            raise invalid_ref()
    if command.replace("-", "_") in SEARCH_OPS:
        for key in ("local", "scan_limit", "near", "before", "after", "refs", "explain", "max_tokens", "tokenizer"):
            if raw.get(key) is None or raw.get(key) is False:
                raw.pop(key, None)
        if any(k in raw for k in ("local", "refs", "explain", "max_tokens")):
            raw.setdefault("view", "brief")
    if command == "history":
        raw["is_scheduled"] = raw.pop("scheduled")
        if raw.get("refs") or raw.get("with_version"):
            raw.setdefault("view", "brief")
    return command.replace("-", "_"), raw


def _selected_accounts(namespace: argparse.Namespace) -> tuple[list[str] | None, bool]:
    if namespace.account is not None:
        if not namespace.account or namespace.account.strip() != namespace.account:
            raise HarnessError("ACCOUNT_REQUIRED", "Invalid alias.", "Specify an exact account name.")
        return [namespace.account], False
    if namespace.accounts:
        return namespace.accounts, False
    return None, bool(namespace.all_accounts)


async def _serve(events) -> None:
    if not set(events) <= set(config.account_names(enabled_only=True)):
        raise HarnessError("INVALID_ARGUMENT", "Invalid event account.", "Choose an exact enabled alias.")
    pool = AccountPool(config, event_accounts=events)
    server = HarnessIPCServer(pool, dispatch_request)
    await server.start()
    try:
        startup = await pool.start_enabled()
    except BaseException:
        await server.stop()
        await pool.close()
        raise
    ready = {
        "ok": True,
        "data": {
            "status": "ready",
            "socket": str(server.socket_path),
            "accounts": pool.status(),
            "startup": startup,
            "events": sorted(pool.event_hubs),
        },
        "error": None,
        "meta": {"transport": "ipc-server"},
    }
    print(dumps(ready, pretty=config.pretty_json), flush=True)
    try:
        await server.serve_forever()
    finally:
        await server.stop()
        await pool.close()


def _print_event(row):
    try:
        print(dumps(row, pretty=False), flush=True)
    except BrokenPipeError:
        # A downstream reader (e.g. head) exited. Avoid flushing the broken
        # buffer again at interpreter shutdown; unwind the IPC writer normally.
        import os
        with open(os.devnull, "w") as sink:
            os.dup2(sink.fileno(), sys.stdout.fileno())
        raise SystemExit(0) from None


async def _dispatch_with_transport(
    command: str,
    args: dict[str, Any],
    *,
    namespace: argparse.Namespace,
    account_names: list[str] | None = None,
    all_accounts: bool = False,
) -> dict[str, Any]:
    request_id = namespace.request_id or str(uuid.uuid4())
    response = None
    if namespace.no_rate_limit:
        args = dict(args, _skip_local_limit=True)
    if (command in {"local_cli", "agent_write", "account_permissions", "wait", "watch"} or namespace.agent or args.get("with_version")) and socket_info(config.ipc_socket)["state"] == "unsafe":
        raise HarnessError("UNSAFE_SOCKET", "Unsafe daemon socket.", "Check socket ownership and permissions.")
    if not namespace.direct:
        try:
            ipc_response = await send_ipc_command(
                command,
                args,
                request_id=request_id,
                account_names=account_names,
                all_accounts=all_accounts,
                on_event=_print_event if command == "watch" else None,
            )
            if ipc_response.get("transport_available", True):
                response = ipc_response
        except HarnessError as exc:
            response = error_envelope(exc, request_id=request_id, operation=command)
            response["meta"]["transport"] = "ipc"

    if response is None:
        if command in {"wait", "watch"}:
            return error_envelope(HarnessError("IPC_REQUIRED", "Listening requires the existing event daemon.",
                                               "Use IPC with serve --events ACCOUNT. Never start a second session."),
                                  request_id=request_id, operation=command)
        if config.ipc_socket.exists():
            return error_envelope(HarnessError("SESSION_BUSY", "A daemon socket exists.",
                                               "Use IPC without --direct or check the daemon."),
                                  request_id=request_id, operation=command)
        direct_cfg = Config()
        pool = AccountPool(direct_cfg, persistent=False)
        try:
            response = await dispatch_request(
                pool,
                command,
                args,
                request_id=request_id,
                account_names=account_names,
                all_accounts=all_accounts,
            )
            response.setdefault("meta", {})["transport"] = "direct"
        finally:
            await pool.close()
    return response


async def _run_account_command(namespace: argparse.Namespace) -> int:
    action = namespace.account_command

    if action == "add":
        # When immediate login is requested, keep the new account disabled until authorization is complete.
        desired_enabled = not namespace.disabled
        from .core.config import validate_sender
        kind, expected = ("user" if namespace.qr else namespace.kind), namespace.expected_id
        if namespace.login and kind is None and namespace.phone is None:
            kind = input("Account type · user / bot [user]: ").strip().lower() or "user"
        kind = kind or "user"
        protocol = namespace.protocol
        if kind == "bot" and namespace.login and protocol is None:
            from .core.auth import choose_bot_protocol
            protocol = choose_bot_protocol()
        protocol = protocol or "mtproto"
        if kind == "bot" and namespace.login and expected is None:
            expected = int(input("Expected bot numeric ID: ").strip())
        if kind == "bot" and namespace.phone is not None:
            raise HarnessError("INVALID_ARGUMENT", "A bot cannot log in by phone.", "Omit --phone.")
        validate_sender(kind, expected, protocol)
        response = await _dispatch_with_transport(
            "account_add",
            {
                "name": namespace.name,
                "session_name": namespace.session_name,
                "enabled": False if namespace.login else desired_enabled,
                "kind": kind, "protocol": protocol, "expected_id": expected, "proxy_endpoint": namespace.proxy_endpoint,
                "make_default": namespace.make_default and not namespace.login,
            },
            namespace=namespace,
        )
        if not response.get("ok"):
            print(dumps(response, pretty=not namespace.compact and config.pretty_json))
            return 1

        if namespace.login:
            refreshed = Config()
            await login_interactive(cfg=refreshed, phone=namespace.phone, qr=namespace.qr, account=namespace.name)
            if desired_enabled:
                response = await _dispatch_with_transport(
                    "account_enable",
                    {"name": namespace.name},
                    namespace=namespace,
                )
            if namespace.make_default and response.get("ok"):
                response = await _dispatch_with_transport(
                    "account_default",
                    {"name": namespace.name},
                    namespace=namespace,
                )
        print(dumps(response, pretty=not namespace.compact and config.pretty_json))
        return 0 if response.get("ok") else 1

    mapping = {
        "list": ("account_list", {}),
        "enable": ("account_enable", {"name": getattr(namespace, "name", None)}),
        "disable": ("account_disable", {"name": getattr(namespace, "name", None)}),
        "default": ("account_default", {"name": getattr(namespace, "name", None)}),
        "remove": (
            "account_remove",
            {"name": getattr(namespace, "name", None), "delete_session": getattr(namespace, "delete_session", False)},
        ),
        "info": (
            "account_info",
            {
                "name": getattr(namespace, "name", None),
                "photo_limit": max(
                    1 if getattr(namespace, "download_photos", False) else 0,
                    getattr(namespace, "photos", 0),
                ),
                "download_photos": getattr(namespace, "download_photos", False),
            },
        ),
        "photos": (
            "account_photos",
            {
                "name": getattr(namespace, "name", None),
                "limit": max(1, getattr(namespace, "limit", 5)),
                "download": getattr(namespace, "download", False),
            },
        ),
    }
    command, args = mapping[action]
    account_names = None
    all_accounts = False
    if action in {"info", "photos"}:
        account_names, all_accounts = _selected_accounts(namespace)
        if getattr(namespace, "name", None) and (account_names or all_accounts):
            response = {
                "ok": False,
                "data": None,
                "error": {
                    "type": "ValueError",
                    "message": "Use either an account name or --account/--accounts/--all-accounts, not both",
                },
                "meta": {"operation": command},
            }
            print(dumps(response, pretty=not namespace.compact and config.pretty_json))
            return 1
    response = await _dispatch_with_transport(
        command,
        args,
        namespace=namespace,
        account_names=account_names,
        all_accounts=all_accounts,
    )
    print(dumps(response, pretty=not namespace.compact and config.pretty_json))
    return 0 if response.get("ok") else 1


async def _diagnostics(namespace):
    name = getattr(namespace, "name", None)
    operation = "doctor" if name is None else "account_status"
    meta = {"operation": operation, "transport": "local"}
    try:
        if any(_selected_accounts(namespace)):
            raise HarnessError("INVALID_ARGUMENT", "Unexpected account selector.",
                               "Use doctor or account status NAME without global account flags.")
        data = diagnose(config) if name is None else local_status(config, name)
        if getattr(namespace, "storage", False):
            from .core.doctor import storage
            data["storage"] = storage(config)
        if getattr(namespace, "check_updates", False):
            from .core.updates import check
            data["update"] = await asyncio.to_thread(check, __version__)
        if name is not None:
            meta["account"] = name
        if getattr(namespace, "check", False):
            require_check(data)
            result = await _dispatch_with_transport(operation, {}, namespace=namespace, account_names=[name])
            meta["transport"] = result["meta"].get("transport", "local")
            if result["ok"]:
                result["data"] = checked_status(data, result)
            else:
                result["meta"].setdefault("account", name)
            if not result["ok"] and result["error"].get("code") == "AUTH_REQUIRED":
                result["error"]["next_action"] = (
                    f"Coordinate with the session owner first. Run tgharness account login {name} "
                    "in a private local terminal. Never share credentials.")
        else:
            result = envelope(data, request_id=namespace.request_id, meta=meta)
    except Exception as exc:
        result = error_envelope(exc, request_id=namespace.request_id, operation=operation)
        result["meta"].update(meta)
    print(dumps(result, pretty=not namespace.compact and config.pretty_json))
    return 0 if result["ok"] else 1


def _login_target(namespace):
    """Resolve once, before any setup prompt, registration or local connection."""
    error = HarnessError("ACCOUNT_REQUIRED", "Choose exactly one account before login.",
                         "Use setup --no-login for shared settings, then account login NAME locally.")
    target = getattr(namespace, "login_account", getattr(namespace, "name", None))
    if namespace.accounts or namespace.all_accounts or (namespace.account is not None and
            (target is not None or namespace.command == "setup")):
        raise error
    if getattr(namespace, "no_login", False):
        return None
    if target is None:
        target = namespace.account
    if target is None:
        names = config.account_names()
        if len(names) != 1:
            raise error
        target = names[0]
    if not target or target != target.strip():
        raise error
    if getattr(namespace, "account_command", None) == "add":
        # Registered disabled; the daemon won't open it until login succeeds.
        return target
    account = config.account(target, allow_disabled=True)
    if getattr(namespace, "qr", False) and account.kind != "user":
        raise HarnessError("INVALID_ARGUMENT", "A bot cannot sign in with a QR code.", "Omit --qr.")
    state = socket_info(config.ipc_socket)["state"]
    if state == "unsafe":
        raise HarnessError("UNSAFE_SOCKET", "Unsafe daemon socket.", "Check daemon ownership locally.")
    if state == "present" and account.enabled:
        raise HarnessError("SESSION_BUSY", "A daemon may own this session.",
                           "Coordinate with the session owner before logging in. Do not start a second client.")
    return target


def _delegated(name, *, login=False):
    if not name:
        return False
    try:
        route = config.account(name)
        return route.agent_login if login else route.agent_writes
    except (HarnessError, KeyError, ValueError, RuntimeError):
        return False


def _automatic(namespace):
    return (namespace.agent and namespace.command in discovery.WRITES and not namespace.dry_run
            and namespace.execute is None and not namespace.accounts and not namespace.all_accounts
            and _delegated(namespace.account))


async def _run(namespace: argparse.Namespace, parser=None) -> int:
    if namespace.command == "money":
        if (namespace.agent or namespace.json or not sys.stdin.isatty() or not sys.stdout.isatty()
                or any(_selected_accounts(namespace)) or namespace.direct or namespace.no_rate_limit):
            raise HarnessError("LOCAL_TERMINAL_REQUIRED", "Operator-only wallet connection.",
                               "Use a private terminal without Telegram account or agent flags.")
        from .core.money import connect
        connect(namespace.address, namespace.manifest, namespace.to, namespace.grams)
        return 0
    if namespace.command in {"miniapp", "wallet"}:
        check_command(namespace.command, agent=namespace.agent)
        if any(_selected_accounts(namespace)) or namespace.direct or namespace.no_rate_limit:
            raise HarnessError("INVALID_ARGUMENT", "No Telegram session needed.", "Omit account and transport flags.")
        from .core.public_tools import miniapp, wallet
        if namespace.command == "miniapp":
            data = miniapp(namespace.link)
        else:
            data = await asyncio.to_thread(wallet, namespace.address, namespace.lookup, namespace.to, namespace.grams)
        meta = {"operation": namespace.command, "transport": "https" if data.get("lookup") else "local"}
        print(dumps(envelope(data, request_id=namespace.request_id, meta=meta), pretty=not namespace.compact))
        return 0
    if namespace.command == "media-cache":
        if namespace.agent:
            raise HarnessError("READ_ONLY", "Operator-only cache controls.", "Ask the operator to manage the cache.")
        if (namespace.account or namespace.accounts or namespace.all_accounts or namespace.direct
                or namespace.no_rate_limit):
            raise HarnessError("INVALID_ARGUMENT", "Cache management covers all accounts in the workdir.",
                               "Use media-cache status or purge without account or transport flags.")
        from .core.media_cache import Cache
        data = Cache(config).manage(namespace.action)
        meta = {"operation": namespace.command, "transport": "local"}
        print(dumps(envelope(data, request_id=namespace.request_id, meta=meta), pretty=not namespace.compact))
        return 0
    if namespace.command in {"limits", "limits-set"}:
        if not namespace.account or namespace.no_rate_limit or namespace.direct:
            raise HarnessError("INVALID_ARGUMENT", "Local limit controls need one explicit account.",
                               "Use --account NAME limits or limits-set without direct mode or overrides.")
        path = config.account(namespace.account).session_file
        if namespace.command == "limits":
            data = limits.status(path)
        else:
            opts = {k: getattr(namespace, k) for k in (*limits.OPTIONS, "profile", "ttl")
                    if getattr(namespace, k) is not None}
            for key in ("reset", "clear_profile"):
                if getattr(namespace, key):
                    opts[key] = True
            data = limits.configure(path, opts)
        meta = {"operation": namespace.command, "transport": "local", "account": namespace.account}
        print(dumps(envelope(data, request_id=namespace.request_id, meta=meta), pretty=not namespace.compact))
        return 0
    if namespace.command in {"commands", "schema", "examples"}:
        alias = (namespace.account if namespace.agent and namespace.command == "schema"
                 and _delegated(namespace.account) else None)
        data = discovery.discover(parser or build_parser(), namespace, delegated_account=alias)
        meta = {"operation": namespace.command, "transport": "local", "scope": "agent", "contract_version": 1}
        if isinstance(data, list):
            meta["count"] = len(data)
        print(dumps(envelope(data, request_id=namespace.request_id, meta=meta), pretty=not namespace.compact))
        return 0
    if getattr(namespace, "account_command", None) == "permissions":
        if namespace.agent or namespace.no_rate_limit or any(_selected_accounts(namespace)):
            raise HarnessError("INVALID_ARGUMENT", "Account permissions require the local operator CLI.",
                               "Use one explicit alias without global account or agent options.")
        args = dict(mode=namespace.access or "status", create=namespace.create, kind=namespace.kind,
                    protocol=namespace.protocol, expected_id=namespace.expected_id)
        result = await _dispatch_with_transport("account_permissions", args, namespace=namespace,
                                                account_names=[namespace.name])
        print(dumps(result, pretty=not namespace.compact and config.pretty_json))
        return 0 if result["ok"] else 1
    if namespace.command == "doctor" or getattr(namespace, "account_command", None) == "status":
        return await _diagnostics(namespace)
    interactive = (namespace.command in {"setup", "login"} or getattr(namespace, "account_command", None) == "login"
                   or getattr(namespace, "login", False))
    tty = sys.stdin.isatty() and sys.stdout.isatty() and not namespace.json
    if getattr(namespace, "qr", False) and (not interactive or namespace.phone is not None
            or getattr(namespace, "no_login", False) or getattr(namespace, "kind", None) == "bot"):
        raise HarnessError("INVALID_ARGUMENT", "QR login requires a user account and no phone argument.",
                           "Use account login NAME --qr in a private terminal.")
    if (namespace.agent and getattr(namespace, "account_command", None) == "login"
            and not namespace.qr and namespace.phone is None and not any(_selected_accounts(namespace))
            and not namespace.no_rate_limit and _delegated(namespace.name, login=True)):
        result = await _dispatch_with_transport("agent_login", {}, namespace=namespace, account_names=[namespace.name])
        print(dumps(result, pretty=not namespace.compact and config.pretty_json))
        return 0 if result["ok"] else 1
    if interactive and (namespace.agent or not tty):
        raise HarnessError("LOCAL_TERMINAL_REQUIRED", "Interactive authorization requires a terminal.",
                           "Run the command locally in a private terminal without --json. Never share codes or passwords.")
    if namespace.command in {"approve", "receipt"}:
        if any(_selected_accounts(namespace)):
            raise HarnessError("INVALID_ARGUMENT", "Plan IDs identify their own account.", "Omit account flags.")
        if namespace.command == "approve":
            if namespace.agent or not tty:
                raise HarnessError("LOCAL_TERMINAL_REQUIRED", "Operator review required.", "Use a private terminal.")
            async def recheck(effect):
                mid = effect.get("message_id") or effect["reply_to"]
                args = dict(chat_id=int(effect["chat_id"]), message_id=int(mid), with_version=True)
                result = await _dispatch_with_transport("inspect", args, namespace=namespace,
                                                        account_names=[effect["account"]])
                if not result.get("ok"):
                    error = result["error"]
                    raise HarnessError(error["code"], "Could not verify the reviewed message. Approval refused.",
                                       "Check the original account and any cooldown before a fresh review.")
                if result["data"].get("target_version") != effect["expect_version"]:
                    raise HarnessError("TARGET_CHANGED", "Message changed. Approval refused.",
                                       "Read the exact target again before any new decision.")
            data = await review.review_local(config, namespace.plan_id, recheck=recheck)
        else:
            data = review.status(config, namespace.plan_id)
        print(dumps(envelope(data, request_id=namespace.request_id,
                             meta={"operation": namespace.command, "transport": "local"}), pretty=not namespace.compact))
        return 0
    if interactive:
        chosen = _login_target(namespace)
        if namespace.command == "login" or getattr(namespace, "account_command", None) == "login":
            await login_interactive(cfg=config, phone=namespace.phone, qr=namespace.qr, account=chosen)
            return 0
    if namespace.command == "setup":
        cfg = setup_interactive(
            api_id=namespace.api_id,
            session_name=namespace.session_name,
            workdir=namespace.workdir,
            qr=namespace.qr,
        )
        if not namespace.no_login:
            await login_interactive(cfg=cfg, phone=namespace.phone, qr=namespace.qr, account=chosen)
        return 0

    action = getattr(namespace, "account_command", None)
    operation = "account_" + action if action else namespace.command.replace("-", "_")
    automatic = _automatic(namespace)
    from .core import local_cli
    mixed = operation == "batch" and hasattr(namespace, "operations")
    local = False
    if (not namespace.agent and namespace.account and not namespace.accounts and not namespace.all_accounts
            and not getattr(namespace, "dry_run", False) and getattr(namespace, "execute", None) is None
            and (operation in local_cli.COMMANDS or operation == "exec" or mixed)):
        try:
            local = config.account(namespace.account).local_cli
        except (HarnessError, KeyError, ValueError, RuntimeError):
            pass  # Let the normal account selector report unknown or disabled aliases.
    if mixed and not local:
        raise HarnessError("READ_ONLY", "Mixed batches require a trusted local CLI.",
                           "Use stdin for scoped read batches or ask the account operator.")
    if not local and not automatic and not getattr(namespace, "dry_run", False) and getattr(namespace, "execute", None) is None:
        check_command(operation, interactive=tty and getattr(namespace, "topic", None) is None, agent=namespace.agent)
    if namespace.command == "serve":
        await _serve(namespace.events)
        return 0

    if namespace.command in {"account", "accounts"}:
        return await _run_account_command(namespace)

    command, args = _command_args(namespace)
    if command == "capabilities":
        from .core.capabilities import fork_support, report
        if not namespace.account:
            raise HarnessError("ACCOUNT_REQUIRED", "One explicit account is required.", "Specify --account NAME.")
        if args.pop("local", False):
            info = local_status(config, namespace.account)
            support = {"protocol": "botapi"} if info["protocol"] == "botapi" else {"fork": fork_support()}
            data = report({"auth": info["auth"], **support}, agent=namespace.agent,
                          writes="auto" if _delegated(namespace.account) else "reviewed",
                          tools=None if info["enabled"] else ())
            response = envelope(data, request_id=namespace.request_id,
                                meta={"operation": command, "account": namespace.account, "transport": "local"})
            print(dumps(response, pretty=not namespace.compact and config.pretty_json))
            return 0
    if namespace.agent and command in {"me", "get_chat"}:
        args["_safe_profile"] = True
    if args.pop("dry_run", False) or args.get("execute") is not None or automatic:
        if automatic:
            args.update(_automatic=True, execute=review.automatic_key(namespace.account, namespace.request_id))
        args["operation"] = command
        command = "agent_write"
    if local:
        args = local_cli.prepare(command, args, config.max_batch_operations)
        command = "local_cli"
    check_legacy_send(config, command)
    selected, all_accounts = _selected_accounts(namespace)
    response = await _dispatch_with_transport(
        command,
        args,
        namespace=namespace,
        account_names=selected,
        all_accounts=all_accounts,
    )
    if command == "capabilities" and response["ok"]:
        if (response["meta"].get("account") != namespace.account or
                (type(args["chat_id"]) is int and response["data"].get("chat_id") != str(args["chat_id"]))):
            raise HarnessError("TARGET_MISMATCH", "Unexpected capability snapshot.", "Check account and chat.")
        response["data"] = report(response["data"], agent=namespace.agent,
                                  writes="auto" if _delegated(namespace.account) else "reviewed")
    if command == "watch":
        _print_event(response)
        return 0 if response.get("ok") else 1
    error = response.get("error") or {}
    if command == "agent_write" and error.get("code") in RECEIPT_ONLY:
        from .core.discovery import receipt_input
        fields = receipt_input(args.get("execute"))
        error["suggested_action"] = {"op": "stop"}
        if fields:
            error["suggested_action"] = {"op": "receipt", "input": fields}
            if not response.get("data") and error["code"] == "OUTCOME_UNKNOWN":
                response["data"] = dict(fields, status="outcome_unknown")
                error["next_action"] = "Check receipt PLAN_ID. Do not resend."
    print(dumps(response, pretty=not namespace.compact and config.pretty_json))
    return 0 if response.get("ok") else 1


def main() -> None:
    parser = build_parser()
    if "setup" in sys.argv[1:] and any(arg.partition("=")[0] == "--api-hash" for arg in sys.argv[1:]):
        parser.error("Use the private setup prompt instead of --api-hash")
    if len(sys.argv) == 1 and sys.stdout.isatty():
        return parser.print_help()
    namespace = parser.parse_args()
    automatic = _automatic(namespace)
    if automatic and namespace.no_rate_limit:
        parser.error("automatic writes cannot skip local limits")
    if (namespace.command in discovery.WRITES and namespace.command not in {"send", "send-media", "upload"}
            and not (namespace.dry_run or namespace.execute is not None or automatic)):
        parser.error("one of the arguments --dry-run --execute is required without account delegation")
    if namespace.command == "help":
        if namespace.topic == ["all"]:
            return parser.print_help(full=True)
        try:
            topic = discovery._parser(parser, " ".join(namespace.topic))
        except (KeyError, StopIteration):
            parser.error("Unknown help topic. Run tgharness help all.")
        return topic.print_help()
    if namespace.no_rate_limit and (namespace.command in {"serve", "mcp", "setup", "login"}
                                    or namespace.accounts or namespace.all_accounts):
        parser.error("--no-rate-limit applies to one request on one account, not a server or batch")
    if namespace.command == "mcp":
        from importlib.util import find_spec
        if sys.version_info < (3, 11) or find_spec("mcp") is None:
            parser.error("MCP needs Python 3.11+ and the tgharness[mcp] extra. Install with pip install '.[mcp]'.")
        if namespace.account or namespace.accounts or namespace.all_accounts or namespace.direct or namespace.view:
            parser.error("MCP uses the daemon and explicit --allow ACCOUNT:CHAT_ID grants only.")
        if namespace.download_mib < 0:
            parser.error("--download-mib must be 0 (off) or a positive integer")
        try:
            from .mcp_server import serve
            asyncio.run(serve(namespace.allow, namespace.writes, namespace.download_mib, namespace.tools,
                              namespace.manage_limits, namespace.checkpoints, namespace.drafts, namespace.manage_topics,
                              namespace.manage_folders, namespace.events, profile=namespace.profile,
                              discovery=namespace.discovery, allow_pack=namespace.allow_pack,
                              emoji_library=namespace.emoji_library, check_updates=namespace.check_updates,
                              allow_app=namespace.allow_app, allow_login=namespace.allow_login,
                              miniapps=namespace.miniapps, allow_wallet=namespace.allow_wallet))
        except KeyboardInterrupt:
            raise SystemExit(130) from None
        except (ValueError, ImportError):
            print("Check --allow ACCOUNT:CHAT_ID, --allow-pack ACCOUNT:NAME, --allow-wallet NAME=ADDRESS, enabled --tools and the tgharness[mcp] extra.", file=sys.stderr)
            raise SystemExit(2) from None
        except Exception:
            print("MCP stopped. Check the stdio transport and SDK installation.", file=sys.stderr)
            raise SystemExit(1) from None
        return
    if namespace.command == "batch" and namespace.operations is None:
        if not namespace.stop_on_error:
            parser.error("--continue-on-error requires --operations")
        del namespace.operations, namespace.stop_on_error
        from .core import batch
        if not namespace.account or namespace.no_rate_limit or sys.stdin.isatty():
            parser.error("batch requires --account NAME and JSON on stdin; no limit override")
        try:
            namespace.requests = batch.parse(sys.stdin.buffer.read(batch.MAX_INPUT + 1))
        except (ValueError, OSError, HarnessError, RecursionError):
            parser.error("batch expects one UTF-8 JSON object up to 64 KiB with uniquely named requests within harness.batch_items")
    if namespace.command == "send-album":
        from .operations import send_album
        if not namespace.account or sys.stdin.isatty():
            parser.error("send-album requires --account NAME and piped JSON")
        try:
            namespace.items = send_album.parse(sys.stdin.buffer.read(send_album.MAX_INPUT + 1))
        except (OSError, ValueError, RecursionError):
            parser.error("send-album expects one UTF-8 JSON object with items, up to 128 KiB without duplicate keys")
    if namespace.command == "send-rich":
        from .operations import rich_send
        if not namespace.account or sys.stdin.isatty():
            parser.error("send-rich requires --account NAME and piped JSON")
        try:
            namespace.rich_message = rich_send.parse(sys.stdin.buffer.read(rich_send.MAX_BYTES + 1))
        except (OSError, ValueError, RecursionError):
            parser.error("send-rich expects one UTF-8 JSON object up to 256 KiB without duplicate keys")
    if getattr(namespace, "text_stdin", False):
        if sys.stdin.isatty():
            parser.error("argument --text-stdin: pipe UTF-8 instead of using a terminal")
        try:
            # The longest valid UTF-8 code point is four bytes. Do not normalize CRLF.
            text = sys.stdin.buffer.read(4096 * 4 + 1).decode("utf-8")
        except (UnicodeError, OSError):
            parser.error("argument --text-stdin: expected valid UTF-8")
        if not text.strip() or len(text) > 4096:
            parser.error("argument --text-stdin: expected 1 to 4096 non-blank characters")
        namespace.text = text
    if getattr(namespace, "expect_version", None) is not None and not (namespace.dry_run or namespace.execute or automatic):
        parser.error("--expect-version requires --dry-run or --execute")
    if getattr(namespace, "custom_emoji", False) and not (namespace.dry_run or namespace.execute or automatic):
        parser.error("--custom-emoji requires --dry-run or --execute")
    spec = OPERATIONS.get(namespace.command.replace("-", "_"))
    if namespace.view == "auto" and namespace.command.replace("-", "_") not in AUTO_OPS:
        parser.error("--view auto requires a message read")
    if namespace.view and namespace.command not in {"history", "context"} and not (spec and spec.views):
        parser.error("--view is not supported for this command")
    try:
        raise SystemExit(asyncio.run(_run(namespace, parser)))
    except KeyboardInterrupt:
        raise SystemExit(130)
    except Exception as exc:
        result = error_envelope(exc, request_id=namespace.request_id, operation=namespace.command)
        print(dumps(result, pretty=False))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
