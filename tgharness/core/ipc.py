import asyncio
import hashlib
import json
import os
import inspect
from pathlib import Path
from typing import Any, Awaitable, Callable

from .config import config
from .errors import HarnessError, unknown_outcome
from .gateway import error_envelope
from .history import token_options
from .refs import SEARCH_OPS, uses_refs
from .operations import OPERATIONS

FRAME_LIMIT = 2 * 1024 * 1024
# A previous daemon understands e.g. "download", but silently ignores max_bytes.
# Use new wire names so it rejects these calls instead of doing unbounded work.
SCOPED = set(OPERATIONS) | {"local_cli", "batch", "mcp_batch", "history", "context", "get_messages", "account_status", "agent_write", "agent_login", "account_permissions", "mcp_read"}
# Do not send agent work to daemons that silently omit the local admission check.
SCOPED.update({"watch", "wait", "me", "resolve", "get_chat", "account_info", "account_photos"})
PREFIX = "scoped.v4."
# Older v4 daemons ignore unknown history parameters. Keep ordinary reads compatible.
TOKEN_PREFIX = "scoped.tokens.v1."
REF_PREFIX = "scoped.refs.v1."
BATCH_PREFIX = "scoped.batch.v1."
DELTA_PREFIX = "scoped.delta.v1."
INBOX_PREFIX = "scoped.inbox.v1."
BUNDLE_PREFIX = "scoped.bundle.v1."
GUARD_PREFIX = "scoped.guard.v1."
DELEGATE_PREFIX = "scoped.delegate.v1."
ADMIN_PREFIX = "scoped.delegation.admin.v1."
SENDER_PREFIX = "scoped.sender.v1."
BOT_PREFIX = "scoped.botapi.v1."
MINIAPP_PREFIX = "scoped.miniapp.v1."
FOCUS_PREFIX = "scoped.bundle.v2."
SEARCH_PREFIX = "scoped.search.v1."
LINK_PREFIX = "scoped.links.v1."
PERMISSIONS_PREFIX = "scoped.permissions.v1."
CAPABILITIES_PREFIX = "scoped.capabilities.v1."
IDENTITY_PREFIX = "scoped.identity.v1."
AUTO_PREFIX = "scoped.auto.v1."
SCHEDULE_PREFIX = "scoped.schedule.v1."
PREVIEW_PREFIX = "scoped.preview.v1."
FRAMES_PREFIX = "scoped.preview.v2."
PACK_PREFIX = "scoped.packs.v2."
LEGACY_PACK_PREFIX = "scoped.packs.v1."
PACK_OPS = ("emoji_pack", "emoji_art", "emoji_save", "emoji_note")
LAYOUT_PREFIX = "scoped.preview.v4."
LAYOUT_PROGRESS = "scoped.progress.v3."
SHEET_PREFIX = "scoped.preview.v3."
SHEET_PROGRESS = "scoped.progress.v2."
RESUME_PREFIX = "scoped.events.v3."
WATCH_PREFIX = "scoped.events.v2."
EVENTS_PREFIX = "scoped.events.v1."
FOLDERS_PREFIX = "scoped.folders.v1."
TOPICS_PREFIX = "scoped.topics.v1."
SAVED_PREFIX = "scoped.saved.v1."
DRAFT_PREFIX = "scoped.drafts.v1."
POLL_PREFIX = "scoped.polls.v1."
TRANSFER_PREFIX = "scoped.transfer.v1."
MUTATION_PREFIX = "scoped.mutations.v1."
EMOJI_PREFIX = "scoped.emoji.v1."
ALBUM_PREFIX = "scoped.album.v1."
MEDIA_PREFIX = "scoped.media.v1."
RICH_PREFIX = "scoped.rich.v1."
RECHECK_PREFIX = "scoped.delta.v2."
PROGRESS_PREFIX = "scoped.progress.v1."
DOWNLOADS = ("download", "download_album", "emoji", "media_preview")
MCP_READS = frozenset({"wait", "watch", "mcp_read", "mcp_batch"})
PROGRESS_LIMIT = 32


def _identity_request(command, args):
    if command in {"batch", "mcp_batch"}:
        rows = args.get("requests")
        return isinstance(rows, list) and any(isinstance(row, dict) and row.get("op") == "identity" for row in rows)
    return command == "account_status" or (command == "mcp_read" and args.get("op") == "identity")


def _mapping_error():
    return HarnessError("SESSION_CHANGED", "Account mapping does not match the daemon.",
                        "Ask the operator to reconcile the session owner and alias. Do not switch accounts.")


