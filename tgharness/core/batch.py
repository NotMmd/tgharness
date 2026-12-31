"""Bounded single-account read fan-out. Only the children acquire rate leases."""
import asyncio
import json
import re
import threading
import time
from functools import lru_cache

from .config import config
from .errors import HarnessError, public_error
from .gateway import envelope, error_envelope
from .mcp_scope import READS, check_chat, denied
from .refs import ADDRESS_OPS
from .views import VIEWS

MAX_INPUT = 65536
ID = r"[A-Za-z0-9_-]{1,32}"


def request_schema(ops=READS):
    return {"type": "array", "minItems": 1, "maxItems": config.batch_items,
            "description": "Ordered independent reads. Check each ok/error; never replay successful items.",
            "items": {"type": "object", "required": ["id", "op"], "additionalProperties": False,
                      "properties": {
                          "id": {"type": "string", "pattern": f"^{ID}$", "description": "Unique within this batch."},
                          "op": {"type": "string", "description": "Enabled reads: " + ", ".join(ops)},
                          "args": {"type": "object", "description": "Read fields only, e.g. {\"chat_id\":\"123\",\"limit\":3}. Omit account, limits overrides, max_tokens and short_refs."},
                          "max_bytes": {"type": "integer", "minimum": 1024, "maximum": config.batch_item_bytes, "default": min(32768, config.batch_item_bytes)},
                          "timeout_ms": {"type": "integer", "minimum": 50, "maximum": 30000, "default": 10000}}}}


def invalid():
    return HarnessError("INVALID_ARGUMENT", "Invalid batch or read arguments.",
                        "Check examples batch. Use distinct item IDs and one account outside requests.")


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def parse(raw):
    if len(raw) > MAX_INPUT:
        raise ValueError
    body = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    if not isinstance(body, dict) or set(body) != {"requests"}:
        raise ValueError
    validate(body["requests"])
    return body["requests"]


def size(value):
    return len(json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode())


def validate(rows):
    if not isinstance(rows, list) or not 1 <= len(rows) <= config.batch_items or size(rows) > MAX_INPUT:
        raise invalid()
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not re.fullmatch(ID, row["id"]):
            raise invalid()
        if row["id"] in seen:
            raise invalid()
        seen.add(row["id"])


@lru_cache(maxsize=1)
def contracts():
    # Derive the accepted fields from the existing read commands, without loading the MCP SDK.
    from ..cli import build_parser
    from .discovery import schema
    root = build_parser()
    result = {}
    for op in READS:
        name = {"identity": "me", "messages": "get-messages", "chat": "get-chat"}.get(op, op.replace("_", "-"))
        spec = schema(root, name)["input_schema"]
        fields = spec["properties"]
        for key in ("recall_pack", "account", "no_rate_limit", "max_bytes", "max_tokens", "tokenizer", "replies"):
            fields.pop(key, None)
        if op == "messages":
            fields["view"] = {"type": "string", "enum": list(VIEWS)}
        if op in ADDRESS_OPS:
            fields["ref"] = {"type": "string", "maxLength": 160}
        result[op] = fields, set(spec["required"]) - {"account"}  # inherited from the enclosing batch
    return result


def prepare(row, allowed, enabled, *, cli):
    op = row.get("op")
    if op not in READS or op not in enabled:
        raise denied()
    if row.keys() - {"id", "op", "args", "max_bytes", "timeout_ms"}:
        raise invalid()
    fields, required = contracts()[op]
    args = row.get("args", {})
    if not isinstance(args, dict) or not args.keys() <= fields.keys():
        raise invalid()
    args = dict(args)
    if "ref" in args:
        if "chat_id" in args or "message_id" in args:
            raise invalid()
    elif not required <= args.keys() or (op in ADDRESS_OPS and "message_id" not in args):
        raise invalid()
    if op == "messages" and "chat_id" not in args:
        raise invalid()
    for key, value in args.items():
        prop = fields[key]
        if key == "message_ids":
            if (not isinstance(value, list) or not 1 <= len(value) <= 20 or
                    not all(type(n) is int and 0 < n < 2**31 for n in value) or len(set(value)) != len(value)):
                raise invalid()
        elif prop["type"] == "integer":
            top = 100 if key == "limit" else prop.get("maximum", 2147483647)
            if type(value) is not int or not prop.get("minimum", 0) <= value <= top:
                raise invalid()
        elif prop["type"] == "boolean":
            if type(value) is not bool:
                raise invalid()
        elif not isinstance(value, str) or not prop.get("minLength", 0) <= len(value) <= prop.get("maxLength", 512):
            raise invalid()
        if "enum" in prop and value not in prop["enum"]:
            raise invalid()
    if "chat_id" in args:
        chat = args["chat_id"]
        if re.fullmatch(r"-?[1-9][0-9]{0,18}", chat):
            check_chat(chat, allowed)
            args["chat_id"] = int(chat)
        elif not cli or not re.fullmatch(r"@[A-Za-z0-9_]{1,32}", chat):
            raise invalid()
    if op == "saved" and "self" not in allowed:
        raise denied()
    if op in ("search_global", "folders") and "*" not in allowed:
        raise denied()
    if "view" in fields:
        args.setdefault("view", "brief")
    if "limit" in fields:
        args.setdefault("limit", 10)
    if op == "history":
        args["is_scheduled"] = args.pop("scheduled", False)
        args["max_bytes"] = row.get("max_bytes", min(32768, config.batch_item_bytes))
    if op == "search" and re.fullmatch(r"-?[0-9]+", args.get("from_user", "")):
        args["from_user"] = int(args["from_user"])
    return {"op": op, "inputs": args, "allowed": allowed}


