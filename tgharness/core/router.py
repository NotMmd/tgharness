import asyncio
import json
import time
import uuid
from dataclasses import dataclass
from typing import Any

from .accounts import AccountPool, account_identity
from .gateway import dispatch, envelope, error_envelope
from .history import token_options
from .refs import uses_refs
from .doctor import check_account, local_status, require_check
from .errors import HarnessError
from . import policy, review, receipts, limits


def _select_accounts(
    pool: AccountPool,
    account_names: list[str] | None = None,
    *,
    all_accounts: bool = False,
) -> list[str]:
    if all_accounts:
        names = pool.config.account_names(enabled_only=True)
        if not names:
            raise RuntimeError("No enabled tgharness accounts are configured")
        return names
    if account_names:
        # Preserve user order while removing duplicates.
        names = list(dict.fromkeys(account_names))
        for name in names:
            pool.config.account(name)  # validate existence + enabled
        return names
    return [pool.config.account().name]


def _batch_envelope(
    children: list[dict[str, Any]],
    accounts: list[str],
    command: str,
    *,
    request_id: str,
    started: float,
) -> dict[str, Any]:
    results = [
        {
            "account": account,
            "ok": child.get("ok", False),
            "data": child.get("data"),
            "error": child.get("error"),
            "meta": child.get("meta", {}),
        }
        for account, child in zip(accounts, children)
    ]
    failures = sum(1 for child in children if not child.get("ok"))
    return {
        "ok": failures == 0,
        "data": {"results": results},
        "error": None
        if failures == 0
        else {
            "type": "BatchOperationError", "code": "BATCH_FAILED", "retryable": False,
            "suggested_action": {"op": "stop"},
            "next_action": "Inspect individual account results. Never replay the entire batch.",
            "message": f"{failures} of {len(accounts)} account operations failed",
        },
        "meta": {
            "request_id": request_id,
            "operation": command,
            "accounts": accounts,
            "success_count": len(accounts) - failures,
            "failure_count": failures,
            "duration_ms": round((time.monotonic() - started) * 1000, 3),
        },
    }


@dataclass
class _PendingRead:
    task: asyncio.Task
    subscribers: int = 0


async def _dispatch_one(pool, account, command, args, *, request_id, local=None):
    options = token_options(command, args)
    try:
        if options is not None:
            from . import budget
            encoder = await asyncio.to_thread(budget.validate, options, 1)
        if local is not None:
            result = await _perform(pool, account, command, args, request_id=request_id, local=local)
        else:
            result = await _shared_read(pool, account, command, args, request_id=request_id)
        if options is None or not result["ok"]:
            return result
        operation = args["op"] if command == "mcp_read" else command
        return await asyncio.to_thread(budget.fit, result, options, account, encoder,
                                       "ipc" if pool.persistent else "direct", operation=operation)
    except HarnessError as exc:
        return error_envelope(exc, request_id=request_id, operation=command)


async def _shared_read(pool, account, command, args, *, request_id):
    # Never coalesce writes, downloads, direct sessions, or different grants/views.
    if not pool.persistent or command not in {"history", "context", "get_messages", "get_chat", "mcp_read"}:
        return await _perform(pool, account, command, args, request_id=request_id)
    key = (account, command, json.dumps(args, sort_keys=True, separators=(",", ":")))
    if not hasattr(pool, "pending_reads"):
        pool.pending_reads = {}
    pending = pool.pending_reads
    read = pending.get(key)
    coalesced = read is not None and not read.task.done()
    if not coalesced:
        read = _PendingRead(asyncio.create_task(_perform(pool, account, command, args, request_id=request_id)))
        pending[key] = read
    read.subscribers += 1
    try:
        result = await asyncio.shield(read.task)
    finally:
        read.subscribers -= 1
        if not read.subscribers:
            # Detach before draining: a new request must not join a dying read.
            if pending.get(key) is read:
                del pending[key]
            if not read.task.done():
                read.task.cancel()
                await asyncio.gather(read.task, return_exceptions=True)
    if coalesced:
        return {**result, "meta": {**result["meta"], "request_id": request_id, "coalesced": True}}
    return result


