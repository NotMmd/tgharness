"""Optional offline token counting. Only explicit, local preparation fetches ranks."""
import hashlib
import json
import os
import sys
import tempfile
from functools import lru_cache
from pathlib import Path
from threading import Lock

from .errors import HarnessError
from .views import VIEWS

# SHA-256 of compact [pattern, hex tokens in rank order], not a pickle or plugin.
DIGESTS = {
    "o200k_base": "744f227610dcd350b7a2698517845be50dd57eb8c166d1e39d19258738fedcf8",
    "cl100k_base": "6116d451062ef4e4a9e671cafbc438e881776759c605078156ae749f2c56d449",
}
ROOT = Path(sys.prefix) / "share" / "tgharness"
_LOCK = Lock()


def _prepare(name):
    from tiktoken_ext import openai_public

    spec = getattr(openai_public, name)()
    ranks = spec["mergeable_ranks"]
    tokens = [t.hex() for t in sorted(ranks, key=ranks.get)]
    blob = json.dumps([spec["pat_str"], tokens], separators=(",", ":")).encode("ascii")
    if hashlib.sha256(blob).hexdigest() != DIGESTS[name]:
        raise ValueError("Unexpected tokenizer data; check the installed tiktoken version.")
    ROOT.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(dir=ROOT, delete=False)
    tmp = Path(stream.name)
    try:
        with stream:
            stream.write(blob)
        os.replace(tmp, ROOT / (name + ".json"))
    finally:
        tmp.unlink(missing_ok=True)


@lru_cache(maxsize=2)
def _load(name):
    try:
        import tiktoken
        with (ROOT / (name + ".json")).open("rb") as fp:
            blob = fp.read(4 * 1024 * 1024)
        if hashlib.sha256(blob).hexdigest() != DIGESTS[name]:
            raise ValueError
        pattern, tokens = json.loads(blob)
        return tiktoken.Encoding(name, pat_str=pattern, special_tokens={},
                                 mergeable_ranks={bytes.fromhex(t): i for i, t in enumerate(tokens)})
    except (ImportError, OSError, ValueError):
        raise HarnessError("TOKENIZER_UNAVAILABLE", "Local tokenizer not prepared.",
                           "Install tgharness[tokens] and run python -m tgharness.core.budget prepare "
                           + name + " in the executing environment, or omit the token budget.") from None


def encoding(name):
    if not isinstance(name, str) or name not in DIGESTS:
        raise HarnessError("INVALID_ARGUMENT", "Unknown tokenizer.", "Use o200k_base or cl100k_base.")
    with _LOCK:  # Prevent two simultaneous cold loads of the same vocabulary.
        return _load(name)


def validate(options, account_count):
    limit = options.get("max_tokens")
    if (type(limit) is not int or not 1 <= limit <= 262144 or account_count != 1
            or options.get("view") not in tuple(VIEWS)):
        raise HarnessError("INVALID_ARGUMENT", "Invalid token budget, view or account scope.",
                           "Use one account, --view auto, brief or detail and --max-tokens 1..262144.")
    return encoding(options.get("tokenizer") or "o200k_base")


def _measure(page, encoder):
    # Count the counter too. Digit groups change at e.g. 1000 tokens.
    meta = page["meta"]
    meta["tokens"] = 0
    for _ in range(5):
        payload = json.dumps(page, ensure_ascii=False, separators=(",", ":"))
        count = len(encoder.encode_ordinary(payload))
        # For both supported tokenizers a longer integer cannot cost less than 0.
        if count > meta["max_tokens"] or count == meta["tokens"]:
            return count
        meta["tokens"] = count
    raise HarnessError("TOKEN_COUNT_FAILED", "Unstable token count.", "Try a smaller page.")


def fit(result, options, account, encoder, transport, *, operation="history"):
    """Fit one finalized logical response, without mutating a shared daemon read."""
    from .history import _cursor

    cap = options["max_tokens"]
    rows = result["data"]
    meta = dict(result["meta"], operation=operation, transport=transport, tokenizer=encoder.name,
                max_tokens=cap, token_scope="compact_envelope")
    if operation == "history":
        ids = meta.pop("_page_ids")
        scope = meta.pop("_page_scope")
    else:
        from ..operations.pages import _token, page_scope
        identity, keys, positions = meta.pop("_page_resume")
        scope = page_scope(operation, options, identity)
    full = {**result, "meta": meta}
    if _measure(full, encoder) <= cap:
        return full

    # Try only complete prefixes. No extra Telegram call, no re-encoding every row prefix.
    scheduled = options.get("is_scheduled", False)
    low, high, best = 1, len(rows) - 1, None
    while low <= high:
        n = (low + high) // 2
        prefix = rows[:n]
        info = dict(meta, collected=n, truncated=True, has_more=True, warning="Token budget reached.")
        if scheduled:
            info.update(next_cursor=None, warning="Scheduled history cannot resume; increase the limit or budget.")
        elif operation == "history":
            info["next_cursor"] = _cursor(scope, ids[n - 1])
        else:
            info["next_cursor"] = _token(scope, keys, len(keys) - len(rows) + n, positions)
            chats = {row["chat_id"] for row in prefix}
            info["chats"] = {k: v for k, v in meta["chats"].items() if k in chats}
        if "senders" in info:
            seen = {row.get("sender_id") for row in prefix}
            info["senders"] = {k: v for k, v in meta["senders"].items() if k in seen}
            if not info["senders"]:
                del info["senders"]
        candidate = {**result, "data": prefix, "meta": info}
        if _measure(candidate, encoder) <= cap:
            best, low = candidate, n + 1
        else:
            high = n - 1
    if best is None:
        raise HarnessError("ITEM_TOO_LARGE" if rows else "BUDGET_TOO_SMALL",
                           "No complete page fits the token budget.",
                           "Increase max_tokens or reduce fields. Retry with the same cursor.")
    return best


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Prepare public tiktoken data in this Python environment.")
    parser.add_argument("action", choices=["prepare"])
    parser.add_argument("name", choices=list(DIGESTS))
    args = parser.parse_args()
    try:
        _prepare(args.name)
        print("Ready:", encoding(args.name).name)
    except ImportError:
        parser.error("Install tgharness[tokens] in this environment first.")
    except (OSError, ValueError, HarnessError):
        parser.error("Could not prepare verified ranks. Check network, environment permissions and package version.")
