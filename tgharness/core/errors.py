"""Errors with public, actionable messages only."""


class HarnessError(Exception):
    def __init__(self, code, message, next_action, *, retryable=False):
        super().__init__(message)
        self.code = code
        self.next_action = next_action
        self.retryable = retryable

    def payload(self):
        return {"type": type(self).__name__, "message": str(self), "code": self.code,
                "retryable": self.retryable, "next_action": self.next_action}


class AccountDisabled(HarnessError, RuntimeError):
    """Preserve RuntimeError for existing Config callers."""


class SessionMissing(HarnessError):
    """Local absence is not evidence that Telegram revoked authorization."""


def unknown_outcome():
    return HarnessError("OUTCOME_UNKNOWN", "The operation may have completed.",
                        "Check the original receipt for a reviewed write. Do not replay the request.")


READ_ONLY = {"watch", "wait", "batch", "mcp_batch", "mcp_read", "account_status", "history", "get_messages", "get_chat", "me", "context", "resolve"}


RECEIPT_ONLY = {"OUTCOME_UNKNOWN", "SUBMITTED_UNVERIFIED", "ALREADY_CLAIMED"}


def public_error(exc, operation):
    # Decide from stable codes and typed values, never Telegram text or command strings.
    error = _classify(exc, operation)
    error["suggested_action"] = suggested_action(error, operation)
    account_guidance(error)
    return error


def account_guidance(error):
    """Explain who can unblock the request without granting a retry or an account switch."""
    code = error.get("code")
    if code == "AUTH_REQUIRED":
        actor = "user"
        reason = {"SessionExpired": "session_expired", "SessionRevoked": "session_revoked",
                  "SessionMissing": "session_missing",
                  "AuthKeyUnregistered": "session_unregistered"}.get(error.get("type"), "auth_required")
    elif code in {"UNKNOWN_ACCOUNT", "ACCOUNT_REQUIRED", "ACCOUNT_DEACTIVATED", "LOCAL_TERMINAL_REQUIRED",
                  "CODE_EXPIRED", "INVALID_CODE", "INVALID_2FA", "LOGIN_CANCELLED"}:
        actor, reason = "user", "choose_account" if code in {"UNKNOWN_ACCOUNT", "ACCOUNT_REQUIRED"} else code.lower()
    elif code in {"ACCOUNT_DISABLED", "DAEMON_OUTDATED", "IDENTITY_UNAVAILABLE", "ACCESS_DENIED",
                  "SETUP_REQUIRED", "SESSION_REQUIRED", "SESSION_BUSY", "UNSAFE_SOCKET", "INVALID_CONFIG",
                  "IPC_UNAVAILABLE", "SESSION_INACCESSIBLE", "SESSION_CHANGED"}:
        actor, reason = "operator", code.lower()
    else:
        return
    error["guidance"] = {"actor": actor, "reason": reason}


def suggested_action(error, operation):
    code = error["code"]
    delay = error.get("retry_after")
    if code in RECEIPT_ONLY and isinstance(operation, str):
        from .discovery import WRITES
        if operation == "agent_write" or operation.replace("_", "-") in WRITES:
            return {"op": "receipt"}
    if code in {"FLOOD_WAIT", "FLOOD_PREMIUM_WAIT", "LOCAL_RATE_LIMIT"} and type(delay) is int and delay > 0:
        return {"op": "wait", "retry_after": delay}
    return {"op": "stop"}


def _classify(exc, operation):
    if isinstance(exc, HarnessError):
        return exc.payload()
    kind = type(exc).__name__
    error = {"type": kind, "retryable": False}
    auth_errors = {
        "PhoneCodeExpired": ("CODE_EXPIRED", "Login code expired."),
        "PhoneCodeInvalid": ("INVALID_CODE", "Invalid login code."),
        "PasswordHashInvalid": ("INVALID_2FA", "Invalid two-step password."),
    }
    if kind == "OperationalError" and "database is locked" in str(exc).lower():
        error.update(code="SESSION_BUSY", message="Session database is locked.",
                     next_action="Check the existing session owner. Do not start a second client.")
    elif kind in auth_errors:
        code, message = auth_errors[kind]
        error.update(code=code, message=message, next_action="Restart login locally; do not share any secrets.")
    elif kind in {"UserDeactivated", "UserDeactivatedBan"}:
        error.update(code="ACCOUNT_DEACTIVATED", message="This account is deactivated.",
                     next_action="Review the account in the official app. Do not retry automatically.")
    elif kind in {"FloodWait", "FloodPremiumWait"}:
        delay = getattr(exc, "value", None)
        error.update(code="FLOOD_PREMIUM_WAIT" if kind == "FloodPremiumWait" else "FLOOD_WAIT", message="Telegram rate limit reached.",
                     next_action="Stop. No reliable retry time was reported.")
        if type(delay) is int and delay > 0:
            error.update(retry_after=delay, retryable=True, next_action="Wait at least retry_after seconds.")
    elif kind in {"ChannelPrivate", "ChatAdminRequired", "Forbidden", "UserBannedInChannel"}:
        error.update(code="ACCESS_DENIED", message="Access denied.",
                     next_action="Check the chosen account and its permissions. Do not auto-join.")
    elif kind in {"SessionRevoked", "SessionExpired", "AuthKeyUnregistered", "Unauthorized"} or (
            isinstance(exc, RuntimeError) and "is not authorized" in str(exc)):
        error.update(code="AUTH_REQUIRED", message="Account is not authorized.",
                     next_action="Ask the user to run tgharness account login NAME locally.")
    elif isinstance(exc, RuntimeError) and str(exc).startswith("Telegram api_id/api_hash are required"):
        error.update(code="SETUP_REQUIRED", message="Local setup required.",
                     next_action="Run tgharness setup in a local terminal.")
    elif isinstance(exc, KeyError) and exc.args and str(exc.args[0]).startswith("Unknown tgharness account:"):
        error.update(code="UNKNOWN_ACCOUNT", message="Selected account is missing.", next_action="Run account list.")
    elif isinstance(exc, (TimeoutError, ConnectionError)):
        from .operations import OPERATIONS
        spec = OPERATIONS.get(operation)
        if operation not in READ_ONLY and (not spec or spec.effect != "read"):
            return unknown_outcome().payload()
        error.update(code="NETWORK_ERROR", message="Read failed.", retryable=True,
                     next_action="Check the connection and retry the read.")
    elif kind in {"PeerIdInvalid", "UsernameNotOccupied", "UsernameInvalid", "MessageIdInvalid"}:
        error.update(code="NOT_FOUND", message="Peer or message unavailable.",
                     next_action="Check the link and account. Absence does not prove deletion.")
    elif isinstance(exc, (TypeError, ValueError, KeyError)):
        error.update(code="INVALID_ARGUMENT", message="Invalid request or unsupported parameter.",
                     next_action="Check --help or describe the method and correct the arguments.")
    else:
        error.update(code="OPERATION_FAILED", message="Operation failed.",
                     next_action="Check account status and permissions. Verify writes before retrying.")
    return error