async def _perform(pool, account, command, args, *, request_id, connection=None, emit=None, local=None):
    args = dict(args)
    skip = local is not None or args.pop("_skip_local_limit", False)
    automatic = args.pop("_automatic", False)
    path = None
    try:
        if command in {"wait", "watch"}:
            from . import events
            seconds = (events.validate(args) if command == "wait" else
                       events.validate_watch(args, streaming=emit is not None))
            hub = pool.event_hubs.get(account)
            if hub is None:
                raise events.unavailable()
        route = pool.config.account(account)
        if route.protocol == "botapi" and not (
                command in {"me", "account_status", "get_chat", "profile", "agent_write", "agent_login", "capabilities"}
                or (command == "mcp_read" and args.get("op") in {"identity", "chat", "profile", "capabilities"})):
            from .bot_api import unsupported
            raise unsupported()
        path = route.session_file
        writing = (command in {"send", "send_media", "upload", "edit", "delete", "forward", "copy", "join", "leave",
                               "raw", "call", "python", "agent_login"} or (command == "agent_write" and args.get("execute") is not None))
        native_send = writing and command == "agent_write" and limits.reviewed_native(args)
        cost = limits.cost(command, args, media_cache=getattr(pool.config, "media_cache_mib", 0))
        async with limits.admit(path, "write" if writing else "read", direct=not pool.persistent,
                                extra_reads=limits.review_reads(args) if native_send else 0,
                                skip=skip, cost=cost,
                                connection=connection.charged if connection else None):
            if command in {"wait", "watch"}:
                if pool.event_hubs.get(account) is not hub:
                    raise events.unavailable()
                app = hub.app
            elif command == "agent_login":
                data = await pool.login(account)
                return envelope(data, request_id=request_id, meta={"account": account, "operation": command})
            else:
                app = await connection.get(pool, account) if connection else await pool.get(account)
            if writing and command != "agent_write" and args.get("chat_id") is not None:
                await asyncio.to_thread(limits.charge_chat, path, args["chat_id"], skip=skip)
            if local is not None:
                started = time.monotonic()
                user = await local.verify(app, command, writing)
                local.require(fresh=writing)
                if command in {"upload", "send_media"}:
                    app.me = user
                elif not writing and command != "me":
                    from .local_cli import _VerifiedRead
                    app = _VerifiedRead(app, user)
            elif command in {"upload", "send_media"} and getattr(app, "me", None) is None:
                user = await app.get_me()
                route.verify_sender(getattr(user, "id", None), getattr(user, "is_bot", None))
                app.me = user
            if local is not None and command == "me":
                result = envelope(user, request_id=request_id, meta={"operation": command,
                                  "duration_ms": round((time.monotonic() - started) * 1000, 3)})
            elif command == "agent_write" and args.get("operation") == "miniapp_run":
                from .app_run import run_app
                data = await run_app(pool.config, app, account, args, skip, automatic=automatic)
                result = envelope(data, request_id=request_id, meta={"operation": "miniapp_run"})
            elif command == "agent_write":
                from contextlib import ExitStack
                with ExitStack() as files:
                    try:
                        effect, content = await policy.prepare(pool.config, app, account, args, files)
                    except HarnessError:
                        if writing and not automatic and args.get("expect_version"):
                            review.invalidate_guard(pool.config, args["execute"], account, args["operation"], args["expect_version"])
                        if writing and not automatic and args.get("operation") in review.MUTATIONS:
                            review.invalidate_mutation(pool.config, args["execute"], account, args["operation"])
                        raise
                    if args.get("execute") is not None:
                        result = await receipts.execute(pool.config, app, effect, args["execute"], request_id, content,
                                                        skip_limit=skip, automatic=automatic)
                    else:
                        result = envelope(review.preview(pool.config, effect), request_id=request_id,
                                          meta={"operation": args["operation"]})
            elif command in {"wait", "watch"}:
                from ..operations.threads import checked_chat
                chat_id = None
                if args.get("chat_id") is not None:
                    chat = await checked_chat(app, args["chat_id"])
                    chat_id = chat.id
                    if getattr(chat, "is_banned", False):
                        hub.invalidate(chat_id)
                        raise events.denied()
                    events.check_chat(chat_id, args.get("_allowed"))
            elif command == "account_status":
                result = envelope(await check_account(pool, account), request_id=request_id, meta={"operation": command})
            elif command in {"account_info", "account_photos"}:
                result = await _inspect_account_one(pool, account, command, args, request_id=request_id)
            elif command in {"call", "raw", "python"}:
                # These can mutate an existing session in place, even while a
                # different request is between reads. Don't reuse its binding.
                pool.session_epoch = object()
                pool.mutable_calls = getattr(pool, "mutable_calls", 0) + 1
                try:
                    result = await dispatch(app, command, args, request_id=request_id, account=account)
                finally:
                    pool.mutable_calls -= 1
            else:
                if command == "changes":
                    args["_root"] = path.parent
                result = await dispatch(app, command, args, request_id=request_id, account=account)
        if command == "capabilities" or (command == "mcp_read" and args.get("op") == "capabilities"):
            if result["ok"]:
                data = result["data"]
                data["limits"] = await asyncio.to_thread(limits.blockers, path, data["chat_id"])
        # Only setup consumes a read and a parallel Telegram slot.
        if command in {"wait", "watch"}:
            meta = {"operation": command, "account": account}
            if skip:
                meta["local_limit_skipped"] = True

            async def publish(data):
                frame = dict(meta, more=True, **data.pop("_watch_meta", {}))
                await emit(envelope(data, request_id=request_id, meta=frame))

            if command == "watch":
                data = await hub.watch(chat_id, args, seconds, publish if emit else None, account=account)
                meta.update(data.pop("_watch_meta", {}))
            else:
                data = await hub.wait(chat_id, seconds)
            result = envelope(data, request_id=request_id, meta=meta)
    except Exception as exc:
        result = error_envelope(exc, request_id=request_id, operation=command)
        if result["error"]["code"] == "PAGE_OVER_BUDGET" and isinstance(exc, limits.PageOverBudget):
            from .discovery import page_patch
            op, fields = (args["op"], args["inputs"]) if command == "mcp_read" else (command, args)
            correction = limits.page_correction(op, fields, exc.cap)
            result["error"]["suggested_action"] = page_patch(op, fields, correction)
    error = result.get("error") or {}
    if command == "watch" and error.get("code") == "EVENT_GAP":
        result["meta"]["partial"] = True
        if args.get("consumer") and not any(args.get(k) for k in ("private", "mentions", "files", "replies")):
            result["meta"]["recovery"] = {"op": "changes", "args": {
                "chat_id": str(chat_id), "consumer": args["consumer"], "backfill": 20, "limit": 20}}
    delay = result["meta"].get("telegram_wait_seconds")
    if error.get("type") in {"FloodWait", "FloodPremiumWait"}:
        delay = error.get("retry_after")
    if path and delay:
        try:
            await asyncio.to_thread(limits.freeze, path, delay)
        except HarnessError:
            # Never replace a server wait or an uncertain receipt with a storage error.
            result["meta"]["cooldown_not_saved"] = True
    result["meta"]["account"] = account
    if skip:
        result["meta"]["local_limit_skipped"] = True
    return result


