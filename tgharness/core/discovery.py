"""Local CLI discovery. No registry entry is permission to invoke an operation."""
import argparse
import re
import shlex
from functools import lru_cache

from .errors import HarnessError
from .operations import OPERATIONS
from .refs import ADDRESS_OPS, AUTO_OPS, SEARCH_OPS
from .views import VIEWS

# Canonical command names, not raw Client methods or aliases.
LIMIT_COMMANDS = ("limits", "limits-set")
LOCAL = {
    "limits": "Inspect configured and effective session budgets, temporary expiry, remaining units, refill and Telegram cooldown.",
    "limits-set": "Set persistent budgets, apply a temporary profile with ttl, clear the profile or reset. Session-wide; keeps usage and waits.",
    "schema": "Inspect one command’s inputs, limits and output before constructing arguments.",
    "examples": "Get argument arrays and sample inputs for one command, without executing it.",
    "commands": "Find agent commands by keyword or effect, without logging in.",
    "miniapp": "Inspect a Mini App link locally. Does not open the app or verify the bot.",
    "doctor": "Inspect local readiness without checking live authorization.",
    "account status": "Inspect one account locally; --check verifies its identity online.",
    "receipt": "Look up a local plan after an uncertain result. Never resends.",
}
READS = {
    "wallet": "Validate an address or draft a Gram transfer offline. Only --lookup shares it with toncenter.com for mainnet reads.",
    "watch": "Stream live events from one opted-in account as NDJSON.",
    "wait": "Wait for the first new message in one chat, including outgoing messages.",
    "batch": "Pipe JSON on stdin for independent reads on one explicit account.",
    "me": "Get the current Telegram identity, not the account registry.",
    "account list": "List configured accounts and runtime state, not proof of authorization.",
    "history": "Read a chronological or newest-first page from one chat.",
    "resolve": "Verify a public or private t.me message, topic or comment link and suggest read actions.",
    "context": "Read a message and selected context. Use focus to avoid chronological neighbors.",
    "get-messages": "Fetch exact message IDs; prefer context for a link.",
    "get-chat": "Read chat metadata without loading history.",
    "methods": "Find names in the installed Client API; not a list of agent permissions.",
    "describe": "Inspect one Client method signature without invoking that method.",
}
WRITES = {
    "miniapp-run": "Review one Mini App launch. Sends Telegram identity to a trusted app and runs JavaScript.",
    "schedule": "Review one plain text for the Telegram scheduled queue, not immediate delivery.",
    "reschedule": "Review changing only the time of your queued text.",
    "cancel-scheduled": "Review cancelling your queued text, not deleting a sent message.",
    "save-draft": "Review saving unsent plain text; create only unless an exact replacement version is supplied.",
    "clear-draft": "Review clearing one unsent plain draft. Never sends a message.",
    "send-poll": "Review one regular poll with ordered options, anonymous by default.",
    "close-poll": "Review permanently closing your own open regular poll.",
    "manage-folder": "Review creating a private folder, changing one override or deleting only a filter.",
    "manage-topic": "Review one forum topic creation, rename, closure or reopening, never General.",
    "save-message": "Review saving one source message with attribution to this account only.",
    "forward-message": "Review one native forward with source attribution; destination first.",
    "copy-message": "Review one native copy without the forward header; destination first.",
    "edit-message": "Review replacing your plain text after comparing before and after.",
    "delete-message": "Review deleting one message for self or everyone; no implicit scope.",
    "react": "Review adding, replacing or removing your own reaction. No paid reactions.",
    "send": "Preview a plain text message or reply; execution needs one approved plan.",
    "send-album": "Preview one ordered outbox album from JSON on stdin; execution needs one approved plan.",
    "send-media": "Preview a staged attachment; use upload for a document.",
    "send-rich": "Preview native rich blocks piped as JSON; execution needs one approved plan.",
    "upload": "Preview a staged document; execution needs one approved plan.",
}


def catalog():
    rows = {name: ("local", text) for name, text in LOCAL.items()}
    rows.update({name: ("read", text) for name, text in READS.items()})
    rows.update({name: ("reviewed_write", text) for name, text in WRITES.items()})
    for name, spec in OPERATIONS.items():
        if spec.effect == "read":
            rows[name.replace("_", "-")] = (spec.effect, spec.help)
    return rows


def commands(query="", effect=None):
    terms = query.casefold().split()
    return [{"name": name, "effect": mode, "summary": text}
            for name, (mode, text) in sorted(catalog().items())
            if (not effect or effect == mode) and all(word in (name + " " + text).casefold() for word in terms)]

