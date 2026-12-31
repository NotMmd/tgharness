import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tgharness.core.errors import HarnessError
from tgharness.core.ipc import config, send_ipc_command


class WireCompatibilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_unknown_version_never_reaches_handler(self):
        from unittest.mock import AsyncMock
        from tgharness.core.ipc import HarnessIPCServer
        handler = AsyncMock(return_value={"ok": True})
        server = HarnessIPCServer(None, handler)
        reader = asyncio.StreamReader()
        wire = "scoped.future.v8.agent_write"
        reader.feed_data(json.dumps({"command": wire, "request_id": "unknown"}).encode() + b"\n")
        reply = json.loads(await server._response_frame(reader, None))
        handler.assert_not_awaited()
        self.assertEqual(reply["error"]["code"], "DAEMON_OUTDATED")
        self.assertEqual(reply["meta"]["operation"], wire)

    def test_mixed_batch_feature_is_order_independent(self):
        from tgharness.core.ipc import _read_prefix
        cases = [([{"op": "saved"}, {"op": "folders"}], "scoped.folders.v1."),
                 ([{"op": "history", "args": {"view": "auto"}}, {"op": "context", "args": {"focus": "quote"}}],
                  "scoped.bundle.v2."),
                 # Prefix selection is independent of the separate batch allowlist.
                 ([{"op": "folders"}, {"op": "capabilities", "args": {"chat_id": 73}}], "scoped.capabilities.v1.")]
        for command in ("batch", "mcp_batch"):
            for rows, want in cases:
                for order in (rows, rows[::-1]):
                    self.assertEqual(_read_prefix(command, {"requests": order}, "old"), want)

    async def test_old_daemon_cannot_silently_ignore_scope_or_download_budget(self):
        received = []

        async def old_daemon(reader, writer):
            request = json.loads(await reader.readline())
            received.append(request["command"])
            # An old daemon recognizes unversioned operations only.
            payload = {"ok": False, "error": {"type": "ValueError"}, "data": None,
                       "meta": {"request_id": request["request_id"], "operation": request["command"]}}
            writer.write(json.dumps(payload).encode() + b"\n")
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "legacy.sock"
            server = await asyncio.start_unix_server(old_daemon, str(path))
            async with server:
                with patch.object(config, "ipc_socket", path):
                    with self.assertRaises(HarnessError) as raised:
                        await send_ipc_command("account_permissions", {"mode": "full"}, account_names=["work"])
                    self.assertEqual(raised.exception.code, "DAEMON_OUTDATED")
                    self.assertEqual(received[-1], "scoped.delegation.admin.v1.account_permissions")
                    recall = {"recall_pack": "AgentArt"}
                    for op, args in (("emoji_note", {"description": "icon"}), ("reactions", recall),
                                     ("mcp_read", {"op": "reactions", "inputs": recall})):
                        with self.assertRaises(HarnessError) as raised:
                            await send_ipc_command(op, args, request_id="memory")
                        self.assertEqual(raised.exception.code, "DAEMON_OUTDATED")
                        self.assertEqual(received[-1], "scoped.packs.v2." + op)
                    auto = {"view": "auto"}
                    batch = {"requests": [{"op": "folders"}, {"op": "history", "args": auto}]}
                    for op, args in (("history", auto), ("mcp_read", {"op": "inspect", "inputs": auto}),
                                     ("batch", batch), ("mcp_batch", batch)):
                        with self.assertRaises(HarnessError) as raised:
                            await send_ipc_command(op, args, request_id="auto")
                        self.assertEqual(raised.exception.code, "DAEMON_OUTDATED")
                        self.assertEqual(received[-1], "scoped.auto.v1." + op)
                    for command in ("download", "search", "dialogs", "history", "agent_write",
                                    "emoji_pack", "emoji_art", "emoji_note", "emoji_save"):
                        with self.assertRaises(HarnessError) as raised:
                            await send_ipc_command(command, {"view": "brief"}, request_id="one")
                        self.assertEqual(raised.exception.code, "DAEMON_OUTDATED")
                        self.assertNotEqual(received[-1], command)
                    with self.assertRaises(HarnessError) as raised:
                        await send_ipc_command("wait", {"chat_id": 73, "timeout": 1}, request_id="wait")
                    self.assertEqual(raised.exception.code, "DAEMON_OUTDATED")
                    self.assertEqual(received[-1], "scoped.events.v1.wait")
                    with self.assertRaises(HarnessError) as raised:
                        await send_ipc_command("watch", {"chat_id": 73}, request_id="watch")
                    self.assertEqual(raised.exception.code, "DAEMON_OUTDATED")
                    self.assertEqual(received[-1], "scoped.events.v2.watch")
                    for key in ("consumer", "cursor"):
                        with self.assertRaises(HarnessError) as raised:
                            await send_ipc_command("watch", {"chat_id": 73, key: "x"}, request_id="resume")
                        self.assertEqual(raised.exception.code, "DAEMON_OUTDATED")
                        self.assertEqual(received[-1], "scoped.events.v3.watch")
                    with self.assertRaises(HarnessError) as raised:
                        await send_ipc_command("media_preview", {"ref": "m1:1:2:3"}, request_id="preview")
                    self.assertEqual(raised.exception.code, "DAEMON_OUTDATED")
                    self.assertEqual(received[-1], "scoped.preview.v1.media_preview")
                    with self.assertRaises(HarnessError) as raised:
                        await send_ipc_command("media_preview", {"ref": "m1:1:2:3", "frames": 3,
                                                                "allow_original": True}, request_id="frames")
                    self.assertEqual(raised.exception.code, "DAEMON_OUTDATED")
                    self.assertEqual(received[-1], "scoped.preview.v2.media_preview")
                    for callback, version in ((None, "preview.v3"), (asyncio.sleep, "progress.v2")):
                        with self.assertRaises(HarnessError) as raised:
                            await send_ipc_command("media_preview", {"emojis": True}, request_id="sheet",
                                                   on_progress=callback)
                        self.assertEqual(raised.exception.code, "DAEMON_OUTDATED")
                        self.assertEqual(received[-1], f"scoped.{version}.media_preview")
                    for callback, version in ((None, "preview.v4"), (asyncio.sleep, "progress.v3")):
                        with self.assertRaises(HarnessError) as raised:
                            await send_ipc_command("media_preview", {"layout": True}, request_id="layout",
                                                   on_progress=callback)
                        self.assertEqual(raised.exception.code, "DAEMON_OUTDATED")
                        self.assertEqual(received[-1], f"scoped.{version}.media_preview")
                    page = {"view": "brief", "max_tokens": 300}
                    for op, args in [("history", page), ("mcp_read", {"op": "history", "inputs": page})]:
                        with self.assertRaises(HarnessError) as raised:
                            await send_ipc_command(op, args, request_id="new")
                        self.assertEqual(raised.exception.code, "DAEMON_OUTDATED")
                        self.assertNotEqual(received[-1], "scoped.v4." + op)
                    for op, args in [("history", {"refs": True, "max_tokens": 500}),
                                     ("download", {"ref": "m1:1:2:3"}),
                                     ("mcp_read", {"op": "history", "inputs": {"refs": True}})]:
                        with self.assertRaises(HarnessError):
                            await send_ipc_command(op, args, request_id="refs")
                        self.assertEqual(received[-1], "scoped.refs.v1." + op)

                    for op in ("batch", "mcp_batch"):
                        with self.assertRaises(HarnessError) as err:
                            await send_ipc_command(op, {}, request_id="reads")
                        self.assertEqual(err.exception.code, "DAEMON_OUTDATED")
                        self.assertEqual(received[-1], "scoped.batch.v1." + op)

                    with self.assertRaises(HarnessError) as err:
                        await send_ipc_command("changes", {"since_last": True}, request_id="poll")
                    self.assertEqual(err.exception.code, "DAEMON_OUTDATED")
                    self.assertEqual(received[-1], "scoped.delta.v1.changes")

                    with self.assertRaises(HarnessError) as err:
                        await send_ipc_command("changes", {"since_last": True, "recheck": 5}, request_id="review")
                    self.assertEqual(err.exception.code, "DAEMON_OUTDATED")
                    self.assertEqual(received[-1], "scoped.delta.v2.changes")

                    for op, args in [("capabilities", {"chat_id": 73}),
                                     ("mcp_read", {"op": "capabilities", "inputs": {"chat_id": 73}})]:
                        with self.assertRaises(HarnessError) as err:
                            await send_ipc_command(op, args, request_id="caps")
                        self.assertEqual(err.exception.code, "DAEMON_OUTDATED")
                        self.assertEqual(received[-1], "scoped.capabilities.v1." + op)

                    for op, args in [("inbox", {}), ("mcp_read", {"op": "inbox"}),
                                     ("mcp_batch", {"requests": [{"op": "inbox"}]})]:
                        with self.assertRaises(HarnessError) as err:
                            await send_ipc_command(op, args, request_id="inbox")
                        self.assertEqual(err.exception.code, "DAEMON_OUTDATED")
                        self.assertEqual(received[-1], "scoped.inbox.v1." + op)

                    with self.assertRaises(HarnessError) as raised:
                        with patch("tgharness.core.ipc._account_binding", return_value="test"):
                            await send_ipc_command("agent_write", {"operation": "send"}, account_names=["work"])
                    self.assertEqual(raised.exception.code, "DAEMON_OUTDATED")
                    self.assertEqual(received[-1], "scoped.sender.v1.agent_write")
                    guarded = {"with_version": True, "view": "auto"}
                    batch = {"requests": [{"op": "identity"}, {"op": "context", "args": dict(guarded, focus="reply")}]}
                    for op, args in [("inspect", guarded), ("history", guarded), ("mcp_read", {"op": "reactions", "inputs": guarded}),
                                     ("batch", batch), ("mcp_batch", batch),
                                     ("agent_write", {"operation": "react", "expect_version": "a" * 32}),
                                     ("agent_write", {"operation": "send_media", "expect_version": "a" * 32})]:
                        with self.assertRaises(HarnessError) as err:
                            with patch("tgharness.core.ipc._account_binding", return_value="synthetic"):
                                await send_ipc_command(op, args, request_id="pin", account_names=["work"])
                        self.assertEqual(err.exception.code, "DAEMON_OUTDATED")
                        self.assertEqual(received[-1], ("scoped.sender.v1." if op == "agent_write" else "scoped.guard.v1.") + op)

                    opts = {"focus": "auto", "view": "auto"}
                    batch = {"requests": [{"op": "identity"}, {"op": "context", "args": opts}]}
                    for op, args in [("context", opts), ("mcp_read", {"op": "context", "inputs": opts}),
                                     ("batch", batch), ("mcp_batch", batch)]:
                        with self.assertRaises(HarnessError) as err:
                            with patch("tgharness.core.ipc._account_binding", return_value="synthetic"):
                                await send_ipc_command(op, args, request_id="focus", account_names=["work"])
                        self.assertEqual(err.exception.code, "DAEMON_OUTDATED")
                        self.assertEqual(received[-1], "scoped.bundle.v2." + op)

                    opts = {"bundle": True}
                    batch = {"requests": [{"op": "context", "args": opts}]}
                    for op, args in [("context", opts), ("mcp_read", {"op": "context", "inputs": opts}),
                                     ("batch", batch), ("mcp_batch", batch), ("context", {})]:
                        with self.assertRaises(HarnessError) as err:
                            await send_ipc_command(op, args, request_id="bundle")
                        self.assertEqual(err.exception.code, "DAEMON_OUTDATED")
                        self.assertEqual(received[-1], ("scoped.bundle.v1." if args else "scoped.v4.") + op)

                    for op, args in [("search", {"near": 42}), ("search", {"before": 0}),
                                     ("search", {"local": True}), ("search_global", {"refs": True}),
                                     ("pinned", {"max_tokens": 300}), ("mentions", {"explain": True}),
                                     ("mcp_read", {"op": "search", "inputs": {"local": True}}),
                                     ("batch", {"requests": [{"op": "search", "args": {"local": True}}]}),
                                     ("mcp_batch", {"requests": [{"op": "pinned", "args": {"refs": True}}]})]:
                        with self.assertRaises(HarnessError) as err:
                            await send_ipc_command(op, args, request_id="search")
                        self.assertEqual(err.exception.code, "DAEMON_OUTDATED")
                        self.assertEqual(received[-1], "scoped.search.v1." + op)

                    for op, args in [("resolve", {"link": "t.me/example/42"}), ("mcp_read", {"op": "resolve"}),
                                     ("context", {"link": "t.me/channel/66?comment=43"}),
                                     ("inspect", {"ref": "t.me/channel/66?single"}),
                                     ("batch", {"requests": [{"op": "search", "args": {"local": True}}, {"op": "resolve"}]})]:
                        with self.assertRaises(HarnessError) as err:
                            await send_ipc_command(op, args, request_id="link")
                        self.assertEqual(err.exception.code, "DAEMON_OUTDATED")
                        self.assertEqual(received[-1], "scoped.links.v1." + op)

                    for op, args in [("me", {"_safe_profile": True}), ("get_chat", {"_safe_profile": True}),
                                     ("profile", {}), ("mcp_read", {"op": "permissions"}),
                                     ("batch", {"requests": [{"op": "resolve"}, {"op": "members"}]})]:
                        with self.assertRaises(HarnessError) as err:
                            await send_ipc_command(op, args, request_id="profile")
                        self.assertEqual(err.exception.code, "DAEMON_OUTDATED")
                        self.assertEqual(received[-1], "scoped.permissions.v1." + op)

                    with self.assertRaises(HarnessError) as err:
                        await send_ipc_command("agent_write", {"operation": "send_rich"}, request_id="native")
                    self.assertEqual(err.exception.code, "DAEMON_OUTDATED")
                    self.assertEqual(received[-1], "scoped.rich.v1.agent_write")
                    with self.assertRaises(HarnessError) as err:
                        await send_ipc_command("agent_write", {"operation": "send_media"}, request_id="media")
                    self.assertEqual(err.exception.code, "DAEMON_OUTDATED")
                    self.assertEqual(received[-1], "scoped.media.v1.agent_write")
                    with self.assertRaises(HarnessError) as err:
                        await send_ipc_command("agent_write", {"operation": "send_album"}, request_id="album")
                    self.assertEqual(err.exception.code, "DAEMON_OUTDATED")
                    self.assertEqual(received[-1], "scoped.album.v1.agent_write")

                    for op, opts in (("emoji", {}), ("agent_write", {"operation": "react"}),
                                     ("agent_write", {"operation": "send", "custom_emoji": True}),
                                     ("mcp_batch", {"requests": [{"op": "members"}, {"op": "reactions"}]})):
                        with self.assertRaises(HarnessError) as err:
                            await send_ipc_command(op, opts, request_id="emoji")
                        self.assertEqual(err.exception.code, "DAEMON_OUTDATED")
                        self.assertEqual(received[-1], "scoped.emoji.v1." + op)

                    for name in ("edit_message", "delete_message"):
                        with self.assertRaises(HarnessError) as err:
                            await send_ipc_command("agent_write", {"operation": name}, request_id="mutation")
                        self.assertEqual(err.exception.code, "DAEMON_OUTDATED")
                        self.assertEqual(received[-1], "scoped.mutations.v1.agent_write")

                    for name in ("forward_message", "copy_message"):
                        with self.assertRaises(HarnessError) as err:
                            await send_ipc_command("agent_write", {"operation": name}, request_id="transfer")
                        self.assertEqual(err.exception.code, "DAEMON_OUTDATED")
                        self.assertEqual(received[-1], "scoped.transfer.v1.agent_write")

                    for op, opts in (("agent_write", {"operation": "send_poll"}),
                                     ("agent_write", {"operation": "close_poll"}), ("poll_results", {}),
                                     ("mcp_read", {"op": "poll_results"}),
                                     ("mcp_batch", {"requests": [{"op": "reactions"}, {"op": "poll_results"}]})):
                        with self.assertRaises(HarnessError) as err:
                            await send_ipc_command(op, opts, request_id="polls")
                        self.assertEqual(err.exception.code, "DAEMON_OUTDATED")
                        self.assertEqual(received[-1], "scoped.polls.v1." + op)

                    for op, opts in (("folders", {}), ("agent_write", {"operation": "manage_folder"}),
                                     ("mcp_read", {"op": "folders"}),
                                     ("batch", {"requests": [{"op": "saved"}, {"op": "folders"}]}),
                                     ("mcp_batch", {"requests": [{"op": "folders"}, {"op": "saved"}]})):
                        with self.assertRaises(HarnessError) as err:
                            await send_ipc_command(op, opts, request_id="folders")
                        self.assertEqual(err.exception.code, "DAEMON_OUTDATED")
                        self.assertEqual(received[-1], "scoped.folders.v1." + op)

                    for op, opts in (("agent_write", {"operation": "save_message"}), ("saved", {}),
                                     ("mcp_read", {"op": "saved"}),
                                     ("batch", {"requests": [{"op": "saved"}, {"op": "draft"}]}),
                                     ("mcp_batch", {"requests": [{"op": "draft"}, {"op": "saved"}]})):
                        with self.assertRaises(HarnessError) as err:
                            await send_ipc_command(op, opts, request_id="saved")
                        self.assertEqual(err.exception.code, "DAEMON_OUTDATED")
                        self.assertEqual(received[-1], "scoped.saved.v1." + op)

                    with self.assertRaises(HarnessError) as err:
                        await send_ipc_command("agent_write", {"operation": "manage_topic"}, request_id="forum")
                    self.assertEqual(err.exception.code, "DAEMON_OUTDATED")
                    self.assertEqual(received[-1], "scoped.topics.v1.agent_write")

                    for action in ("schedule", "reschedule", "cancel_scheduled"):
                        with self.assertRaises(HarnessError) as err:
                            await send_ipc_command("agent_write", {"operation": action}, request_id="queue")
                        self.assertEqual(err.exception.code, "DAEMON_OUTDATED")
                        self.assertEqual(received[-1], "scoped.schedule.v1.agent_write")

                    for op, opts in (("agent_write", {"operation": "save_draft"}),
                                     ("agent_write", {"operation": "clear_draft"}), ("draft", {}),
                                     ("mcp_read", {"op": "draft"}),
                                     ("mcp_batch", {"requests": [{"op": "poll_results"}, {"op": "draft"}]})):
                        with self.assertRaises(HarnessError) as err:
                            await send_ipc_command(op, opts, request_id="drafts")
                        self.assertEqual(err.exception.code, "DAEMON_OUTDATED")
                        self.assertEqual(received[-1], "scoped.drafts.v1." + op)
