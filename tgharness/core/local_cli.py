"""Compatibility for an explicitly trusted MTProto operator, never MCP or --agent."""
from pathlib import Path

from . import policy
from .config import Config
from .errors import HarnessError
from .gateway import envelope


WRITES = {"send", "send_media", "upload", "delete", "forward", "copy", "join", "leave", "edit", "call", "raw", "python"}
COMMANDS = WRITES | {"me", "get_chat", "history", "get_messages", "dialogs", "search",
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


class _VerifiedRead:
    """Only a single trusted read may borrow the checked session identity."""
    def __init__(self, app, user):
        self.app, self.user = app, user

    def __getattr__(self, name):
        return getattr(self.app, name)

    async def get_me(self):
        return self.user


class _LocalRequest:
    """Reuse sender verification only for consecutive reads on the same connection."""
    def __init__(self, pool, name):
        self.pool = pool
        self.route = pool.config.account(name)
        self.app = self.session = self.epoch = None
        self.stamp = None

    def require(self, *, fresh=False):
        if fresh:
            self.stamp = None
        current = policy.require_delegation(self.pool.config, self.route.name, local=True, snapshot=self)
        if current != self.route:
            raise HarnessError("SESSION_CHANGED", "Account changed during local request.",
                               "Stop. Check the selected account and restart the daemon.")

    def current_config(self, path):
        # Replacement changes the inode; even a same-size edit with restored mtime
        # changes ctime. Never reuse this snapshot across requests or for writes.
        info = path.stat()
        stamp = (path, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        if self.stamp != stamp:
            self.config = Config(path)
            self.stamp = stamp
        else:
            # Environment overrides and resolved directories can still change.
            self.config._read_values()
        return self.config

    async def verify(self, app, command, writing):
        session = getattr(app, "session", app)
        epoch = getattr(self.pool, "session_epoch", None)
        stable = (not writing and not self.route.in_memory and session is not None
                  and not getattr(self.pool, "mutable_calls", 0))
        if stable and command != "me" and app is self.app and session is self.session and epoch is self.epoch:
            return self.user
        # Invalidate before the await: failed checks and arbitrary operator calls
        # must not leave a usable binding under --continue-on-error.
        self.app = None
        user = await app.get_me()
        self.route.verify_sender(getattr(user, "id", None), getattr(user, "is_bot", None))
        if session is not getattr(app, "session", app):
            raise HarnessError("SESSION_CHANGED", "Session changed during sender verification.",
                               "Stop. Check the selected session and restart the daemon.")
        if stable:
            self.app, self.session, self.epoch = app, session, epoch
            self.user = user
        return user


async def run(pool, name, args, rid, perform):
    batch, stop = args.get("batch"), args.get("stop_on_error")
    if type(batch) is not bool or type(stop) is not bool:
        raise policy.invalid()
    ops = validate(args.get("operations"), pool.config.max_batch_operations if batch else 1)
    local = _LocalRequest(pool, name)
    results = []
    for index, (op, params) in enumerate(ops):
        local.require()
        result = await perform(pool, name, op, params, request_id=rid, local=local)
        if not batch:
            return result
        results.append(dict(index=index, command=op, response=result))
        if not result["ok"] and (stop or result["error"]["type"] in {"FloodWait", "FloodPremiumWait"}):
            break
    completed = len(results) == len(ops) and all(item["response"]["ok"] for item in results)
    data = dict(requested=len(ops), executed=len(results), completed=completed, results=results)
    out = envelope(data, request_id=rid, meta=dict(operation="batch", batch=True, account=name))
    if not completed:
        failure = HarnessError("BATCH_FAILED", "One or more local operations failed.",
                               "Inspect the individual results. Do not replay the batch.")
        out.update(ok=False, error=failure.payload())
    return out