SAMPLES = {
    "miniapp-run": ("miniapp-run 74 Store https://shop.example.org --dry-run",),
    "watch": ("watch --chat @example --new --edits --timeout 1 --limit 3",
              "watch --chat @example --consumer monitor --timeout 1 --limit 1"),
    "wait": ("wait --chat @example --timeout 1",),
    "schedule": ("schedule 73 --text-stdin --at TOMORROW --dry-run",),
    "reschedule": ("reschedule 73 99 --at TOMORROW --dry-run",),
    "cancel-scheduled": ("cancel-scheduled 73 99 --dry-run",),
    "save-draft": ("save-draft 73 --text-stdin --dry-run",),
    "clear-draft": ("clear-draft @example --topic 7 --dry-run",),
    "send-poll": ("send-poll @example 'When?' Morning Evening --multiple-choice --open-period 600 --dry-run",),
    "close-poll": ("close-poll @example 85 --dry-run",),
    "batch": ("batch",),
    "limits": ("limits",),
    "limits-set": ("limits-set --read 30 --write 10", "limits-set --profile conservative --ttl 30m",
                   "limits-set --clear-profile"),
    "commands": ("commands search --effect read", "commands --effect reviewed_write"),
    "schema": ("schema history", "schema account status"), "examples": ("examples send",),
    "wallet": ("wallet 0:" + "01" * 32,),
    "miniapp": ("miniapp https://t.me/ExampleBot/Store",),
    "doctor": ("doctor",), "account status": ("account status work",),
    "receipt": ("receipt 11111111111111111111111111111111",),
    "me": ("me",), "account list": ("account list",),
    "history": ("--view auto history @example --limit 10", "--view detail history @example --fields id,text,entities",
                "--view brief history @example --refs --limit 5"),
    "resolve": ("resolve https://t.me/example/42", "resolve t.me/c/1234567890/7/42",
                "resolve 'https://t.me/channel/66?comment=43'"),
    "context": ("--view detail context https://t.me/example/7/42 --parents 2 --around 1",
                "--view brief context https://t.me/example/7/42 --bundle",
                "--view auto context https://t.me/example/7/42 --focus auto"),
    "get-messages": ("get-messages 42 --chat -1001234567890 --replies 0",), "get-chat": ("get-chat @example",),
    "methods": ("methods history",), "describe": ("describe get_chat_history",),
    "send": ("send @example hello --dry-run", "send @example --text-stdin --reply-to 42 --topic 7 --dry-run"),
    "manage-folder": ("manage-folder create --title Project --peer-id 73 --dry-run",
                      "manage-folder add --folder-id 2 --peer-id 73 --dry-run",
                      "manage-folder remove --folder-id 2 --peer-id -77 --dry-run",
                      "manage-folder delete --folder-id 2 --dry-run"),
    "manage-topic": ("manage-topic @example create --title Project --dry-run",
                     "manage-topic @example rename --topic 17 --title Updates --dry-run",
                     "manage-topic @example close --topic 17 --dry-run",
                     "manage-topic @example reopen --topic 18 --dry-run"),
    "save-message": ("save-message -77 81 --dry-run",),
    "forward-message": ("forward-message @example -77 81 --topic 7 --dry-run",),
    "copy-message": ("copy-message @example -77 81 --dry-run",),
    "edit-message": ("edit-message @example 71 'Updated text' --dry-run",),
    "delete-message": ("delete-message -77 71 --scope self --dry-run",),
    "react": ("react @example 42 set 🔥 --dry-run",),
    "send-album": ("send-album @example --dry-run",),
    "send-media": ("send-media photo @example sample.png --caption Report --dry-run",),
    "send-rich": ("send-rich @example --dry-run",),
    "upload": ("upload @example report.pdf --caption Report --dry-run",),
}
RESULTS = {
    "miniapp-run": "a pending plan or a count of completed UI steps, not proof of settlement",
    "watch": "one envelope per match or deadline",
    "wait": "a brief message with ref or status=timeout",
    "schedule": "pending plan or queue receipt",
    "reschedule": "pending plan or queue time-change receipt",
    "cancel-scheduled": "pending plan or queue removal receipt",
    "save-draft": "pending plan or storage receipt",
    "clear-draft": "pending plan or clearance receipt",
    "send-poll": "pending plan or poll definition receipt",
    "close-poll": "pending plan or closure receipt",
    "manage-folder": "pending diff or folder receipt",
    "manage-topic": "pending plan or forum topic receipt",
    "save-message": "pending plan or verified saved address",
    "forward-message": "pending plan or content and attribution receipt",
    "copy-message": "pending plan or content and header removal receipt",
    "edit-message": "pending plan or exact text readback receipt",
    "delete-message": "pending plan or acknowledgement and local visibility receipt",
    "react": "pending plan or receipt verifying own reactions",
    "batch": "ordered item envelopes",
    "limits": "local rate status", "limits-set": "updated local rate status",
    "wallet": "Mainnet address validation or requested public TON data",
    "miniapp": "Unverified bot and app names, mode and presence of a start parameter",
    "commands": "command[]", "schema": "command contract", "examples": "example[]", "doctor": "diagnostics",
    "account status": "account status", "receipt": "plan status", "me": "user", "account list": "account[]",
    "history": "message[]", "resolve": "target", "context": "target, parents, before, after and unavailable",
    "get-messages": "message or message[]", "get-chat": "chat", "methods": "method[]", "describe": "method",
    "send-album": "pending plan or group receipt with ordered member statuses",
    "send-media": "pending plan or submission receipt",
    "send-rich": "pending plan or submission receipt",
    "send": "pending plan or submission receipt", "upload": "pending plan or submission receipt",
}
NOTES = {
    "watch": "Needs serve --events ACCOUNT. Use --chat; only explicit --mentions or --private may span chats. Replay requires one chat and consumer.",
    "wait": "Needs serve --events ACCOUNT. No history polling or replay; use changes to check gaps.",
    "schedule": "Use an explicit topic in forums. A verified scheduled_id is not a delivery ID.",
    "reschedule": "Use the id from history --scheduled. Check the original text and both times.",
    "cancel-scheduled": "Use the id from history --scheduled. Disappearance alone is not proof of cancellation.",
    "draft": "Private unsent content. A missing or incomplete dialog does not prove an empty draft.",
    "save-draft": "Read draft first. Only replace a plain draft with explicit permission. Do not retry.",
    "clear-draft": "Check the exact unsent text before approval. Do not retry.",
    "poll-results": "Null votes are unknown, not zero. Do not add option counts to infer total voters.",
    "send-poll": "Groups or anonymous channel polls. open_period starts on send, not approval.",
    "close-poll": "Irreversible. Review the poll ID, deadline and choices. Do not repeat.",
    "reactions": "mine is null if incomplete. Inspect custom_emoji for emoji --id or tg_emoji with download permission.",
    "saved": "Use only this account’s saved ID or saved reference, not the source message ID.",
    "manage-folder": "Check folders first. Removing unpins and excludes from dynamic rules. Never retry automatically.",
    "manage-topic": "Owner or Manage Topics admin only. Check topics before editing. Never retry an uncertain creation.",
    "save-message": "chat_id is the source. Only use the returned ref after verification.",
    "forward-message": "Check both peers. Never switch to copy if protected or denied.",
    "copy-message": "Removes the forward header only. The body can still identify the author.",
    "edit-message": "Plain text only. A changed message invalidates approval; preview again.",
    "delete-message": "self is unavailable in channels and supergroups. Never infer remote visibility or retry.",
    "react": "set replaces all your ordinary choices. Use reactions to check current limits.",
    "changes": ("For monitoring, not context recovery. Use inspect for one missing or edited message, "
                "history for a missing window. Start with from_now or backfill; save meta.next_cursor after processing. "
                "With since_last, process data and meta.updates before separate ACK of meta.ack instead. "
                "Optional recheck: check partial; silence says nothing beyond meta.coverage.checked."),
    "batch": 'Pipe {"requests":[{"id":"a","op":"identity"}]}. Omit account inside items. Check every item before retrying.',
    "commands": "Filter by keyword before requesting an individual schema.",
    "doctor": "Follow guidance.actor and reason. Confirm one alias; a default or session file does not prove identity.",
    "schema": "This describes CLI inputs for a single account, not a permission grant or an MCP tool.",
    "examples": "Use argv directly without shell interpolation. Replace sample aliases and IDs before use.",
    "me": "Compare the numeric ID, not just the username. Agent mode omits contact details.",
    "account list": "For a private readiness check prefer doctor. Do not expose local session paths.",
    "methods": "Use commands for supported agent actions. This is library inspection only.",
    "describe": "A method signature is not authorization to run it.",
    "get-chat": "Agent mode returns only identity fields. Use history for messages.",
    "capabilities": "One account and chat. Snapshot only, never approval.",
    "permissions": "Missing flags are unknown. Reported rights never authorize an action.",
    "members": "Check meta.visibility and meta.partial. A limited or denied view is not an empty group.",
    "album": "Only visible members are included. This does not save files.",
    "media-info": "Inspect size and protected-content status before requesting a file. This does not save files.",
    "replies": "A channel discussion can have a different chat and root ID. Inspect meta.root.",
    "thread": "For comments on a post, use replies instead of guessing a forum topic.",
    "history": "Use brief for scanning, detail for formatting. Optional max_tokens covers the compact JSON envelope. Keep account, chat and filters fixed.",
    "context": "Use focus alone for quote, direct reply, album, topic or auto. Bundle sequence_ids are not replies. Check meta.partial and data.unavailable.",
    "resolve": "For a known read use inspect or context directly. Never send private links to web search or switch accounts on denial.",
    "account status": "Only --check contacts Telegram; ask permission first. Compare identity.id, not the alias. Never switch on failure.",
    "receipt": "A timeout is not proof of failure. Check the original plan and destination instead of retrying.",
    "send": "Use --text-stdin for multiline UTF-8; trailing newlines count. A preview never sends; approval expires in five minutes.",
    "send-album": "2–10 photos/videos, subject to Telegram limits. Video metadata uses ffprobe. Do not retry a partial group.",
    "send-media": "Use an outbox basename. No sticker caption. Checks metadata, not remote bytes.",
    "upload": "Use a basename staged in outbox beside the config, not a URL or path. Verification checks document metadata, not remote bytes.",
    "probe-message": "Unavailable does not mean deleted. Check access before drawing conclusions.",
    "search": "Local mode checks a bounded sample, not the entire chat. Match keys fold ي/ك and ignore ZWNJ. Use local with near for neighbors only, or explain for server results.",
    "search-global": "Prefer search for a single chat. Pair each message ID with its chat ID.",
    "get-messages": "Prefer context for an unfamiliar link. Message IDs are scoped to a chat.",
    "inbox": "Read-only. Check latest, earlier, reasons and gaps. Absence is not proof of no replies.",
    "dialogs": "Use folder to limit scope. Check meta for incomplete scans.",
}
BOUNDS = {"parents": (0, 8), "around": (0, 10), "scan_limit": (1, 2000), "max_bytes": (2, 1048576),
          "max_tokens": (1, 262144)}