async def _dispatch_batch(
    pool: AccountPool,
    accounts: list[str],
    command: str,
    args: dict[str, Any],
    *,
    request_id: str,
) -> dict[str, Any]:
    started = time.monotonic()
    children = await asyncio.gather(
        *(
            _dispatch_one(
                pool,
                name,
                command,
                args,
                request_id=f"{request_id}:{name}",
            )
            for name in accounts
        )
    )
    return _batch_envelope(children, accounts, command, request_id=request_id, started=started)


async def _inspect_account_one(
    pool: AccountPool,
    name: str,
    command: str,
    args: dict[str, Any],
    *,
    request_id: str,
) -> dict[str, Any]:
    try:
        account_cfg = pool.config.account(name)
        app = await pool.get(name)
        if command == "account_info":
            data = await account_identity(
                app,
                account_cfg,
                include_photos=args.get("photo_limit", 0) > 0 or args.get("download_photos", False),
                photo_limit=max(0, int(args.get("photo_limit", 0))),
                download_photos=args.get("download_photos", False),
                download_root=pool.config.download_dir / "profiles" / name,
            )
        else:
            limit = max(1, int(args.get("limit", 5)))
            data = await account_identity(
                app,
                account_cfg,
                include_photos=True,
                photo_limit=limit,
                download_photos=args.get("download", False),
                download_root=pool.config.download_dir / "profiles" / name,
            )
            data = {
                "account": data["account"],
                "identity": data["identity"],
                "profile_photo_count": data["profile_photo_count"],
                "profile_photos": data.get("profile_photos", []),
                "profile_photos_returned": data.get("profile_photos_returned", 0),
                "profile_photos_downloaded": data.get("profile_photos_downloaded", False),
            }
        data["account"]["default"] = name == pool.config.default_account
        return envelope(data, request_id=request_id, meta={"operation": command, "account": name})
    except Exception as exc:
        result = error_envelope(exc, request_id=request_id, operation=command)
        result.setdefault("meta", {})["account"] = name
        return result


