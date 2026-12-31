"""Exercise the trusted local path with real routing, grants and admission."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, patch

import yaml

from tgharness.core.accounts import AccountPool
from tgharness.core.config import Config
from tgharness.core.router import dispatch_request


class LocalCLI(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "config.yaml"
        self.path.write_text(f"telegram:\n  workdir: {temp.name}\n  accounts:\n"
                             "    work: {expected_id: 202, local_cli: true}\n")
        self.pool = AccountPool(Config(self.path))
        self.app = Obj(get_me=AsyncMock(return_value=Obj(id=202, is_bot=False)),
                       get_chat=AsyncMock(return_value=Obj(id=73)), session=object())
        self.pool.clients["work"] = self.app

    def batch(self, *operations):
        args = dict(batch=True, operations=list(operations), stop_on_error=True)
        return dispatch_request(self.pool, "local_cli", args, account_names=["work"])

    async def test_me_returns_the_verified_response_once_per_item(self):
        self.app.get_me.side_effect = [Obj(id=202, is_bot=False, first_name=str(i)) for i in range(20)]
        out = await self.batch(*[{"command": "me"}] * 10)
        self.assertTrue(out["data"]["completed"], out)
        self.assertEqual(self.app.get_me.await_count, 10)
        self.assertEqual([r["response"]["data"]["first_name"] for r in out["data"]["results"]],
                         [str(i) for i in range(10)])

    chat = {"command": "get-chat", "args": {"chat_id": 73}}

    async def test_stable_reads_verify_once_per_request(self):
        out = await self.batch(*[self.chat] * 10)
        self.assertTrue(out["data"]["completed"], out)
        self.assertEqual(self.app.get_chat.await_count, 10)
        self.assertEqual(self.app.get_me.await_count, 1)
        self.app.get_me.return_value = Obj(id=999, is_bot=False)
        out = await self.batch(self.chat)
        self.assertEqual(out["data"]["results"][0]["response"]["error"]["code"], "SENDER_MISMATCH")
        self.assertEqual(self.app.get_chat.await_count, 10)

    async def test_reference_history_shares_the_verified_identity(self):
        async def empty(*args, **kwargs):
            for row in ():
                yield row

        self.app.get_chat_history = empty
        op = dict(command="history", args=dict(chat_id=73, refs=True, view="brief", limit=1))
        out = await self.batch(*[op] * 10)
        self.assertTrue(out["data"]["completed"], out)
        self.assertEqual(self.app.get_me.await_count, 1)

    async def test_local_upload_passes_premium_status_to_fork(self):
        self.app.me = None
        self.app.get_me.return_value.is_premium = True
        self.app.send_document = AsyncMock(return_value=Obj(id=1))
        out = await self.batch(dict(command="upload", args=dict(chat_id=73, file="doc")))
        self.assertTrue(out["data"]["completed"], out)
        self.assertIs(self.app.me, self.app.get_me.return_value)
        self.app.get_me.assert_awaited_once()

    async def test_operator_upload_initializes_premium_status(self):
        self.app.me = None
        self.app.get_me.return_value.is_premium = True
        self.app.send_document = AsyncMock(return_value=Obj(id=1))
        out = await dispatch_request(self.pool, "upload", {"chat_id": 73, "file": "doc"}, account_names=["work"])
        self.assertTrue(out["ok"], out)
        self.assertIs(self.app.me, self.app.get_me.return_value)

    async def test_unchanged_grants_parse_once_per_request(self):
        for item in (self.chat, {"command": "me"}):
            with self.subTest(item=item), patch.object(yaml, "safe_load", wraps=yaml.safe_load) as parse:
                out = await self.batch(*[item] * 10)
                self.assertTrue(out["data"]["completed"], out)
                self.assertLessEqual(parse.call_count, 1)

    async def test_stable_batch_does_not_reread_unchanged_yaml(self):
        reads = []
        original = Path.open

        def track(path, *args, **kwargs):
            if path == self.path:
                reads.append(path)
            return original(path, *args, **kwargs)

        with patch.object(Path, "open", track):
            out = await self.batch(*[self.chat] * 10)
        self.assertTrue(out["data"]["completed"], out)
        self.assertEqual(len(reads), 1)

    async def test_mutating_call_forces_a_new_live_check(self):
        def switch():
            self.app.get_me.return_value = Obj(id=999, is_bot=False)

        self.app.switch = switch
        out = await self.batch(self.chat, {"command": "call", "args": {"method": "switch"}}, self.chat)
        self.assertEqual(out["data"]["results"][2]["response"]["error"]["code"], "SENDER_MISMATCH")
        self.assertEqual(self.app.get_me.await_count, 3)
        self.app.get_chat.assert_awaited_once()

    async def test_session_replacement_forces_a_new_live_check(self):
        def reconnect(chat_id):
            self.app.session = object()
            self.app.get_me.return_value = Obj(id=202, is_bot=True)
            return Obj(id=chat_id)

        self.app.get_chat.side_effect = reconnect
        out = await self.batch(self.chat, self.chat)
        self.assertEqual(out["data"]["results"][1]["response"]["error"]["code"], "SENDER_MISMATCH")
        self.app.get_chat.assert_awaited_once()

    send = {"command": "send", "args": {"chat_id": 73, "text": "local"}}

    async def test_write_does_not_reuse_read_identity(self):
        self.app.get_me.side_effect = [Obj(id=i, is_bot=False) for i in (202, 999)]
        self.app.send_message = AsyncMock()
        out = await self.batch(self.chat, self.send)
        self.assertEqual(out["data"]["results"][1]["response"]["error"]["code"], "SENDER_MISMATCH")
        self.app.send_message.assert_not_awaited()

    async def test_same_size_revocation_between_reads(self):
        import os

        def revoke(chat_id):
            original = self.path.stat()
            self.path.write_text(self.path.read_text().replace("true", "1   "))
            os.utime(self.path, ns=(original.st_atime_ns, original.st_mtime_ns))
            return Obj(id=chat_id)

        self.app.get_chat.side_effect = revoke
        out = await self.batch(self.chat, self.chat)
        self.assertEqual(out["error"]["code"], "READ_ONLY")
        self.app.get_chat.assert_awaited_once()

    async def test_removed_grant_during_sender_check(self):
        def revoke():
            self.path.unlink()
            return Obj(id=202, is_bot=False)

        self.app.get_me.side_effect = revoke
        out = await self.batch(self.chat)
        self.assertEqual(out["data"]["results"][0]["response"]["error"]["code"], "READ_ONLY")
        self.app.get_chat.assert_not_awaited()

    async def test_revoke_while_charging_write(self):
        self.app.send_message = AsyncMock(return_value=Obj(id=1))
        with patch("tgharness.core.limits.charge_chat", side_effect=lambda *a, **kw: self.path.unlink()):
            out = await self.batch(self.send)
        self.app.send_message.assert_not_awaited()
        self.assertEqual(out["data"]["results"][0]["response"]["error"]["code"], "READ_ONLY")

    async def test_session_changed_during_verification_stops_dispatch(self):
        def reconnect():
            self.app.session = object()
            return Obj(id=202, is_bot=False)

        self.app.get_me.side_effect = reconnect
        out = await self.batch(self.chat)
        self.app.get_chat.assert_not_awaited()
        self.assertEqual(out["data"]["results"][0]["response"]["error"]["code"], "SESSION_CHANGED")

    async def test_in_memory_route_rechecks_each_read(self):
        self.path.write_text(self.path.read_text().replace("local_cli", "in_memory: true, local_cli"))
        self.pool.config = Config(self.path)
        self.app.get_me.side_effect = [Obj(id=i, is_bot=False) for i in (202, 999)]
        out = await self.batch(self.chat, self.chat)
        self.app.get_chat.assert_awaited_once()
        self.assertEqual(out["data"]["results"][1]["response"]["error"]["code"], "SENDER_MISMATCH")

    async def test_changed_account_during_verification_denies_dispatch(self):
        def swap():
            self.path.write_text(self.path.read_text().replace("202", "999"))
            self.pool.config = Config(self.path)
            return Obj(id=202, is_bot=False)

        self.app.get_me.side_effect = swap
        out = await self.batch(self.chat)
        self.app.get_chat.assert_not_awaited()
        self.assertEqual(out["data"]["results"][0]["response"]["error"]["code"], "SESSION_CHANGED")

    async def test_client_bound_session_switch(self):
        del self.app.session
        replacement = Obj(get_me=AsyncMock(return_value=Obj(id=999, is_bot=False)), get_chat=AsyncMock())

        def read(chat_id):
            if self.app.get_chat.await_count == 2:
                self.pool.clients["work"] = replacement
            return Obj(id=chat_id)

        self.app.get_chat.side_effect = read
        out = await self.batch(self.chat, self.chat, self.chat)
        self.assertEqual(out["data"]["results"][2]["response"]["error"]["code"], "SENDER_MISMATCH")
        self.app.get_me.assert_awaited_once()
        replacement.get_chat.assert_not_awaited()

    async def test_interleaved_operator_call_invalidates_read_binding(self):
        def switch():
            self.app.get_me.return_value = Obj(id=999, is_bot=False)

        async def read(chat_id):
            await self.batch({"command": "call", "args": {"method": "switch"}})
            return Obj(id=chat_id)

        self.app.switch = switch
        self.app.get_chat.side_effect = read
        out = await self.batch(self.chat, self.chat)
        self.app.get_chat.assert_awaited_once()
        self.assertEqual(out["data"]["results"][1]["response"]["error"]["code"], "SENDER_MISMATCH")
