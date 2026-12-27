"""Local diagnostics use filesystem metadata only; no socket probes or session reads."""
import os
import stat

from .config import validate_account_name
from .errors import HarnessError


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
    exists = not account.in_memory and account.session_file.is_file()
    socket = socket_info(cfg.ipc_socket)
    if socket["state"] == "unsafe":
        action = "Check daemon socket ownership and permissions locally."
    elif not configured:
        action = "tgharness setup"
    elif not account.enabled:
        action = f"Review disabled account {name} locally before enabling it."
    elif account.in_memory:
        action = "Use a persistent session for CLI account checks."
    elif not exists:
        action = f"tgharness account login {name}"
    else:
        action = f"tgharness account status {name} --check"
    return {"name": name, "configured": configured, "enabled": account.enabled,
            "default": cfg.default_account == name, "session_exists": exists,
            "in_memory": account.in_memory, "socket": socket, "auth": "unknown", "next_action": action}


def diagnose(cfg):
    accounts = [local_status(cfg, name) for name in cfg.account_names()]
    default = next(item for item in accounts if item["default"])
    return {"configured": default["configured"], "default_account": default["name"],
            "socket": default["socket"], "next_action": default["next_action"], "accounts": accounts}


def require_check(status):
    for blocked, code, reason in (
        (status["socket"]["state"] == "unsafe", "UNSAFE_SOCKET", "Unsafe daemon socket."),
        (not status["configured"], "SETUP_REQUIRED", "Missing configuration."),
        (not status["enabled"], "ACCOUNT_DISABLED", "Account disabled."),
        (status["in_memory"], "SESSION_REQUIRED", "No persistent session."),
        (not status["session_exists"], "AUTH_REQUIRED", "Session file missing."),
    ):
        if blocked:
            raise HarnessError(code, reason, status["next_action"])


async def check_account(pool, name):
    status = local_status(pool.config, name)
    require_check(status)
    app = await pool.get(name)
    user = await app.get_me()
    if not getattr(user, "id", None):
        raise HarnessError("IDENTITY_UNAVAILABLE", "Could not confirm account identity.",
                           "Inspect the selected account locally before using it.")
    status.update(auth="verified", identity={"id": str(user.id), "username": getattr(user, "username", None)},
                  next_action=None)
    return status
