"""One approved Mini App interaction. Launch URLs stay in the session owner and worker."""
import asyncio
import json
import re
from urllib.parse import urlsplit

from . import limits, review
from .errors import HarnessError, unknown_outcome
from .public_tools import APP_NAME


def valid_target(name, origin):
    return (isinstance(name, str) and (name == '@main' or bool(re.fullmatch(APP_NAME, name)))
            and isinstance(origin, str) and len(origin) <= 253
            and bool(re.fullmatch(r'https://(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}', origin)))


def _steps(value):
    if value is None:
        return []
    invalid = HarnessError('INVALID_ARGUMENT', 'Invalid interaction list.',
                           'Use up to five click, expect or fill steps with public labels. No passwords.')
    if not isinstance(value, str) or len(value) > 2048:
        raise invalid

    def unique(pairs):
        if len(pairs) != len(dict(pairs)):
            raise invalid
        return dict(pairs)

    try:
        items = json.loads(value, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise invalid from None
    if not isinstance(items, list) or len(items) > 5:
        raise invalid
    for step in items:
        if (not isinstance(step, dict) or set(step) not in ({'expect'}, {'click'}, {'fill', 'value'})
                or not all(isinstance(v, str) and v.strip() and len(v) <= 128 and v.isprintable()
                           for v in step.values())):
            raise invalid
    return items


async def run_app(cfg, client, account, args, skip, *, automatic=False):
    from pyrogram import enums, raw
    from ..operations.threads import checked_chat
    from . import webview

    route = cfg.account(account)
    bot, name, origin = (args.get(k) for k in ('chat_id', 'app', 'origin'))
    if (skip or route.kind != 'user' or route.protocol != 'mtproto' or type(bot) is not int
            or not 0 < bot < 2**63 or not valid_target(name, origin)
            or args.keys() - {'chat_id', 'app', 'origin', 'steps', 'execute', 'operation'}):
        raise HarnessError('INVALID_ARGUMENT', 'Invalid launch request.',
                           'Select one personal MTProto account, bot ID, app name and HTTPS origin.')
    steps = _steps(args.get('steps'))
    me = await client.get_me()
    route.verify_sender(me.id, getattr(me, 'is_bot', None))
    chat = await checked_chat(client, bot)
    if chat.type != enums.ChatType.BOT:
        raise HarnessError('NOT_BOT', 'Not a bot.', 'Check the numeric ID.')
    effect = dict(operation='miniapp_run', sender_id=str(me.id), account=account, chat_id=str(bot),
                  app=name, origin=origin, steps=steps, write_allowed=False,
                  warning='Shares Telegram identity. Runs third-party JavaScript. Steps can change app data.')
    key = args.get('execute')
    if key is None:
        return review.preview(cfg, effect)
    peer = await client.resolve_peer(bot)
    if not isinstance(peer, raw.types.InputPeerUser) or peer.user_id != bot:
        raise HarnessError('TARGET_MISMATCH', 'Bot identity changed.', 'Stop and verify the bot.')
    user = raw.types.InputUser(user_id=bot, access_hash=peer.access_hash)
    if name == '@main':
        query = raw.functions.messages.RequestMainWebView(peer=peer, bot=user, platform='web')
    else:
        ref = raw.types.InputBotAppShortName(bot_id=user, short_name=name)
        query = raw.functions.messages.RequestAppWebView(peer=peer, app=ref, platform='web', write_allowed=False)
    webview.require_browser()
    review.claim(cfg, key, effect, automatic=automatic, before_claim=lambda: limits.charge_chat(route.session_file, bot))
    try:
        result = await asyncio.wait_for(client.invoke(query, retries=0, sleep_threshold=0), timeout=8)
        if not isinstance(result, raw.types.WebViewResultUrl) or len(result.url) > 32768:
            raise ValueError
        parts = urlsplit(result.url)
        if (not result.url.startswith(origin + '/') or parts.scheme != 'https'
                or parts.netloc != origin[8:] or any(ord(c) < 32 or c == chr(92) for c in result.url)):
            raise ValueError
        await webview.execute(result.url, origin, steps)
        receipt = dict(operation='miniapp_run', account=account, chat_id=str(bot), status='completed',
                       steps_completed=len(steps), origin=origin)
        if automatic:
            receipt["plan_id"] = key
        review.finish(cfg, key, receipt)
        return receipt
    except Exception:
        raise unknown_outcome() from None
