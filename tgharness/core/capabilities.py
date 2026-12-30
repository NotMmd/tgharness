"""Advisory snapshots. Never use these results as an authorization check."""

# A read-only tool for pins or members isn't an administration tool.
TOOLS = {"read": "tg_history", "send": "tg_send", "pin": None,
         "delete": "tg_delete_message", "download": "tg_download", "manage_members": None}


def fork_support():
    """Inspect the installed client, not remote state or the MCP bridge's environment."""
    try:
        from pyrogram.client import Client
        from pyrogram import raw
    except ImportError:
        return dict.fromkeys(TOOLS, "unknown")
    methods = {"read": "get_chat_history", "send": "send_message", "pin": "pin_chat_message",
               "delete": "invoke", "download": "stream_media", "manage_members": "ban_chat_member"}
    result = {key: "supported" if callable(getattr(Client, method, None)) else "unsupported"
              for key, method in methods.items()}
    for group in ("messages", "channels"):
        if not callable(getattr(getattr(raw.functions, group, None), "DeleteMessages", None)):
            result["delete"] = "unsupported"
    return result


async def capabilities(app, command, args, account):
    from .bot_api import BotAPI
    if isinstance(app, BotAPI):
        chat = await app.get_chat(args["chat_id"])
        return dict(protocol="botapi", auth="verified", chat_id=str(chat.id), chat_type=chat.type.name.lower(),
                    user_id=str(app.account.expected_id), runtime={}), {}
    from ..operations.permissions import capability_evidence
    data = await capability_evidence(app, args["chat_id"])
    return dict(data, auth="verified", fork=fork_support()), {}


def _host(action, agent, tools, writes, download_mib):
    tool = TOOLS[action]
    if not tool:
        return "not_exposed"
    if tools is not None and tool not in tools:
        return "disabled"
    if action in ("send", "delete"):
        return {"reviewed": "reviewed", "preview": "preview_only", "auto": "enabled"}.get(writes, "disabled")
    if action == "download" and (agent if tools is None else not download_mib):
        return "disabled"
    return "enabled"


def _runtime(data, action):
    if "runtime" not in data or "limits" not in data:
        return "not_checked", 0
    keys = ["cooldown", "burst_limit"]
    if action in ("read", "download"):
        keys.append("read_limit")
    else:
        keys.extend(("write_limit", "per_chat_limit"))
    wait, reason = max((data["limits"].get(k, 0), k) for k in keys)
    if wait:
        return reason, wait
    condition = data["runtime"].get(action)
    if condition and condition["status"] != "allowed":
        return (condition["reason"] if condition["status"] == "denied" else "not_checked"), 0
    return "no_known_blocker", 0


def _decision(host, fork, telegram, runtime, verified):
    if host not in ("enabled", "reviewed"):
        return "denied", "host_" + host
    if fork == "unsupported":
        return "denied", "fork_unsupported"
    if telegram["status"] == "denied":
        return "denied", telegram["reason"]
    if runtime not in ("not_checked", "no_known_blocker"):
        return "denied", runtime
    if not verified:
        return "unknown", "auth_unverified"
    if fork != "supported":
        return "unknown", "fork_unknown"
    if telegram["status"] != "allowed":
        return "unknown", telegram["reason"]
    if runtime == "not_checked":
        return "unknown", "runtime_unknown"
    if host == "reviewed":
        return "unknown", "approval_required"
    return "allowed", "no_known_blocker"


def report(data, *, agent=True, tools=None, writes="reviewed", download_mib=0):
    """Apply the calling surface's policy last, outside any shared daemon read."""
    result = {k: data[k] for k in ("chat_id", "chat_type", "user_id", "role") if k in data}
    result["auth"] = data.get("auth", "unknown")
    if data.get("protocol") == "botapi":
        result["protocol"] = "botapi"
    rows = result["capabilities"] = {}
    for action in TOOLS:
        host = _host(action, agent, tools, writes, download_mib)
        fork = data.get("fork", {}).get(action, "unknown")
        if result.get("protocol") == "botapi":
            fork = "not_applicable"
        tg = data.get("telegram", {}).get(action, {"status": "unknown", "reason": "not_checked"})
        runtime, delay = _runtime(data, action)
        status, reason = _decision(host, fork, tg, runtime, result["auth"] == "verified")
        if result.get("protocol") == "botapi" and host in ("enabled", "reviewed"):
            if action != "send":
                status, reason = "denied", "protocol_unsupported"
            elif status == "unknown" and result["auth"] == "verified":
                reason = "bot_send_rights_unverified"
        row = rows[action] = dict(status=status, reason=reason, host=host, fork=fork,
                                  telegram={"status": tg["status"], "reason": tg["reason"]}, runtime=runtime)
        if delay and reason == runtime:
            row["retry_after"] = delay
    if download_mib and rows["download"]["host"] == "enabled" and result.get("protocol") != "botapi":
        result["download_max_bytes"] = download_mib * 1024**2
    return result
