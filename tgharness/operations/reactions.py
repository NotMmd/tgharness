"""Scoped reaction reads and reviewed changes to the current account only."""
from ..core.errors import HarnessError
from ..core.refs import target
from . import emoji
from .context import _fetch
from .threads import checked_id, reference


def _key(kind):
    value = getattr(kind, "emoji", None)
    if value:
        return value
    eid = getattr(kind, "custom_emoji_id", None)
    if emoji.valid(eid):
        return "custom:" + eid
    return "paid" if getattr(kind, "type", None) == "paid" else None


def state(msg):
    raw = getattr(getattr(msg, "_raw", None), "reactions", None)
    unavailable = bool(getattr(raw, "min", False) or getattr(raw, "reactions_as_tags", False))
    counts, chosen = {}, []
    rows = getattr(getattr(msg, "reactions", None), "reactions", None) or []
    for row in rows:
        key = _key(row.type)
        if key is None or key in counts:
            unavailable = True
            continue
        counts[key] = row.count
        if key != "paid" and row.chosen_order is not None:  # zero is the first choice
            chosen.append((row.chosen_order, key))
    if raw is not None and len(raw.results) != len(rows):
        unavailable = True
    return counts, None if unavailable else [key for _, key in sorted(chosen)]


async def policy(app, chat_id, user, *, chat=None):
    from pyrogram import raw
    if chat is None:
        chat = await app.get_chat(chat_id, force_full=True)
    if chat.id != chat_id:
        raise HarnessError("TARGET_MISMATCH", "Unexpected reaction destination.", "Check the original chat.")
    rule = chat.available_reactions
    private = chat.type.name in ("PRIVATE", "BOT")
    premium = bool(getattr(user, "is_premium", False))
    limit = getattr(rule, "max_reaction_count", None)
    custom = bool(getattr(rule, "allow_custom_emoji", False) or private)
    if private or getattr(rule, "all_are_enabled", False):
        items = await app.invoke(raw.functions.messages.GetAvailableReactions(hash=0), retries=0, sleep_threshold=0)
        if not hasattr(items, "reactions"):
            raise HarnessError("POLICY_UNKNOWN", "Reaction list unavailable.", "Check the chat later.")
        available = [r.reaction for r in items.reactions if not r.inactive and (premium or not r.premium)]
        mode = "private_defaults" if private else "all"
    else:
        available = [key for obj in getattr(rule, "reactions", None) or [] if (key := _key(obj)) not in (None, "paid")]
        mode = "listed" if rule else "disabled_or_unknown"
    return dict(mode=mode, allowed=available, other_custom=custom, premium=premium,
                local_choice_cap=3 if premium else 1, distinct_limit=limit)


async def inspect_reactions(app, command, args, account):
    me = await app.get_me()
    chat, msg, _ = await target(app, args, user=me, full=True)
    counts, mine = state(msg)
    selected = args.get("recall_pack")
    restricted = emoji.protected(chat, msg)
    if selected is not None and restricted:
        raise HarnessError("PROTECTED_MEDIA", "Restricted or ephemeral message.", "Do not recall notes here.")
    data = dict(reference(chat.id, msg.id), counts=counts, mine=mine, custom_emoji=emoji.occurrences(msg),
                protected=restricted, policy=await policy(app, chat.id, me, chat=chat))
    if args.get("with_version"):
        from ..core.views import observed_version
        data["target_version"] = observed_version(msg, me.id)
    if selected is not None:
        from .gallery import recall
        data["recall"] = await recall(app, account, me.id, selected, data["custom_emoji"])
    return data, {}


def change(mode, value, counts, mine, rules):
    if mine is None:
        raise HarnessError("REACTIONS_INCOMPLETE", "Own reactions unavailable or saved tags.", "Do not overwrite them.")
    if (mode not in ("add", "set", "remove") or not isinstance(value, str) or not 1 <= len(value) <= 64
            or value == "paid" or (value.startswith("custom:") and not emoji.valid(value[7:]))):
        raise HarnessError("INVALID_ARGUMENT", "Unsupported reaction.", "Choose Unicode or custom:ID; no paid reactions.")
    if mode == "remove":
        after = [v for v in mine if v != value]
    else:
        if value not in rules["allowed"]:
            if not value.startswith("custom:") or not rules["other_custom"]:
                raise HarnessError("REACTION_NOT_ALLOWED", "Reaction not enabled here.", "Check reactions policy.allowed.")
            if not rules["premium"]:
                raise HarnessError("PREMIUM_REQUIRED", "Unlisted custom reactions require Premium here.", "Use a listed reaction.")
        after = [value] if mode == "set" else list(dict.fromkeys([*mine, value]))
        if len(after) > rules["local_choice_cap"]:
            raise HarnessError("REACTION_LIMIT", "Local account choice limit reached.", "Review set to replace choices.")
        active = {k for k, count in counts.items() if k != "paid" and count > int(k in mine)}
        if rules["distinct_limit"] and len(active.union(after)) > rules["distinct_limit"]:
            raise HarnessError("REACTION_LIMIT", "Chat distinct reaction limit reached.", "Choose an existing reaction.")
    if mine == after:
        raise HarnessError("NO_CHANGE", "Selection already matches.", "No write needed.")
    return after


async def prepare(app, effect, args, user):
    from pyrogram import raw
    from ..core.policy import verified_peer
    mid = checked_id(args.get("message_id"))
    chat = int(effect["chat_id"])
    msg = await _fetch(app, chat, mid)
    topic = getattr(msg, "message_thread_id", None)
    if effect["topic"] is not None and topic != effect["topic"]:
        raise HarnessError("TOPIC_MISMATCH", "Unexpected topic.", "Verify the target message.")
    from ..core.views import review_context
    effect["target_context"] = review_context(msg)
    counts, before = state(msg)
    mode, value = args.get("mode"), args.get("reaction")
    rules = await policy(app, chat, user)
    after = change(mode, value, counts, before, rules)
    effect.update(message_id=str(mid), topic=topic, before=before, after=after, mode=mode, reaction=value)
    items: list[raw.base.Reaction] = []
    for key in after:
        if key.startswith("custom:"):
            items.append(raw.types.ReactionCustomEmoji(document_id=int(key[7:])))
        else:
            items.append(raw.types.ReactionEmoji(emoticon=key))
    # In this fork [] writes a trailing TL vector while leaving its presence bit unset.
    query = raw.functions.messages.SendReaction(peer=await verified_peer(app, effect), msg_id=mid, reaction=items or None)
    query.write()  # Fail serialization before consuming the plan.
    return effect, query


async def execute(app, effect, query, data):
    data.update(message_id=effect["message_id"], expected=effect["after"])
    await app.invoke(query, retries=0, sleep_threshold=0)
    data.update(status="submitted_unverified")
    msg = await _fetch(app, int(effect["chat_id"]), int(effect["message_id"]))
    _, mine = state(msg)
    data.update(mine=mine)
    if mine == effect["after"] and getattr(msg, "message_thread_id", None) == effect["topic"]:
        data.update(status="verified", verification="own_reactions")
