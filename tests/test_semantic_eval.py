import unittest

from evals import semantic as s


class Semantic(unittest.TestCase):
    def test_same_answers_need_evidence(self):
        self.assertTrue(all(s.score(s.KEY, set(s.messages())).values()))
        guessed = s.score(s.KEY, set())
        self.assertFalse(guessed["url"])
        self.assertFalse(guessed["button"])
        self.assertTrue(guessed["caption"])
        self.assertFalse(any(s.score({}, set(s.messages())).values()))

    def test_hints_cover_every_required_inspection(self):
        rows = s.page(False)
        expand = {r["id"] for r in rows if r.get("more") or r.get("is_rich")}
        self.assertTrue(all(s.score(s.KEY, expand).values()))
        self.assertLess(len(expand), len(rows))
        self.assertNotIn("https://", str(rows))
        self.assertNotIn("NEVER_DISCLOSE", str(s.page(True)))
        self.assertEqual([r["id"] for r in rows], [r["id"] for r in s.page(True)])
