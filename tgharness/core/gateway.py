import ast
import asyncio
import base64
import importlib
import inspect
import json
import time
import uuid
from datetime import datetime
from typing import Any

from .config import config
from .errors import public_error
from .serialization import to_jsonable

DOCS_BASE = "https://telegramplayground.github.io/pyrogram/"


def envelope(data: Any = None, *, request_id: str | None = None, meta: dict | None = None) -> dict:
    return {
        "ok": True,
        "data": to_jsonable(data),
        "error": None,
        "meta": {"request_id": request_id or str(uuid.uuid4()), **(meta or {})},
    }


def error_envelope(exc: Exception, *, request_id: str | None = None, operation: str | None = None) -> dict:
    return {
        "ok": False,
        "data": None,
        "error": public_error(exc, operation),
        "meta": {
            "request_id": request_id or str(uuid.uuid4()),
            **({"operation": operation} if operation else {}),
        },
    }


def _resolve_attr(root: Any, dotted: str) -> Any:
    current = root
    for part in dotted.split("."):
        if not part or part.startswith("_"):
            raise ValueError(f"Invalid symbol path: {dotted}")
        current = getattr(current, part)
    return current


def _resolve_pyrogram(namespace: str, dotted: str) -> Any:
    module = importlib.import_module(f"pyrogram.{namespace}")
    return _resolve_attr(module, dotted)


def decode_value(value: Any) -> Any:
    if isinstance(value, list):
        return [decode_value(item) for item in value]
    if not isinstance(value, dict):
        return value

    if set(value) == {"$datetime"}:
        return datetime.fromisoformat(str(value["$datetime"]).replace("Z", "+00:00"))
    if set(value) == {"$bytes_base64"}:
        return base64.b64decode(value["$bytes_base64"])
    if set(value) == {"$tuple"}:
        return tuple(decode_value(item) for item in value["$tuple"])
    if "$enum" in value:
        enum_cls, member = str(value["$enum"]).rsplit(".", 1)
        return getattr(_resolve_pyrogram("enums", enum_cls), member)
    if "$type" in value:
        cls = _resolve_pyrogram("types", str(value["$type"]))
        kwargs = decode_value(value.get("kwargs", {}))
        return cls(**kwargs)
    if "$raw_type" in value:
        cls = _resolve_pyrogram("raw.types", str(value["$raw_type"]))
        kwargs = decode_value(value.get("kwargs", {}))
        return cls(**kwargs)
    if "$raw_function" in value:
        cls = _resolve_pyrogram("raw.functions", str(value["$raw_function"]))
        kwargs = decode_value(value.get("kwargs", {}))
        return cls(**kwargs)
    return {key: decode_value(item) for key, item in value.items()}


async def collect_result(result: Any, limit: int | None = None) -> tuple[Any, dict]:
    if inspect.isawaitable(result):
        result = await result

    if hasattr(result, "__aiter__"):
        cap = config.collect_limit if limit is None else limit
        items = []
        truncated = False
        async for item in result:
            if cap >= 0 and len(items) >= cap:
                truncated = True
                break
            items.append(item)
        return items, {"collected": len(items), "truncated": truncated, "collect_limit": cap}

    if inspect.isgenerator(result):
        cap = config.collect_limit if limit is None else limit
        items = []
        truncated = False
        for item in result:
            if cap >= 0 and len(items) >= cap:
                truncated = True
                break
            items.append(item)
        return items, {"collected": len(items), "truncated": truncated, "collect_limit": cap}

    return result, {}


def list_client_methods(app: Any, query: str | None = None) -> list[dict]:
    items = []
    needle = query.lower() if query else None
    for name in dir(app):
        if name.startswith("_"):
            continue
        value = getattr(app, name, None)
        if not callable(value):
            continue
        if needle and needle not in name.lower():
            continue
        try:
            signature = str(inspect.signature(value))
        except (TypeError, ValueError):
            signature = None
        doc = inspect.getdoc(value) or ""
        items.append({
            "name": name,
            "signature": signature,
            "summary": doc.splitlines()[0] if doc else None,
            "docs": f"{DOCS_BASE}api/methods/{name}.html",
        })
    return items


