"""Rolling local budgets, shared by direct CLI processes and the IPC daemon."""
import asyncio
from contextlib import asynccontextmanager, contextmanager
import hashlib
import json
import math
import os
import re
import tempfile
from time import time as now

from .errors import HarnessError
from .refs import SEARCH_OPS

WINDOW = 60
RECOVERY = 300
PROFILES = {
    "conservative": dict(read=15, write=5, connections=6, per_chat=2, burst=2, parallel=1),
}
# Also used by JSON Schema, where $ may match before a final newline.
TTL_PATTERN = r"^(?:(?:[1-9]|[1-5][0-9])[sm]|(?:[1-9]|1[0-9]|2[0-4])h)(?![\s\S])"
# Default, minimum, maximum, public help. No account-status multiplier.
OPTIONS = {
    "read": (30, 1, 120, "Read units per rolling minute; large pages cost more."),
    "write": (10, 1, 30, "Write attempts per rolling minute."),
    "connections": (12, 1, 30, "Direct connections per rolling minute."),
    "per_chat": (3, 1, 15, "Write attempts per destination per rolling minute."),
    "burst": (3, 1, 12, "Immediate requests; refills one per second."),
    "parallel": (2, 1, 4, "Concurrent requests per session."),
    "wait_ms": (1000, 0, 2000, "Maximum local queue delay for reads in ms. Zero fails fast."),
}
DEFAULTS = {k: v[0] for k, v in OPTIONS.items()}
BUCKETS = ("read", "write", "connections")


class PageOverBudget(HarnessError):
    def __init__(self, cap):
        self.cap = cap  # Effective at admission; not part of the public payload.
        super().__init__("PAGE_OVER_BUDGET", "Page exceeds the current rate budget.",
                         "Inspect the current account budget before trying again.")


class Throttled(HarnessError):
    reason = "LOCAL_RATE_LIMIT"
    message = "Local account budget exhausted."
    action = "Wait retry_after seconds. Prefer the daemon for repeated calls."

    def __init__(self, delay, **details):
        self.delay = delay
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


def _check_wait(state, stamp):
    if state.get("until", 0) > stamp:
        raise ServerWait(state["until"] - stamp)


def freeze(path, seconds):
    with _store(path) as state:
        state["until"] = max(state.get("until", 0), now() + seconds)


def _temporary(state, stamp):
    if "temporary" not in state:
        return None
    entry = state["temporary"]
    if not isinstance(entry, dict) or entry.keys() != {"profile", "expires_at"}:
        raise ValueError
    deadline = entry["expires_at"]
    if (not isinstance(entry["profile"], str) or entry["profile"] not in PROFILES
            or type(deadline) not in (int, float) or not 0 < deadline <= stamp + 24 * 3600):
        raise ValueError
    if stamp >= deadline:
        del state["temporary"]
        return None
    return entry


def _policy(state, stamp):
    configured = {**DEFAULTS, **state.get("settings", {})}
    remaining = max(0, state.get("until", -RECOVERY) + RECOVERY - stamp)
    effective = configured.copy()
    temporary = _temporary(state, stamp)
    if temporary is not None:
        for key, cap in PROFILES[temporary["profile"]].items():
            effective[key] = min(effective[key], cap)
    if remaining:
        factor = 1 - 0.5 * min(1, remaining / RECOVERY)
        for key in (*BUCKETS, "per_chat", "burst"):
            effective[key] = max(1, int(effective[key] * factor))
    return configured, effective, math.ceil(remaining), temporary


def _debt(state, stamp):
    return max(0, state.get("burst_until", 0) - stamp)


def _hits(state, key, stamp):
    return sorted(t for t in state.get(key, []) if t > stamp - WINDOW)


