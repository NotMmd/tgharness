import importlib.util
import subprocess
import sys
import tempfile
import unittest


class Imports(unittest.TestCase):
    def test_base_lazy(self):
        snippet = "from tgharness.cli import build_parser; import sys; build_parser(); "
        snippet += "assert not {'mcp', 'pyrogram', 'tiktoken'} & sys.modules.keys()"
        with tempfile.TemporaryDirectory() as home:
            result = subprocess.run([sys.executable, "-I", "-c", snippet], cwd=home, env={"HOME": home},
                                    capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_filter_contract(self):
        from pyrogram.enums import MessagesFilter
        from tgharness.operations.search import FILTERS
        self.assertEqual(set(FILTERS), {f.name.lower().replace("_", "-") for f in MessagesFilter if f.name != "EMPTY"})

@unittest.skipUnless(importlib.util.find_spec("mcp"), "install the mcp extra")
class Contract(unittest.IsolatedAsyncioTestCase):
    def test_temporary_profile_input_contracts(self):
        from jsonschema import Draft202012Validator as Validator
        from tgharness.cli import build_parser
        from tgharness.core.discovery import schema
        from tgharness.mcp_server import Bridge
        cli = schema(build_parser(), "limits-set")["input_schema"]
        mcp = Bridge(["work:1"], manage_limits=True).tools["tg_limits_set"].input_schema
        for contract in (cli, mcp):
            Validator.check_schema(contract)
            valid = Validator(contract).is_valid
            pair = dict(account="work", profile="conservative", ttl="30m")
            for ttl in ("1s", "59s", "1m", "59m", "1h", "24h"):
                self.assertTrue(valid(dict(pair, ttl=ttl)), ttl)
            for ttl in (True, 30, "01s", "30m\n", "0h", "60m", "-3s", "25h", "۱m", "1d", "1.5h"):
                self.assertFalse(valid(dict(pair, ttl=ttl)), ttl)
            for ok in ({"reset": True}, {"clear_profile": True}, {"read": 1, "write": 2}):
                self.assertTrue(valid(dict(ok, account="work")))
            for bad in ({}, {"profile": "conservative"}, {"ttl": "30m"}, dict(pair, profile="reader"),
                        dict(pair, clear_profile=True), dict(pair, reset=True), dict(pair, read=1),
                        {"clear_profile": True, "read": 1}, {"clear_profile": False}):
                self.assertFalse(valid(dict(bad, account="work")), bad)
            self.assertFalse(valid({"profile": "conservative", "ttl": "1m"}))

    def test_profile_grant_matrix(self):
        from tgharness.mcp_server import Bridge, REVIEWED, DOWNLOADS
        local = {"tg_status", "tg_accounts"}
        forbidden = {"tg_" + k for k in (*REVIEWED, *DOWNLOADS, "limits_set", "receipt", "draft", "watch")}
        profiles = ("minimal", "reader", "assistant", "full")
        broad = dict(writes="reviewed", download_mib=8, manage_limits=True, events=True,
                     checkpoints=True, drafts=True, manage_topics=True, manage_folders=True)
        grants = ["work:*", "work:self"]
        previous = local
        for profile in profiles:
            with self.subTest(profile=profile):
                self.assertEqual(set(Bridge([], profile=profile, **broad).tools), local)
                default = Bridge(["work:73"], profile=profile)
                self.assertFalse(forbidden.intersection(default.tools))
                self.assertNotIn("tg_search_global", default.tools)
                self.assertNotIn("tg_saved", default.tools)
                bridge = Bridge(grants, profile=profile, **broad)
                self.assertLess(previous, set(bridge.tools))
                self.assertEqual(set(bridge.tools), set(bridge.validators))
                self.assertEqual(list(bridge.tools.values()), bridge.listing.tools)
                previous = set(bridge.tools)
                if profile in ("minimal", "reader"):
                    self.assertFalse(forbidden.intersection(previous))
                if profile == "reader":
                    self.assertTrue({"tg_search", "tg_topics", "tg_replies", "tg_thread", "tg_batch"} <= previous)
                if profile == "assistant":
                    self.assertTrue({"tg_inbox", "tg_send", "tg_receipt", "tg_emoji", "tg_media_preview"} <= previous)
                    self.assertFalse({"tg_limits_set", "tg_delete_message", "tg_manage_folder"} & previous)
        self.assertEqual(Bridge(grants, **broad).listing, Bridge(grants, profile="full", **broad).listing)
        for opts in ({"profile": "unknown"}, {"profile": "reader", "tools": "tg_what"},
                     {"profile": "assistant", "tools": "tg_send"}):
            with self.assertRaises(ValueError):
                Bridge(grants, **opts)

    def test_profile_builds_only_visible_schemas(self):
        from unittest.mock import patch
        from tgharness import mcp_server as server
        with patch.object(server, "inputs_for", wraps=server.inputs_for) as build:
            bridge = server.Bridge(["work:*"], "reviewed", 8, profile="reader", manage_limits=True,
                                   events=True, tools="tg_history,tg_batch,tg_send,tg_inbox,tg_limits_set")
        self.assertEqual(set(bridge.tools), {"tg_accounts", "tg_status", "tg_history", "tg_batch"})
        self.assertEqual(bridge.batch_reads, ["history"])
        self.assertEqual([call.args[1] for call in build.call_args_list], ["history", "batch"])
        with self.assertRaises(ValueError):
            server.Bridge(["work:*"], tools="tg_batch,tg_inbox", profile="reader")

    async def test_profile_denies_hidden_operation_before_dispatch(self):
        from tgharness.mcp_server import Bridge
        from tgharness.core.errors import HarnessError
        bridge = Bridge(["work:*"], "reviewed", 1, profile="reader")
        with self.assertRaises(HarnessError) as error:
            await bridge.execute("send", {}, "test")
        self.assertEqual(error.exception.code, "ACCESS_DENIED")

    def test_watch_contract(self):
        from tgharness.mcp_server import Bridge
        for bridge in (Bridge(["work:*"], "reviewed"), Bridge(["work:self"], events=True)):
            self.assertNotIn("tg_watch", bridge.tools)
        bridge = Bridge(["work:73"], events=True)
        self.assertNotIn("watch", bridge.batch_reads)
        self.assertTrue(bridge.tools["tg_watch"].annotations.read_only_hint)
        schema = bridge.tools["tg_watch"].input_schema
        self.assertEqual(schema["properties"]["timeout"]["default"], 30)
        self.assertNotIn("limit", schema["properties"])
        valid = bridge.validators["tg_watch"].is_valid
        self.assertTrue(valid(dict(account="work", chat_id="73", consumer="worker")))
        self.assertFalse(valid(dict(account="work", chat_id="73", consumer="bad name")))
        self.assertFalse(valid(dict(account="work", chat_id="73", cursor="w1")))
        self.assertTrue(valid(dict(account="work", chat_id="73", new=True, edits=True, files=True)))
        self.assertFalse(valid(dict(account="work", chat_id="73", files=True, deletes=True)))
        self.assertFalse(valid(dict(account="work", chat_id="73", private=True, deletes=True)))

    def test_wait_contract(self):
        from tgharness.mcp_server import Bridge
        for grants in ([], ["work:self"]):
            self.assertNotIn("tg_wait", Bridge(grants, events=True).tools)
        bridge = Bridge(["work:73"], events=True)
        self.assertNotIn("wait", bridge.batch_reads)
        self.assertTrue(bridge.tools["tg_wait"].annotations.read_only_hint)
        validate = bridge.validators["tg_wait"].is_valid
        self.assertTrue(validate(dict(account="work", chat_id="73", timeout=300)))
        for args in ({"timeout": True}, {"timeout": 0}, {"timeout": 301}, {"chat_id": "@user"},
                     {"chat_id": 73}, {"_allowed": ["*"]}):
            self.assertFalse(validate({"account": "work", "chat_id": "73", **args}))

    def test_folder_contract(self):
        from tgharness.mcp_server import Bridge
        from jsonschema import Draft202012Validator
        for mode in ("off", "preview", "reviewed"):
            for bridge in (Bridge(["work:*"], mode), Bridge(["work:73"], mode, manage_folders=True)):
                self.assertNotIn("tg_folders", bridge.tools)
                self.assertNotIn("folders", bridge.batch_reads)
                self.assertNotIn("tg_manage_folder", bridge.tools)
            bridge = Bridge(["work:*"], mode, manage_folders=True)
            self.assertIn("folders", bridge.batch_reads)
            self.assertNotIn("manage_folder", bridge.batch_reads)
            if mode == "off":
                self.assertNotIn("tg_manage_folder", bridge.tools)
                continue
            tool = bridge.tools["tg_manage_folder"]
            self.assertTrue(tool.annotations.destructive_hint)
            self.assertEqual("execute" in tool.input_schema["properties"], mode == "reviewed")
            valid = Draft202012Validator(tool.input_schema).is_valid
            args = dict(account="work", action="delete", folder_id=2)
            self.assertTrue(valid(args))
            for bad in (dict(args, folder_id=1), dict(args, peer_id="73"), dict(args, action="add"),
                        dict(args, action="create", title="Work", peer_id="73")):
                self.assertFalse(valid(bad))

    def test_topic_admin_contract(self):
        from tgharness.mcp_server import Bridge
        from jsonschema import Draft202012Validator
        name = "tg_manage_topic"
        for mode in ("off", "preview", "reviewed"):
            self.assertNotIn(name, Bridge(["work:*"], mode).tools)
            bridge = Bridge(["work:73"], mode, manage_topics=True)
            self.assertNotIn("manage_topic", bridge.batch_reads)
            if mode == "off":
                self.assertNotIn(name, bridge.tools)
                continue
            tool = bridge.tools[name]
            self.assertTrue(tool.annotations.destructive_hint)
            self.assertEqual("execute" in tool.input_schema["properties"], mode == "reviewed")
            check = Draft202012Validator(tool.input_schema)
            args = dict(account="work", chat_id="-1001234567890", action="close", topic=7)
            self.assertTrue(check.is_valid(args))
            for bad in (dict(args, topic=1), dict(args, title="name"), dict(args, action="rename"),
                        dict(args, action="create", title="name"), dict(args, topic=True)):
                self.assertFalse(check.is_valid(bad))

    def test_private_draft_contract(self):
        from tgharness.mcp_server import Bridge
        from jsonschema import Draft202012Validator as Validator
        names = {"tg_draft", "tg_save_draft", "tg_clear_draft"}
        for mode in ("off", "preview", "reviewed"):
            default = Bridge(["work:*"], mode)
            self.assertFalse(names & default.tools.keys())
            self.assertNotIn("draft", default.batch_reads)
            enabled = Bridge(["work:73"], mode, drafts=True)
            self.assertEqual(names & enabled.tools.keys(), {"tg_draft"} if mode == "off" else names)
            self.assertTrue(enabled.tools["tg_draft"].annotations.read_only_hint)
            if mode == "off":
                continue
            for name in names - {"tg_draft"}:
                tool = enabled.tools[name]
                self.assertTrue(tool.annotations.destructive_hint)
                self.assertEqual("execute" in tool.input_schema["properties"], mode == "reviewed")
            check = Validator(enabled.tools["tg_save_draft"].input_schema)
            args = dict(account="work", chat_id="73", text="hello")
            self.assertTrue(check.is_valid(args))
            for change in (dict(text=" "), dict(text_stdin=True), dict(topic=0), dict(replace_version="x")):
                self.assertFalse(check.is_valid({**args, **change}))

    def test_schemas_and_annotations(self):
        from jsonschema import Draft202012Validator as Validator
        from tgharness.mcp_server import Bridge
        full = Bridge(["work:*"], "reviewed", 8)
        writes = {"tg_schedule", "tg_reschedule", "tg_cancel_scheduled",
                  "tg_close_poll", "tg_send_poll", "tg_forward_message", "tg_copy_message", "tg_edit_message", "tg_delete_message", "tg_react", "tg_emoji", "tg_download", "tg_download_album", "tg_upload", "tg_send", "tg_send_rich", "tg_send_media", "tg_send_album"}
        self.assertIn("tg_inspect", full.tools)
        self.assertIn("tg_batch", full.tools)
        self.assertTrue(full.tools["tg_inbox"].annotations.read_only_hint)
        self.assertTrue({"tg_profile", "tg_permissions", "tg_members"} <= full.tools.keys())
        self.assertEqual(len(full.tools), 51)
        self.assertTrue(full.tools["tg_capabilities"].annotations.read_only_hint)
        filtered = Bridge(["work:12"], tools="tg_capabilities")
        self.assertNotIn("tg_", str(filtered.tools["tg_capabilities"].input_schema))
        self.assertNotIn("capabilities", full.batch_reads)
        self.assertNotIn("tg_media_preview", Bridge(["work:*"], "reviewed").tools)
        self.assertNotIn("media_preview", full.batch_reads)
        self.assertTrue(full.tools["tg_media_preview"].annotations.read_only_hint)
        preview = Bridge(["work:1"], "preview")
        for name in ("tg_schedule", "tg_reschedule", "tg_cancel_scheduled"):
            self.assertNotIn("execute", preview.tools[name].input_schema["properties"])
            self.assertEqual(full.tools[name].annotations.destructive_hint, name != "tg_schedule")
        schedule = Validator(full.tools["tg_schedule"].input_schema)
        good = dict(account="work", chat_id="1", text="hi", at="2027-01-02T10:00:00+03:30")
        self.assertTrue(schedule.is_valid(good))
        for change in (dict(at="2027-01-02T10:00:00"), dict(at="tomorrow"), dict(text=" "), dict(message_id=1)):
            self.assertFalse(schedule.is_valid(dict(good, **change)))
        self.assertTrue(full.tools["tg_poll_results"].annotations.read_only_hint)
        self.assertTrue(full.tools["tg_close_poll"].annotations.destructive_hint)
        poll = Validator(full.tools["tg_send_poll"].input_schema)
        draft = dict(account="work", chat_id="1", question="?", options=["A", "B"])
        self.assertTrue(poll.is_valid(draft))
        for change in (dict(question=" "), dict(options=["A"]), dict(options=["A", "A"]), dict(open_period=4),
                       dict(open_period=2628001), dict(public_voters=1), dict(options=["A", "B" * 101])):
            self.assertFalse(poll.is_valid({**draft, **change}))
        for name in ("tg_send_poll", "tg_close_poll"):
            self.assertNotIn("execute", Bridge(["work:1"], "preview").tools[name].input_schema["properties"])
        for name in ("tg_forward_message", "tg_copy_message"):
            transfer = Validator(full.tools[name].input_schema)
            self.assertTrue(transfer.is_valid(dict(account="work", chat_id="1", from_chat_id="-77", message_id=1)))
            self.assertFalse(transfer.is_valid(dict(account="work", chat_id="1", from_chat_id="@example", message_id=1)))
            self.assertNotIn("execute", Bridge(["work:1"], "preview").tools[name].input_schema["properties"])
        for key in ("tg_edit_message", "tg_delete_message"):
            self.assertTrue(full.tools[key].annotations.destructive_hint)
            self.assertNotIn("execute", Bridge(["work:1"], "preview").tools[key].input_schema["properties"])
        deletion = Validator(full.tools["tg_delete_message"].input_schema)
        args = dict(account="work", chat_id="123", message_id=1)
        self.assertFalse(deletion.is_valid(args))
        self.assertFalse(deletion.is_valid(dict(args, scope="all")))
        self.assertTrue(deletion.is_valid(dict(args, scope="self")))
        album = Validator(full.tools["tg_send_album"].input_schema)
        photo = dict(media_type="photo", file="p.png")
        for n in (1, 2, 10, 11):
            self.assertEqual(album.is_valid(dict(account="work", chat_id="1", items=[photo] * n)), 2 <= n <= 10)
        self.assertFalse(album.is_valid(dict(account="work", chat_id="1", items=[photo, dict(photo, media_type="voice")])))
        self.assertNotIn("execute", Bridge(["work:1"], "preview").tools["tg_send_album"].input_schema["properties"])
        media = Validator(full.tools["tg_send_media"].input_schema)
        sticker = dict(account="work", chat_id="1", media_type="sticker", file="s.webp")
        self.assertTrue(media.is_valid(sticker))
        self.assertFalse(media.is_valid(dict(sticker, caption="not supported")))
        self.assertFalse(media.is_valid(dict(sticker, media_type="document")))
        self.assertNotIn("execute", Bridge(["work:1"], "preview").tools["tg_send_media"].input_schema["properties"])
        native = full.tools["tg_send_rich"].input_schema
        call = dict(account="work", chat_id="1", rich_message={"blocks": [{"type": "paragraph", "text": "ok"}]})
        self.assertTrue(Validator(native).is_valid(call))
        self.assertFalse(Validator(native).is_valid(dict(call, rich_message={"html": "hello"})))
        preview = Bridge(["work:1"], "preview").tools["tg_send_rich"]
        self.assertNotIn("execute", preview.input_schema["properties"])
        portable = full.tools["tg_changes"]
        managed = Bridge(["work:1"], checkpoints=True).tools["tg_changes"]
        self.assertFalse(managed.annotations.read_only_hint)
        self.assertNotIn("forget", managed.input_schema["properties"])
        request = dict(account="work", chat_id="1", consumer="job", since_last=True)
        self.assertFalse(Validator(portable.input_schema).is_valid(request))
        self.assertTrue(Validator(managed.input_schema).is_valid(request))
        self.assertNotIn("recheck", portable.input_schema["properties"])
        self.assertTrue(Validator(managed.input_schema).is_valid(dict(request, recheck=32)))
        self.assertFalse(Validator(managed.input_schema).is_valid(dict(request, recheck=33)))
        self.assertFalse(Validator(managed.input_schema).is_valid(dict(request, since_last=False, recheck=1)))
        conflict = dict(request, ack="a"*32, from_now=True, backfill=2)
        self.assertFalse(Validator(managed.input_schema).is_valid(conflict))
        self.assertFalse(Validator(managed.input_schema).is_valid(dict(request, ack="a"*32)))
        self.assertFalse(Bridge(["work:1"], manage_limits=True).tools["tg_limits_set"].annotations.read_only_hint)
        for name, tool in full.tools.items():
            with self.subTest(tool=name):
                self.assertTrue(tool.description)
                self.assertTrue(tool.name.startswith("tg_"))
                Validator.check_schema(tool.input_schema)
                Validator.check_schema(tool.output_schema)
                self.assertFalse(tool.input_schema["additionalProperties"])
                self.assertEqual(tool.annotations.read_only_hint, name not in writes)
                self.assertNotIn("file_name", tool.input_schema["properties"])
                if name not in ("tg_status", "tg_accounts"):
                    self.assertIn("account", tool.input_schema["required"])
                self.assertFalse(Validator(tool.input_schema).is_valid({"unknown": "x"}))
        minimal = Bridge(["work:123"])
        self.assertFalse(set(minimal.tools) & (writes | {"tg_receipt", "tg_search_global", "tg_raw", "tg_call",
                                                       "tg_approve", "tg_python", "tg_login", "tg_exec"}))
        for grant in ("", "work:", "work:0", "work:a", " :1", "work:1:2", "work:1,2", "*:*", "work:01"):
            with self.assertRaises(ValueError):
                Bridge([grant])
        with self.assertRaises(ValueError):
            Bridge(["work:123"], tools="tg_download")

    async def test_cross_chat_stops_before_replies(self):
        from types import SimpleNamespace as Obj
        from unittest.mock import AsyncMock
        from tgharness.core.mcp_scope import scoped_read
        from tgharness.core.errors import HarnessError
        client = Obj(get_chat=AsyncMock(return_value=Obj(id=12, type=Obj(name="CHANNEL"))),
                     get_discussion_message=AsyncMock(return_value=Obj(id=42, chat=Obj(id=13), empty=False)),
                     get_discussion_replies=AsyncMock())
        req = {"op": "replies", "allowed": ["12"], "inputs": {"chat_id": 12, "message_id": 1}}
        with self.assertRaises(HarnessError) as caught:
            await scoped_read(client, req, "work")
        self.assertEqual(caught.exception.code, "ACCESS_DENIED")
        client.get_discussion_replies.assert_not_called()

    async def test_only_valid_same_read_patches_leave_the_bridge(self):
        from unittest.mock import patch
        from tgharness.mcp_server import Bridge
        bridge = Bridge(["work:12"], tools="tg_dialogs")
        for suggestion in ({"op": "send", "input": {"text": "PRIVATE"}},
                           {"op": "dialogs", "patch": {"no_rate_limit": True}},
                           {"op": "dialogs", "patch": {"scan_limit": 2001}},
                           {"op": "dialogs", "patch": {"scan_limit": 300}},
                           {"op": "dialogs", "patch": {"scan_limit": 100}, "input": "PRIVATE"}):
            reply = {"ok": False, "error": {"code": "PAGE_OVER_BUDGET", "suggested_action": suggestion}}
            with patch.object(bridge, "execute", return_value=reply):
                result = await bridge.invoke(None, "tg_dialogs", {"account": "work", "scan_limit": 300})
            self.assertEqual(result["error"]["suggested_action"], {"op": "stop"})

    async def test_capabilities_rejects_mismatched_daemon_peer(self):
        from unittest.mock import patch
        from tgharness import mcp_server as server
        from tgharness.core.errors import HarnessError
        bridge = server.Bridge(["work:12", "work:13"], profile="reader")
        self.assertNotIn("tg_capabilities", server.Bridge(["work:12"], profile="minimal").tools)
        self.assertNotIn("tg_capabilities", server.Bridge(["work:self"]).tools)
        reply = {"ok": True, "meta": {"account": "work"}, "data": {"chat_id": "13"}}
        with (patch.object(server, "resource_account_active", return_value=True),
              patch.object(server, "socket_info", return_value={"state": "present"}),
              patch.object(server, "send_ipc_command", return_value=reply) as send):
            with self.assertRaises(HarnessError) as caught:
                await bridge.execute("capabilities", {"account": "work", "chat_id": "12"}, "test")
            self.assertEqual(caught.exception.code, "ACCESS_DENIED")
            send.assert_awaited_once()

    async def test_capacity_and_strict_validation(self):
        from mcp.types import CallToolRequestParams as Params
        from tgharness.mcp_server import Bridge
        bridge = Bridge(["work:12"])
        async with bridge.slots, bridge.slots:
            result = await bridge.call(None, Params(name="tg_status"))
            self.assertTrue(result.is_error)
            self.assertEqual(result.structured_content["error"]["code"], "BUSY")
        result = await bridge.call(None, Params(name="tg_messages", arguments={"account": "work", "chat_id": "12",
                                                                             "message_ids": [42.0]}))
        self.assertEqual(result.structured_content["error"]["code"], "INVALID_ARGUMENT")
