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

# A previous daemon understands e.g. "download", but silently ignores max_bytes.
# Use new wire names so it rejects these calls instead of doing unbounded work.
SCOPED = set(OPERATIONS) | {"local_cli", "batch", "mcp_batch", "history", "context", "get_messages", "account_status", "agent_write", "agent_login", "account_permissions", "mcp_read"}
# Do not send agent work to daemons that silently omit the local admission check.
SCOPED.update({"watch", "wait", "me", "resolve", "get_chat", "account_info", "account_photos"})
# One wire registry for both ends. Old daemons must reject features they cannot honor.
WIRE = {key: f"scoped.{key}.v1." for key in (
    "tokens", "refs", "batch", "delta", "inbox", "bundle", "guard", "delegate", "sender", "botapi",
    "miniapp", "search", "links", "permissions", "capabilities", "identity", "auto", "schedule",
    "preview", "progress", "events", "folders", "topics", "saved", "drafts", "polls", "transfer",
    "mutations", "emoji", "album", "media", "rich",
)}
WIRE.update(base="scoped.v4.", admin="scoped.delegation.admin.v1.", focus="scoped.bundle.v2.",
            recheck="scoped.delta.v2.", packs="scoped.packs.v2.", legacy_packs="scoped.packs.v1.",
            watch="scoped.events.v2.", resume="scoped.events.v3.", frames="scoped.preview.v2.",
            sheet="scoped.preview.v3.", layout="scoped.preview.v4.",
            sheet_progress="scoped.progress.v2.", layout_progress="scoped.progress.v3.")
FEATURE = {prefix: key for key, prefix in WIRE.items()}
PACK_OPS = ("emoji_pack", "emoji_art", "emoji_save", "emoji_note")
WRITE_FEATURE = {
    "send_rich": "rich", "send_media": "media", "send_album": "album", "react": "emoji",
    "edit_message": "mutations", "delete_message": "mutations", "manage_topic": "topics",
    "forward_message": "transfer", "copy_message": "transfer", "save_message": "saved",
    "schedule": "schedule", "reschedule": "schedule", "cancel_scheduled": "schedule",
    "manage_folder": "folders", "save_draft": "drafts", "clear_draft": "drafts",
    "send_poll": "polls", "close_poll": "polls",
}
# Highest requirement wins, independent of batch item order.
READ_PRIORITY = ("miniapp", "guard", "focus", "packs", "auto", "capabilities", "folders", "saved",
                 "drafts", "polls", "emoji", "permissions", "links", "search", "bundle", "inbox")
READ_FEATURE = {"capabilities": "capabilities", "folders": "folders", "saved": "saved", "draft": "drafts",
                "poll_results": "polls", "emoji": "emoji", "reactions": "emoji", "resolve": "links",
                "profile": "permissions", "permissions": "permissions", "members": "permissions", "inbox": "inbox"}
IDENTITY_FEATURES = {"auto", "focus", "guard", "miniapp"}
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
    features = set()
    for op, opts in reads:
        if not isinstance(op, str) or not isinstance(opts, dict):
            continue
        features.add(READ_FEATURE.get(op))
        if op == "profile" and opts.get("miniapp") is not None:
            return WIRE["miniapp"]
        if opts.get("with_version"):
            features.add("guard")
        if op == "context" and "focus" in opts:
            features.add("focus")
        if op == "reactions" and opts.get("recall_pack") is not None:
            features.add("packs")
        if opts.get("view") == "auto":
            features.add("auto")
        if opts.get("_safe_profile"):
            features.add("permissions")
        link = opts.get("link") or opts.get("ref")
        if isinstance(link, str) and "?" in link:
            features.add("links")
        if op in SEARCH_OPS and any(opts.get(k) is not None and opts[k] is not False
                                    for k in ("local", "scan_limit", "near", "before", "after", "refs", "explain", "max_tokens", "tokenizer")):
            features.add("search")
        if op == "context" and opts.get("bundle"):
            features.add("bundle")
    return next((WIRE[key] for key in READ_PRIORITY if key in features), default)


