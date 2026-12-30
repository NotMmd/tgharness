"""A bounded worker for trusted, reviewed HTTPS apps. No CDP, profiles or page output."""
import asyncio
from importlib.util import find_spec
import ipaddress
import json
import os
import shutil
import signal
import socket
import sys
import tempfile
from urllib.parse import urlsplit

from .errors import HarnessError


def require_browser():
    if not find_spec('playwright') or not shutil.which('chromium') or os.geteuid() == 0:
        raise HarnessError('BROWSER_REQUIRED', 'Sandboxed Chromium required.',
                           'Install the browser extra and system chromium, then restart as a non-root user.')


async def execute(url, origin, steps):
    # Keep the launch URL off argv and out of the host environment and browser logs.
    with tempfile.TemporaryDirectory() as home:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, '-I', '-m', 'tgharness.core.webview', cwd=home, start_new_session=True,
            env=dict(HOME=home, TMPDIR=home, PATH='/usr/local/bin:/usr/bin:/bin', LANG='C.UTF-8'),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        try:
            await asyncio.wait_for(proc.communicate(json.dumps([url, origin, steps]).encode()), 22)
            if proc.returncode != 0:
                raise RuntimeError('Browser did not complete')
        finally:
            if proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await proc.wait()


def resolve(host):
    rows = socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)
    addresses = [ipaddress.ip_address(row[4][0]) for row in rows]
    if not addresses or any(not ip.is_global or ip.is_multicast for ip in addresses):
        raise ValueError
    return str(addresses[0])


def fetch(req, host, ip):
    # Do not continue browser requests: redirects could otherwise escape the route handler.
    # Connect to the prechecked public IP, retaining hostname verification and TLS SNI.
    from http.client import HTTPSConnection
    parts = urlsplit(req.url)
    if parts.scheme != 'https' or parts.netloc != host or req.method not in ('GET', 'HEAD', 'POST'):
        raise ValueError
    body = req.post_data_buffer
    if body and len(body) > 65536:
        raise ValueError
    path = (parts.path or '/') + ('?' + parts.query if parts.query else '')
    headers = {k: v for k, v in req.all_headers().items() if k.lower() not in
               ('host', 'connection', 'transfer-encoding', 'content-length', 'accept-encoding', 'upgrade')}
    conn = HTTPSConnection(host, timeout=5)
    conn._create_connection = lambda addr, *a, **kw: socket.create_connection((ip, 443), *a, **kw)
    try:
        conn.request(req.method, path, body, headers)
        response = conn.getresponse()
        if 300 <= response.status < 400 or response.status < 200:
            raise ValueError
        payload = response.read(4194305)
        if len(payload) > 4194304:
            raise ValueError
        keep = {k: v for k, v in response.getheaders() if k.lower() not in
                ('connection', 'transfer-encoding', 'content-length', 'alt-svc', 'refresh', 'location', 'upgrade')}
        return dict(status=response.status, headers=keep, body=payload)
    finally:
        conn.close()


def render(url, origin, steps, ip):
    from playwright.sync_api import sync_playwright
    host = urlsplit(origin).hostname
    with sync_playwright() as engine:
        browser = engine.chromium.launch(
            executable_path=shutil.which('chromium'), chromium_sandbox=True, headless=True,
            args=['--host-resolver-rules=MAP * ~NOTFOUND', '--proxy-server=http://127.0.0.1:0',
                  '--proxy-bypass-list=<-loopback>',
                  '--disable-quic', '--force-webrtc-ip-handling-policy=disable_non_proxied_udp'])
        try:
            context = browser.new_context(accept_downloads=False, service_workers='block', permissions=[],
                                          viewport={'width': 390, 'height': 844})
            page = context.new_page()
            page.set_default_timeout(2500)
            context.on('page', lambda popup: popup.close())
            context.route_web_socket('**/*', lambda ws: ws.close())

            budget = [64, 16 * 1024**2]

            def gate(route):
                req = route.request
                if (budget[0] > 0 and req.url.startswith(origin + '/') and req.frame == page.main_frame
                        and not req.redirected_from and req.resource_type not in ('media', 'eventsource')):
                    budget[0] -= 1
                    response = fetch(req, host, ip)
                    budget[1] -= len(response['body'])
                    if budget[1] < 0:
                        raise ValueError
                    route.fulfill(**response)
                else:
                    route.abort()

            context.route('**/*', gate)
            response = page.goto(url, wait_until='domcontentloaded', timeout=8000)
            if response is None or not response.ok or response.request.redirected_from:
                raise ValueError
            page.locator('body').wait_for(state='visible')
            for step in steps:
                if not page.url.startswith(origin + '/'):
                    raise ValueError
                if 'click' in step:
                    page.get_by_role('button', name=step['click'], exact=True).click()
                elif 'expect' in step:
                    page.get_by_text(step['expect'], exact=True).wait_for(state='visible')
                else:
                    field = page.get_by_label(step['fill'], exact=True)
                    field.and_(page.locator('textarea,input:not([type]),input[type=text],input[type=search]')).fill(step['value'])
            if not page.url.startswith(origin + '/'):
                raise ValueError
        finally:
            browser.close()


if __name__ == '__main__':
    try:
        target, site, actions = json.load(sys.stdin)
        render(target, site, actions, resolve(urlsplit(site).hostname))
    except Exception:
        sys.exit(1)
