import tempfile
import unittest
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from tgharness.core import limits
from tgharness.core.errors import HarnessError


class Limits(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "alias.session"

    def test_configure_is_atomic_and_does_not_erase_history(self):
        with patch.object(limits, "now", return_value=1000):
            limits.reserve(self.path, "read")
            doc = limits.configure(self.path, {"read": 1, "write": 2})
            self.assertEqual(doc["remaining"]["read"], 0)
            with self.assertRaises(HarnessError) as err:
                limits.reserve(self.path, "read")
            self.assertEqual(err.exception.payload()["retry_after"], 60)
            for bad in ({"read": 10, "write": 0}, {"read": True}, {"premium": True},
                        {"reset": True, "read": 60}, {"burst": 999}, {}):
                with self.assertRaises(HarnessError):
                    limits.configure(self.path, bad)
            self.assertEqual(limits.status(self.path)["configured"]["read"], 1)
            doc = limits.configure(self.path, {"reset": True})
            self.assertEqual(doc["remaining"]["read"], 29)
            self.assertFalse(self.path.exists())

    def test_weight_burst_and_refill(self):
        with patch.object(limits, "now", return_value=100) as clock:
            for _ in range(3):
                limits.reserve(self.path, "read")
            with self.assertRaises(HarnessError) as err:
                limits.reserve(self.path, "write")
            self.assertEqual(err.exception.payload()["bucket"], "burst")
            clock.return_value += 1
            limits.reserve(self.path, "read", cost=limits.cost("history", {"limit": 1000}))
            self.assertEqual(limits.status(self.path)["remaining"]["read"], 17)
            self.assertEqual(limits.cost("mcp_read", {"op": "history", "inputs": {"limit": 5}}), 1)
            self.assertEqual(limits.cost("dialogs", {"scan_limit": 500, "pinned_only": True}), 5)
            self.assertEqual(limits.cost("search_global", {"scope": "all", "cursor": "p1.220." + "a" * 24, "refs": True}), 8)
            self.assertEqual(limits.cost("mcp_read", {"op": "search", "inputs": {"local": True, "refs": True}}), 2)
            self.assertEqual(limits.status(self.path.with_name("other"))["remaining"]["read"], 30)

    def test_refill_after_lowering_limits(self):
        with patch.object(limits, "now", return_value=100) as clock:
            limits.reserve(self.path, "read", direct=True)
            clock.return_value += 0.5
            limits.reserve(self.path, "read", direct=True)
            limits.reserve(self.path, "read")
            clock.return_value += 0.5
            doc = limits.configure(self.path, {"read": 1, "burst": 1})
            self.assertEqual(doc["next_refill_seconds"]["read"], 60)
            self.assertEqual(doc["next_refill_seconds"]["burst"], 2)

    def test_direct_share_and_explicit_override(self):
        limits.configure(self.path, {"connections": 1})
        self.assertEqual(limits.status(self.path)["remaining"]["connections"], 1)
        limits.reserve(self.path, "read", direct=True)
        with self.assertRaises(HarnessError) as blocked:
            limits.reserve(self.path, "read", direct=True)
        self.assertEqual(blocked.exception.payload()["bucket"], "direct")
        limits.reserve(self.path, "read", direct=True, skip=True)
        with self.assertRaises(HarnessError):
            limits.reserve(self.path, "read", direct=True)
        limits.reserve(self.path, "read")
        self.assertEqual(limits.status(self.path)["remaining"]["read"], 28)

    def test_adaptive_recovery_and_no_reset_during_cooldown(self):
        with patch.object(limits, "now", return_value=100) as clock:
            limits.freeze(self.path, 30)
            doc = limits.configure(self.path, {"reset": True})
            self.assertEqual(doc["cooldown_seconds"], 30)
            clock.return_value = 130
            self.assertEqual(limits.status(self.path)["effective"]["read"], 15)
            clock.return_value = 280
            self.assertTrue(15 < limits.status(self.path)["effective"]["read"] < 30)
            clock.return_value = 430
            self.assertEqual(limits.status(self.path)["effective"]["read"], 30)

    def test_chat_budget_isolated(self):
        limits.configure(self.path, {"per_chat": 1})
        limits.charge_chat(self.path, 1234)
        with self.assertRaises(HarnessError):
            limits.charge_chat(self.path, "1234")
        limits.charge_chat(self.path, 1235)
        self.assertNotIn("1234", str(limits.status(self.path)))

    def test_bad_storage_fails_closed(self):
        (self.path.parent / ".tgharness-limits").symlink_to(self.path.parent, target_is_directory=True)
        with self.assertRaises(HarnessError) as denied:
            limits.reserve(self.path, "read", skip=True)
        self.assertEqual(denied.exception.code, "LIMIT_STORAGE")

    def test_concurrent_writes(self):
        limits.configure(self.path, {"burst": 12})
        def write(_):
            try:
                limits.reserve(self.path, "write")
                return True
            except HarnessError as exc:
                self.assertEqual(exc.code, "LOCAL_RATE_LIMIT")
                return False
        with ThreadPoolExecutor(2) as executor:
            self.assertEqual(sum(executor.map(write, range(20))), 10)

    def test_server_wait_survives_bypass_and_isolation(self):
        with patch.object(limits, "now", return_value=100) as clock:
            limits.freeze(self.path, 17)
            limits.freeze(self.path, 2)
            clock.return_value = 101.5
            with self.assertRaises(HarnessError) as blocked:
                limits.reserve(self.path, "write", skip=True)
            self.assertEqual(blocked.exception.code, "FLOOD_WAIT")
            self.assertEqual(blocked.exception.payload()["retry_after"], 16)
            limits.reserve(self.path.with_name("other.session"), "read")
            clock.return_value = 117
            limits.reserve(self.path, "read")

class Scheduling(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from types import SimpleNamespace as Obj
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.session"
        self.pool = Obj(config=Obj(account=lambda name: Obj(protocol="mtproto", session_file=self.path)), persistent=True)

    async def test_identical_inflight_only(self):
        import asyncio
        from unittest.mock import AsyncMock
        from tgharness.core.router import dispatch_request
        self.pool.get = AsyncMock(return_value=object())
        async def dispatch(app, command, args, request_id, account):
            await asyncio.sleep(0.05)
            return {"ok": True, "meta": {"request_id": request_id}, "data": []}
        async def one(i, chat):
            return await dispatch_request(self.pool, "history", {"chat_id": chat},
                                          request_id=str(i), account_names=["home"])
        with patch("tgharness.core.router.dispatch", dispatch):
            first, second, third = await asyncio.gather(one(1, 42), one(2, 42), one(3, 43))
            self.assertEqual(self.pool.get.await_count, 2)
            self.assertEqual([x["meta"]["request_id"] for x in (first, second, third)], ["1", "2", "3"])
            await one(4, 42)
            self.assertEqual(self.pool.get.await_count, 3)

    async def test_parallel_bound_release_and_no_quota_charge_on_rejection(self):
        limits.configure(self.path, {"parallel": 1, "wait_ms": 0})
        async with limits.admit(self.path, "read"):
            with self.assertRaises(limits.Throttled) as caught:
                async with limits.admit(self.path, "read"):
                    self.fail("unexpected admission")
            self.assertEqual(caught.exception.payload()["bucket"], "parallel")
        async with limits.admit(self.path, "read"):
            self.assertEqual(limits.status(self.path)["remaining"]["read"], 28)

    async def test_soft_wait_not_applied_to_writes_or_server_errors(self):
        limits.configure(self.path, {"burst": 1, "wait_ms": 1500})
        limits.reserve(self.path, "read")
        with self.assertRaises(limits.Throttled):
            async with limits.admit(self.path, "write"):
                self.fail()
        async with limits.admit(self.path, "read"):
            self.assertEqual(limits.status(self.path)["remaining"]["read"], 28)
        limits.freeze(self.path, 1)
        with self.assertRaises(limits.ServerWait):
            async with limits.admit(self.path, "read", skip=True):
                self.fail()

    def test_download_validation_cost(self):
        self.assertEqual(limits.cost("download", {}), 1)
        self.assertEqual(limits.cost("download", {"chat_id": -77}, media_cache=True), 6)
        self.assertEqual(limits.cost("download", {"chat_id": 73}, media_cache=True), 8)
        self.assertEqual(limits.cost("mcp_read", {"op": "download_album", "inputs": {"chat_id": -77}},
                                     media_cache=True), 8)

    def test_folder_cost(self):
        self.assertEqual(limits.cost("folders", {}), 2)
        for action in ("create", "add", "remove", "delete"):
            args = dict(operation="manage_folder", action=action)
            cost = 2 if action == "delete" else 3
            self.assertEqual(limits.cost("agent_write", args), cost)
            self.assertEqual(limits.review_reads(dict(args, execute="plan")), cost + 2)

    def test_topic_admin_cost(self):
        for action in ("create", "rename", "close", "reopen"):
            args = dict(operation="manage_topic", action=action)
            self.assertEqual(limits.cost("agent_write", args), 3 if action == "create" else 4)
            args["execute"] = "plan"
            self.assertEqual(limits.review_reads(args), 4 if action == "create" else 6)

    def test_saved_cost(self):
        self.assertEqual(limits.cost("saved", {"limit": 1}), 2)
        self.assertEqual(limits.cost("mcp_read", {"op": "saved", "inputs": {"limit": 100}}), 3)
        self.assertEqual(limits.cost("saved", {"message_id": 81, "limit": 100}), 2)
        self.assertEqual(limits.cost("agent_write", {"operation": "save_message"}), 4)
        self.assertEqual(limits.review_reads({"operation": "save_message", "execute": "plan"}), 5)

    def test_schedule_cost(self):
        for op in ("schedule", "reschedule", "cancel_scheduled"):
            args = dict(operation=op, topic=7)
            self.assertEqual(limits.cost("agent_write", args), 3 if op == "schedule" else 4)
            args["execute"] = "x"
            self.assertEqual(limits.review_reads(args), 4 if op == "schedule" else 6)
            self.assertEqual(limits.cost("agent_write", args), 1)

    def test_draft_cost(self):
        self.assertEqual(limits.cost("draft", {}), 2)
        for op in ("save_draft", "clear_draft"):
            args = dict(operation=op, topic=7)
            self.assertEqual(limits.cost("agent_write", args), 3)
            args["execute"] = "x"
            self.assertEqual(limits.review_reads(args), 5)
            self.assertEqual(limits.cost("agent_write", args), 1)

    def test_poll_cost(self):
        self.assertEqual(limits.cost("poll_results", {}), 2)
        for op in ("send_poll", "close_poll"):
            args = dict(operation=op)
            self.assertEqual(limits.cost("agent_write", args), 3)
            args.update(execute="x", topic=7)
            self.assertEqual(limits.cost("agent_write", args), 1)
            self.assertEqual(limits.review_reads(args), 5)

    def test_transfer_cost(self):
        for op in ("forward_message", "copy_message"):
            args = dict(operation=op, topic=7)
            self.assertEqual(limits.cost("agent_write", args), 7)
            args.update(execute="x")
            self.assertEqual(limits.cost("agent_write", args), 1)
            self.assertEqual(limits.review_reads(args), 8)

    def test_mutation_cost(self):
        for op in ("edit_message", "delete_message"):
            args = dict(operation=op)
            self.assertTrue(limits.reviewed_native(args))
            self.assertEqual(limits.cost("agent_write", args), 3)
            args.update(topic=7, execute="x")
            self.assertEqual(limits.cost("agent_write", args), 1)
            self.assertEqual(limits.review_reads(args), 5)

    def test_album_cost(self):
        args = dict(operation="send_album", items=[{}] * 10, topic=7, reply_to_message_id=42)
        self.assertEqual(limits.cost("agent_write", args), 4)
        args["execute"] = "approved"
        self.assertEqual(limits.cost("agent_write", args), 10)
        self.assertEqual(limits.review_reads(args), 5)

    def test_guarded_read_and_claim_cost(self):
        self.assertEqual(limits.cost("inspect", {"with_version": True}), 3)
        self.assertEqual(limits.cost("history", {"with_version": True, "limit": 101}), 3)
        self.assertEqual(limits.page_correction("history", {"with_version": True, "limit": 101}, 2), {"limit": 100})
        self.assertEqual(limits.page_correction("history", {"with_version": True, "limit": 101}, 1), {})
        self.assertEqual(limits.cost("context", dict(with_version=True, focus="auto")), 6)
        self.assertEqual(limits.cost("context", dict(with_version=True, focus="auto", link="m1:202:73:42")), 6)
        args = dict(operation="send", expect_version="a"*32, reply_to_message_id=42)
        self.assertEqual(limits.cost("agent_write", args), 3)
        self.assertEqual(limits.review_reads(dict(args, execute="b"*32)), 5)

    def test_link_cost(self):
        link = "t.me/channel/66?comment=43"
        self.assertEqual(limits.cost("resolve", {"link": "t.me/channel/66"}), 2)
        self.assertEqual(limits.cost("mcp_read", {"op": "resolve", "inputs": {"link": link}}), 4)
        self.assertEqual(limits.cost("inspect", {"ref": link}), 5)
        self.assertEqual(limits.cost("context", {"link": link, "bundle": True, "parents": 2}), 8)

    def test_member_page_cost(self):
        self.assertEqual(limits.cost("permissions", {}), 3)
        self.assertEqual(limits.cost("members", {"limit": 100}), 3)
        self.assertEqual(limits.cost("mcp_read", {"op": "members", "inputs": {"limit": 100, "cursor": "p1.200." + "a" * 24}}), 4)
        self.assertEqual(limits.cost("members", {"cursor": "p1.975." + "a" * 24, "limit": 50}), 7)
