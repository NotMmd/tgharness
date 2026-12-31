"""Guard the offline agent catalog against parser and policy drift."""
import argparse
import unittest

from tgharness.cli import build_parser, _command_args
from tgharness.core.discovery import catalog, examples, schema
from tgharness.core.operations import OPERATIONS
from tgharness.core.policy import check_command


class Discovery(unittest.TestCase):
    def setUp(self):
        self.root = build_parser()

    def test_focus_schema_forbids_implicit_widening(self):
        doc = schema(self.root, "context")["input_schema"]
        self.assertEqual(set(doc["properties"]["focus"]["enum"]), {"auto", "quote", "reply", "album", "topic"})
        self.assertIn("focus", doc.get("not", {}).get("required", []))
        self.assertTrue(any(e["input"].get("focus") == "auto" for e in examples(self.root, "context")))


    def test_guarded_history_contract(self):
        inputs = schema(self.root, "history")["input_schema"]
        self.assertIn("with_version", inputs["properties"])
        self.assertEqual(inputs["if"]["required"], ["with_version"])
        self.assertEqual([x["required"] for x in inputs["then"]["not"]["anyOf"]], [["fields"], ["scheduled"]])

    def test_guarded_write_contract(self):
        for key in ("send", "send-rich", "send-album", "send-media", "upload", "react"):
            guards = schema(self.root, key)["input_schema"]
            self.assertEqual(guards["properties"]["expect_version"]["pattern"], "^[0-9a-f]{32}$")
            if key != "react":
                self.assertEqual(guards["dependentRequired"]["expect_version"], ["reply_to_message_id"])

    def test_canonical_examples_round_trip(self):
        names = catalog()
        for name, spec in OPERATIONS.items():
            self.assertEqual(name.replace("_", "-") in names, spec.effect == "read")
        for name, (mode, _) in names.items():
            with self.subTest(name=name):
                doc = schema(self.root, name)
                contract = doc["input_schema"]
                self.assertFalse(contract["additionalProperties"])
                self.assertTrue(doc["output"])
                items = examples(self.root, name)
                self.assertTrue(items)
                if mode == "read":
                    check_command(name.replace("-", "_").replace(" ", "_"), agent=True)
                for item in items:
                    args = self.root.parse_args(item["argv"][1:])
                    path = " ".join(filter(None, (args.command, getattr(args, "account_command", None))))
                    self.assertEqual(path, name)
                    self.assertTrue(args.agent and args.json)
                    self.assertNotIn("version", _command_args(args)[1])
                    self.assertLessEqual(set(contract["required"]), set(item["input"]))
                    self.assertLessEqual(set(item["input"]), contract["properties"].keys())
                    if mode == "reviewed_write":
                        self.assertTrue(args.account and args.dry_run and not args.execute)

    def test_all_leaf_options_are_in_the_contract(self):
        for name in catalog():
            node = self.root
            for word in name.split():
                node = next(a.choices[word] for a in node._actions if isinstance(a, argparse._SubParsersAction))
            props = schema(self.root, name)["input_schema"]["properties"]
            expected = {a.dest for a in node._actions if a.dest != "help"}
            if name == "batch":
                # Mixed operations are operator-only and must not appear in agent discovery.
                operator = {"operations", "stop_on_error"}
                self.assertTrue(operator <= expected)
                self.assertTrue(operator.isdisjoint(props))
                expected -= operator
                self.assertEqual(props["requests"]["x-cli-position"], "stdin")
                expected.add("requests")
            if name == "send-album":
                self.assertEqual(props["items"]["x-cli-position"], "stdin")
                expected.add("items")
            if name == "send-rich":
                self.assertEqual(props["rich_message"]["x-cli-position"], "stdin")
                expected.add("rich_message")
            self.assertEqual({k for k, v in props.items() if v["x-cli-position"] != "global"}, expected, name)

    def test_effects_and_constraints(self):
        self.assertEqual(schema(self.root, "search-global")["input_schema"]["properties"]["scope"]["enum"],
                         ["main", "archive", "all"])
        for name in ("send", "upload", "send-rich", "send-media", "send-album", "react", "edit-message", "delete-message",
                     "forward-message", "copy-message", "send-poll", "close-poll", "save-draft", "clear-draft",
                     "schedule", "reschedule", "cancel-scheduled"):
            spec = schema(self.root, name)["input_schema"]
            self.assertIn("account", spec["required"])
            self.assertIn("allOf", spec)
        self.assertNotIn("view", schema(self.root, "media-info")["input_schema"]["properties"])

    def test_every_input_is_explained(self):
        for name in catalog():
            doc = schema(self.root, name)
            for key, field in doc["input_schema"]["properties"].items():
                self.assertTrue(field.get("description"), (name, key))
        self.assertIn("rich_message", schema(self.root, "history")["fields"]["detail"])
        self.assertNotIn("rich_message", schema(self.root, "history")["fields"]["brief"])


    def test_batch_stdin(self):
        import json
        self.assertIn("batch", catalog())
        contract = schema(self.root, "batch")["input_schema"]
        self.assertEqual(set(contract["required"]), {"account", "requests"})
        self.assertNotIn("no_rate_limit", contract["properties"])
        example = examples(self.root, "batch")[0]
        self.assertEqual(json.loads(example["stdin"])["requests"], example["input"]["requests"])

    def test_link_discovery(self):
        from tgharness.core.discovery import commands
        self.assertIn("resolve", [row["name"] for row in commands("t.me")])
        inputs = [row["input"]["link"] for row in examples(self.root, "resolve")]
        self.assertTrue(any("t.me/c/" in url for url in inputs))
        self.assertTrue(any("?comment=" in url for url in inputs))
