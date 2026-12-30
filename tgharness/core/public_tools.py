"""Account-independent tools. Never open a Telegram client or return launch data."""
import re
from urllib.parse import parse_qsl, urlsplit

from .errors import HarnessError


APP_NAME = r'[a-zA-Z][a-zA-Z0-9_]{0,63}'


def miniapp(link):
    """Parse direct links, not signed WebView URLs. No network or bot verification."""
    invalid = HarnessError('INVALID_MINIAPP', 'Expected a public Telegram Mini App link.',
                           'Use https://t.me/BotName?startapp or https://t.me/BotName/AppName.')
    if (not isinstance(link, str) or len(link) > 1024 or not link.isascii()
            or not link.isprintable() or any(c in link for c in ' #\\%')):
        raise invalid
    if link.startswith('t.me/'):
        link = 'https://' + link
    try:
        parts = urlsplit(link)
        items = parse_qsl(parts.query, keep_blank_values=True, max_num_fields=4)
    except ValueError:
        raise invalid from None
    params = dict(items)
    if len(items) != len(params) or any(not item for item in parts.query.split('&') if parts.query):
        raise invalid
    if parts.scheme == 'tg' and parts.netloc == 'resolve' and not parts.path:
        bot = params.pop('domain', '')
        app = params.pop('appname', None)
    elif parts.scheme == 'https' and parts.netloc.lower() in ('t.me', 'telegram.me'):
        path = parts.path.removesuffix('/').split('/')
        if len(path) not in (2, 3):
            raise invalid
        bot, app = path[1], path[2] if len(path) == 3 else None
    else:
        raise invalid
    if (not re.fullmatch(r'[a-zA-Z][a-zA-Z0-9_]{3,31}', bot)
            or bot.lower() in {'joinchat', 'share', 'addstickers', 'addemoji', 'proxy', 'socks', 'invoice',
                               'boost', 'giftcode', 'addlist', 'login', 'nft', 'addtheme', 'setlanguage',
                               'confirmphone', 'contact', 'addwallpaper', 'privatepost', 'resolve', 'gift'}
            or (app is None and 'startapp' not in params)
            or (app is not None and not re.fullmatch(APP_NAME, app))
            or params.keys() - {'startapp', 'mode'}
            or not re.fullmatch(r'[a-zA-Z0-9_-]{0,512}', params.get('startapp', ''))
            or params.get('mode', 'compact') not in ('compact', 'fullscreen')):
        raise invalid
    return dict(kind='named' if app else 'main', bot=bot, app=app, mode=params.get('mode'),
                has_start_param=bool(params.get('startapp')), verified=False)


def address(value):
    """Canonicalize raw or checksum-protected mainnet TON addresses."""
    import base64
    import binascii
    if isinstance(value, str) and re.fullmatch(r'(?:0|-1):[0-9a-fA-F]{64}', value):
        return value.lower()
    if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_-]{48}|[A-Za-z0-9+/]{48}', value):
        raw = base64.urlsafe_b64decode(value)
        if (raw[0] in (0x11, 0x51) and raw[1] in (0, 255)
                and binascii.crc_hqx(raw[:-2], 0).to_bytes(2, 'big') == raw[-2:]):
            return ('0:' if raw[1] == 0 else '-1:') + raw[2:-2].hex()
    raise HarnessError('INVALID_ADDRESS', 'Invalid public TON address.',
                       'Use a mainnet friendly address or a raw workchain:hex address, never a recovery phrase.')


def _amount(value):
    # Never pass amounts through floats, including on the JSON wire.
    if type(value) not in (str, int) or not re.fullmatch('[0-9]{1,40}', str(value)):
        raise ValueError
    return str(int(value))


def _transaction(row):
    ident = row['transaction_id']
    if (type(row['utime']) is not int or not 0 <= row['utime'] < 2**32
            or not re.fullmatch(r'[a-zA-Z0-9+/]{43}=', ident['hash'])
            or not isinstance(row['out_msgs'], list)):
        raise ValueError
    inbound = row['in_msg']
    return dict(lt=_amount(ident['lt']), hash=ident['hash'], unix_time=row['utime'],
                fee_nanograms=_amount(row['fee']),
                in_nanograms='0' if inbound is None else _amount(inbound['value']),
                out_nanograms=str(sum(int(_amount(msg['value'])) for msg in row['out_msgs'])))


def transfer(value, to, grams):
    sender = address(value)
    if (not isinstance(to, str) or len(to) != 48 or address(to) == sender
            or not isinstance(grams, str) or not re.fullmatch(r'(?:0|[1-9][0-9]{0,9})(?:\.[0-9]{1,9})?', grams)):
        raise HarnessError('INVALID_TRANSFER', 'Invalid destination or amount.',
                           'Use a different friendly mainnet address and a positive decimal with at most nine places.')
    units, _, fraction = grams.partition('.')
    nano = int(units + fraction.ljust(9, '0'))
    if not nano:
        raise HarnessError('INVALID_TRANSFER', 'Zero amount.', 'Choose a positive amount.')
    return dict(network='-239', **{'from': sender}, messages=[dict(address=to, amount=str(nano))])


def wallet(value, lookup=None, to=None, grams=None):
    data = dict(address=address(value), network='mainnet', lookup=lookup)
    if to is not None or grams is not None:
        if lookup is not None:
            raise HarnessError('INVALID_TRANSFER', 'Drafts are offline.', 'Omit lookup.')
        data.update(request=transfer(value, to, grams), submitted=False)
    if lookup is None:
        return data
    from http.client import HTTPSConnection, HTTPException
    import json
    from urllib.parse import urlencode

    params = {'address': data['address']}
    if lookup == 'transactions':
        method = 'getTransactions'
        params['limit'] = 5
    elif lookup == 'balance':
        method = 'getAddressBalance'
    else:
        raise HarnessError('INVALID_ARGUMENT', 'Unsupported lookup.', 'Choose balance or transactions.')
    data['provider'] = 'toncenter.com'
    conn = HTTPSConnection(data['provider'], timeout=5)
    try:
        conn.request('GET', '/api/v2/' + method + '?' + urlencode(params),
                     headers={'Accept': 'application/json', 'User-Agent': 'tgharness'})
        response = conn.getresponse()
        if response.status == 429:
            raise HarnessError('WALLET_RATE_LIMIT', 'TON Center rate limit reached.',
                               'Wait before requesting another public lookup.')
        if response.status != 200:
            raise ValueError
        body = response.read(524289)
        if len(body) > 524288:
            raise ValueError
        obj = json.loads(body)
        if obj['ok'] is not True:
            raise ValueError
        result = obj['result']
        if lookup == 'balance':
            amount = data['nanograms'] = _amount(result)
            digits = amount.zfill(10)
            data['grams'] = digits[:-9] + '.' + digits[-9:]
        else:
            if not isinstance(result, list) or len(result) > 5:
                raise ValueError
            data['transactions'] = [_transaction(row) for row in result]
        return data
    except (OSError, HTTPException, ValueError, TypeError, KeyError, RecursionError):
        raise HarnessError('WALLET_UNAVAILABLE', 'No usable mainnet response from TON Center.',
                           'Check connectivity or try a smaller balance lookup. Do not assume zero.') from None
    finally:
        conn.close()
