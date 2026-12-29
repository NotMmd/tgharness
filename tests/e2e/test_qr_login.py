"""Login through the installed CLI, an isolated PTY and synthetic MTProto responses."""
import os
import pty
import select
import shutil
import subprocess
import time
from tgharness.core.qr_login import ENCODER_PATH
from .base import OfflineCase, TIMEOUT


class TerminalQR(OfflineCase):
    def test_qr_login_requires_local_tty(self):
        self.configure()
        for opts in [('account', 'login', 'work', '--qr'), ('--agent', 'login', '--account', 'work', '--qr'),
                     ('setup', '--qr'), ('account', 'add', 'new', '--login', '--qr')]:
            self.assertEqual(self.invoke(*opts, code=1)['error']['code'], 'LOCAL_TERMINAL_REQUIRED')
        self.assertNotIn('new', self.config.read_text())
        for opts in [('setup', '--no-login', '--qr'), ('account', 'add', 'new', '--kind', 'bot', '--login', '--qr'),
                     ('account', 'login', 'work', '--qr', '--phone', 'test')]:
            self.assertEqual(self.invoke(*opts, code=1)['error']['code'], 'INVALID_ARGUMENT')

    def test_qr_login_cli(self):
        self.configure()
        (self.home / 'qr-fixture').touch()
        master, slave = pty.openpty()
        try:
            import fcntl, struct, termios
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 50, 100, 0, 0))
            opts = {**self.options, 'stdin': slave, 'stdout': slave, 'stderr': slave}
            with subprocess.Popen([*self.cli, 'account', 'login', 'work', '--qr'], **opts) as child:
                data = b''
                deadline = time.monotonic() + TIMEOUT
                try:
                    while time.monotonic() < deadline:
                        if select.select([master], [], [], 0.1)[0]:
                            data += os.read(master, 8192)
                        elif child.poll() is not None:
                            break
                    text = data.decode()
                    self.assertNotIn('tg://', text)
                    self.assertNotIn('fixture-secret', text)
                    self.assertNotIn('Phone [', text)
                    if shutil.which('qrencode', path=ENCODER_PATH):
                        self.assertEqual(child.poll(), 0, text[-300:])
                        self.assertIn('Logged in as', text)
                        self.assertIn('202', text)
                        self.assertIn('█', text)
                        self.assertLess(text.index('\x1b[?1049l'), text.index('Logged in as'))
                        self.assertEqual((self.home / 'qr-result').read_text(), 'office:202:False')
                    else:
                        self.assertIn('QR_UNAVAILABLE', text)
                finally:
                    if child.poll() is None:
                        child.kill()
        finally:
            os.close(master)
            os.close(slave)