def _report(state, stamp):
    configured, effective, recovery, temporary = _policy(state, stamp)
    if temporary is not None:
        temporary = dict(temporary, remaining_seconds=math.ceil(temporary["expires_at"] - stamp))
    available, refill = {}, {}
    for key in BUCKETS:
        # Keep the previous ledger key so upgrades preserve direct usage.
        hits = _hits(state, "direct" if key == "connections" else key, stamp)
        available[key] = max(0, effective[key] - len(hits))
        index = max(0, len(hits) - effective[key])
        refill[key] = math.ceil(hits[index] + WINDOW - stamp) if hits else 0
    debt = _debt(state, stamp)
    available["burst"] = max(0, effective["burst"] - math.ceil(debt))
    refill["burst"] = round(debt - min(effective["burst"], math.ceil(debt)) + 1, 3) if debt else 0
    return dict(configured=configured, effective=effective, temporary=temporary, remaining=available,
                next_refill_seconds=refill, window_seconds=WINDOW, recovery_seconds=recovery,
                cooldown_seconds=max(0, math.ceil(state.get("until", 0) - stamp)))


def status(path):
    with _store(path) as state:
        return _report(state, now())


def configure(path, changes):
    if not isinstance(changes, dict):
        changes = {}
    reset = changes.get("reset") is True and len(changes) == 1
    clear = changes.get("clear_profile") is True and len(changes) == 1
    profile, ttl = changes.get("profile"), changes.get("ttl")
    activate = (changes.keys() == {"profile", "ttl"} and isinstance(profile, str) and profile in PROFILES
                and isinstance(ttl, str) and re.fullmatch(TTL_PATTERN, ttl))
    update = changes and all(k in OPTIONS and type(v) is int and OPTIONS[k][1] <= v <= OPTIONS[k][2]
                             for k, v in changes.items())
    if not (reset or clear or activate or update):
        raise HarnessError("INVALID_ARGUMENT", "Invalid rate settings.",
                           "Set integer fields, profile with ttl, clear_profile alone or reset alone. "
                           "Inspect limits-set schema.")
    with _store(path) as state:
        stamp = now()
        if activate:
            seconds = int(ttl[:-1]) * {"s": 1, "m": 60, "h": 3600}[ttl[-1]]
            state["temporary"] = dict(profile=profile, expires_at=stamp + seconds)
        elif reset or clear:
            state.pop("temporary", None)
            if reset:
                state.pop("settings", None)
        else:
            state["settings"] = {**state.get("settings", {}), **changes}
        return _report(state, stamp)


def reviewed_native(args):
    return args.get("operation") in {"miniapp_run", "manage_folder", "manage_topic", "schedule", "reschedule", "cancel_scheduled",
                                     "save_draft", "clear_draft", "close_poll", "send_poll", "send_rich", "send_media", "send_album", "react", "edit_message",
                                     "delete_message", "forward_message", "copy_message", "save_message"} or bool(args.get("custom_emoji") or args.get("expect_version"))


def review_reads(args):
    # Confirm identity and chat, optional topic and reply, then read back on execution.
    extra = 3 if args.get("operation") == "react" else int(bool(args.get("custom_emoji")))
    if args.get("expect_version") and args.get("execute") is not None:
        extra += 1  # final exact target read after consuming the approval
    if args.get("operation") == "manage_folder":
        # Identity, filter snapshot, optional peer, final compare and readback.
        return 2 + int(args.get("action") != "delete") + 2 * int(args.get("execute") is not None)
    if args.get("operation") == "manage_topic":
        # Identity, forum, rights, existing state; on execution recheck then verify.
        edit = args.get("action") != "create"
        return 3 + int(edit) + (1 + int(edit) if args.get("execute") is not None else 0)
    if args.get("operation") == "save_message":
        return 4 + int(args.get("execute") is not None)  # identity, source chat/protection/message, readback
    if args.get("operation") in ("forward_message", "copy_message"):
        # Source chat + message, private-source protection (worst case), destination rights.
        extra = 4
    if args.get("operation") in ("close_poll", "send_poll", "edit_message", "delete_message"):
        extra = 1  # Poll posting rights or target version before preview or claim.
    if args.get("operation") in ("reschedule", "cancel_scheduled"):
        extra = 1 + int(args.get("execute") is not None)  # Snapshot, then recheck after claim.
    if args.get("operation") in ("save_draft", "clear_draft"):
        # Identity, chat, scoped snapshot (includes topic), final compare and readback.
        return 3 if args.get("execute") is None else 5
    return 2 + extra + sum(args.get(k) is not None for k in ("topic", "reply_to_message_id", "execute"))


