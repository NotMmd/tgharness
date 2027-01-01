"""Incremental delivery of visible messages with optional bounded rechecks."""
import asyncio
import json
import re

from ..core import checkpoints as cp
from ..core.errors import HarnessError
from ..core.mcp_scope import check_chat
from ..core.refs import format_ref
from ..core.views import fields_for, project, sender, topic
from .threads import checked_chat, checked_id
from .recheck import compare, matches


def invalid():
    return HarnessError("INVALID_ARGUMENT", "Invalid changes request.",
                        "Use --consumer NAME with --since-last, --from-now, --backfill 1..100 or --cursor. ACK separately.")


async def scan(app, chat, count, *, after=None, through=None):
    rows = []
    previous = after if after is not None else 2**31
    # Leave room for the exclusive lower boundary when the forward page is one item.
    fetch = max(2, count) if after is not None else count
    from ..core.history import history_window
    from .pages import INCOMPLETE
    incomplete = False
    async for msg in history_window(app, chat, fetch, after or 0, 0, after is not None):
        if msg is INCOMPLETE:
            incomplete = True
            continue
        if getattr(getattr(msg, "chat", None), "id", None) != chat:
            raise HarnessError("TARGET_MISMATCH", "Unexpected history peer.", "Verify the chat.")
        mid = checked_id(msg.id)
        if getattr(msg, "empty", False) or (mid <= previous if after is not None else mid >= previous):
            raise HarnessError("HISTORY_GAP", "Cannot verify message order or visibility.",
                               "Keep the previous cursor and check the chat.")
        if through is not None and mid > through:
            break
        previous = mid
        rows.append(msg)
        if mid == through or len(rows) == count:
            break
    if incomplete and len(rows) < count and previous != through:
        raise HarnessError("HISTORY_GAP", "Incomplete history window.",
                           "Retry from the previous checkpoint. No progress saved.")
    return rows


def render(messages, owner, chat, args, low, high):
    view = args.get("view", "brief")
    fields = fields_for(view, None)
    budget = args.get("max_bytes") or 32768
    data, people = [], {}
    used, through, scanned = 2, low, 0
    for msg in messages:
        thread = topic(msg)
        if matches(msg, args):
            row = project(msg, fields)
            row["ref"] = format_ref(owner, chat, msg.id, thread)
            used += len(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode()) + bool(data)
            if used > budget:
                if not data:
                    raise HarnessError("ITEM_TOO_LARGE", "First matching message exceeds budget.",
                                       "Increase max_bytes or use brief view. No progress saved.")
                break
            data.append(row)
            if "sender_id" in row:
                people[row["sender_id"]] = sender(msg)
        through = msg.id
        scanned += 1
    if through < high and scanned == len(messages) and scanned < args.get("limit", 20):
        raise HarnessError("HISTORY_GAP", "Snapshot end is no longer visible.",
                           "Check access and the previous checkpoint. Do not infer deletion.")
    meta = dict(chat_id=str(chat), view=view, scanned=scanned, collected=len(data),
                through=str(through), snapshot_end=str(high), has_more=through < high)
    if people:
        meta["senders"] = people
    return data, meta


def validate(args):
    count, backfill = args.get("limit", 20), args.get("backfill")
    initial = int(args.get("from_now", False)) + (backfill is not None)
    managed = args.get("since_last", False)
    single = [name for name in ("ack", "forget", "cursor") if args.get(name) is not None]
    if args.get("status"):
        single.append("status")
    if (not re.fullmatch(cp.CONSUMER, args["consumer"]) or not 1 <= count <= 100 or
            backfill is not None and not 1 <= backfill <= 100 or
            args.get("max_bytes") is not None and not 2 <= args["max_bytes"] <= 262144 or
            initial > 1 or len(single) + bool(initial or managed) != 1 or
            args.get("kind", "all") not in ("all", "text", "media")):
        raise invalid()
    for name in ("ack", "forget"):
        if name in single and not re.fullmatch("[a-f0-9]{32}", args[name]):
            raise invalid()
    if args.get("topic") is not None:
        checked_id(args["topic"])
    size = args.get("recheck")
    if size is not None and (type(size) is not int or not 1 <= size <= 32 or
                             not (managed or single in (["status"], ["ack"], ["forget"]))):
        raise HarnessError("INVALID_ARGUMENT", "Recheck needs a managed checkpoint.",
                           "Use --since-last --recheck 1..32 and repeat the window for ACK/status/forget.")
    return single[0] if single else "poll"


