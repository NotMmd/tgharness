"""Linux, isolated, synthetic history benchmark. Run with -I inside unshare -Urn.

See docs/benchmarks.md. Only supply trusted package roots. No live mode.
"""
import argparse
from contextlib import ExitStack
import json
import math
import os
from pathlib import Path
import select
import signal
import socket
import statistics
import subprocess as sp
import sys
import tempfile
import time

CHAT = '-1001234567890'
HERE = Path(__file__).resolve().parent
WARMUP = 5


def summarize(samples):
    if not samples:
        raise ValueError('empty measurement')
    return round(statistics.median(samples), 3), round(sorted(samples)[math.ceil(.95 * len(samples)) - 1], 3)


def verify(reply, transport):
    if not reply.get('ok') or reply['meta'].get('transport') != transport or reply['meta'].get('local_limit_skipped'):
        raise ValueError('failed or misrouted request: ' + str(reply.get('error')))
    actual = [(str(m['id']), m.get('caption'), str(m.get('reply_to', m.get('reply_to_message_id'))),
               str(m.get('topic_id', m.get('message_thread_id'))), m.get('media', '').lower().split('.')[-1])
              for m in reply['data']]
    if actual != [(str(i), '👋 می‌رسیم', str(i - 1), '7', 'document') for i in range(49, 29, -1)]:
        raise ValueError('history parity failed')


# Use the same entry point for all revisions. Patch before any eager imports;
# leave optional Telegram dependencies lazy in IPC clients and stdio bridges.
ENTRY = '''
import sys, runpy
root, tests = sys.argv[1:3]
del sys.argv[1:3]
if root:
    sys.path.insert(0,root)
if '--direct' in sys.argv or 'serve' in sys.argv:
    sys.path.insert(0, tests)
    from support.fake_telegram import deny_network, OfflineClient
    sys.addaudithook(deny_network)
    import pyrogram
    class Client(OfflineClient):
        async def __aenter__(self):
            await self.connect()
            return self
        async def __aexit__(self,*exc):
            await self.stop()
    pyrogram.Client = Client
    from tgharness.cli import main
    main()
else:
    runpy.run_path(tests+'/support/fake_telegram.py',run_name='__main__')
'''


def state(home):
    return sum(f.stat().st_size for f in home.rglob('*') if f.is_file() and f.name != 'fixture.yaml')


def cpu(process):
    # Scheduler runtime (ns) for the persistent process's surviving threads.
    return sum(int(f.read_text().split()[0]) for f in Path(f'/proc/{process.pid}/task').glob('*/schedstat')) / 1e6


def rss(process):
    for line in Path(f'/proc/{process.pid}/status').read_text().splitlines():
        if line.startswith('VmRSS:'):
            return int(line.split()[1])
    raise RuntimeError('missing RSS')


def stop(proc):
    if proc.stdin is None and proc.poll() is None:
        proc.send_signal(signal.SIGINT)
    try:
        proc.communicate(timeout=15)
    except sp.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise
    if proc.returncode not in (0, 130):
        raise RuntimeError('unclean fixture shutdown')


def receive(proc):
    if not select.select([proc.stdout], [], [], 20)[0]:
        raise TimeoutError('fixture timeout')
    return json.loads(proc.stdout.readline())


