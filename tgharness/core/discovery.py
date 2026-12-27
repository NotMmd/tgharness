"""Local CLI discovery. No registry entry is permission to invoke an operation."""
from .operations import OPERATIONS

# Canonical command names, not raw Client methods or aliases.
LOCAL = {
    "commands": "Find agent commands by keyword or effect, without logging in.",
    "doctor": "Inspect local readiness without checking live authorization.",
    "account status": "Inspect one account locally; --check verifies its identity online.",
    "receipt": "Look up a local plan after an uncertain result. Never resends.",
}
READS = {
    "me": "Get the current Telegram identity, not the account registry.",
    "account list": "List configured accounts and runtime state, not proof of authorization.",
    "history": "Read a chronological or newest-first page from one chat.",
    "resolve": "Check a Telegram message link and identify the destination.",
    "context": "Read one linked message with its reply chain and neighbors.",
    "get-messages": "Fetch exact message IDs; prefer context for a link.",
    "get-chat": "Read chat metadata without loading history.",
    "methods": "Find names in the installed Client API; not a list of agent permissions.",
    "describe": "Inspect one Client method signature without invoking that method.",
}
WRITES = {
    "send": "Preview a plain text message or reply; execution needs one approved plan.",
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
