"""Owner-selected budgets must reach the consumer, not just the advertised schema."""
import asyncio
import io
import json
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from tgharness.core import batch, ipc
from tgharness.core.config import Config
from tgharness.core.errors import HarnessError
from tgharness.operations import preview


class TransferBudgets(unittest.IsolatedAsyncioTestCase):
    def settings(self, **options):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            path.write_text(json.dumps({"harness": options}))
            return Config(path)

    def test_invalid_budgets(self):
        for key, value in (("batch_items", True), ("batch_item_bytes", 1023),
                           ("ipc_frame_bytes", -1), ("preview_input_bytes", 0), ("preview_output_bytes", 0)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.settings(**{key: value})

    def test_preview_cli_leaves_default_to_owner(self):
        from tgharness.cli import _command_args, build_parser
        parser = build_parser()
        for extra in ([], ["--max-bytes", "1024"]):
            ns = parser.parse_args(["media", "preview", "73", "12", *extra])
            command, args = _command_args(ns)
            self.assertEqual(command, "media_preview")
            self.assertEqual(args.get("max_bytes", 1), 1024 if extra else 1)

    async def test_batch_schema_and_execution(self):
        cfg = self.settings(batch_items=12, batch_item_bytes=200000)
        with patch.object(batch, "config", cfg, create=True):
            self.assertEqual(batch.request_schema()["maxItems"], 12)
            rows = [dict(id=str(i), op="identity", max_bytes=200000) for i in range(9)]
            perform = AsyncMock(return_value={"ok": True, "data": "x" * 145000, "meta": {}})
            out = await batch.run(SimpleNamespace(persistent=False), "work", "batch", {"requests": rows}, "id", perform)
            self.assertEqual(out["meta"]["success_count"], 9)
            cfg.batch_item_bytes = 2048
            self.assertEqual(batch.request_schema()["items"]["properties"]["max_bytes"]["default"], 2048)

    async def test_large_ipc_reply(self):
        cfg = self.settings(ipc_frame_bytes=3 * 1024**2)
        reader = asyncio.StreamReader()
        reader.feed_data(b'{"command":"me","request_id":"q","args":{}}\n')
        body = "x" * (2 * 1024**2)
        server = ipc.HarnessIPCServer(None, AsyncMock(return_value={"data": body}))
        with patch.object(ipc, "config", cfg):
            self.assertEqual(len(json.loads(await server._response_frame(reader, None))["data"]), len(body))

    @unittest.skipUnless(find_spec("PIL"), "requires preview extra")
    async def test_renderer_uses_both_budgets(self):
        from PIL import Image
        stream = io.BytesIO()
        Image.new("RGB", (32, 32)).save(stream, format="PNG")
        cfg = self.settings(preview_input_bytes=9 * 1024**2, preview_output_bytes=4096)
        with patch.object(preview, "config", cfg):
            _, jpeg = await preview._render([stream.getvalue() + bytes(8 * 1024**2)])
            self.assertTrue(jpeg.startswith(b"\xff\xd8"))
            cfg.preview_output_bytes = 32
            with self.assertRaises(HarnessError) as err:
                await preview._render([stream.getvalue()])
            self.assertEqual(err.exception.code, "PREVIEW_FAILED")
