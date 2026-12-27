import unittest

from tgharness.core.gateway import error_envelope


class ErrorTests(unittest.TestCase):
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