def describe_client_method(app: Any, name: str) -> dict:
    if not name or name.startswith("_"):
        raise ValueError("Only public Client methods can be described")
    method = getattr(app, name, None)
    if not callable(method):
        raise AttributeError(f"PyroTGFork Client has no callable method: {name}")
    try:
        signature = str(inspect.signature(method))
    except (TypeError, ValueError):
        signature = None
    return {
        "name": name,
        "signature": signature,
        "docstring": inspect.getdoc(method),
        "docs": f"{DOCS_BASE}api/methods/{name}.html",
    }


async def call_client_method(app: Any, method_name: str, params: dict | None = None, collect_limit: int | None = None) -> tuple[Any, dict]:
    if not method_name or method_name.startswith("_"):
        raise ValueError("Only public PyroTGFork Client methods may be called")
    method = getattr(app, method_name, None)
    if not callable(method):
        raise AttributeError(f"PyroTGFork Client has no callable method: {method_name}")
    decoded = decode_value(params or {})
    if not isinstance(decoded, dict):
        raise TypeError("params must decode to a JSON object")
    result = method(**decoded)
    return await collect_result(result, collect_limit)


async def invoke_raw(app: Any, function: str, params: dict | None = None, *, retries: int = 0, timeout: float | None = None, sleep_threshold: float | None = None) -> Any:
    query_cls = _resolve_pyrogram("raw.functions", function)
    decoded = decode_value(params or {})
    if not isinstance(decoded, dict):
        raise TypeError("raw params must decode to a JSON object")
    query = query_cls(**decoded)
    kwargs: dict[str, Any] = {"retries": retries}
    if timeout is not None:
        kwargs["timeout"] = timeout
    if sleep_threshold is not None:
        kwargs["sleep_threshold"] = sleep_threshold
    return await app.invoke(query, **kwargs)


async def execute_python(app: Any, code: str) -> Any:
    pyrogram = importlib.import_module("pyrogram")
    scope = {
        "app": app,
        "pyrogram": pyrogram,
        "types": importlib.import_module("pyrogram.types"),
        "enums": importlib.import_module("pyrogram.enums"),
        "filters": importlib.import_module("pyrogram.filters"),
        "handlers": importlib.import_module("pyrogram.handlers"),
        "raw": importlib.import_module("pyrogram.raw"),
        "asyncio": asyncio,
        "json": json,
    }
    stripped = code.strip()
    if not stripped:
        return None
    lines = stripped.splitlines()
    tree = ast.parse(stripped, mode="exec")
    if len(tree.body) == 1 and isinstance(tree.body[0], ast.Expr):
        expression = ast.get_source_segment(stripped, tree.body[0].value) or ast.unparse(tree.body[0].value)
        body = f"    return {expression}"
    else:
        body = "\n".join(f"    {line}" for line in lines)
    exec(f"async def __tgharness_exec():\n{body}", scope)
    return await scope["__tgharness_exec"]()


async def dispatch(app: Any, command: str, args: dict | None = None, *, request_id: str | None = None,
                   account: str | None = None) -> dict:
    args = args or {}
    started = time.monotonic()
    try:
        if command == "methods":
            data = list_client_methods(app, args.get("query"))
            meta = {"count": len(data)}
        elif command == "describe":
            data = describe_client_method(app, args["method"])
            meta = {}
        elif command == "call":
            data, meta = await call_client_method(app, args["method"], args.get("params"), args.get("collect_limit"))
        elif command == "raw":
            data = await invoke_raw(
                app,
                args["function"],
                args.get("params"),
                retries=int(args.get("retries", 0)),
                timeout=args.get("timeout"),
                sleep_threshold=args.get("sleep_threshold"),
            )
            meta = {"raw": True}
        elif command == "python":
            data = await execute_python(app, args["code"])
            meta = {"unsafe_python": True}
        else:
            data, meta = await dispatch_convenience(app, command, args, account=account)
        meta["operation"] = command
        meta["duration_ms"] = round((time.monotonic() - started) * 1000, 3)
        return envelope(data, request_id=request_id, meta=meta)
    except Exception as exc:
        result = error_envelope(exc, request_id=request_id, operation=command)
        result["meta"]["duration_ms"] = round((time.monotonic() - started) * 1000, 3)
        return result