HELP = {
    "effect": "Local by default, Telegram reads, or actions requiring a reviewed plan.",
    "name": "Exact configured account alias, not a Telegram username.",
    "min_id": "Exclude message IDs at or below this bound; zero disables it.",
    "max_id": "Exclude message IDs at or above this bound; zero disables it.",
    "reverse": "Return older messages first.", "scheduled": "Read the Telegram queue: id is scheduled_id, date is due time. No cursor.",
    "replies": "Depth of nested replies to fetch. Use zero to request only the target.",
    "method": "Exact public Client method name, for example get_chat_history.",
    "disable_notification": "Use --silent for a notification without sound.",
    "caption": "Optional plain text caption; up to 1024 characters, or 2048 with Premium.",
    "query": "Search terms for this scope. Telegram controls matching.",
    "topic_id": "The selected forum's topic ID, not the chat ID.",
    "scope": "Required search scope: main, archived chats, or both.",
    "media_type": "Telegram media type. Use upload for documents. Stickers do not accept captions.",
    "media": "Restrict Telegram search to one server-supported filter.",
    "folder": "Select the main list, the archive, or both.",
    "chat_type": "Return only this type of chat.", "pinned_only": "Return only dialogs pinned in the selected folder.",
    "chat_id": "A chat ID as a decimal string or @username. Do not infer it from a display name.",
    "message_id": "Message ID within this chat.", "message_ids": "One ID, comma-separated IDs or a JSON array as one CLI argument.",
    "link": "Public or private t.me message link, including topic paths or ?comment=ID.",
    "topic": "Forum topic ID within the selected chat.", "reply_to_message_id": "Message ID in this destination and topic.",
    "file": "Staged basename only; Telegram account limits apply.", "plan_id": "Plan identifier returned by --dry-run.",
    "account": "Configured sender alias, not a numeric Telegram ID.",
    "view": "Use auto for per-message evidence, brief to scan or detail for the full projection.",
    "limit": "Maximum items in this page. Inspect meta.has_more before continuing.",
    "target": "Canonical name from commands. Use a space for nested commands.",
    "check": "Verify the selected identity online, only with permission.",
}