def _prefix(command, args, progress, identity):
    if command == "agent_write":
        if "expect_version" in args:
            return WIRE["guard"]
        return WIRE[WRITE_FEATURE.get(args.get("operation"), "emoji" if args.get("custom_emoji") else "base")]
    if command == "media_preview":
        if args.get("layout"):
            return WIRE["layout_progress" if progress else "layout"]
        if args.get("emojis") or args.get("emoji_page") is not None:
            return WIRE["sheet_progress" if progress else "sheet"]
        if not progress:
            motion = any(args.get(k) is not None for k in ("frames", "emoji_id"))
            return WIRE["frames" if motion else "preview"]
    if progress:
        return WIRE["progress"]
    if command in PACK_OPS:
        return WIRE["packs"]
    if command == "wait":
        return WIRE["events"]
    if command == "watch":
        return WIRE["resume" if "consumer" in args or "cursor" in args else "watch"]
    if command in {"batch", "mcp_batch"}:
        default = "batch"
    elif command == "changes":
        default = "recheck" if args.get("recheck") is not None else "delta"
    elif uses_refs(command, args):
        default = "refs"
    else:
        default = "tokens" if token_options(command, args) is not None else "base"
    prefix = _read_prefix(command, args, WIRE[default])
    return WIRE["identity"] if identity and FEATURE[prefix] not in IDENTITY_FEATURES else prefix


