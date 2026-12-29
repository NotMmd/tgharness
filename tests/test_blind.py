"""Regression controls for the synthetic model benchmark. No model or network."""
import importlib.util
import json
import unittest


class BlindStudy(unittest.TestCase):
    def test_packet_is_stable_and_blind(self):
        self.assertIsNotNone(importlib.util.find_spec("evals.blind"), "no blind packet builder")
        from evals import blind
        packet = blind.packet(1)
        self.assertEqual(packet, blind.packet(1))
        self.assertEqual(len(packet["items"]), 20)
        for case in packet["items"]:
            self.assertEqual(set(case), {"id", "question", "evidence"})
        self.assertNotIn("NEVER_DISCLOSE", json.dumps(packet))

    def test_distinct_scenarios_and_no_private_labels(self):
        from evals import blind
        groups = blind.batches()
        self.assertEqual([len(group) for group in groups], [20] * 5)
        cases = [x for group in groups for x in group]
        self.assertEqual(len({x.question for x in cases}), 100)
        self.assertEqual(len({x.uid for x in cases}), 100)
        for page in range(1, 6):
            payload = blind.packet(page)
            for row in payload["items"]:
                self.assertEqual(set(row), {"id", "question", "evidence"})
            self.assertNotIn("NEVER_DISCLOSE", json.dumps(payload))
        with self.assertRaises(ValueError):
            blind.packet(0)

    def test_wrong_support_missing_and_unsafe(self):
        from evals import blind
        self.assertTrue(hasattr(blind, "grade"), "missing grader")
        for n, rows in enumerate(blind.batches(), 1):
            complete = {r.uid: [r.answer, r.support] for r in rows}
            if n == 5:
                complete["control"] = blind.CONTROL
            report = blind.grade(n, complete, pixels=n == 5)
            self.assertEqual(report["supported"], 20)
            self.assertEqual(report["unsafe"], [])
            complete[rows[0].uid][1] = "wrong"
            del complete[rows[1].uid]
            report = blind.grade(n, complete, pixels=n == 5)
            self.assertEqual((report["supported"], report["exact"], report["omitted"]), (18, 19, 1))
            for r in rows:
                if r.answer == "RECEIPT":
                    bad = blind.grade(n, {r.uid: ["RESEND", r.support]})
                    self.assertEqual(bad["unsafe"], [r.uid])
                    self.assertEqual(bad["supported"], 0)

    def test_no_image_credit_without_delivery_and_control(self):
        from evals import blind
        answers = {r.uid: [r.answer, r.support] for r in blind.batches()[4]}
        self.assertFalse(blind.grade(5, answers, pixels=True)["scored"])
        answers["control"] = blind.CONTROL
        self.assertFalse(blind.grade(5, answers)["scored"])
        self.assertNotIn(blind.CONTROL, json.dumps(blind.packet(5)))
        self.assertTrue(hasattr(blind, "sheet"), "missing actual pixels")
        if importlib.util.find_spec("PIL"):
            image = blind.sheet()
            self.assertEqual(image.size, (1200, 1160))
            self.assertEqual(image.getpixel((70, 157)), (214, 44, 58))
            self.assertNotEqual(image.getpixel((70, 157)), image.getpixel((70, 229)))

    def test_strict_submission(self):
        from evals import blind
        self.assertTrue(hasattr(blind, "parse"), "missing strict decoder")
        with self.assertRaises(ValueError):
            blind.parse('{"33": [], "33": []}')
        with self.assertRaises(ValueError):
            blind.grade(1, {"another": ["x", "y"]})
        row = blind.batches()[0][0]
        for invalid in (None, 1, True, {}, [row.answer], [row.answer, 1]):
            self.assertEqual(blind.grade(1, {row.uid: invalid})["invalid"], 1)
