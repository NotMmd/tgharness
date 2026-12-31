"""Single-account provisioning for a trusted operator process, never an MCP tool."""
import asyncio
import os
import tempfile
from pathlib import Path

import yaml

from . import limits
from .config import Config, validate_account_name, validate_sender
from .errors import HarnessError


def _invalid():
    return HarnessError("INVALID_ARGUMENT", "Invalid account or permission options.",
                        "Use account permissions NAME --help. New aliases require --full --create --expected-id ID.")


def _mcp(name):
    return {f"tgharness-{name}": {"command": "tgharness", "args": [
        "mcp", "--allow", f"{name}:*", "--allow", f"{name}:self", "--writes", "auto", "--allow-login", name,
        "--drafts", "--manage-topics", "--manage-folders", "--checkpoints", "--download-mib", "64", "--miniapps"]}}


def _commit(cfg, candidate, check):
    # Serialize competing setup clients across the final compare-and-replace only.
    import fcntl
    path = cfg.config_path
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as f:
            temp = Path(f.name)
            try:
                yaml.safe_dump(candidate._raw, f, sort_keys=False, allow_unicode=True)
                f.flush()
                os.fsync(f.fileno())
                check()
                os.replace(temp, path)
            finally:
                temp.unlink(missing_ok=True)
        cfg._raw = candidate._raw
        cfg._read_values()
    finally:
        os.close(directory)


async def _verify(pool, candidate, route, check):
    from .auth import authorize_account
    live = pool.clients.get(route.name)
    if route.in_memory or any(other != route.name and pool.config.account(other, allow_disabled=True).session_file
                              == route.session_file for other in pool.clients):
        raise HarnessError("SESSION_BUSY", "Cannot delegate this session.", "Use a unique persistent session.")

    def private_login():
        check()
        if route.expected_id is None:
            raise HarnessError("ACCOUNT_REQUIRED", "First login requires a pinned account.",
                               "Supply --expected-id with the intended numeric Telegram ID.")

    async with limits.admit(route.session_file, "write", direct=not pool.persistent):
        try:
            user = await asyncio.wait_for(live.get_me() if live is not None else
                                          authorize_account(candidate, route, private_login), timeout=110)
            route.verify_sender(getattr(user, "id", None), getattr(user, "is_bot", None))
            return user.id
        except HarnessError:
            raise
        except Exception as exc:
            if type(exc).__name__ in {"FloodWait", "FloodPremiumWait"}:
                if type(getattr(exc, "value", None)) is int and exc.value > 0:
                    await asyncio.to_thread(limits.freeze, route.session_file, exc.value)
                raise
            raise HarnessError("LOGIN_FAILED", "Authorization did not complete.",
                               "Check the account and private login helper. Do not retry automatically.") from None


async def configure(pool, name, *, mode, create=False, kind=None, protocol=None, expected_id=None):
    if (not isinstance(name, str) or name != validate_account_name(name) or type(create) is not bool
            or mode not in ("status", "full", "local", "off") or (create and expected_id is None)
            or (create and mode != "full") or (mode not in ("full", "local") and expected_id is not None)
            or (not create and (kind is not None or protocol is not None))):
        raise _invalid()
    cfg = pool.config
    async with pool._lock(name):
        # Include scalar types: YAML `true` and `1` compare equal in Python but
        # only the boolean grants access. Never serialize this snapshot to logs.
        original = yaml.safe_dump(cfg._raw, sort_keys=False)

        def unchanged():
            if not cfg.config_path.is_symlink() and yaml.safe_dump(cfg._raw, sort_keys=False) == original:
                current = Config(cfg.config_path)
                if yaml.safe_dump(current._raw, sort_keys=False) == original:
                    return current
            raise HarnessError("CONFIG_CHANGED", "Configuration changed or is linked.",
                               "Check the local config and daemon before continuing.")

        candidate = unchanged()
        if create:
            empty = (not cfg._raw.get("telegram") and not cfg.bot_token and not pool.clients
                     and not cfg.account(allow_disabled=True).session_file.exists())
            if not empty and name in cfg.accounts:
                raise _invalid()
            kind = "user" if kind is None else kind
            protocol = "mtproto" if protocol is None else protocol
            validate_sender(kind, expected_id, protocol, cfg.proxy)
            if empty:
                candidate._raw["telegram"] = {"default_account": name, "accounts": {}}
                entries = candidate._raw["telegram"]["accounts"]
            else:
                entries = candidate._materialize_accounts()
            entries[name] = dict(session_name=name, kind=kind, protocol=protocol, expected_id=expected_id)
            candidate._read_values()
            if not empty and any(candidate.account(alias, allow_disabled=True) != cfg.account(alias, allow_disabled=True)
                                 for alias in cfg.accounts):
                raise _invalid()
        route = candidate.account(name, allow_disabled=mode not in ("full", "local"))
        if mode == "local" and route.protocol != "mtproto":
            raise _invalid()
        if mode != "status":
            entries = candidate._materialize_accounts()
            entry = entries[name] = dict(candidate.accounts[name])
            if mode in ("full", "local"):
                if expected_id is not None:
                    validate_sender(route.kind, expected_id, route.protocol, route.proxy)
                    route.verify_sender(expected_id, route.kind == "bot")
                    entry["expected_id"] = expected_id
                    candidate._read_values()
                    route = candidate.account(name)
                entry["expected_id"] = await _verify(pool, candidate, route, unchanged)
            if mode == "local":
                entry["local_cli"] = True
            else:
                entry.update(agent_login=mode == "full", agent_writes=mode == "full")
                if mode == "off":
                    entry.pop("local_cli", None)
            candidate._read_values()
            route = candidate.account(name, allow_disabled=True)
            if yaml.safe_dump(candidate._raw, sort_keys=False) == original:
                unchanged()
            else:
                _commit(cfg, candidate, unchanged)
            if mode in ("full", "local"):
                pool.start_errors.pop(name, None)
        data = dict(account=name, kind=route.kind, protocol=route.protocol, expected_id=route.expected_id,
                    local_cli=route.local_cli, agent_writes=route.agent_writes, agent_login=route.agent_login, enabled=route.enabled)
        if mode == "full":
            data.update(authorized=True, mcpServers=_mcp(name))
        return data