def _parser(root, name):
    # One adapter for argparse internals; tested against every advertised command.
    for word in name.split():
        sub = next(a for a in root._actions if isinstance(a, argparse._SubParsersAction))
        root = sub.choices[word]
    return root


def _arguments(root, name):
    spec = OPERATIONS.get(name.replace("-", "_"))
    global_keys = set()
    if name not in LOCAL and name not in ("account list", "wallet"):
        global_keys.add("account")
        if name not in ("batch", "miniapp-run"):
            global_keys.add("no_rate_limit")
    if name in LIMIT_COMMANDS:
        global_keys.add("account")
    if name == "account status":
        global_keys.add("no_rate_limit")
    if name in {"context", "history"} or (spec and spec.views):
        global_keys.add("view")
    for action in root._actions:
        if action.dest in global_keys:
            yield action, "global"
    for action in _parser(root, name)._actions:
        if name == "batch" and action.dest in {"operations", "stop_on_error"}:
            continue  # These belong only to the trusted operator CLI.
        if action.dest != "help":
            yield action, "option" if action.option_strings else "positional"


def _field(action, position, name):
    key = action.dest
    kind = "boolean" if action.nargs == 0 else "integer" if action.type is int else "string"
    prop = {"type": kind, "x-cli-position": position}
    if action.option_strings:
        prop["x-cli-flag"] = action.option_strings[0]
    if action.choices:
        prop["enum"] = list(action.choices)
    if key in {"dry_run", "text_stdin"}:
        prop["const"] = True
    elif action.default is not None:
        prop["default"] = action.default
    if key in BOUNDS:
        prop["minimum"], prop["maximum"] = BOUNDS[key]
    if key == "limit":
        prop.update(minimum=1, maximum=1000 if name == "history" else 100)
    if key == "at":
        from ..operations.scheduled import AT
        prop["pattern"] = AT
    if key in {"topic", "topic_id", "message_id", "scheduled_id", "reply_to_message_id"}:
        prop["minimum"] = 1
        if name in {"edit-message", "delete-message", "forward-message", "copy-message", "send-poll", "close-poll", "poll-results",
                    "saved", "save-message", "draft", "save-draft", "clear-draft", "schedule", "reschedule", "cancel-scheduled"}:
            prop["maximum"] = 2147483647
    if key in {"plan_id", "execute", "replace_version", "expect_version"}:
        prop["pattern"] = "^[0-9a-f]{32}$"
    if key == "text":
        prop.update(minLength=1, maxLength=4096, pattern=r"\S")
    if key == "caption":
        prop["maxLength"] = 2048
    if kind == "string" and (action.required or key == "account") and action.default != "":
        prop["minLength"] = 1
    if action.help or key in HELP:
        prop["description"] = action.help or HELP[key]
    if key == "view" and name.replace("-", "_") not in AUTO_OPS:
        prop["enum"] = ["brief", "detail"]
        prop["description"] = "Use brief for summaries or detail for additional fields."
    return prop


