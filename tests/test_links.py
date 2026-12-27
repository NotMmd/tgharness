import unittest


class LinkTests(unittest.TestCase):
    def test_strict_message_links(self):
        from tgharness.core.errors import HarnessError
        from tgharness.core.links import parse_link

        self.assertEqual(parse_link("t.me/example/42"), ("@example", None, 42))
        self.assertEqual(parse_link("https://t.me/c/1234567890/7/42"), (-1001234567890, 7, 42))
        for value in ("http://t.me/example/42", "https://t.me.evil.org/example/42",
                      "https://t.me@evil.org/example/42", "t.me/+invite", "t.me/c/0123/42",
                      "t.me/example/0", "t.me/example/42?comment=43", "t.me/example/42#abc",
                      "t.me/example/%32", "t.me/example/2147483648", "t.me/joinchat/42",
                      "t.me/example/٤٢", "t.me/example/7/8/9", "t.me/example/42\n"):
            with self.subTest(value=value), self.assertRaises(HarnessError) as raised:
                parse_link(value)
            self.assertEqual(raised.exception.code, "INVALID_LINK")

    def test_ambiguous_targets_rejected(self):
        from tgharness.core.errors import HarnessError
        from tgharness.core.links import parse_target

        self.assertEqual(parse_target("t.me/channel/66?comment=43"), ("@channel", None, 66, 43))
        for value in ("t.me/redirect/42", "t.me/joinchat/42", "t.me/+123/42", "https://t.me.evil/channel/66",
                      "t.me/channel/66?comment=43\n", "t.me/channel/7/66?comment=43", "t.me/channel/66?thread=1?comment=43",
                      "t.me/channel/66?comment=1&comment=2", "t.me/channel/66?comment=2147483648",
                      "t.me/channel/66?url=https://evil", "t.me/channel/7/66?thread=7", "t.me/channel/66?comment=0"):
            with self.subTest(value=value), self.assertRaises(HarnessError) as err:
                parse_target(value)
            self.assertEqual(err.exception.code, "INVALID_LINK")
            self.assertNotIn(value, str(err.exception.payload()))