"""Optional request-local callback for positive deltas of streamed media bytes."""
from collections.abc import Awaitable, Callable
from contextvars import ContextVar

reporter: ContextVar[Callable[[int], Awaitable[None]] | None] = ContextVar("media_progress", default=None)
