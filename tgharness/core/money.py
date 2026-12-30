"""Private terminal only. Delegate approval, signing and broadcast to Telegram Money."""
import json
from pathlib import Path
import re
import shutil
import subprocess

from .errors import HarnessError
from .public_tools import address, transfer


def connect(value, manifest, to, grams):
    sender = address(value)
    tx = transfer(value, to, grams) if to is not None or grams is not None else None
    if len(manifest) > 512 or not re.fullmatch(
            r'https://(?:[a-zA-Z0-9-]+\.)+[a-zA-Z]{2,63}/(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-]+\.json', manifest):
        raise HarnessError('INVALID_MANIFEST', 'Expected a public HTTPS manifest URL.',
                           'Host your own TON Connect manifest without queries or credentials.')
    print('Telegram Money | MAINNET | One-time connection via tonbridge.telegram.org')
    print('Use only your own manifest:', manifest)
    print('Expected sender:', sender)
    if tx:
        print('Recipient:', to, '\nAmount:', grams, 'Gram, plus any wallet fees. Transfers are irreversible.')
    phrase = 'CONNECT' if not tx else 'REQUEST ' + grams + ' TO ' + to[-8:]
    if input('Type ' + phrase + ' to continue: ') != phrase:
        raise HarnessError('NOT_APPROVED', 'Cancelled before pairing.', 'No request was sent.')
    sdk = Path.home() / '.local/share/tgharness/ton-connect/node_modules/@tonconnect/sdk'
    node = shutil.which('node')
    if not node or not (sdk / 'package.json').is_file():
        raise HarnessError('SDK_REQUIRED', 'Install Node 22+ and the optional TON Connect SDK.',
                           'See docs/public-tools.md for the pinned installation command.')
    print('Open the private link below in Telegram. Never share it. Pair only your own wallet.', flush=True)
    try:
        result = subprocess.run([node, str(Path(__file__).with_suffix('.cjs')), str(sdk)],
                                input=json.dumps(dict(manifest=manifest, sender=sender, tx=tx)),
                                text=True, stderr=subprocess.DEVNULL, env={}, timeout=240)
        if not result.returncode:
            return
    except (OSError, subprocess.TimeoutExpired, KeyboardInterrupt):
        pass
    raise HarnessError('WALLET_UNCONFIRMED', 'Connection or transfer not confirmed.',
                       'Check wallet activity and connected apps. Do not resend automatically.')
