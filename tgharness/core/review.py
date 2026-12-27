"""Short-lived local review queue. Telegram clients never grant permission."""
from contextlib import contextmanager, closing
import json
import os
import sqlite3
import time
import uuid

from .errors import HarnessError

TTL = 300


@contextmanager
def _ledger(cfg):
    folder = cfg.config_path.parent / ("." + cfg.config_path.name + ".reviews")
    folder.mkdir(mode=0o700, exist_ok=True)
    info = folder.lstat()
    path = folder / "plans.db"
    if (folder.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077
            or path.is_symlink()):
        raise HarnessError("UNSAFE_STORAGE", "Cannot use review storage.", "Check local permissions.")
    with closing(sqlite3.connect(path, timeout=1)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA secure_delete=ON")
        db.execute("CREATE TABLE IF NOT EXISTS plans (id TEXT PRIMARY KEY, expires INTEGER, "
                   "effect TEXT, state TEXT, receipt TEXT)")
        db.execute("BEGIN IMMEDIATE")
        now = int(time.time())
        db.execute("DELETE FROM plans WHERE expires <= ?", (now - 86400,))
        db.execute("UPDATE plans SET state='expired', effect=NULL WHERE expires <= ? AND effect IS NOT NULL", (now,))
        yield db


def preview(cfg, effect):
    key = uuid.uuid4().hex
    expires = int(time.time()) + TTL
    with _ledger(cfg) as db:
        db.execute("INSERT INTO plans VALUES (?, ?, ?, 'pending', NULL)", (key, expires, json.dumps(effect)))
    return {"status": "pending", "plan_id": key, "expires_at": expires, "effect": effect,
            "next_action": "Ask the operator to review locally with tgharness approve " + key}