def _encode(value):
    return (json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def _oversize():
    return HarnessError("FRAME_TOO_LARGE", "IPC frame exceeds the configured ipc_frame_bytes.",
                        "Check request and result size. Verify writes before retrying.")


def _local_oversize(args, response, rid):
    from .local_cli import WRITES
    if not args.get("batch"):
        if args["operations"][0]["command"].replace("-", "_") in WRITES:
            raise unknown_outcome()
        raise _oversize()
    data = response["data"]
    if not data or not any(item["command"] in WRITES for item in data["results"]):
        raise _oversize()
    # Preserve the outcome of each attempted operation without echoing bodies.
    error = HarnessError("BATCH_RESULT_TRUNCATED", "Local batch ran but its results exceed the IPC frame.",
                         "Check item_ok in input order and verify writes. Do not replay the batch.")
    summary = error_envelope(error, request_id=rid, operation="batch")
    summary["data"] = dict(requested=data["requested"], executed=data["executed"], completed=data["completed"],
                           item_ok=[item["response"]["ok"] for item in data["results"]])
    frame = _encode(summary)
    if len(frame) > config.ipc_frame_bytes:
        raise unknown_outcome()
    return frame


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
        try:
            params = inspect.signature(handler).parameters
            extra = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
        except (TypeError, ValueError):
            params, extra = {}, True
        self._account_names = extra or "account_names" in params
        self._all_accounts = extra or "all_accounts" in params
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
        self.server = await asyncio.start_unix_server(self._handle, path=str(self.socket_path), limit=config.ipc_frame_bytes)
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
            if len(line) > config.ipc_frame_bytes:
                raise _oversize()
            parsed = json.loads(line)
            if not isinstance(parsed, dict) or not line.endswith(b"\n"):
                raise ValueError("Malformed IPC request")
            request = parsed
            wire = request.get("command", "")
            prefix, _, suffix = wire.rpartition(".")
            feature = FEATURE.get(prefix + ".")
            if feature:
                request["command"] = suffix
            elif wire.startswith("scoped."):
                raise HarnessError("DAEMON_OUTDATED", "Unknown IPC version.", "Use a matching daemon version.")
            handler_kwargs = {"request_id": request.get("request_id")}
            if self._account_names:
                handler_kwargs["account_names"] = request.get("account_names") or None
            if self._all_accounts:
                handler_kwargs["all_accounts"] = bool(request.get("all_accounts", False))
            command = request.get("command", "")
            args = request.get("args") or {}
            if command == "account_permissions":
                if (feature != "admin" or request.get("all_accounts") or
                        request.get("account_binding") != _admin_binding(self.client.config, request.get("account_names"))):
                    raise _mapping_error()
            if command in {"agent_login", "local_cli"} or (command == "agent_write" and "_automatic" in args):
                if feature != "delegate":
                    raise _mapping_error()
            names = request.get("account_names")
            sender = command == "agent_write" and names and len(names) == 1
            if sender and feature not in {"sender", "botapi", "delegate"}:
                raise _mapping_error()
            identity = _identity_request(command, args)
            if feature == "identity" and not identity:
                raise _mapping_error()
            bound = feature in {"botapi", "delegate"} and command != "account_add"
            if bound or sender or (identity and feature in IDENTITY_FEATURES | {"identity"}):
                if request.get("all_accounts") or request.get("account_binding") != _account_binding(self.client.config, names):
                    raise _mapping_error()
            with_progress = feature in {"progress", "sheet_progress", "layout_progress"}
            if with_progress and (command not in DOWNLOADS or not request.get("request_id")):
                raise ValueError("Invalid progress request")
            if command in DOWNLOADS or command in MCP_READS or command == "emoji_art":
                if self._stopped.is_set():
                    return None
                if command == "watch" and request.get("stream") is True:
                    async def emit(event):
                        frame = _encode(event)
                        if len(frame) > config.ipc_frame_bytes:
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
            if len(frame) > config.ipc_frame_bytes:
                if command == "local_cli":
                    return _local_oversize(args, response, request.get("request_id"))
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
            asyncio.open_unix_connection(path=str(socket_path), limit=config.ipc_frame_bytes), timeout)
    except FileNotFoundError:
        return {"transport_available": False}
    except (OSError, asyncio.TimeoutError):
        raise HarnessError("IPC_UNAVAILABLE", "Cannot connect to the configured socket.",
                           "Check the daemon and socket ownership.") from None
    try:
        args = args or {}
        identity = _identity_request(command, args)
        single = account_names and len(account_names) == 1
        sender = command == "agent_write" and single
        bot_route = (command in SCOPED and single and account_names[0] in config.accounts
                     and config.account(account_names[0], allow_disabled=True).protocol == "botapi")
        if command == "account_permissions":
            prefix = WIRE["admin"]
        elif command in {"agent_login", "local_cli"} or (command == "agent_write" and "_automatic" in args):
            prefix, sender = WIRE["delegate"], True
        elif bot_route or (command == "account_add" and args.get("protocol") == "botapi"):
            prefix = WIRE["botapi"]
        elif sender or command == "account_add":
            prefix = WIRE["sender"]
        else:
            prefix = _prefix(command, args, on_progress is not None, identity)
        wire_name = prefix + command if command in SCOPED or command == "account_add" else command
        streaming = command == "watch" and on_event is not None
        request = {"request_id": request_id, "command": wire_name, "args": args,
                   "account_names": account_names, "all_accounts": bool(all_accounts)}
        if command == "account_permissions":
            request["account_binding"] = _admin_binding(config, account_names)
        elif identity or sender or bot_route:
            request["account_binding"] = _account_binding(config, account_names)
        if streaming:
            request["stream"] = True
        frame = _encode(request)
        if len(frame) > config.ipc_frame_bytes:
            raise _oversize()
        # After write() even a broken connection cannot prove non-delivery.
        try:
            writer.write(frame)
            await asyncio.wait_for(writer.drain(), timeout)
            seconds = args.get("timeout", 30) if command in {"wait", "watch"} else 0
            extra = seconds if type(seconds) is int and 1 <= seconds <= 300 else 0
            if command in {"agent_login", "account_permissions"}:
                extra = 120
            if command == "agent_write" and args.get("operation") == "miniapp_run":
                extra = 35
            if command in ("media_preview", "emoji_art", "emoji_save"):
                extra = 30  # allow the bounded transfer and worker to return a typed timeout
            # The final reply includes the receipt. Do not abandon a working
            # transfer just because it takes longer than a metadata request.
            files = {"upload", "send_media", "download", "download_album"}
            local_transfer = command == "local_cli" and any(
                isinstance(item, dict) and str(item.get("command")).replace("-", "_") in files
                for item in args.get("operations", []))
            transfer = (command in files or local_transfer
                        or (command == "agent_write" and args.get("operation") in
                            {"upload", "send_media", "send_album"})
                        or (command == "mcp_read" and args.get("op") in {"download", "download_album"}))
            # Progress is optional and can be coalesced. Bound the callback,
            # not the whole transfer or the gap after the last progress frame.
            deadline = None if (streaming and seconds is None) or transfer else timeout + extra
            previous = frames = 0
            while True:
                line = await asyncio.wait_for(reader.readline(), deadline)
                response = json.loads(line)
                if on_progress is not None and isinstance(response, dict) and "progress_bytes" in response:
                    count = response["progress_bytes"]
                    frames += 1
                    if (not line.endswith(b"\n") or len(line) > config.ipc_frame_bytes or frames > PROGRESS_LIMIT
                            or set(response) != {"request_id", "progress_bytes"} or response["request_id"] != request_id
                            or type(count) is not int or not previous < count <= 2**53 - 1):
                        raise ValueError("Invalid IPC progress")
                    previous = count
                    await asyncio.wait_for(on_progress(count), timeout)
                    continue
                if (not line.endswith(b"\n") or len(line) > config.ipc_frame_bytes or not isinstance(response, dict)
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
                                   "Resume with the last processed watch cursor." if args.get("consumer") else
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