class SharedClient:
    """One connection attempt, including failures. No shared message results."""
    def __init__(self):
        self.charged = threading.Event()
        self.task = None

    async def get(self, pool, account):
        if self.task is None:
            self.task = asyncio.create_task(pool.get(account))
        return await asyncio.shield(self.task)

    async def finish(self):
        if self.task is not None:
            if not self.task.done():
                self.task.cancel()
            # A disconnect can race the last item's timeout while startup is
            # already unwinding. Don't cancel the client's disconnect midway.
            drain = asyncio.gather(self.task, return_exceptions=True)
            try:
                await asyncio.shield(drain)
            except asyncio.CancelledError:
                await drain
                raise


async def run(pool, account, command, args, rid, perform):
    cli = command == "batch"
    if set(args) != ({"requests"} if cli else {"requests", "allowed", "enabled"}):
        raise invalid()
    rows = args["requests"]
    validate(rows)
    allowed, enabled = (["*", "self"], READS) if cli else (args["allowed"], args["enabled"])
    if not allowed or not isinstance(allowed, list) or not isinstance(enabled, (list, tuple)):
        raise denied()
    connection = SharedClient()
    # Leave room for JSON encoding and transport; the IPC client times out on the whole frame.
    deadline = time.monotonic() + max(0, pool.config.ipc_timeout * 0.9) if pool.persistent else None

    async def one(row):
        start = time.monotonic()
        key = row["id"]
        op = row.get("op") if row.get("op") in READS else "batch"
        try:
            cap = row.get("max_bytes", min(32768, config.batch_item_bytes))
            millis = row.get("timeout_ms", 10000)
            if (type(cap) is not int or not 1024 <= cap <= config.batch_item_bytes or
                    type(millis) is not int or not 50 <= millis <= 30000):
                raise invalid()
            request = prepare(row, allowed, enabled, cli=cli)
            remaining = millis / 1000 - (time.monotonic() - start)
            if deadline is not None:
                remaining = min(remaining, deadline - time.monotonic())
            # Run the owned read, not a shielded shared task. A timeout must
            # release its lease and cannot cancel an unrelated single read.
            child = await asyncio.wait_for(perform(pool, account, "mcp_read", request,
                                                   request_id=key, connection=connection), remaining)
        except asyncio.TimeoutError:
            exc = HarnessError("READ_TIMEOUT", "Read deadline exceeded.",
                               "Check the deadline for this item. Do not replay the batch.", retryable=True)
            child = error_envelope(exc, request_id=key, operation=op)
        except Exception as exc:
            child = error_envelope(exc, request_id=key, operation=op)
        meta = child["meta"]
        for field in ("request_id", "account", "operation"):
            meta.pop(field, None)
        meta["duration_ms"] = round((time.monotonic() - start) * 1000, 3)
        result = {"id": key, "op": op, **child}
        if not child["ok"]:
            return result
        try:
            length = size(result)
        except (ValueError, TypeError, RecursionError):
            exc = HarnessError("INVALID_RESPONSE", "Cannot encode this read.", "Inspect the source separately.")
        else:
            if length <= cap:
                return result
            exc = HarnessError("ITEM_TOO_LARGE", "Read result exceeds its byte budget.",
                               "Review this item's max_bytes or select fewer fields where supported.")
        error = public_error(exc, op)
        safe_meta = {"duration_ms": meta["duration_ms"]}
        delay = meta.get("telegram_wait_seconds")
        if type(delay) is int and delay > 0:
            safe_meta["telegram_wait_seconds"] = delay
            error.update(retry_after=delay, suggested_action={"op": "wait", "retry_after": delay})
        result.update(ok=False, data=None, error=error, meta=safe_meta)
        return result

    try:
        # A cancelled gather normally returns as soon as the first child exits.
        # Drain every lease before finishing the shared connection attempt.
        results = await asyncio.gather(*(one(row) for row in rows), return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result
    finally:
        await connection.finish()
    failures = sum(not item["ok"] for item in results)
    partial = bool(failures or any(item["meta"].get("partial") for item in results))
    meta = dict(operation="batch", account=account, partial=partial,
                success_count=len(rows) - failures, failure_count=failures)
    reply = envelope(request_id=rid, meta=meta)
    reply["data"] = results
    if failures == len(rows):
        failure = HarnessError("BATCH_FAILED", "All reads failed.", "Inspect each error. Do not replay the batch.")
        reply.update(ok=False, error=public_error(failure, "batch"))
    return reply