def read_inputs(request):
    op, fields = request["op"], request["inputs"]
    if op == "dialogs" and "*" not in request.get("allowed", ()):
        fields = dict(fields, _allowed=request.get("allowed", ()))
    return op, fields


def cost(command, args, *, media_cache=False):
    if command == "agent_write" and reviewed_native(args):
        if args.get("execute") is None:
            return review_reads(args)
        if args["operation"] == "send_album" and isinstance(args.get("items"), list):
            return max(1, min(10, len(args["items"])))
    if command == "mcp_read":
        command, args = read_inputs(args)
    link = args.get("link") or args.get("ref")
    comment = isinstance(link, str) and "?comment=" in link
    if media_cache and command in {"download", "download_album"}:
        # Reserve fresh identity, chat, message and optional album/comment lookups twice.
        peer = args.get("chat_id")
        private = not (type(peer) is int and peer < 0)  # references and names may resolve to a user
        return 2 * (3 + int(private) + int(command == "download_album") + 2 * int(comment))
    if command == "reactions" and args.get("recall_pack") is not None:
        # Bound chat, target, identity, reaction policy, available reactions and one pack.
        return 6 + int(bool(args.get("ref"))) + 2 * int(comment)
    if command == "inspect" and args.get("with_version"):
        return 5 if comment else 3
    if command == "resolve":
        return 4 if comment else 2
    if command in {"emoji_pack", "emoji_note", "emoji_save", "emoji_art"}:
        if command in ("emoji_pack", "emoji_art"):
            from ..operations.gallery import page_limit
            page_limit(command, args)
        # Identity + fresh set metadata, then at most six original/thumbnail streams.
        if command == "emoji_art":
            return 3 if args.get("emoji_id") else 8
        return 3 if command == "emoji_save" else 2
    if command == "media_preview":
        if args.get("emojis") or args.get("layout"):
            # Two scoped source checks, one document batch and up to six streams.
            private = not (type(args.get("chat_id")) is int and args["chat_id"] < 0)
            return 13 + 2 * int(private) + 4 * int(comment)
        return (14 if args.get("album") else 4) + 2 * int(comment) + int(bool(args.get("emoji_id")))
    if command in {"emoji", "reactions"}:
        return (5 if command == "reactions" else 4) + (2 if comment else int(bool(args.get("ref"))))
    if command in ("thread", "replies"):
        from ..operations.threads import thread_id
        thread_id(command, args)
    if command == "saved":
        from ..operations.saved import validate_address
        from ..operations.pages import search_window
        validate_address(args)
        if args.get("message_id") is not None or args.get("ref") is not None:
            return 2
        return 1 + math.ceil(search_window(command, args)[1] / 100)  # identity + bounded search/history
    if command in ("poll_results", "draft", "folders"):
        return 2  # identity or chat + raw snapshot
    if command in ("permissions", "capabilities"):
        return 3  # chat, current identity, member record
    if command == "members":
        from ..operations.pages import search_window
        return 2 + math.ceil(search_window(command, args)[1] / 200)  # chat, visibility, participant pages
    if command == "context" and args.get("focus") is not None:
        # Reserve before resolution; an absent relation never triggers a fallback scan.
        base = 4 if comment else 3 if isinstance(link, str) and link.startswith("m1:") else 2
        if args.get("with_version") and base != 3:
            base += 1
        mode = args["focus"]
        return base + (3 if mode == "auto" else 0 if mode == "quote" else 1)
    if command == "context" and args.get("bundle"):
        # Resolve chat + target, one shared ID window, one topic and bounded ancestors.
        depth = args.get("parents", 2)
        return 4 + int(bool(args.get("with_version"))) + (2 if comment else 0) + (depth if type(depth) is int and 0 <= depth <= 8 else 8)
    if command == "context" and args.get("with_version"):
        depth = args.get("parents", 2)
        return 3 + (2 if comment else 0) + (depth if type(depth) is int and 0 <= depth <= 8 else 8) + 2 * int(bool(args.get("around", 2)))
    if comment:
        return 4 if command == "context" else 5

    if command == "inbox":
        from ..operations.pages import position
        position(args, 100)
        # Reserve the ceiling before the first RPC; never fan out on a separate lease.
        budget = args.get("rpc_limit", 5)
        return budget if type(budget) is int and 2 <= budget <= 8 else 1
    if command == "changes":
        # A resumed poll may need both a high-water lookup and a forward page.
        if args.get("since_last") and args.get("recheck"):
            return 3  # reserve one extra batched lookup, never one per message
        return 2 if args.get("since_last") or args.get("cursor") else 1
    if command in ("dialogs", "unread"):
        from ..operations.dialogs import scan_window
        folder, cap, need = scan_window(command, args)
        return math.ceil(min(cap, need) / 100) * (2 if folder == "all" else 1)
    if command == "history":
        return max(1, min(10, ((args.get("limit") or 20) + 99) // 100)) + int(bool(args.get("with_version")))
    if command in SEARCH_OPS:
        from ..operations.pages import search_window
        _, count = search_window(command, args)
        chunks = 1 if args.get("local") else math.ceil(count / 100)
        base = 3 if command == "search_global" else 1
        folders = 2 if command == "search_global" and args.get("scope") == "all" else 1
        return base + (chunks - 1) * folders + int(bool(args.get("refs")))
    return 1


def page_correction(command, args, cap):
    """Return only a page-size change that fits the admission budget."""
    if type(cap) is not int or cap <= 0:
        return {}
    if command == "history":
        # h1 cursors exclude limit, but scheduled history cannot resume.
        limit = args.get("limit")
        if args.get("is_scheduled") or type(limit) is not int or not 1 <= limit <= 1000:
            return {}
        pages = cap - int(bool(args.get("with_version")))
        if pages < 1:
            return {}
        correction = {"limit": 100 * pages}
    elif command in ("dialogs", "unread"):
        # p1 binds scan_limit; adding it to legacy dialogs also changes the output format.
        if args.get("cursor") is not None:
            return {}
        if command == "dialogs" and not any(args.get(k) for k in (
                "view", "folder", "pinned_only", "chat_type", "scan_limit")):
            return {}
        scan = args.get("scan_limit")
        if scan is not None and (type(scan) is not int or not 1 <= scan <= 2000):
            return {}
        limit = args.get("limit", 20)
        if type(limit) is not int or not 1 <= limit <= 100:
            return {}
        folder = args.get("folder")
        if folder not in (None, "main", "archive", "all"):
            return {}
        folders = 2 if folder == "all" else 1
        if cap < folders:
            return {}
        correction = {"scan_limit": 100 * (cap // folders)}
    else:
        return {}
    if cost(command, args) > cap >= cost(command, {**args, **correction}):
        return correction
    return {}


def _charge(state, key, cap, cost, stamp, label):
    if cost > cap:
        raise PageOverBudget(cap)
    hits = _hits(state, key, stamp)
    excess = len(hits) + cost - cap
    if excess > 0:
        raise Throttled(hits[excess - 1] + WINDOW - stamp, bucket=label, limit=cap, window_seconds=WINDOW)
    state[key] = hits + [stamp] * cost


def blockers(path, chat):
    """Only immediate known waits; do not reserve units or return the ledger."""
    key = hashlib.sha256(str(chat).casefold().encode()).hexdigest()
    with _store(path) as state:
        stamp = now()
        info = _report(state, stamp)
        waits = {k + "_limit": max(1, math.ceil(info["next_refill_seconds"][k]))
                 for k in ("read", "write", "burst") if not info["remaining"][k]}
        if info["cooldown_seconds"]:
            waits["cooldown"] = info["cooldown_seconds"]
        cap = info["effective"]["per_chat"]
        hits = _hits(state.get("chats", {}), key, stamp)
        if len(hits) >= cap:
            waits["per_chat_limit"] = math.ceil(hits[-cap] + WINDOW - stamp)
        return waits


def charge_chat(path, chat, *, skip=False):
    key = hashlib.sha256(str(chat).casefold().encode()).hexdigest()
    with _store(path) as state:
        stamp = now()
        _check_wait(state, stamp)
        policy = _policy(state, stamp)[1]
        if skip:
            return
        chats = {k: v for k, v in state.get("chats", {}).items() if v and max(v) > stamp - WINDOW}
        _charge(chats, key, policy["per_chat"], 1, stamp, "per_chat")
        state["chats"] = chats


def _slot(path, cap):
    # Called with the ledger locked. File descriptors also release on process exit.
    import fcntl
    root = path.parent / ".tgharness-limits"
    key = hashlib.sha256(os.fsencode(path.name)).hexdigest()
    active, held = 0, None
    try:
        for n in range(OPTIONS["parallel"][2]):
            fd = os.open(root / f"{key}.{n}", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                active += 1
            else:
                if held is None:
                    held = fd
            finally:
                if held != fd:
                    os.close(fd)
        if active >= cap:
            raise Throttled(0.1, bucket="parallel", limit=cap)
        result = os.fdopen(held, "rb")
        held = None
        return result
    finally:
        if held is not None:
            os.close(held)


def reserve(path, kind, *, direct=False, skip=False, cost=1, acquire=False, connection=None, extra_reads=0):
    with _store(path) as state:
        stamp = now()
        _check_wait(state, stamp)
        policy = _policy(state, stamp)[1]
        if not skip:
            if direct and (connection is None or not connection.is_set()):
                _charge(state, "direct", policy["connections"], 1, stamp, "direct")
            if extra_reads:
                _charge(state, "read", policy["read"], extra_reads, stamp, "read")
            _charge(state, kind, policy[kind], cost, stamp, kind)
            debt = _debt(state, stamp)
            if debt + 1 > policy["burst"]:
                error = Throttled(debt + 1 - policy["burst"], bucket="burst", limit=policy["burst"])
                error.queue_ms = policy["wait_ms"]
                raise error
            state["burst_until"] = stamp + debt + 1
            if acquire:
                try:
                    lease = _slot(path, policy["parallel"])
                    # Siblings share a single direct client. Under the session lock,
                    # mark it charged only after a successful admission.
                    if direct and connection is not None:
                        connection.set()
                    return lease
                except Throttled as exc:
                    exc.queue_ms = policy["wait_ms"]
                    raise


def _release_late(task):
    # A worker already holding or acquiring a file lock cannot be cancelled.
    if not task.cancelled() and task.exception() is None:
        lease = task.result()
        if lease is not None:
            lease.close()


@asynccontextmanager
async def admit(path, kind, **options):
    # Only short local waits, never sleep on Telegram errors or retry a submission.
    loop = asyncio.get_running_loop()
    started = loop.time()
    while True:
        try:
            attempt = asyncio.create_task(asyncio.to_thread(reserve, path, kind, acquire=True, **options))
            lease = await asyncio.shield(attempt)
            break
        except asyncio.CancelledError:
            attempt.add_done_callback(_release_late)
            raise
        except Throttled as exc:
            budget = getattr(exc, "queue_ms", 0) / 1000
            if kind != "read" or loop.time() - started + exc.delay > budget:
                raise
            await asyncio.sleep(exc.delay)
    try:
        yield
    finally:
        if lease is not None:
            lease.close()