def _either(a, b):
    return {"oneOf": [{"required": [a]}, {"required": [b]}]}


def change_modes(props):
    # One standalone operation or a poll with at most one initialization option.
    choices = [{"required": [k]} for k in ("cursor", "ack", "status", "forget") if k in props]
    poll = [{"required": [k]} for k in ("from_now", "backfill", "since_last") if k in props]
    return choices + [{"anyOf": poll}]


@lru_cache(maxsize=4)
def _action_schema(name):
    # Use the same generated contracts even in base installs without the MCP extra.
    from ..cli import build_parser
    return schema(build_parser(), name)["input_schema"]


def receipt_input(plan_id):
    if not isinstance(plan_id, str) or len(plan_id) != 32:
        return None
    contract = _action_schema("receipt")
    field = contract["properties"]["plan_id"]
    if contract["required"] == ["plan_id"] and re.fullmatch(field["pattern"], plan_id):
        return {"plan_id": plan_id}
    return None


PAGE_FIELDS = {"history": "limit", "dialogs": "scan_limit", "unread": "scan_limit"}


def _valid_scalar(prop, value):
    # Only the flat, bounded read contracts in PAGE_FIELDS. No MCP import on CLI.
    if not prop or value not in prop.get("enum", (value,)):
        return False
    if prop["type"] == "integer":
        return type(value) is int and prop.get("minimum", value) <= value <= prop.get("maximum", value)
    if prop["type"] == "boolean":
        return type(value) is bool
    return (prop["type"] == "string" and isinstance(value, str) and
            prop.get("minLength", 0) <= len(value) <= prop.get("maxLength", len(value)))


def page_patch(name, args, correction):
    """Verify the merged read, but expose only a single generated integer."""
    stop = {"op": "stop"}
    key = PAGE_FIELDS.get(name)
    if not key or not isinstance(correction, dict) or correction.keys() != {key}:
        return stop
    contract = _action_schema(name)
    values = {k: v for k, v in args.items() if v is not None}
    if name == "history":
        if type(values.get("chat_id")) is int:
            values["chat_id"] = str(values["chat_id"])
        if "is_scheduled" in values:
            values["scheduled"] = values.pop("is_scheduled")
        if values.get("scheduled") and (values.get("refs") or "cursor" in values):
            return stop
    previous = values.get(key, 200 if key == "scan_limit" else 20)
    if type(previous) is not int or type(correction[key]) is not int or correction[key] >= previous:
        return stop
    values.update(correction)
    if not values.keys() >= set(contract["required"]):
        return stop
    for field, needed in contract.get("dependentRequired", {}).items():
        if field in values and not values.keys() >= set(needed):
            return stop
    if any(not _valid_scalar(contract["properties"].get(k), v) for k, v in values.items()):
        return stop
    return {"op": name, "patch": {key: correction[key]}}