class Run:
    def __init__(self, stack, build, root, view, mode):
        self.key = f'{build}/{mode}/{view}'
        self.mode = mode
        self.view = view
        self.seq = 0
        self.samples = []
        self.services = {}
        self.home = home = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        config = home / 'fixture.yaml'
        config.write_text('telegram:\n  api_id: 1\n  api_hash: synthetic\n  no_updates: true\n'
                          '  session_name: office\nharness:\n  pretty_json: false\n')
        env = dict(HOME=str(home), TMPDIR=str(home), XDG_RUNTIME_DIR=str(home), XDG_CONFIG_HOME=str(home/'conf'),
                   XDG_DATA_HOME=str(home/'data'), TGHARNESS_CONFIG=str(config), TGHARNESS_WORKDIR=str(home/'state'),
                   TGHARNESS_IPC_SOCKET='bench.sock', TGHARNESS_NO_UPDATES='1', TGHARNESS_PRETTY_JSON='0')
        self.opts = dict(cwd=home, env=env, stdout=sp.PIPE)
        self.cmd = [sys.executable, '-I', '-c', ENTRY, root, str(HERE)]
        self.args = ['--compact'] + (['--direct'] if mode == 'direct' else [])
        if view != 'full':
            self.args.extend(['--view', view])
        self.args.extend(['history', CHAT, '--limit', '20'])
        if mode == 'direct':
            return
        proc = sp.Popen(self.cmd + ['serve'], stdin=sp.DEVNULL, **self.opts)
        stack.callback(stop, proc)
        ready = receive(proc)
        if not ready['ok'] or ready['data']['status'] != 'ready' or any(ready['data'].get('startup', {}).values()):
            raise RuntimeError('fixture startup failed')
        self.services['daemon'] = proc
        if mode == 'mcp':
            bridge = sp.Popen(self.cmd + ['mcp', '--allow', 'default:' + CHAT], stdin=sp.PIPE, **self.opts)
            stack.callback(stop, bridge)
            self.services['bridge'] = bridge

    def call(self):
        self.seq += 1
        before = {k: cpu(v) for k, v in self.services.items()}
        cost = peak = 0
        start = time.perf_counter_ns()
        if self.mode == 'mcp':
            bridge = self.services['bridge']
            params = {'name': 'tg_history', 'arguments': dict(account='default', chat_id=CHAT, view=self.view, limit=20),
                      '_meta': {'io.modelcontextprotocol/protocolVersion': '2026-07-28',
                                'io.modelcontextprotocol/clientInfo': {'name': 'offline', 'version': '1'},
                                'io.modelcontextprotocol/clientCapabilities': {}}}
            request = dict(jsonrpc='2.0', id=self.seq, method='tools/call', params=params)
            bridge.stdin.write((json.dumps(request) + '\n').encode())
            bridge.stdin.flush()
            frame = receive(bridge)
            if frame['id'] != self.seq or frame['result']['isError']:
                raise RuntimeError('invalid MCP response')
            reply = frame['result']['structuredContent']
        else:
            with sp.Popen(self.cmd + self.args, stdin=sp.DEVNULL, **self.opts) as proc:
                raw = proc.stdout.read()
                _, status, usage = os.wait4(proc.pid, 0)
                proc.returncode = os.waitstatus_to_exitcode(status)
                if proc.returncode:
                    raise RuntimeError(f'{self.key}: {raw[:250]!r}')
                cost = (usage.ru_utime + usage.ru_stime) * 1000
                peak = usage.ru_maxrss
                reply = json.loads(raw)
        elapsed = (time.perf_counter_ns() - start) / 1e6
        cost += sum(cpu(p) - before[k] for k, p in self.services.items())
        verify(reply, 'direct' if self.mode == 'direct' else 'ipc')
        if (self.home/'writes').exists():
            raise RuntimeError('unexpected mutation')
        if self.seq > WARMUP:
            self.record(elapsed, cost, peak, reply)

    def record(self, elapsed, cost, peak, reply):
        # In-memory Unicode replies would inflate later wait4 peaks across fork/exec.
        body = json.dumps(reply, ensure_ascii=False, separators=(',', ':')).encode()
        self.spool.write(body + b'\n')
        self.samples.append((elapsed, cost, peak))

    def finish(self):
        self.resident = {k: rss(v) for k, v in self.services.items()}
        self.disk = state(self.home)

    def summary(self, encoder):
        times, costs, peaks = zip(*self.samples)
        self.spool.seek(0)
        sizes, tokens = [], []
        for line in self.spool:
            body = line.removesuffix(b'\n')
            sizes.append(len(body))
            tokens.append(len(encoder.encode_ordinary(body.decode())))
        if len(tokens) != len(times):
            raise RuntimeError('incomplete sample set')
        med, tail = summarize(times)
        return dict(n=len(times), errors=0, median_ms=med, p95_ms=tail, cpu_ms=summarize(costs)[0],
                    cli_peak_kib=statistics.median(peaks) or None, rss_kib=self.resident, state_bytes=self.disk,
                    utf8_bytes=statistics.median(sizes), o200k_base=statistics.median(tokens))


def measure(files, builds, mode, rounds):
    with ExitStack() as stack:
        runs = [Run(stack, name, root, view, mode) for name, root, modern in builds
                for view in (['full', 'brief'] if modern else ['full'])]
        if mode == 'ipc':
            runs += [Run(stack, name, root, 'brief', 'mcp') for name, root, modern in builds if modern]
        due = {}
        for run in runs:
            run.spool = files.enter_context(tempfile.TemporaryFile())
        for i in range(rounds + WARMUP):
            # Independent synthetic owners. Keep default admission enabled. Never time pacing sleeps.
            for run in runs:
                time.sleep(max(0, due.get(run.key, 0) - time.monotonic()))
                run.call()
                due[run.key] = time.monotonic() + (5.1 if mode == 'direct' else 2.05)
        for run in runs:
            run.finish()
        return runs


def main():
    if not sys.flags.isolated or any(name != 'lo' for _, name in socket.if_nameindex()):
        raise SystemExit('Run Python -I in an isolated Linux network namespace.')
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('legacy', 'modern'):
        parser.add_argument('--' + flag, action='append', default=[], metavar='LABEL=PACKAGE_PARENT')
    parser.add_argument('--smoke', action='store_true')
    args = parser.parse_args()
    builds = [('candidate', '', True)]
    for modern, entries in [(False, args.legacy), (True, args.modern)]:
        for entry in entries:
            name, path = entry.split('=', 1)
            root = Path(path).resolve()
            if not (root/'tgharness/cli.py').is_file() or any(name == key for key, *_ in builds):
                parser.error('invalid package or duplicate name')
            builds.append((name, str(root), modern))
    if args.smoke:
        global WARMUP
        WARMUP = 0
    with ExitStack() as files:
        runs = measure(files, builds, 'direct', 1 if args.smoke else 10)
        runs += measure(files, builds, 'ipc', 1 if args.smoke else 100)
        # Do not let tokenizer allocation inflate child RSS.
        from tgharness.core.budget import encoding
        from importlib.metadata import version
        enc = encoding('o200k_base')
        print(json.dumps(dict(python=sys.version.split()[0], fork=version('pyrotgfork'), mcp=version('mcp'),
                              warmups=WARMUP, rows=20, runs={r.key: r.summary(enc) for r in runs}), indent=2))


if __name__ == '__main__':
    main()
