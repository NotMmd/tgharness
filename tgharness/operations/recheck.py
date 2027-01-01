"""Bounded snapshots of observed evidence, never an archive or a delete feed."""
import asyncio
import time

from ..core.checkpoints import digest
from ..core.errors import HarnessError
from ..core.refs import format_ref
from ..core.views import DETAIL, media_kind, menu_digest, project, topic


def matches(msg, args):
    kind = args.get("kind", "all")
    if args.get("topic") and args["topic"] != topic(msg):
        return False
    if kind == "media":
        return media_kind(msg) is not None
    if kind == "text" and getattr(getattr(msg, "_raw", None), "rich_message", None):
        return bool(project(msg, {"text"}).get("text"))
    return kind == "all" or bool(getattr(msg, kind, None))


def reactions(msg):
    raw = getattr(getattr(msg, "_raw", None), "reactions", None)
    items = getattr(getattr(msg, "reactions", None), "reactions", None)
    if items is None or getattr(raw, "min", False):
        return None
    counts = []
    for item in items:
        kind = getattr(item, "type", None)
        if kind is None or type(item.count) is not int or item.count < 0:
            return None
        counts.append((type(kind).__name__, str(getattr(kind, "emoji", "")),
                       str(getattr(kind, "custom_emoji_id", "")), item.count))
    # A ranking change or a different current user's selection is not a count change.
    return [digest(sorted(counts)), sum(r[-1] for r in counts)]


def snapshot(msg, scope):
    row = project(msg, DETAIL)
    media = getattr(msg, row.get("media", ""), None)
    # Stable file identity, not expiring file handles or sender metadata.
    body = digest(scope, msg.id, *(row.get(k) for k in ("text", "caption", "entities", "rich_message", "media")),
                  getattr(media, "file_unique_id", None))
    menu = menu_digest(msg, row)
    if menu:
        body = digest(body, menu)
    if row.get("buttons_partial"):
        body = None
    replies = getattr(getattr(getattr(msg, "_raw", None), "replies", None), "replies", None)
    return dict(topic=topic(msg), body=None if row.get("rich_partial") else body, reactions=reactions(msg),
                replies=replies if type(replies) is int and replies >= 0 else None)


def differences(prior, current, ref):
    if current["body"] and prior["body"] and current["body"] != prior["body"]:
        yield dict(type="edited", ref=ref)
    for field in ("reactions", "replies"):
        before, after = prior[field], current[field]
        if before is not None and after is not None and before != after:
            if field == "reactions":
                before, after = before[1], after[1]
            yield dict(type=field + "_changed", ref=ref, before=before, after=after)


def local_parent(msg):
    header = getattr(getattr(msg, "_raw", None), "reply_to", None)
    if getattr(msg, "external_reply", None) or getattr(header, "reply_to_peer_id", None):
        return None
    parent = getattr(msg, "reply_to_message_id", None)
    # A forum topic routing header alone does not prove a direct reply.
    if parent and parent != topic(msg):
        return str(parent)
    return None


class RecheckGap(HarnessError):
    def __init__(self, keys):
        super().__init__("RECHECK_GAP", "Previous messages could not be checked.",
                         "Retry this poll later. No progress saved.", retryable=True)
        self.gap = list(keys)

    def payload(self):
        return {**super().payload(), "gap": self.gap}


async def fetch(app, chat, keys):
    if not keys:
        return {}
    try:
        messages = await app.get_messages(chat, message_ids=[int(k) for k in keys], replies=0)
    except (asyncio.TimeoutError, TimeoutError, ConnectionError):
        raise RecheckGap(keys) from None
    if messages is None:
        raise RecheckGap(keys)
    result = {}
    for msg in messages:
        if not msg or getattr(msg, "empty", False):
            continue
        key = str(msg.id)
        if key not in keys or key in result or getattr(getattr(msg, "chat", None), "id", None) != chat:
            raise HarnessError("TARGET_MISMATCH", "Unexpected peer or message in recheck.",
                               "Verify chat access; the checkpoint has not advanced.")
        result[key] = msg
    return result


def preserve_unknown(current, prior, key, unknown):
    # Do not interpret omitted counts as zero, or an incomplete body as an edit.
    for field in ("body", "reactions", "replies"):
        if current[field] is None:
            unknown.setdefault(field, []).append(key)
            current.setdefault("unknown", []).append(field)
            current[field] = prior.get(field)


async def compare(app, chat, owner, scope, record, seed, args):
    old = record.get("window", {})
    found = await fetch(app, chat, old)
    window, updates = {}, []
    unavailable, gap, unknown = [], [], {}
    for key, prior in old.items():
        msg = found.get(key)
        ref = format_ref(owner, chat, int(key), prior["topic"])
        if not msg or not matches(msg, args) or topic(msg) != prior["topic"]:
            # Missing, empty or outside the previous scope is not a delete event.
            unavailable.append(key)
            window[key] = dict(prior, missing=True)
            if not prior.get("missing"):
                updates.append(dict(type="unavailable", ref=ref))
            continue
        if prior.get("missing"):
            gap.append(key)
            updates.append(dict(type="available", ref=ref))
        current = window[key] = snapshot(msg, scope)
        updates.extend(differences(prior, current, ref))
        preserve_unknown(current, prior, key, unknown)
        if not prior.get("missing") and set(prior.get("unknown", [])) - set(current.get("unknown", [])):
            gap.append(key)

    incoming = [msg for msg in seed if matches(msg, args)]
    for msg in incoming:
        parent = local_parent(msg)
        if parent in old:
            updates.append(dict(type="reply", ref=format_ref(owner, chat, int(parent), old[parent]["topic"]),
                                reply_ref=format_ref(owner, chat, msg.id, topic(msg))))
    # Only fingerprint rows that can survive rotation into the next window.
    for msg in incoming[-args["recheck"]:]:
        key = str(msg.id)
        window[key] = snapshot(msg, scope)
        preserve_unknown(window[key], {}, key, unknown)
    tracking = sorted(window, key=int)[-args["recheck"]:]
    coverage = dict(checked=list(old), tracking=tracking, baseline_at=record.get("sampled_at"),
                    sampled_at=int(time.time()))
    if unknown:
        coverage["unknown"] = unknown
    if unavailable:
        coverage["unavailable"] = unavailable
    if gap:
        coverage["gap"] = gap
    return dict(window={k: window[k] for k in tracking}, updates=updates, coverage=coverage,
                partial=bool(unavailable or gap or unknown))
