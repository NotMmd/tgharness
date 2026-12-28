"""Short, volatile per-scope replay windows; the reader owns its offset."""
import asyncio
import json
import re
import secrets
from collections import deque

from .checkpoints import digest
from .errors import HarnessError

MAX_STREAMS = 8
MAX_ROWS = 64
MAX_BYTES = 128 * 1024
IDLE_SECONDS = 120


def gap():
    return HarnessError("EVENT_GAP", "The requested watch window is no longer available.",
                        "Start a fresh watch without cursor and check recent history if permitted. "
                        "A backfill cannot restore all events.")


def cursor(scope, epoch, offset):
    return f"w1.{epoch}.{offset}.{digest(scope, epoch, offset)}"


def position(scope, value):
    match = re.fullmatch(r"w1\.([a-f0-9]{24})\.([0-9]{1,19})\.[a-f0-9]{32}", value)
    if match:
        epoch, number = match.groups()
        if value == cursor(scope, epoch, int(number)):
            return epoch, int(number)
    raise HarnessError("INVALID_CURSOR", "Watch cursor does not match this scope.",
                       "Keep the original account, grants, chat, consumer and filters.")


class Journal:
    def __init__(self, scope):
        self.scope = scope
        self.epoch = secrets.token_hex(12)
        self.rows = deque()
        self.size = self.tail = 0
        self.changed = asyncio.Event()
        self.error = self.timer = None
        self.active = False

    def append(self, data):
        if self.error:
            return
        raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
        self.tail += 1
        self.rows.append(raw)
        self.size += len(raw)
        # An oversized event advances the floor too. Never silently skip it.
        while len(self.rows) > MAX_ROWS or self.size > MAX_BYTES:
            self.size -= len(self.rows.popleft())
        self.changed.set()

    def stop(self, error):
        if self.timer:
            self.timer.cancel()
        self.error = error
        self.rows.clear()
        self.size = 0
        self.changed.set()

    def check(self, offset):
        if self.error:
            raise self.error
        if not self.tail - len(self.rows) <= offset <= self.tail:
            raise gap()

    async def read(self, offset, limit, seconds, emit):
        self.check(offset)
        if self.active:
            raise HarnessError("BUSY", "This consumer is already reading.", "Use a separate consumer for each reader.")
        if self.timer:
            self.timer.cancel()
            self.timer = None
        self.active = True
        head = self.tail
        start = offset

        def meta(seq):
            return {"next_cursor": cursor(self.scope, self.epoch, seq), "replayed": seq <= head}

        async def consume():
            nonlocal offset
            while True:
                self.check(offset)
                if offset == self.tail:
                    self.changed.clear()
                    await self.changed.wait()
                    continue
                row = json.loads(self.rows[offset - self.tail])
                row["_watch_meta"] = meta(offset + 1)
                if emit is None or offset + 1 - start == limit:
                    return row
                await emit(row)
                offset += 1

        try:
            return await asyncio.wait_for(consume(), seconds)
        except asyncio.TimeoutError:
            self.check(offset)
            return {"status": "timeout", "_watch_meta": {"next_cursor": cursor(self.scope, self.epoch, offset)}}
        finally:
            self.active = False
