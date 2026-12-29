"""Local diagnostics use filesystem metadata only; no socket probes or session reads."""
import os
import stat

from .config import validate_account_name
from .errors import HarnessError, SessionMissing


def storage(cfg):
    """Report logical sizes, not disk allocation. Never open databases or prune files."""
    from . import emoji_library, review
    from .media_cache import Cache

    cache = Cache(cfg)
    data = dict(partial=False, media_limit_bytes=cache.cap, review_max_plans=review.MAX_PLANS,
                review_max_effect_bytes=review.MAX_EFFECT_BYTES, receipt_retention_seconds=review.RETENTION)

    def size(path):
        try:
            if path.parent.resolve() == path.parent:
                info = path.lstat()
                if stat.S_ISREG(info.st_mode):
                    return info.st_size
        except FileNotFoundError:
            return 0
        except (OSError, RuntimeError):
            pass
        data['partial'] = True
        return 0

    def database(path):
        return sum(size(path.with_name(path.name + suffix)) for suffix in ('', '-wal', '-shm', '-journal'))

    files = {cfg.account(name, allow_disabled=True).session_file for name in cfg.account_names()}
    data['sessions_bytes'] = sum(map(database, files))
    data['reviews_bytes'] = database(review.directory(cfg) / 'plans.db')
    data['checkpoints_bytes'] = sum(size(p / '.tgharness-checkpoints' / 'streams.json')
                                    for p in {file.parent for file in files})
    data['emoji_bytes'] = 0
    try:
        root = emoji_library.owner_root(cfg.workdir)
        data['emoji_bytes'] = size(root / '.tgharness-emoji-library' / 'notes.json')
    except HarnessError:
        data['partial'] = True
    data['media_bytes'] = 0
    try:
        fd = os.open(cache.root, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
        try:
            with os.scandir(fd) as entries:
                for index, entry in enumerate(entries):
                    if index >= 1024 or not entry.is_file(follow_symlinks=False):
                        data['partial'] = True
                        break
                    data['media_bytes'] += entry.stat(follow_symlinks=False).st_size
        finally:
            os.close(fd)
    except FileNotFoundError:
        pass
    except OSError:
        data['partial'] = True
    return data


def socket_info(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return {"state": "absent", "owner": None}
    except OSError:
        return {"state": "unsafe", "owner": None}
    own = info.st_uid == os.getuid()
    safe = own and stat.S_ISSOCK(info.st_mode) and not info.st_mode & 0o077
    return {"state": "present" if safe else "unsafe", "owner": "self" if own else "other"}


def local_status(cfg, name):
    if not name or name != validate_account_name(name):
        raise HarnessError("INVALID_ARGUMENT", "Expected one exact account name.", "Run tgharness doctor.")
    account = cfg.account(name, allow_disabled=True)
    configured = bool(cfg.api_id and cfg.api_hash)
    exists = inaccessible = False
    if account.protocol == "botapi":
        from .bot_api import private_file
        configured = True
        try:
            inaccessible = not private_file(account.bot_file.lstat())
        except FileNotFoundError:
            configured = False
        except OSError:
            inaccessible = True
    elif not account.in_memory:
        try:
            info = account.session_file.lstat()
            exists = stat.S_ISREG(info.st_mode)
            inaccessible = not exists or not os.access(account.session_file, os.R_OK | os.W_OK)
        except FileNotFoundError:
            pass
        except OSError:
            inaccessible = True
    socket = socket_info(cfg.ipc_socket)
    status = {"name": name, **account.routing(), "configured": configured, "enabled": account.enabled,
              "default": cfg.default_account == name, "session_exists": exists,
              "in_memory": account.in_memory, "socket": socket, "auth": "unknown"}
    reason, actor, action = _step(status, inaccessible)
    if reason == "setup_required" and len(cfg.accounts) > 1:
        action = "tgharness setup --no-login"
    return dict(status, guidance={"actor": actor, "reason": reason}, next_action=action)


def _step(status, inaccessible):
    name = status["name"]
    if status["socket"]["state"] == "unsafe":
        return "unsafe_socket", "operator", "Check daemon socket ownership and permissions locally."
    if status["protocol"] == "botapi":
        if not status["enabled"]:
            return "account_disabled", "operator", f"Review disabled account {name} locally before enabling it."
        if inaccessible or not status["configured"]:
            return "credential_required", "user", f"tgharness account login {name}"
        return "verify_with_permission", "agent", f"tgharness account status {name} --check"
    if not status["configured"]:
        return "setup_required", "operator", "tgharness setup"
    if not status["enabled"]:
        return "account_disabled", "operator", f"Review disabled account {name} locally before enabling it."
    if status["in_memory"]:
        return "session_required", "operator", "Use a persistent session for CLI account checks."
    if inaccessible:
        return "session_inaccessible", "operator", "Check the session file type and permissions locally."
    if not status["session_exists"]:
        return "session_missing", "user", f"tgharness account login {name}"
    return "verify_with_permission", "agent", f"tgharness account status {name} --check"


def diagnose(cfg):
    accounts = [local_status(cfg, name) for name in cfg.account_names()]
    default = next(item for item in accounts if item["default"])
    guidance, action = default["guidance"], default["next_action"]
    if len(accounts) > 1 and default["configured"] and default["socket"]["state"] != "unsafe":
        guidance = {"actor": "user", "reason": "choose_account"}
        action = "Confirm one alias with the user; the default is not proof of identity."
    return {"configured": default["configured"], "default_account": default["name"],
            "socket": default["socket"], "guidance": guidance, "next_action": action, "accounts": accounts}


def require_check(status):
    reason = status["guidance"]["reason"]
    if reason != "verify_with_permission":
        if reason == "session_missing":
            raise SessionMissing("AUTH_REQUIRED", "Session file missing.", status["next_action"])
        raise HarnessError(reason.upper(), reason.replace("_", " ").capitalize() + ".", status["next_action"])


async def check_account(pool, name):
    status = local_status(pool.config, name)
    require_check(status)
    app = await pool.get(name)
    return _verified(status, await live_identity(app))


async def live_identity(app):
    user = await app.get_me()
    if type(getattr(user, "id", None)) is not int or user.id <= 0:
        raise _unverified()
    return checked_identity({"id": str(user.id), "username": getattr(user, "username", None)})


def _unverified():
    return HarnessError("IDENTITY_UNAVAILABLE", "Could not confirm account identity.",
                        "Check the selected alias and its session owner locally. Do not switch accounts.")


def checked_identity(identity):
    uid = identity.get("id") if isinstance(identity, dict) else None
    if (not isinstance(uid, str) or not uid.isascii() or not uid.isdigit() or uid.startswith("0")
            or len(uid) > 19 or int(uid) >= 2**63 or not isinstance(identity.get("username"), (str, type(None)))):
        raise _unverified()
    return {"id": uid, "username": identity.get("username")}


def _verified(status, identity):
    return dict(status, auth="verified", identity=identity,
                guidance={"actor": "none", "reason": "verified"}, next_action=None)


def checked_status(local, reply):
    # Never certify a legacy/foreign reply by filling in the requested alias.
    meta, data = reply["meta"], reply.get("data")
    if (meta.get("operation") != "account_status" or meta.get("account") != local["name"]
            or not isinstance(data, dict) or data.get("name") != local["name"] or data.get("auth") != "verified"):
        raise _unverified()
    return _verified(local, checked_identity(data.get("identity")))