def schema(root, name, *, delegated_account=None):
    mode, summary = catalog()[name]
    spec = OPERATIONS.get(name.replace("-", "_"))
    props, required = {}, []
    for action, position in _arguments(root, name):
        props[action.dest] = _field(action, position, name)
        if action.required or ((name in WRITES or name in LIMIT_COMMANDS or name in ("draft", "saved", "folders", "wait", "watch", "capabilities", "emoji-pack")) and action.dest == "account"):
            required.append(action.dest)
    inputs = {"$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object",
              "properties": props, "required": required, "additionalProperties": False}
    if name == "miniapp-run":
        props["steps"].update(maxLength=2048)
    if name == "wallet":
        inputs["dependentRequired"] = {"to": ["grams"], "grams": ["to"]}
        inputs["not"] = {"required": ["to", "lookup"]}
    if name == "profile":
        from .public_tools import APP_NAME
        props["miniapp"].update(maxLength=64, pattern=f"^(@main|{APP_NAME})$")
    if name == "context":
        inputs["not"] = {"required": ["focus"], "anyOf": [
            {"required": ["parents"]}, {"required": ["around"]},
            {"required": ["bundle"], "properties": {"bundle": {"const": True}}}]}
    if name == "emoji-pack":
        props["limit"].update(maximum=48)
        props["after"].update(minimum=1)
        props["query"].update(minLength=1, maxLength=128)
        inputs["dependentRequired"] = {"after": ["pack_version"]}
    if name in ("wait", "watch"):
        props["timeout"].update(minimum=1, maximum=300)
    if name == "watch":
        props["consumer"].update(pattern="^[A-Za-z0-9_-]{1,48}$", maxLength=48)
        props["cursor"].update(minLength=1, maxLength=80)
        inputs["dependentRequired"] = {"consumer": ["chat_id"], "cursor": ["consumer"]}

        def enabled(key):
            return {"required": [key], "properties": {key: {"const": True}}}
        inputs["anyOf"] = [{"required": ["chat_id"]}, enabled("mentions"), enabled("private")]
        inputs["not"] = {"anyOf": [
            {"allOf": [{"anyOf": [enabled("deletes"), enabled("reactions")]},
                       {"anyOf": [enabled(k) for k in ("files", "mentions", "replies")]}]},
            {"allOf": [enabled("private"), enabled("deletes")]},
        ]}
    if name == "folders":
        props["folder_id"].update(minimum=2, maximum=2147483647)
        props["query"].update(minLength=1, maxLength=128, pattern=r"\S")
        props["view"]["description"] = "Detail includes pinned, included and excluded chat IDs."
    if name == "saved":
        props["query"].update(minLength=1, maxLength=512, pattern=r"\S")
        props["ref"].update(minLength=1, maxLength=160)
        inputs["not"] = {"anyOf": [{"required": [a, b]} for a in ("ref", "message_id") for b in ("query", "cursor")]
                         + [{"required": ["ref", "message_id"]}]}
    if name.replace("-", "_") in SEARCH_OPS:
        inputs["dependentRequired"] = {"tokenizer": ["max_tokens"]}
    if name == "search":
        props["scan_limit"].update(maximum=100)
        props["query"]["description"] = "Telegram query, or a nonempty substring for local mode."
        inputs["if"] = {"required": ["local"], "properties": {"local": {"const": True}}}
        inputs["then"] = {"required": ["query"], "properties": {"query": {"pattern": r"[^\s\u200c]"}}}
        inputs["else"] = {"not": {"anyOf": [{"required": [k]} for k in ("scan_limit", "near")]}}
        props["near"].update(minimum=1, maximum=2147483647)
        for side in ("before", "after"):
            props[side].update(minimum=0, maximum=49)
            inputs["dependentRequired"][side] = ["near"]
        conflicts = [{"required": [k]} for k in ("scan_limit", "from_user", "media", "since", "until")]
        conflicts.append({"required": ["before", "after"], "properties": {"before": {"const": 0}, "after": {"const": 0}}})
        inputs["then"].update({"if": {"required": ["near"]}, "then": {"not": {"anyOf": conflicts}}})
    if name == "inbox":
        props["scan_limit"].update(minimum=1, maximum=100)
        props["rpc_limit"].update(minimum=2, maximum=8)
        inputs["if"] = {"required": ["folder"], "properties": {"folder": {"const": "all"}}}
        inputs["then"] = {"properties": {"scan_limit": {"minimum": 2}, "rpc_limit": {"minimum": 3}}}
    if name == "changes":
        required.append("account")
        props["consumer"].update(pattern="^[A-Za-z0-9_-]{1,48}$", maxLength=48)
        props["backfill"].update(minimum=1, maximum=100)
        props["recheck"].update(minimum=1, maximum=32)
        inputs["dependentSchemas"] = {"recheck": {"anyOf": [{"required": [k]} for k in
                                                          ("since_last", "ack", "status", "forget")]}}
        props["max_bytes"].update(maximum=262144, default=32768)
        props["limit"]["description"] = "Visible messages scanned before filters; pending retries replay the original page."
        for key in ("ack", "forget"):
            props[key]["pattern"] = "^[a-f0-9]{32}$"
        for key in ("status", "from_now", "since_last"):
            props[key].pop("default", None)
            props[key]["const"] = True
        inputs["oneOf"] = change_modes(props)
        inputs["not"] = {"required": ["from_now", "backfill"]}
    if name == "batch":
        from .batch import request_schema
        props["requests"] = dict(request_schema(), **{"x-cli-position": "stdin"})
        required.extend(["account", "requests"])
    if name.replace("-", "_") in ADDRESS_OPS:
        # CLI accepts one address or two positional arguments, never both.
        inputs["if"] = {"properties": {"chat_id": {"pattern": r"^(?:m1:|(?:https://)?t\.me/)"}}}
        inputs["then"] = {"not": {"required": ["message_id"]}}
        inputs["else"] = {"required": ["message_id"]}
    if name == "limits-set":
        from .limits import OPTIONS, TTL_PATTERN
        for key, (_, low, high, _) in OPTIONS.items():
            props[key].update(minimum=low, maximum=high)
        props["ttl"].update(pattern=TTL_PATTERN, maxLength=3)
        for key in ("reset", "clear_profile"):
            props[key].pop("default", None)
            props[key]["const"] = True
        # Count the required account in each mode. A profile never edits the baseline.
        inputs.update({
            "minProperties": 2,
            "if": {"anyOf": [{"required": ["profile"]}, {"required": ["ttl"]}]},
            "then": {"required": ["profile", "ttl"], "maxProperties": 3},
            "else": {"if": {"anyOf": [{"required": ["reset"]}, {"required": ["clear_profile"]}]},
                     "then": {"maxProperties": 2}},
        })
    if name == "manage-folder":
        props["folder_id"].update(minimum=2, maximum=255)
        props["title"].update(minLength=1, maxLength=12, pattern=r"^(?=.*\S)[^\x00-\x1f\x7f]+$")
        props["peer_id"].update(pattern=r"^-?[1-9][0-9]{0,18}$")
        inputs["oneOf"] = [
            {"properties": {"action": {"const": "create"}}, "required": ["title", "peer_id"],
             "not": {"required": ["folder_id"]}},
            {"properties": {"action": {"enum": ["add", "remove"]}}, "required": ["folder_id", "peer_id"],
             "not": {"required": ["title"]}},
            {"properties": {"action": {"const": "delete"}}, "required": ["folder_id"],
             "not": {"anyOf": [{"required": ["title"]}, {"required": ["peer_id"]}]}},
        ]
    if name == "manage-topic":
        props["topic"].update(minimum=2, maximum=2147483647, description="Exact non-General topic ID; omit on create.")
        props["title"].update(minLength=1, maxLength=128, pattern=r"^(?=.*\S)[^\x00-\x1f\x7f]+$")
        inputs["oneOf"] = [
            {"properties": {"action": {"const": "create"}}, "required": ["title"], "not": {"required": ["topic"]}},
            {"properties": {"action": {"const": "rename"}}, "required": ["topic", "title"]},
            {"properties": {"action": {"enum": ["close", "reopen"]}}, "required": ["topic"], "not": {"required": ["title"]}},
        ]
    if name == "send-poll":
        props["question"].update(minLength=1, maxLength=255, pattern=r"\S")
        props["options"].update(type="array", minItems=2, maxItems=12, uniqueItems=True,
                                items={"type": "string", "minLength": 1, "maxLength": 100, "pattern": r"\S"})
        props["open_period"].update(minimum=5, maximum=2628000)
    if name == "send-album":
        from ..operations import send_album
        props["items"] = send_album.schema()
        required.append("items")
    if name == "send-media":
        from ..operations.send_media import KINDS
        props["media_type"]["enum"] = list(KINDS)
        inputs["if"] = {"properties": {"media_type": {"const": "sticker"}}}
        inputs["then"] = {"not": {"required": ["caption"]}}
    if name == "send-rich":
        from ..operations.rich_send import describe
        describe(inputs)
    if name in WRITES:
        if "expect_version" in props and "reply_to_message_id" in props:
            inputs["dependentRequired"] = {"expect_version": ["reply_to_message_id"]}
        if delegated_account:
            props["account"]["const"] = delegated_account
            inputs["allOf"] = [{"not": {"required": ["dry_run", "execute"]}}]
            summary = "Executes immediately unless --dry-run or --execute is supplied. " + summary
        else:
            inputs["allOf"] = [_either("dry_run", "execute")]
        if name in ("send", "save-draft", "schedule"):
            inputs["allOf"].append(_either("text", "text_stdin"))
    extra = {"write_mode": "auto"} if delegated_account and name in WRITES else {}
    if name == "history":
        inputs["dependentRequired"] = {"fields": ["view"], "max_bytes": ["view"],
                                       "max_tokens": ["view"], "tokenizer": ["max_tokens"]}
        inputs["not"] = {"required": ["scheduled"], "properties": {"scheduled": {"const": True}},
                         "anyOf": [{"required": ["cursor"]}, {"required": ["refs"], "properties": {"refs": {"const": True}}}]}
        inputs["if"] = {"required": ["with_version"], "properties": {"with_version": {"const": True}}}
        inputs["then"] = {"not": {"anyOf": [{"required": ["fields"]},
                                             {"required": ["scheduled"], "properties": {"scheduled": {"const": True}}}]}}
        extra["fields"] = {view: sorted(fields) for view, fields in VIEWS.items()}
    output = spec.output if spec else RESULTS[name]
    caveat = NOTES.get(name, "")
    if "cursor" in props and name != "changes":
        caveat += " Continue only with meta.next_cursor from the same scope."
    return {"name": name, "effect": mode, "description": f"{summary.rstrip('.')}. Returns {output}. {caveat}".strip(),
            **extra, "input_schema": inputs, "output": output, "examples_command": "tgharness --agent --json examples " + name}


