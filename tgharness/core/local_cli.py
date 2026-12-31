"""Compatibility for an explicitly trusted MTProto operator, never MCP or --agent."""
from pathlib import Path

from . import policy
from .gateway import envelope


COMMANDS = {"me", "get_chat", "history", "get_messages", "send", "send_media", "upload", "delete",
            "forward", "copy", "join", "leave", "edit", "call", "raw", "python", "dialogs", "search",
            "download", "download_album", "media_info", "album", "context", "resolve", "inspect"}


def prepare(command, args, cap):
    batch = command == "batch"
    items = args["operations"] if batch else [{"command": command, "args": args}]
    operations = validate(items, cap if batch else 1)
    # IPC runs with the daemon's cwd. Resolve local paths at the caller instead.
    for op, params in operations:
        if op in {"upload", "send_media"}:
            source = params.get("file")
            if not isinstance(source, str) or not source:
                raise policy.invalid()
            if not source.startswith(("http://", "https://")):
                path = Path(source).expanduser()
                if op == "upload" or path.is_file():
                    if not path.is_file():
                        raise policy.invalid()
                    params["file"] = str(path.absolute())
    return dict(batch=batch, operations=items, stop_on_error=args.get("stop_on_error", True))


def validate(items, cap):
    if not isinstance(items, list) or not 1 <= len(items) <= cap:
        raise policy.invalid()
    operations = []
    for item in items:
        if (not isinstance(item, dict) or set(item) - {"command", "args"}
                or not isinstance(item.get("command"), str)):
            raise policy.invalid()
        op = item["command"].replace("-", "_")
        params = item.get("args", {})
        if (op not in COMMANDS or not isinstance(params, dict)
                or any(k.startswith("_") or k in {"account", "accounts", "all_accounts"} for k in params)):
            raise policy.invalid()
        operations.append((op, params))
    return operations


async def run(pool, name, args, rid, perform):
    batch, stop = args.get("batch"), args.get("stop_on_error")
    if type(batch) is not bool or type(stop) is not bool:
        raise policy.invalid()
    ops = validate(args.get("operations"), pool.config.max_batch_operations if batch else 1)
    results = []
    for index, (op, params) in enumerate(ops):
        policy.require_delegation(pool.config, name, local=True)
        result = await perform(pool, name, op, params, request_id=rid, trusted_local=True)
        if not batch:
            return result
        results.append(dict(index=index, command=op, response=result))
        if not result["ok"] and (stop or result["error"]["type"] in {"FloodWait", "FloodPremiumWait"}):
            break
    completed = len(results) == len(ops) and all(item["response"]["ok"] for item in results)
    data = dict(requested=len(ops), executed=len(results), completed=completed, results=results)
    return envelope(data, request_id=rid, meta=dict(operation="batch", batch=True, account=name))