def _account_binding(cfg, names):
    # Detect stale mappings, not credentials or identity. Never open the session file.
    if not isinstance(names, list) or len(names) != 1 or not isinstance(names[0], str):
        raise _mapping_error()
    try:
        account = cfg.account(names[0], allow_disabled=True)
    except (KeyError, ValueError):
        raise _mapping_error() from None
    if account.name != names[0]:
        raise _mapping_error()
    parts = (account.name.encode(), os.fsencode(account.session_file), bytes([account.in_memory]),
             account.kind.encode(), str(account.expected_id).encode())
    if account.protocol == "botapi":
        parts += (b"botapi",)
    return hashlib.sha256(b"\0".join(parts)).hexdigest()


def _admin_binding(cfg, names):
    if not isinstance(names, list) or len(names) != 1 or not isinstance(names[0], str):
        raise _mapping_error()
    route = _account_binding(cfg, names) if names[0] in cfg.accounts else "new"
    parts = (os.fsencode(cfg.config_path.resolve()), os.fsencode(cfg.workdir), names[0].encode(), route.encode())
    return hashlib.sha256(b"\0".join(parts)).hexdigest()


def _read_prefix(command, args, default):
    # A mixed batch requires the newest feature used by any of its children.
    if command in {"batch", "mcp_batch"}:
        reads = [(r.get("op"), r.get("args", {})) for r in args.get("requests", []) if isinstance(r, dict)]
    elif command == "mcp_read":
        reads = [(args.get("op"), args.get("inputs", {}))]
    else:
        reads = [(command, args)]
    if any(op == "profile" and isinstance(opts, dict) and opts.get("miniapp") is not None for op, opts in reads):
        return MINIAPP_PREFIX
    if any(isinstance(opts, dict) and opts.get("with_version") for _, opts in reads):
        return GUARD_PREFIX
    if any(op == "context" and isinstance(opts, dict) and "focus" in opts for op, opts in reads):
        return FOCUS_PREFIX
    if any(op == "reactions" and isinstance(opts, dict) and opts.get("recall_pack") is not None for op, opts in reads):
        return PACK_PREFIX
    if any(isinstance(opts, dict) and opts.get("view") == "auto" for _, opts in reads):
        return AUTO_PREFIX
    prefix = default
    for op, opts in reads:
        if not isinstance(op, str) or not isinstance(opts, dict):
            continue
        if op == "capabilities":
            return CAPABILITIES_PREFIX
        if op == "saved" or (op == "agent_write" and opts.get("operation") == "save_message"):
            prefix = SAVED_PREFIX
        if op == "folders" or (op == "agent_write" and opts.get("operation") == "manage_folder"):
            return FOLDERS_PREFIX
        if prefix == SAVED_PREFIX:
            continue
        if prefix == DRAFT_PREFIX:
            continue
        if op == "draft" or (op == "agent_write" and opts.get("operation") in ("save_draft", "clear_draft")):
            prefix = DRAFT_PREFIX
            continue
        if prefix == POLL_PREFIX:
            continue
        if op == "poll_results" or (op == "agent_write" and opts.get("operation") in ("send_poll", "close_poll")):
            prefix = POLL_PREFIX
            continue
        if prefix == EMOJI_PREFIX:
            continue
        if op in {"emoji", "reactions"} or (op == "agent_write" and (opts.get("custom_emoji") or opts.get("operation") == "react")):
            prefix = EMOJI_PREFIX
            continue
        if op in {"profile", "permissions", "members"} or opts.get("_safe_profile") or prefix == PERMISSIONS_PREFIX:
            prefix = PERMISSIONS_PREFIX
            continue
        if prefix == LINK_PREFIX:
            continue
        link = opts.get("link") or opts.get("ref")
        if op == "resolve" or (isinstance(link, str) and "?" in link):
            prefix = LINK_PREFIX
            continue
        if prefix == SEARCH_PREFIX:
            continue
        if op in SEARCH_OPS and any(opts.get(k) is not None and opts[k] is not False
                                    for k in ("local", "scan_limit", "near", "before", "after", "refs", "explain", "max_tokens", "tokenizer")):
            prefix = SEARCH_PREFIX
        if op == "context" and opts.get("bundle"):
            prefix = BUNDLE_PREFIX
        if op == "inbox" and prefix != BUNDLE_PREFIX:
            prefix = INBOX_PREFIX
    return prefix