def examples(root, name):
    spec = OPERATIONS.get(name.replace("-", "_"))
    recipes = (spec.example,) if spec else SAMPLES[name]
    if name == "saved":
        recipes += ("saved طرح", "saved --ref m1:202:202:91")
    if name == "search":
        recipes += ("search -1001234567890 میرسیم --local --scan-limit 20 --refs --limit 3",
                    "search -1001234567890 میکنم --local --near 42 --before 2 --after 2")
    if name == "changes":
        recipes += ("changes -1001234567890 --consumer monitor --since-last --from-now --recheck 10",)
    results = []
    for recipe in recipes:
        argv = ["--agent", "--json"]
        if name in LIMIT_COMMANDS or (name not in LOCAL and name not in ("account list", "wallet")):
            argv.extend(["--account", "work"])
        if name in ("schedule", "reschedule"):
            from datetime import datetime, timedelta, timezone
            tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
            recipe = recipe.replace("TOMORROW", tomorrow.strftime("%Y-%m-%dT%H:%M:%SZ"))
        argv.extend(shlex.split(recipe))
        parsed = root.parse_args(argv)
        values = {}
        for action, _ in _arguments(root, name):
            value = getattr(parsed, action.dest)
            if value is None or value is False or (value == action.default and not action.required):
                continue
            if isinstance(value, list) and action.dest != "options":
                value = (" " if action.dest == "target" else ",").join(map(str, value))
            elif action.type is not int and type(value) is int:
                value = str(value)
            values[action.dest] = value
        item = {"argv": ["tgharness", *argv], "input": values}
        if name == "batch":
            import json
            from .config import config
            values["requests"] = [{"id": "recent", "op": "history", "args": {"chat_id": "-1001234567890", "limit": 2}},
                                  {"id": "pins", "op": "pinned", "args": {"chat_id": "-1001234567890", "limit": 1}}][:config.batch_items]
            item["stdin"] = json.dumps({"requests": values["requests"]}, separators=(",", ":"))
        if name == "send-album":
            import json
            values["items"] = [{"media_type": "photo", "file": "sample.png", "caption": "Overview"},
                               {"media_type": "video", "file": "clip.mp4", "caption": "Details"}]
            item["stdin"] = json.dumps({"items": values["items"]}, separators=(",", ":"))
        if name == "send-rich":
            import json
            values["rich_message"] = {"rtl": True, "blocks": [
                {"type": "heading", "text": "گزارش"},
                {"type": "paragraph", "text": [{"type": "bold", "text": "آماده"}, " ",
                    {"type": "link", "text": "منبع", "url": "https://example.org/"}]},
                {"type": "quote", "text": "متن نقل قول"},
                {"type": "table", "header": True, "rows": [["موضوع", "تعداد"], ["درس", "۲"]]},
            ]}
            item["stdin"] = json.dumps(values["rich_message"], ensure_ascii=False)
        if values.get("text_stdin"):
            item["stdin"] = "سلام\nگزارش آماده‌ست"
        results.append(item)
    return results


def discover(root, args, *, delegated_account=None):
    if args.command == "commands":
        return commands(args.query, args.effect)
    name = " ".join(args.target)
    if name not in catalog():
        raise HarnessError("UNKNOWN_COMMAND", "Not an agent command.", "Run tgharness --agent --json commands.")
    return schema(root, name, delegated_account=delegated_account) if args.command == "schema" else examples(root, name)