def committed(record):
    return str(record["pos"]) if record.get("pos") is not None else None


async def changes(app, command, args, account):
    op = validate(args)
    allowed = args.get("_allowed")
    check_chat(args["chat_id"], allowed)
    chat = (await checked_chat(app, args["chat_id"])).id
    check_chat(chat, allowed)
    owner = checked_id64((await app.get_me()).id)
    scope = cp.digest("changes-v1", args["consumer"], account, owner, chat, args.get("topic"), args.get("kind", "all"))
    size = args.get("recheck")
    if size:
        scope = cp.digest("recheck-v1", scope, size)
    managed = args.get("since_last", False)
    count, backfill = args.get("limit", 20), args.get("backfill")
    if op in ("ack", "forget", "status"):
        await scan(app, chat, 1)  # Re-check visibility even on a lost ACK response.
        result = await asyncio.to_thread(cp.state, args["_root"], scope, op, key=args[op])
        if op == "status":
            state, usage = result
            meta = dict(committed=committed(state), pending=bool(state.get("pending")),
                        version=state.get("version"), expires_at=state.get("expires"))
            if allowed is None:
                meta.update(streams=usage, capacity=cp.CAPACITY)
            return [], meta
        return [], {"forgotten": True} if op == "forget" else {"committed": committed(result)}

    record = (await asyncio.to_thread(cp.state, args["_root"], scope) or {}) if managed else {}
    pending = record.get("pending")
    baseline = []
    if pending:
        low, high, end = pending["low"], pending["high"], pending["end"]
        if low == end:
            await scan(app, chat, 1)
            rows = []
        else:
            # Old checkpoints lack a row count. IDs may be sparse.
            size_hint = pending.get("scanned", end - low)
            rows = await scan(app, chat, min(100, size_hint), after=low, through=end)
    elif op == "cursor" or record:
        low, high = cp.position(scope, args["cursor"]) if not record else (record["pos"], record["high"])
        if low == high:
            latest = await scan(app, chat, 1)
            high = max(low, latest[0].id if latest else 0)
        rows = await scan(app, chat, count, after=low, through=high) if low < high else []
    else:
        if not backfill and not args.get("from_now"):
            raise HarnessError("START_REQUIRED", "No active checkpoint.", "Start with --from-now or --backfill 1..100.")
        latest = await scan(app, chat, backfill or size or 1)
        if size and not backfill:
            baseline = latest[::-1]
        high = latest[0].id if latest else 0
        low = latest[-1].id - 1 if backfill and latest else high
        rows = latest[::-1][:count] if backfill else []
    data, meta = render(rows, owner, chat, args, low, pending["end"] if pending else high)
    through = int(meta["through"])
    if not managed:
        meta["next_cursor"] = cp.cursor(scope, through, high)
        return data, meta

    meta.update(committed=committed(record), replayed=bool(pending))
    page = dict(low=low, end=through, high=high, ids=cp.digest([row["ref"] for row in data]))
    if not pending or "scanned" in pending:
        page["scanned"] = meta["scanned"]
    changed = False
    if size:
        # A retry must not change evidence under an already issued ACK.
        seed = baseline or rows[:meta["scanned"]]
        review = pending["review"] if pending else await compare(app, chat, owner, scope, record, seed, args)
        page["review"] = review
        meta.update({k: review[k] for k in ("coverage", "updates", "partial")})
        changed = review["window"] != record.get("window")
    if pending or not record or through > low or changed:
        if pending and pending != dict(page, ack=pending["ack"]):
            raise HarnessError("PAGE_CHANGED", "Cannot replay the entire pending page.",
                               "Restore the page budget and check visibility. No progress saved.")
        staged = await asyncio.to_thread(cp.state, args["_root"], scope, "stage", page=page,
                                         expected=record.get("version"))
        meta.update(ack=staged["pending"]["ack"], snapshot_end=str(high), has_more=through < high)
    return data, meta


def checked_id64(value):
    if type(value) is not int or not 0 < value < 2**63:
        raise HarnessError("AUTH_REQUIRED", "No verified identity.", "Check the selected account.")
    return value
