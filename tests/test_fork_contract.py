"""Check PyroTGFork method signatures without opening sessions."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class ForkContractTests(unittest.TestCase):
    def test_gateway_calls_bind_to_installed_client(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(
                [sys.executable, "-I", str(Path(__file__).resolve())],
                cwd=tmp,
                env={"HOME": tmp, "TMPDIR": tmp, "XDG_RUNTIME_DIR": tmp},
                stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", timeout=20,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("send_video_note", result.stdout)
        self.assertIn("get_chat_history", result.stdout)
        for method in ("get_chat_member", "read_chat_history", "send_chat_action"):
            self.assertIn(method, result.stdout.splitlines())


if __name__ == "__main__":
    import asyncio
    import inspect

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from support.fake_telegram import deny_network

    sys.addaudithook(deny_network)
    from pyrogram import Client
    from tgharness.cli import _command_args, build_parser
    from tgharness.core.gateway import call_client_method, dispatch_convenience

    class SignatureProbe:
        # Bind the arguments the gateway actually emits. Never instantiate a Client.
        def __getattr__(self, name):
            signature = inspect.signature(getattr(Client, name))

            async def check(*args, **kwargs):
                signature.bind(None, *args, **kwargs)
                print(name)

            async def stream(*args, **kwargs):
                await check(*args, **kwargs)
                for item in ():
                    yield item

            return stream if name in {"get_chat_history", "get_dialogs", "search_messages"} else check

    async def check_gateway():
        probe = SignatureProbe()
        # Parse migration recipes and bind the decoded arguments, never a real client.
        parser = build_parser()
        for method, params in (
            ("get_chat_member", '{"chat_id":100,"user_id":42}'),
            ("read_chat_history", '{"chat_id":100,"max_id":42}'),
            ("send_chat_action", '{"chat_id":100,"action":{"$enum":"ChatAction.TYPING"},"message_thread_id":7}'),
        ):
            ns = parser.parse_args(["--account", "work", "call", method, "--params", params])
            command, args = _command_args(ns)
            assert command == "call"
            await call_client_method(probe, args["method"], args["params"])
        inspect.signature(Client.get_dialogs).bind(None, limit=21, pinned_only=True, chat_list=1)
        inspect.signature(Client.get_dialogs_count).bind(None, chat_list=1)
        for op in ("me", "history", "get_messages", "send", "upload",
                   "edit", "delete", "forward", "copy", "search", "get_chat", "join", "leave"):
            await dispatch_convenience(probe, op, {
                "chat_id": 100, "from_chat_id": 101, "message_id": 42, "message_ids": [42],
                "text": "offline", "file": "offline.txt", "reply_to_message_id": 1,
            })
        for kind in ("photo", "video", "audio", "voice", "animation", "video_note", "sticker", "document"):
            await dispatch_convenience(probe, "send_media", {
                "chat_id": 100, "media_type": kind, "file": "offline", "caption": "fixture",
                "reply_to_message_id": 42,
            })
        # Probe the optional features required by the next slices, without any calls.
        inspect.signature(Client.get_messages).bind(None, 100, message_ids=[1, 2], replies=0)
        inspect.signature(Client.stream_media).bind(None, object())
        inspect.signature(Client.get_chat).bind(None, 100, force_full=False)
        inspect.signature(Client.get_chat_history).bind(None, 100, offset_id=42, is_scheduled=True)
        inspect.signature(Client.search_messages).bind(None, 100, message_thread_id=42, offset_id=1)
        inspect.signature(Client.send_message).bind(None, 100, "text", reply_parameters=None, message_thread_id=42)
        inspect.signature(Client.get_forum_topics).bind(None, 100, query="q", limit=1)
        inspect.signature(Client.get_forum_topic).bind(None, 100, 7)
        inspect.signature(Client.get_discussion_message).bind(None, 100, 7)
        inspect.signature(Client.get_discussion_replies).bind(None, 100, 7, limit=2)
        inspect.signature(Client.search_global).bind(None, "q", filter=None, limit=2, chat_list=1)
        inspect.signature(Client.search_messages).bind(None, 100, query="q", from_user=5, min_date=None,
                                                       max_date=None, filter=None, limit=2, message_thread_id=7)

    asyncio.run(check_gateway())