async def dispatch_request(
    pool: AccountPool,
    command: str,
    args: dict | None = None,
    *,
    request_id: str | None = None,
    account_names: list[str] | None = None,
    all_accounts: bool = False,
    emit=None,
) -> dict[str, Any]:
    """Route one harness request to one or more configured account sessions."""
    args = args or {}
    rid = request_id or str(uuid.uuid4())

    try:
        skip = args.get("_skip_local_limit", False)
        if type(skip) is not bool or (skip and (all_accounts or len(account_names or []) > 1)):
            raise HarnessError("INVALID_ARGUMENT", "Invalid local limit override.", "Use a boolean for one account.")
        if command in {"wait", "watch"}:
            name = policy.single_account(pool.config, account_names, all_accounts)
            if not pool.persistent or name not in pool.event_accounts or pool.config.account(name).no_updates:
                raise HarnessError("EVENTS_DISABLED", "Live events are off for this account.",
                                   "Ask the operator about serve --events ACCOUNT and no_updates.")
            return await _perform(pool, name, command, args, request_id=rid, emit=emit)
        if (command in {"emoji_pack", "emoji_note", "emoji_art", "emoji_save",
                        "changes", "emoji", "media_preview", "draft", "saved", "folders", "capabilities"}
                or (command == "reactions" and args.get("recall_pack") is not None)
                or (command == "mcp_read" and args.get("op") == "capabilities")):
            name = policy.single_account(pool.config, account_names, all_accounts)
            return await _dispatch_one(pool, name, command, args, request_id=rid)
        if command == "local_cli":
            from . import local_cli
            name = policy.single_account(pool.config, account_names, all_accounts)
            return await local_cli.run(pool, name, args, rid, _dispatch_one)
        if command in {"batch", "mcp_batch"}:
            from . import batch
            name = policy.single_account(pool.config, account_names, all_accounts)
            return await batch.run(pool, name, command, args, rid, _perform)
        if command == "agent_login":
            name = policy.single_account(pool.config, account_names, all_accounts)
            if args:
                raise policy.invalid()
            policy.require_delegation(pool.config, name, login=True)
            return await _perform(pool, name, command, args, request_id=rid)
        if command == "agent_write":
            name = policy.single_account(pool.config, account_names, all_accounts)
            if "_automatic" in args:
                import re
                from .discovery import WRITES
                key = args.get("execute")
                if (args["_automatic"] is not True or skip or not isinstance(key, str)
                        or not re.fullmatch("[0-9a-f]{32}", key)
                        or args.get("operation") not in {op.replace("-", "_") for op in WRITES}):
                    raise policy.invalid()
                policy.require_delegation(pool.config, name)
            if args.get("operation") in review.MUTATIONS and args.get("execute") is not None:
                # Do not let two approved plans race the same local version check.
                async with pool.mutation_locks.setdefault(name, asyncio.Lock()):
                    return await _dispatch_one(pool, name, command, args, request_id=rid)
            return await _dispatch_one(pool, name, command, args, request_id=rid)

        if command == "account_status":
            if all_accounts or not account_names or len(account_names) != 1:
                raise HarnessError("INVALID_ARGUMENT", "Expected exactly one account.", "Specify account status NAME.")
            require_check(local_status(pool.config, account_names[0]))

        if command == "account_list":
            return envelope(
                pool.status(),
                request_id=rid,
                meta={"operation": command, "count": len(pool.config.account_names())},
            )

        if command == "account_permissions":
            from .delegation import configure
            if all_accounts or not account_names or len(account_names) != 1 or "_skip_local_limit" in args:
                raise policy.invalid()
            name = account_names[0]
            data = await configure(pool, name, **args)
            return envelope(data, request_id=rid, meta={"operation": command, "account": name})

        if command == "account_add":
            account_cfg = pool.config.add_account(
                args["name"],
                session_name=args.get("session_name"),
                enabled=args.get("enabled", True),
                make_default=args.get("make_default", False),
                kind=args.get("kind", "user"), expected_id=args.get("expected_id"),
                protocol=args.get("protocol", "mtproto"), proxy_endpoint=args.get("proxy_endpoint"),
            )
            return envelope(
                account_cfg.public_dict(default=account_cfg.name == pool.config.default_account),
                request_id=rid,
                meta={"operation": command},
            )

        if command == "account_enable":
            data = await pool.enable(args["name"])
            return envelope(data, request_id=rid, meta={"operation": command})

        if command == "account_disable":
            data = await pool.disable(args["name"])
            return envelope(data, request_id=rid, meta={"operation": command})

        if command == "account_default":
            account_cfg = pool.config.set_default_account(args["name"])
            return envelope(
                account_cfg.public_dict(default=True),
                request_id=rid,
                meta={"operation": command},
            )

        if command == "account_remove":
            data = await pool.remove(args["name"], delete_session=args.get("delete_session", False))
            return envelope(data, request_id=rid, meta={"operation": command})

        if command in {"account_info", "account_photos"} and args.get("name"):
            if account_names or all_accounts:
                raise ValueError("Use either an account name or an account selector, not both")
            account_names = [args["name"]]

        policy.check_legacy_send(pool.config, command)
        selected = _select_accounts(pool, account_names, all_accounts=all_accounts)
        if uses_refs(command, args) and (all_accounts or len(selected) != 1):
            raise HarnessError("INVALID_ARGUMENT", "Message references require one account.", "Select --account NAME.")
        if len(selected) != 1 and token_options(command, args) is not None:
            raise HarnessError("INVALID_ARGUMENT", "Token budgets require one account.", "Select --account NAME.")
        if len(selected) == 1:
            return await _dispatch_one(pool, selected[0], command, args, request_id=rid)
        return await _dispatch_batch(pool, selected, command, args, request_id=rid)
    except Exception as exc:
        return error_envelope(exc, request_id=rid, operation=command)
