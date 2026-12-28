"""Portable checkpoints are positions, never proof of access."""
import hashlib
import json
import os
import re
import secrets
import tempfile
import time

from .errors import HarnessError


CONSUMER = r"[A-Za-z0-9_-]{1,48}"


def digest(*parts):
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()[:32]


def cursor(scope, low, high):
    return f"d1.{low}.{high}.{digest(scope, low, high)}"


def position(scope, value):
    match = re.fullmatch(r"d1\.([0-9]{1,10})\.([0-9]{1,10})\.[0-9a-f]{32}", value)
    if match:
        low, high = map(int, match.groups())
        if low <= high < 2**31 and value == cursor(scope, low, high):
            return low, high
    raise HarnessError("INVALID_CURSOR", "Cursor does not match this stream.",
                       "Keep the account, chat, consumer, topic and filter unchanged.")


CAPACITY = 256
TTL = 30 * 86400


def _replace(file, records):
    tmp = tempfile.NamedTemporaryFile(dir=file.parent, delete=False)
    try:
        with tmp:
            tmp.write(json.dumps(records, separators=(",", ":")).encode())
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, file)
        fd = os.open(file.parent, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        if os.path.exists(tmp.name):
            os.unlink(tmp.name)


def _update(records, scope, op, now, key, page, expected):
    old = records.get(scope) or {}
    pending = old.get("pending")
    if op == "get":
        return old or None
    if op == "status":
        return old, len(records)
    if op == "forget":
        if not key or key != old.get("version"):
            raise HarnessError("CHECKPOINT_CONFLICT", "Checkpoint changed.", "Inspect --status before clearing.")
        del records[scope]
        return None
    if op == "ack":
        if key and key == old.get("last_ack"):
            return old  # Lost response: never consume a second page.
        if not pending or key != pending["ack"]:
            raise HarnessError("STALE_ACK", "No matching pending page.", "Poll again with the same scope.")
        record = dict(pos=pending["end"], high=pending["high"], last_ack=key, pending=None)
        if "review" in pending:
            # Commit positions and observations together. Discard delivered notices.
            record["window"] = pending["review"]["window"]
            record["sampled_at"] = pending["review"]["coverage"]["sampled_at"]
    elif op == "stage":
        if pending and pending == dict(page, ack=pending["ack"]):
            return old
        if pending or old.get("version") != expected:
            raise HarnessError("CHECKPOINT_CONFLICT", "Concurrent poll or ACK.", "Poll again with --since-last.")
        if not old and len(records) >= CAPACITY:
            raise HarnessError("CHECKPOINT_FULL", "Checkpoint capacity reached.", "Use a cursor or clear a retired stream.")
        record = dict(old, pos=old.get("pos"), pending=dict(page, ack=secrets.token_hex(16)))
    else:
        raise ValueError
    records[scope] = dict(record, version=secrets.token_hex(16), expires=now + TTL)
    return records[scope]


def state(root, scope, op="get", *, key=None, page=None, expected=None):
    # A stable lock survives ledger replacement. No network I/O within the lock.
    import fcntl
    folder = root / ".tgharness-checkpoints"
    file = folder / "streams.json"
    try:
        if op != "stage" and not folder.exists():
            return _update({}, scope, op, int(time.time()), key, page, expected)
        folder.mkdir(mode=0o700, exist_ok=True)
        info = folder.lstat()
        if folder.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077 or file.is_symlink():
            raise PermissionError
        with open(os.open(folder / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "r+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            now = int(time.time())
            raw = json.loads(file.read_bytes()) if file.exists() else {}
            records = {k: v for k, v in raw.items() if v["expires"] > now}
            before = records.get(scope)
            result = _update(records, scope, op, now, key, page, expected)
            if before != records.get(scope):
                _replace(file, records)
            return result
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise HarnessError("CHECKPOINT_UNAVAILABLE", "Cannot safely access checkpoints.",
                           "Check directory ownership, permissions and ledger integrity.") from None
