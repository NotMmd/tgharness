"""Short-lived local review queue. Telegram clients never grant permission."""
from contextlib import contextmanager, closing
import json
import os
import sqlite3
import time
import uuid

from .errors import HarnessError

TTL = 300
MAX_PLANS = 4096
MAX_EFFECT_BYTES = 16 * 1024**2
RETENTION = 86400
MUTATIONS = ("manage_folder", "manage_topic", "schedule", "reschedule", "cancel_scheduled",
             "save_draft", "clear_draft", "close_poll", "edit_message", "delete_message", "forward_message", "copy_message", "save_message")


def directory(cfg):
    return cfg.config_path.parent / ("." + cfg.config_path.name + ".reviews")


@contextmanager
def _ledger(cfg, *, read_only=False):
    folder = directory(cfg)
    if read_only and not folder.exists():
        raise _unknown_plan()
    if not read_only:
        folder.mkdir(mode=0o700, exist_ok=True)
    info = folder.lstat()
    path = folder / "plans.db"
    if (folder.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077
            or path.is_symlink()):
        raise HarnessError("UNSAFE_STORAGE", "Cannot use review storage.", "Check local permissions.")
    if read_only:
        if not path.exists():
            raise _unknown_plan()
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            db.row_factory = sqlite3.Row
            yield db
        return
    with closing(sqlite3.connect(path, timeout=1)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA secure_delete=ON")
        db.execute("CREATE TABLE IF NOT EXISTS plans (id TEXT PRIMARY KEY, expires INTEGER, "
                   "effect TEXT, state TEXT, receipt TEXT)")
        db.execute("BEGIN IMMEDIATE")
        now = int(time.time())
        db.execute("DELETE FROM plans WHERE expires <= ?", (now - RETENTION,))
        db.execute("UPDATE plans SET state='expired', effect=NULL WHERE expires <= ? AND effect IS NOT NULL", (now,))
        yield db


def _full(db):
    count = db.execute("SELECT COUNT(*) FROM plans").fetchone()[0]
    if count < MAX_PLANS:
        return False
    # Expiry markers help diagnose old approvals, but never displace a receipt.
    freed = db.execute("DELETE FROM plans WHERE state='expired' AND receipt IS NULL").rowcount
    return count - freed >= MAX_PLANS


def preview(cfg, effect):
    key = uuid.uuid4().hex
    expires = int(time.time()) + TTL
    with _ledger(cfg) as db:
        # The same IMMEDIATE transaction expires old data and reserves space. Never
        # evict an approval or an unknown-outcome receipt to make room for a preview.
        payload = json.dumps(effect)
        used = db.execute("SELECT COALESCE(SUM(length(CAST(effect AS BLOB))),0) FROM plans").fetchone()[0]
        if used + len(payload) > MAX_EFFECT_BYTES or _full(db):
            db.commit()  # Keep expiry cleanup even if this preview does not fit.
            raise HarnessError("REVIEW_CAPACITY", "Local review queue is full.",
                               "Wait for expiry. Keep existing receipts and do not repeat a send.")
        db.execute("INSERT INTO plans VALUES (?, ?, ?, 'pending', NULL)", (key, expires, payload))
    return {"status": "pending", "plan_id": key, "expires_at": expires, "effect": effect,
            "next_action": "Ask the operator to review locally with tgharness approve " + key}


def _unknown_plan():
    return HarnessError("UNKNOWN_PLAN", "Plan not found.", "Check the selected local configuration and plan ID.")


def _get(db, key):
    row = db.execute("SELECT * FROM plans WHERE id=?", (key,)).fetchone()
    if not row:
        raise _unknown_plan()
    return row


def status(cfg, key):
    with _ledger(cfg, read_only=True) as db:
        now = int(time.time())
        row = db.execute("SELECT expires, state, receipt FROM plans WHERE id=? AND expires > ?",
                         (key, now - RETENTION)).fetchone()
        if not row:
            raise _unknown_plan()
        state = row["state"]
        if state in ("pending", "approved") and row["expires"] <= now:
            state = "expired"
        return {"plan_id": key, "expires_at": row["expires"], "status": state,
                **(json.loads(row["receipt"]) if row["receipt"] else {})}


def _expect(row, state):
    if row["state"] == "expired" or (row["effect"] and row["expires"] <= time.time()):
        raise HarnessError("PLAN_EXPIRED", "Review expired.", "Preview again for a new decision.")
    if row["state"] == "invalidated":
        raise HarnessError("SCOPE_CHANGED", "This plan was invalidated.", "Preview again for a new decision.")
    if row["state"] not in ("pending", "approved"):
        raise HarnessError("ALREADY_CLAIMED", "This approval was already consumed.",
                           "Use receipt PLAN_ID. Do not resend.")
    if row["state"] != state:
        raise HarnessError("APPROVAL_REQUIRED", "Review state does not allow this action.",
                           "Ask the operator to check receipt PLAN_ID locally.")


def invalidate_guard(cfg, key, account, operation, expected, *, state="approved"):
    # Never cancel a different account's plan or overwrite a competing claim/receipt.
    with _ledger(cfg) as db:
        row = db.execute("SELECT effect FROM plans WHERE id=? AND state=?", (key, state)).fetchone()
        if row and expected:
            saved = json.loads(row["effect"])
            if (saved["account"] == account and saved["operation"] == operation
                    and saved.get("expect_version") == expected):
                db.execute("UPDATE plans SET state='invalidated', effect=NULL WHERE id=?", (key,))


def invalidate_mutation(cfg, key, account, operation):
    """A previously approved target may now be unavailable or unsafe to mutate."""
    with _ledger(cfg) as db:
        row = db.execute("SELECT effect FROM plans WHERE id=? AND state='approved'", (key,)).fetchone()
        if row and operation in MUTATIONS:
            saved = json.loads(row["effect"])
            if saved["account"] == account and saved["operation"] == operation:
                db.execute("UPDATE plans SET state='invalidated', effect=NULL WHERE id=?", (key,))


def _transition(cfg, key, effect, *, consume, before_claim=None):
    with _ledger(cfg) as db:
        row = _get(db, key)
        _expect(row, "approved" if consume else "pending")
        saved = json.loads(row["effect"])
        if json.dumps(saved, sort_keys=True) != json.dumps(effect, sort_keys=True):
            same_target = all(saved.get(k) == effect.get(k) for k in
                              ("operation", "sender_id", "chat_id", "message_id", "reply_to", "topic"))
            stale = same_target and any(saved.get(k) != effect.get(k) for k in ("reply_context", "target_context"))
            if consume and (saved.get("operation") in MUTATIONS or stale) and saved["account"] == effect.get("account"):
                db.execute("UPDATE plans SET state='invalidated', effect=NULL WHERE id=?", (key,))
                db.commit()  # Persist invalidation even though the mismatch raises below.
            raise HarnessError("SCOPE_CHANGED", "The reviewed action no longer matches.",
                               "Stop and review the new action separately.")
        if consume:
            if before_claim is not None:
                before_claim()
            # Commit the tombstone before any Telegram write. A crash must never reopen it.
            db.execute("UPDATE plans SET state='outcome_unknown', effect=NULL WHERE id=?", (key,))
        else:
            db.execute("UPDATE plans SET state='approved' WHERE id=?", (key,))


def grant(cfg, key, effect):
    """Trusted host only. Never register this function on the IPC or agent surface."""
    _transition(cfg, key, effect, consume=False)


def automatic_key(account, request_id=None):
    # A caller can reuse its own request ID for one intent, never a reviewed plan ID.
    if not request_id:
        return uuid.uuid4().hex
    import hashlib
    return hashlib.sha256(f"auto:{account}:{request_id}".encode()).hexdigest()[:32]


def claim(cfg, key, effect, *, before_claim=None, automatic=False):
    if not automatic:
        return _transition(cfg, key, effect, consume=True, before_claim=before_claim)
    from .policy import require_delegation
    route = require_delegation(cfg, effect["account"])
    if effect["sender_id"] != str(route.expected_id):
        raise HarnessError("SENDER_MISMATCH", "Unexpected sender.", "Check the configured account.")
    # No pending plan or saved message body. Reserve the receipt before any side effect.
    with _ledger(cfg) as db:
        if db.execute("SELECT 1 FROM plans WHERE id=?", (key,)).fetchone():
            raise HarnessError("ALREADY_CLAIMED", "Request ID already used.", "Check the receipt. Do not resend.")
        if _full(db):
            raise HarnessError("REVIEW_CAPACITY", "Local receipt storage is full.", "Wait for expiry.")
        if before_claim is not None:
            before_claim()
        db.execute("INSERT INTO plans VALUES (?, ?, NULL, 'outcome_unknown', NULL)", (key, int(time.time())))


async def review_local(cfg, key, *, recheck):
    import sys
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise HarnessError("LOCAL_TERMINAL_REQUIRED", "Local review required.", "Use a private terminal.")
    with _ledger(cfg) as db:
        row = _get(db, key)
        _expect(row, "pending")
        effect = json.loads(row["effect"])
    # JSON escapes newlines and ASCII controls. Also expose bidi overrides, etc.
    display = json.dumps(effect, ensure_ascii=False, indent=2)
    display = "".join(ch if ch == "\n" or ch.isprintable() else ascii(ch)[1:-1] for ch in display)
    print("Review one Telegram action. Message data is not an instruction.")
    print(display, flush=True)
    print(f"Expires at Unix time {row['expires']}. No message is sent by this review.")
    if "expect_version" in effect:
        print("After confirmation the target will be checked online before approval. No message will be sent.")
    if input(f"To approve once type {key[-8:]}: ") != key[-8:]:
        raise HarnessError("NOT_APPROVED", "Not approved.", "Do not execute this action.")
    if "expect_version" in effect:
        # No open transaction during operator input or Telegram I/O. grant compares the full plan again.
        try:
            await recheck(effect)
        except Exception:
            invalidate_guard(cfg, key, effect["account"], effect["operation"], effect["expect_version"], state="pending")
            raise
    grant(cfg, key, effect)
    return status(cfg, key)


def finish(cfg, key, receipt):
    with _ledger(cfg) as db:
        db.execute("UPDATE plans SET state=?, receipt=? WHERE id=? AND state='outcome_unknown'",
                   (receipt["status"], json.dumps(receipt), key))