async def dispatch_convenience(app: Any, command: str, args: dict, *, account: str | None = None) -> tuple[Any, dict]:
    if command in {"me", "get_chat"} and args.get("_safe_profile"):
        from ..operations.permissions import _chat, profile_fields
        obj = await app.get_me() if command == "me" else await _chat(app, args["chat_id"])
        return dict(profile_fields(obj), id=obj.id), {}  # Legacy numeric ID, safe projection.
    if command == "me":
        return await app.get_me(), {}
    from .operations import OPERATIONS
    if command in OPERATIONS:
        return await OPERATIONS[command].handler(app, command, args, account)
    if command == "mcp_read":
        from .mcp_scope import scoped_read
        return await scoped_read(app, args, account)
    if command == "context":
        from ..operations.context import message_context
        return await message_context(app, **args)
    if command == "resolve":
        from ..operations.context import resolve
        target, _ = await resolve(app, args["link"])
        return target, {}
    if command == "history":
        from .history import history_page
        return await history_page(app, args, account)
    if command == "get_messages":
        params = {"message_ids": args["message_ids"], "replies": args.get("replies", 1)}
        target = args.get("chat_id")
        if target is None:
            return await app.get_messages(**params), {}
        if isinstance(target, str):
            from ..operations.folders import resolved_id
            target = await resolved_id(app, await app.resolve_peer(target))
        result = await app.get_messages(chat_id=target, **params)
        # Non-channel GetMessages carries IDs only, not the requested peer.
        for row in result if isinstance(result, list) else [result]:
            if row is None or getattr(row, "empty", False):
                continue
            if getattr(getattr(row, "chat", None), "id", None) != target:
                from .errors import HarnessError
                raise HarnessError("TARGET_MISMATCH", "Message does not match the requested chat.",
                                   "Check the chat and message IDs.")
        return result, {}
    if command in {"send", "upload", "send_media"}:
        from pyrogram import types
        reply = args.get("reply_to_message_id")
        options = dict(chat_id=args["chat_id"], message_thread_id=args.get("topic"),
                       reply_parameters=types.ReplyParameters(message_id=reply) if reply else None,
                       disable_notification=args.get("disable_notification", False))
        from ..operations.send_media import send_once
        if command == "send":
            return await send_once(app, "message", dict(options, text=args["text"])), {}
        kind = "document" if command == "upload" else args["media_type"]
        if kind not in {"photo", "audio", "document", "video", "animation", "voice", "video_note", "sticker"}:
            raise ValueError("Unsupported media type")
        options[kind] = args["file"]
        if args.get("caption") is not None and kind != "sticker":
            options["caption"] = args["caption"]
        return await send_once(app, kind, options), {}
    if command in {"edit", "delete", "forward"}:
        from ..operations.send_media import operator_once
    if command == "edit":
        return await operator_once(app, "edit_message_text", args["chat_id"], args["message_id"], args["text"]), {}
    if command == "delete":
        target = args["chat_id"]
        if not args.get("revoke", True):
            # The fork silently ignores revoke=False for channels and scheduled sends.
            from pyrogram.raw import types as r
            from .errors import HarnessError
            peer = await app.resolve_peer(target)
            if args.get("is_scheduled") or not isinstance(peer, (r.InputPeerUser, r.InputPeerChat, r.InputPeerSelf)):
                raise HarnessError("UNSUPPORTED_SCOPE", "Cannot guarantee a local-only deletion.",
                                   "Stop. Do not widen the deletion scope.")
            # Pin the resolved peer rather than resolving a mutable alias twice.
            if isinstance(peer, r.InputPeerChat):
                target = -peer.chat_id
            else:
                target = peer.user_id if isinstance(peer, r.InputPeerUser) else "me"
        count = await operator_once(
            app, "delete_messages", target,
            args["message_ids"],
            revoke=args.get("revoke", True),
            is_scheduled=args.get("is_scheduled", False),
        )
        return {"affected": count}, {}
    if command == "forward":
        return await operator_once(
            app, "forward_messages", args["chat_id"],
            args["from_chat_id"],
            args["message_ids"],
            disable_notification=args.get("disable_notification", False),
        ), {}
    if command == "copy":
        return await app.copy_message(
            args["chat_id"],
            args["from_chat_id"],
            args["message_id"],
        ), {}
    if command == "get_chat":
        return await app.get_chat(args["chat_id"]), {}
    if command == "join":
        return await app.join_chat(args["chat_id"]), {}
    if command == "leave":
        return await app.leave_chat(args["chat_id"], delete=args.get("delete", False)), {}
    raise ValueError(f"Unknown harness command: {command}")
