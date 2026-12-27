"""Rolling local budgets, shared by direct CLI processes and the IPC daemon."""
from contextlib import contextmanager
import hashlib
import json
import math
import os
import tempfile
from time import time as now

from .errors import HarnessError

WINDOW = 60
TIER_TTL = 300
FREE = {"read": 30, "write": 10, "direct": 12}


class Throttled(HarnessError):
    reason = "LOCAL_RATE_LIMIT"
    message = "Local account budget exhausted."
    action = "Wait retry_after seconds. Prefer the daemon for repeated calls."

    def __init__(self, delay, **details):
        self.details = dict(details, retry_after=max(1, math.ceil(delay)))
        super().__init__(self.reason, self.message, self.action, retryable=True)

    def payload(self):
        return {**super().payload(), **self.details}


class ServerWait(Throttled):
    reason = "FLOOD_WAIT"
    message = "Telegram cooldown active."
    action = "Wait retry_after seconds. The local override does not apply."


@contextmanager
def _store(path):
    # Stable lock across atomic replacements. Never open the Telegram session.
    import fcntl
    folder = path.parent / ".tgharness-limits"
    file = folder / (hashlib.sha256(os.fsencode(path.name)).hexdigest() + ".json")
    try:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = folder.lstat()
        if folder.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077 or file.is_symlink():
            raise PermissionError
        with open(os.open(folder / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "r+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = json.loads(file.read_bytes()) if file.exists() else {}
            if not isinstance(state, dict):
                raise ValueError
            before = state.copy()
            yield state
            if state != before:
                tmp = tempfile.NamedTemporaryFile(dir=folder, delete=False)
                try:
                    with tmp:
                        tmp.write(json.dumps(state, separators=(",", ":")).encode())
                    os.replace(tmp.name, file)
                finally:
                    if os.path.exists(tmp.name):
                        os.unlink(tmp.name)
    except (OSError, ValueError, TypeError):
        raise HarnessError("LIMIT_STORAGE", "Cannot check local limits.",
                           "Check the session directory permissions and rate state.") from None


def set_tier(path, premium):
    with _store(path) as state:
        state.update(premium=premium is True, expires=now() + TIER_TTL)


def freeze(path, seconds):
    with _store(path) as state:
        state["until"] = max(state.get("until", 0), now() + seconds)


def reserve(path, kind, *, direct=False, skip=False):
    with _store(path) as state:
        stamp = now()
        if state.get("until", 0) > stamp:
            raise ServerWait(state["until"] - stamp)
        stale = state.get("expires", 0) <= stamp
        premium = not stale and state.get("premium") is True
        if not skip:
            for bucket in (["direct", kind] if direct else [kind]):
                hits = sorted(t for t in state.get(bucket, []) if t > stamp - WINDOW)
                cap = FREE[bucket] * (2 if premium else 1)
                if len(hits) >= cap:
                    raise Throttled(hits[-cap] + WINDOW - stamp, bucket=bucket,
                                    tier="premium" if premium else "free", limit=cap, window_seconds=WINDOW)
                state[bucket] = hits + [stamp]
        # Reserve one identity lookup across concurrent clients; recover from a failed probe.
        if stale and state.get("probe_after", 0) <= stamp:
            state["probe_after"] = stamp + 15
            return True
        return False