def _encode(value):
    return (json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def _oversize():
    return HarnessError("FRAME_TOO_LARGE", "IPC frame exceeds 2 MiB.",
                        "Check request and result size. Verify writes before retrying.")


class _ByteProgress:
    """No queued chunks, user strings or file names. Reserve the last frame for a flush."""
    def __init__(self, writer, rid):
        self.writer = writer
        self.rid = rid
        self.total = self.sent = self.frames = 0
        self.next_at = 0.0

    async def add(self, delta):
        if self.writer is None or delta <= 0:
            return
        self.total += delta
        now = asyncio.get_running_loop().time()
        if self.frames < PROGRESS_LIMIT - 1 and now >= self.next_at:
            self.next_at = now + 0.25
            await self.flush()

    async def flush(self):
        if self.sent == self.total:
            return
        self.frames += 1
        self.sent = self.total
        self.writer.write(_encode({"request_id": self.rid, "progress_bytes": self.sent}))
        await asyncio.wait_for(self.writer.drain(), config.ipc_timeout)


class HarnessIPCServer:
    def __init__(self, client: Any, handler: Callable[..., Awaitable[dict]], socket_path: str | Path | None = None):
        self.client = client
        self.handler = handler
        self.socket_path = Path(socket_path or config.ipc_socket)
        self.server: asyncio.AbstractServer | None = None
        self._owns_socket = False
        self._waits = set()
        self._stopped = asyncio.Event()

    async def start(self) -> None:
        self._stopped.clear()
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        if self.socket_path.exists():
            try:
                reader, writer = await asyncio.wait_for(
                    asyncio.open_unix_connection(path=str(self.socket_path)),
                    timeout=0.5,
                )
            except (ConnectionRefusedError, FileNotFoundError):
                self.socket_path.unlink(missing_ok=True)
            except asyncio.TimeoutError as exc:
                raise RuntimeError(f"IPC socket liveness check timed out at {self.socket_path}") from exc
            else:
                writer.close()
                await writer.wait_closed()
                raise RuntimeError(f"IPC server already active at {self.socket_path}")
        self.server = await asyncio.start_unix_server(self._handle, path=str(self.socket_path), limit=FRAME_LIMIT)
        os.chmod(self.socket_path, 0o600)
        self._owns_socket = True

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            frame = await self._response_frame(reader, writer)
            if frame is None:
                return
            writer.write(frame)
            await asyncio.wait_for(writer.drain(), timeout=config.ipc_timeout)
        except (ConnectionError, asyncio.TimeoutError):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, BrokenPipeError):
                pass

    async def _response_frame(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> bytes | None:
        request = {}
        try:
            try:
                line = await asyncio.wait_for(reader.readline(), timeout=config.ipc_timeout)
            except ValueError:
                raise _oversize() from None
            if not line:
                return None
            if len(line) > FRAME_LIMIT:
                raise _oversize()
            parsed = json.loads(line)
            if not isinstance(parsed, dict) or not line.endswith(b"\n"):
                raise ValueError("Malformed IPC request")
            request = parsed
            wire = request.get("command", "")
            for prefix in (ADMIN_PREFIX, DELEGATE_PREFIX, MINIAPP_PREFIX, BOT_PREFIX, SENDER_PREFIX, GUARD_PREFIX, FOCUS_PREFIX, LAYOUT_PREFIX, LAYOUT_PROGRESS, AUTO_PREFIX, PACK_PREFIX, LEGACY_PACK_PREFIX, IDENTITY_PREFIX, CAPABILITIES_PREFIX, PROGRESS_PREFIX, SHEET_PROGRESS, SHEET_PREFIX,
                           FRAMES_PREFIX, PREVIEW_PREFIX, RESUME_PREFIX, WATCH_PREFIX, EVENTS_PREFIX, FOLDERS_PREFIX, TOPICS_PREFIX,
                           SAVED_PREFIX, SCHEDULE_PREFIX, DRAFT_PREFIX, POLL_PREFIX, TRANSFER_PREFIX, MUTATION_PREFIX, EMOJI_PREFIX,
                           ALBUM_PREFIX, MEDIA_PREFIX, RICH_PREFIX, PERMISSIONS_PREFIX, LINK_PREFIX, SEARCH_PREFIX, BUNDLE_PREFIX, INBOX_PREFIX,
                           RECHECK_PREFIX, DELTA_PREFIX, BATCH_PREFIX, REF_PREFIX, TOKEN_PREFIX, PREFIX):
                if wire.startswith(prefix):
                    request["command"] = wire.removeprefix(prefix)
                    break
            handler_kwargs = {"request_id": request.get("request_id")}
            try:
                params = inspect.signature(self.handler).parameters
                accepts_extra = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
            except (TypeError, ValueError):
                params = {}
                accepts_extra = True
            if accepts_extra or "account_names" in params:
                handler_kwargs["account_names"] = request.get("account_names") or None
            if accepts_extra or "all_accounts" in params:
                handler_kwargs["all_accounts"] = bool(request.get("all_accounts", False))
            command = request.get("command", "")
            args = request.get("args") or {}
            if command == "account_permissions":
                if (not wire.startswith(ADMIN_PREFIX) or request.get("all_accounts") or
                        request.get("account_binding") != _admin_binding(self.client.config, request.get("account_names"))):
                    raise _mapping_error()
            if command in {"agent_login", "local_cli"} or (command == "agent_write" and "_automatic" in args):
                if not wire.startswith(DELEGATE_PREFIX):
                    raise _mapping_error()
            if wire.startswith((BOT_PREFIX, DELEGATE_PREFIX)) and command != "account_add":
                if request.get("all_accounts") or request.get("account_binding") != _account_binding(
                        self.client.config, request.get("account_names")):
                    raise _mapping_error()
            if command == "agent_write" and request.get("account_names") and len(request["account_names"]) == 1:
                if not wire.startswith((SENDER_PREFIX, BOT_PREFIX, DELEGATE_PREFIX)) or request.get("account_binding") != _account_binding(
                        self.client.config, request["account_names"]):
                    raise _mapping_error()
            if wire.startswith(IDENTITY_PREFIX) or (wire.startswith((AUTO_PREFIX, FOCUS_PREFIX, GUARD_PREFIX, MINIAPP_PREFIX)) and _identity_request(command, args)):
                if (request.get("all_accounts") or not _identity_request(command, args)
                        or request.get("account_binding") != _account_binding(self.client.config, request.get("account_names"))):
                    raise _mapping_error()
            with_progress = wire.startswith((PROGRESS_PREFIX, SHEET_PROGRESS, LAYOUT_PROGRESS))
            if with_progress and (command not in DOWNLOADS or not request.get("request_id")):
                raise ValueError("Invalid progress request")
            if command in DOWNLOADS or command in MCP_READS or command == "emoji_art":
                if self._stopped.is_set():
                    return None
                if command == "watch" and request.get("stream") is True:
                    async def emit(event):
                        frame = _encode(event)
                        if len(frame) > FRAME_LIMIT:
                            raise _oversize()
                        writer.write(frame)
                        try:
                            await asyncio.wait_for(writer.drain(), config.ipc_timeout)
                        except asyncio.TimeoutError:
                            raise HarnessError("EVENT_GAP", "Slow event reader.", "Check for gaps with changes.") from None
                    handler_kwargs["emit"] = emit
                if with_progress:
                    from .progress import reporter
                    progress = _ByteProgress(writer, request.get("request_id"))
                    token = reporter.set(progress.add)
                    try:
                        response = await self._wait_until_disconnect(reader, command, args, handler_kwargs)
                        if response and response.get("ok"):
                            await progress.flush()
                    finally:
                        reporter.reset(token)
                        progress.writer = None
                else:
                    response = await self._wait_until_disconnect(reader, command, args, handler_kwargs)
                if response is None:
                    return None
            else:
                response = await self.handler(self.client, command, args, **handler_kwargs)
            frame = _encode(response)
            if len(frame) > FRAME_LIMIT:
                if command == "agent_write" and args.get("execute") is not None:
                    # The handler ran; a delivery failure is not evidence of rejection.
                    raise unknown_outcome()
                raise _oversize()
        except Exception as exc:
            failure = exc if isinstance(exc, HarnessError) else unknown_outcome()
            rid = request.get("request_id")
            frame = _encode(error_envelope(failure, request_id=rid, operation=request.get("command")))
        return frame

    async def _wait_until_disconnect(self, reader, command, args, kwargs):
        # Exactly one request per connection. EOF or another byte ends this reader's work.
        # Never propagate a disconnect into a write that may already have reached Telegram.
        pending = asyncio.create_task(self.handler(self.client, command, args, **kwargs))
        disconnected = asyncio.create_task(reader.read(1))
        self._waits.add(pending)
        try:
            await asyncio.wait((pending, disconnected), return_when=asyncio.FIRST_COMPLETED)
            if disconnected.done() or pending.cancelled():
                return None
            return pending.result()
        finally:
            self._waits.discard(pending)
            disconnected.cancel()
            pending.cancel()
            await asyncio.gather(pending, disconnected, return_exceptions=True)

    async def serve_forever(self) -> None:
        if self.server is None:
            await self.start()
        # start_unix_server already accepts clients. Cancel waits before draining
        # connections: Server.serve_forever can otherwise block shutdown on 3.12+.
        try:
            await self._stopped.wait()
        finally:
            await self.stop()

    async def stop(self) -> None:
        self._stopped.set()
        if self.server is not None:
            server, self.server = self.server, None
            server.close()
            pending = tuple(self._waits)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            await server.wait_closed()
        if self._owns_socket and self.socket_path.exists():
            self.socket_path.unlink()
        self._owns_socket = False


async def send_ipc_command(
    command: str,
    args: dict | None = None,
    *,
    timeout: float | None = None,
    request_id: str | None = None,
    account_names: list[str] | None = None,
    all_accounts: bool = False,
    on_event=None,
    on_progress=None,
) -> dict:
    if on_progress is not None and (command not in DOWNLOADS or not request_id):
        raise ValueError("Progress requires a transfer and a request ID")
    socket_path = config.ipc_socket
    timeout = config.ipc_timeout if timeout is None else timeout
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_unix_connection(path=str(socket_path), limit=FRAME_LIMIT), timeout)
    except FileNotFoundError:
        return {"transport_available": False}
    except (OSError, asyncio.TimeoutError):
        raise HarnessError("IPC_UNAVAILABLE", "Cannot connect to the configured socket.",
                           "Check the daemon and socket ownership.") from None
    try:
        prefix = TOKEN_PREFIX if token_options(command, args or {}) is not None else PREFIX
        if uses_refs(command, args or {}):
            prefix = REF_PREFIX
        if command in {"batch", "mcp_batch"}:
            prefix = BATCH_PREFIX
        if command == "changes":
            prefix = RECHECK_PREFIX if (args or {}).get("recheck") is not None else DELTA_PREFIX
        prefix = _read_prefix(command, args or {}, prefix)
        if command == "agent_write" and (args or {}).get("operation") == "send_rich":
            prefix = RICH_PREFIX
        if command == "agent_write" and (args or {}).get("operation") == "send_media":
            prefix = MEDIA_PREFIX
        if command == "agent_write" and (args or {}).get("operation") == "send_album":
            prefix = ALBUM_PREFIX
        if command == "agent_write" and (args or {}).get("operation") in ("edit_message", "delete_message"):
            prefix = MUTATION_PREFIX
        if command == "agent_write" and (args or {}).get("operation") in ("forward_message", "copy_message"):
            prefix = TRANSFER_PREFIX
        if command == "agent_write" and (args or {}).get("operation") in ("schedule", "reschedule", "cancel_scheduled"):
            prefix = SCHEDULE_PREFIX
        if command == "agent_write" and (args or {}).get("operation") == "manage_topic":
            prefix = TOPICS_PREFIX
        if command == "media_preview":
            motion = any((args or {}).get(k) is not None for k in ("frames", "emoji_id"))
            prefix = FRAMES_PREFIX if motion else PREVIEW_PREFIX
        if command == "wait":
            prefix = EVENTS_PREFIX
        if command == "watch":
            prefix = RESUME_PREFIX if {"consumer", "cursor"}.intersection(args or {}) else WATCH_PREFIX
        if on_progress is not None:
            prefix = PROGRESS_PREFIX
        # A legacy daemon could otherwise preview the parent attachment instead.
        if command == "media_preview" and ((args or {}).get("emojis") or (args or {}).get("emoji_page") is not None):
            prefix = SHEET_PROGRESS if on_progress is not None else SHEET_PREFIX
        if command == "media_preview" and (args or {}).get("layout"):
            prefix = LAYOUT_PROGRESS if on_progress is not None else LAYOUT_PREFIX
        if command in PACK_OPS:
            prefix = PACK_PREFIX
        identity = _identity_request(command, args or {})
        if command == "agent_write" and "expect_version" in (args or {}):
            prefix = GUARD_PREFIX  # legacy writers must never ignore a read precondition
        if identity and prefix not in (AUTO_PREFIX, FOCUS_PREFIX, GUARD_PREFIX, MINIAPP_PREFIX):
            prefix = IDENTITY_PREFIX
        # A pre-sender daemon would ignore the caller's intended account kind.
        sender = command == "agent_write" and account_names and len(account_names) == 1
        if sender or command == "account_add":
            prefix = SENDER_PREFIX
        bot_route = (command in SCOPED and account_names and len(account_names) == 1
                     and account_names[0] in config.accounts
                     and config.account(account_names[0], allow_disabled=True).protocol == "botapi")
        if bot_route or (command == "account_add" and (args or {}).get("protocol") == "botapi"):
            prefix = BOT_PREFIX
        if command in {"agent_login", "local_cli"} or (command == "agent_write" and "_automatic" in (args or {})):
            prefix, sender = DELEGATE_PREFIX, True
        if command == "account_permissions":
            prefix = ADMIN_PREFIX
        wire_name = prefix + command if command in SCOPED or command == "account_add" else command
        streaming = command == "watch" and on_event is not None
        request = {"request_id": request_id, "command": wire_name, "args": args or {},
                   "account_names": account_names, "all_accounts": bool(all_accounts)}
        if command == "account_permissions":
            request["account_binding"] = _admin_binding(config, account_names)
        elif identity or sender or bot_route:
            request["account_binding"] = _account_binding(config, account_names)
        if streaming:
            request["stream"] = True
        frame = _encode(request)
        if len(frame) > FRAME_LIMIT:
            raise _oversize()
        # After write() even a broken connection cannot prove non-delivery.
        try:
            writer.write(frame)
            await asyncio.wait_for(writer.drain(), timeout)
            seconds = (args or {}).get("timeout", 30) if command in {"wait", "watch"} else 0
            extra = seconds if type(seconds) is int and 1 <= seconds <= 300 else 0
            if command in {"agent_login", "account_permissions"}:
                extra = 120
            if command == "agent_write" and (args or {}).get("operation") == "miniapp_run":
                extra = 35
            if command in ("media_preview", "emoji_art", "emoji_save"):
                extra = 30  # allow the bounded transfer and worker to return a typed timeout
            # The final reply includes the receipt. Do not abandon a working
            # transfer just because it takes longer than a metadata request.
            transfer = (command in {"local_cli", "upload", "send_media", "download", "download_album"}
                        or (command == "agent_write" and (args or {}).get("operation") in
                            {"upload", "send_media", "send_album"})
                        or (command == "mcp_read" and (args or {}).get("op") in {"download", "download_album"}))
            deadline = None if (streaming and seconds is None) or (transfer and on_progress is None) else timeout + extra
            if on_progress is not None:
                end = asyncio.get_running_loop().time() + deadline
                previous = frames = 0
            while True:
                if on_progress is not None:
                    deadline = end - asyncio.get_running_loop().time()
                line = await asyncio.wait_for(reader.readline(), deadline)
                response = json.loads(line)
                if on_progress is not None and isinstance(response, dict) and "progress_bytes" in response:
                    count = response["progress_bytes"]
                    frames += 1
                    if (not line.endswith(b"\n") or len(line) > FRAME_LIMIT or frames > PROGRESS_LIMIT
                            or set(response) != {"request_id", "progress_bytes"} or response["request_id"] != request_id
                            or type(count) is not int or not previous < count <= 2**53 - 1):
                        raise ValueError("Invalid IPC progress")
                    previous = count
                    await asyncio.wait_for(on_progress(count), end - asyncio.get_running_loop().time())
                    continue
                if (not line.endswith(b"\n") or len(line) > FRAME_LIMIT or not isinstance(response, dict)
                        or not isinstance(response.get("ok"), bool) or not isinstance(response.get("meta"), dict)
                        or (request_id and response["meta"].get("request_id") != request_id)):
                    raise ValueError("Invalid IPC response")
                if not streaming or response["meta"].get("more") is not True:
                    break
                if not response["ok"] or response["meta"].get("operation") != "watch":
                    raise ValueError("Invalid watch frame")
                response["meta"]["transport"] = "ipc"
                on_event(response)
        except (OSError, asyncio.TimeoutError, ValueError):
            if command in {"wait", "watch"}:
                raise HarnessError("EVENT_STREAM_LOST", "Lost the event connection.",
                                   "Resume with the last processed watch cursor." if (args or {}).get("consumer") else
                                   "Check the daemon and use history or changes for any gap.") from None
            raise unknown_outcome() from None
        if wire_name != command and response["meta"].get("operation") == wire_name:
            raise HarnessError("DAEMON_OUTDATED", "The daemon cannot honor this operation.",
                               "Use a matching daemon version. Do not bypass session ownership.")
        response["meta"]["transport"] = "ipc"
        return response
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except (ConnectionError, BrokenPipeError):
            pass
