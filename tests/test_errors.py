import unittest

from tgharness.core.gateway import error_envelope


class RecoveryTransport(unittest.IsolatedAsyncioTestCase):
    async def test_oversize_after_execution_is_not_a_failed_write(self):
        import asyncio
        import json
        from unittest.mock import AsyncMock, patch
        from tgharness.core import ipc
        handler = AsyncMock(return_value={"data": "PRIVATE" * 500})
        server = ipc.HarnessIPCServer(None, handler)
        for execute, code in ((None, "FRAME_TOO_LARGE"), ("a" * 32, "OUTCOME_UNKNOWN")):
            reader = asyncio.StreamReader()
            args = {"operation": "send", "execute": execute}
            request = {"command": "agent_write", "args": args, "request_id": "small"}
            reader.feed_data(json.dumps(request).encode() + b"\n")
            with patch.object(ipc.config, "ipc_frame_bytes", 1024):
                reply = json.loads(await server._response_frame(reader, None))
            self.assertEqual(reply["error"]["code"], code)
            self.assertNotIn("PRIVATE", str(reply))
        self.assertEqual(handler.await_count, 2)

    async def test_oversize_batch_child_keeps_cooldown(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from tgharness.core import batch
        rows = [{"op": "identity", "id": "me", "max_bytes": 1024}]
        for data in ("PRIVATE" * 500, {object()}):
            perform = AsyncMock(return_value={"ok": True, "data": data, "meta": {"telegram_wait_seconds": 45}})
            reply = await batch.run(SimpleNamespace(persistent=False), "work", "batch", {"requests": rows}, "id", perform)
            child, = reply["data"]
            self.assertFalse(child["ok"])
            self.assertEqual(child["meta"].get("telegram_wait_seconds"), 45)
            self.assertEqual(child["error"]["suggested_action"], {"op": "wait", "retry_after": 45})
            self.assertNotIn("PRIVATE", str(reply))


class ErrorTests(unittest.TestCase):
    def test_structured_wait_is_not_a_replay(self):
        from tgharness.core.limits import Throttled
        for kind in ("FloodWait", "FloodPremiumWait"):
            for delay in (True, -1, None, "PRIVATE", 17):
                exc = type(kind, (Exception,), {"value": delay})("PRIVATE")
                error = error_envelope(exc, operation="history")["error"]
                expected = {"op": "wait", "retry_after": 17} if delay == 17 else {"op": "stop"}
                self.assertEqual(error.get("suggested_action"), expected)
                self.assertNotIn("PRIVATE", str(error))
                self.assertIn("next_action", error)
        error = error_envelope(Throttled(1.5), operation="mcp_read")["error"]
        self.assertEqual(error["suggested_action"], {"op": "wait", "retry_after": 2})

    def test_denied_and_ambiguous_errors_never_replay(self):
        from tgharness.core.errors import HarnessError
        for code in ("ACCESS_DENIED", "ITEM_TOO_LARGE", "BUDGET_TOO_SMALL", "AUTH_REQUIRED"):
            err = error_envelope(HarnessError(code, "error", "hint"), operation="history")["error"]
            self.assertEqual(err.get("suggested_action"), {"op": "stop"})
        err = error_envelope(TimeoutError("PRIVATE"), operation="send")["error"]
        self.assertEqual(err["suggested_action"], {"op": "receipt"})
        self.assertNotIn("PRIVATE", str(err))

    def test_recovery_fields_are_narrow_and_schema_checked(self):
        from tgharness.core import discovery
        for name, args, correction in (
            ("history", {"chat_id": 12, "limit": 500}, {"limit": 100}),
            ("dialogs", {"scan_limit": 200}, {"scan_limit": 100}),
            ("unread", {}, {"scan_limit": 100}),
        ):
            self.assertEqual(discovery.page_patch(name, args, correction), {"op": name, "patch": correction})
            key = next(iter(correction))
            for invalid in ({}, {key: True}, {key: 0}, {key: 10000}, {key: 1.0}, {key: "PRIVATE"},
                            {key: 10, "no_rate_limit": True}, {"chat_id": 42}, {"execute": "a" * 32}):
                self.assertEqual(discovery.page_patch(name, args, invalid), {"op": "stop"})
        for args in ({}, {"chat_id": ""}, {"chat_id": 12, "view": "invalid"},
                     {"chat_id": 12, "max_tokens": 120}, {"chat_id": 12, "is_scheduled": True, "refs": True}):
            self.assertEqual(discovery.page_patch("history", args, {"limit": 100}), {"op": "stop"})
        self.assertEqual(discovery.page_patch("send", {"text": "PRIVATE"}, {"limit": 1}), {"op": "stop"})
        for bad in (True, "a" * 32 + "\n", "PRIVATE", "z" * 32, None):
            self.assertIsNone(discovery.receipt_input(bad))

    def test_lost_reads_and_multi_account_failures_never_request_receipts(self):
        import time
        from tgharness.core.errors import unknown_outcome
        from tgharness.core.router import _batch_envelope
        child = error_envelope(unknown_outcome(), operation="dialogs")
        batch = _batch_envelope([child], ["work"], "dialogs", request_id="x", started=time.monotonic())
        for result in (batch, child):
            self.assertEqual(result["error"].get("suggested_action"), {"op": "stop"})

    def test_flood_wait(self):
        exc = type("FloodWait", (Exception,), {"value": 17})("internal fixture")
        error = error_envelope(exc, operation="history")["error"]
        self.assertEqual(error["code"], "FLOOD_WAIT")
        self.assertEqual(error["retry_after"], 17)
        self.assertTrue(error["retryable"])
        self.assertNotIn("internal fixture", str(error))

    def test_untrusted_error_values_are_not_exposed(self):
        for name, code in [("ChannelPrivate", "ACCESS_DENIED"), ("SessionRevoked", "AUTH_REQUIRED"),
                           ("OtherError", "OPERATION_FAILED")]:
            exc = type(name, (Exception,), {"value": "fixture", "x": "fixture"})("fixture")
            error = error_envelope(exc)["error"]
            self.assertNotIn("fixture", str(error))
            self.assertEqual(error["code"], code)
            self.assertFalse(error["retryable"])
            self.assertTrue(error["next_action"])

    def test_timeout_of_write_is_ambiguous(self):
        error = error_envelope(TimeoutError(), operation="send")["error"]
        self.assertEqual(error["code"], "OUTCOME_UNKNOWN")
        self.assertFalse(error["retryable"])
