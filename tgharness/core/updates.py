"""Optional stable-release notice. No credentials, redirects or remote content in output."""
from http.client import HTTPSConnection, HTTPException
import json
import os
import re
import stat
import tempfile
import time

from .config import DATA_HOME

_REPO = 'NotMmd/tgharness'
_VERSION = r'v?(0|[1-9][0-9]{0,7})\.(0|[1-9][0-9]{0,7})\.(0|[1-9][0-9]{0,7})'
_LIMIT = 512 * 1024


def _latest():
    conn = HTTPSConnection('api.github.com', timeout=3)
    try:
        conn.request('GET', f'/repos/{_REPO}/releases/latest',
                     headers={'User-Agent': 'tgharness', 'Accept': 'application/vnd.github+json'})
        response = conn.getresponse()
        if response.status != 200:
            return None
        payload = response.read(_LIMIT + 1)
        if len(payload) > _LIMIT:
            return None
        data = json.loads(payload)
        if isinstance(data, dict) and data.get('draft') is False and data.get('prerelease') is False:
            tag = data.get('tag_name')
            if isinstance(tag, str) and re.fullmatch(_VERSION, tag):
                return tag
        return None
    finally:
        conn.close()


def _cached(path, now):
    try:
        with open(path, 'rb', opener=lambda p, flags: os.open(p, flags | os.O_NOFOLLOW | os.O_NONBLOCK)) as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_size > 256:
                return False, None
            item = json.loads(f.read(257))
        tag, checked = item['tag'], item['checked']
        if tag is not None and not (isinstance(tag, str) and re.fullmatch(_VERSION, tag)):
            return False, None
        if type(checked) is int and 0 <= now - checked < (86400 if tag else 900):
            return True, tag
    except (OSError, TypeError, KeyError, ValueError, RecursionError):
        pass
    return False, None


def _save(path, tag, now):
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False)
        try:
            with tmp:
                json.dump(dict(tag=tag, checked=now), tmp)
            os.replace(tmp.name, path)
        finally:
            if os.path.exists(tmp.name):
                os.unlink(tmp.name)
    except OSError:
        pass


def check(current):
    path = DATA_HOME / 'release.json'
    now = int(time.time())
    cached, tag = _cached(path, now)
    if not cached:
        try:
            tag = _latest()
        except (OSError, HTTPException, ValueError, RecursionError):
            tag = None
        _save(path, tag, now)
    info = {'current': current, 'status': 'unavailable', 'cached': cached}
    local = re.fullmatch(_VERSION + r'((?:a|b|rc)[0-9]+)?', current)
    remote = re.fullmatch(_VERSION, tag) if tag else None
    if local and remote:
        here = tuple(map(int, local.groups()[:3]))
        latest = tuple(map(int, remote.groups()))
        newer = latest > here or (latest == here and local[4])
        info.update(latest=tag, status='available' if newer else 'ahead' if here > latest else 'current',
                    url=f'https://github.com/{_REPO}/releases/tag/{tag}')
        if newer:
            info['next_action'] = 'Tell the user about this release. Do not install without approval.'
    return info
