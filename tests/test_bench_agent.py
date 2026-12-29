import unittest


class ReportChecks(unittest.TestCase):
    def test_percentile_is_nearest_rank(self):
        from bench_agent import summarize
        self.assertEqual(summarize(list(range(100, 0, -1))), (50.5, 95))
        self.assertEqual(summarize([2, 1, 3]), (2, 3))
        with self.assertRaises(ValueError):
            summarize([])

    def test_compact_envelopes_are_spooled_until_tokenization(self):
        import tempfile
        from types import SimpleNamespace
        from bench_agent import Run
        run = Run.__new__(Run)
        run.samples, run.resident, run.disk = [], {}, 0
        with tempfile.TemporaryFile() as run.spool:
            for text in ['سلام', 'ab']:
                run.record(1, 2, 3, {'caption': text})
            self.assertEqual(run.samples, [(1, 2, 3)] * 2)
            stats = run.summary(SimpleNamespace(encode_ordinary=list))
            self.assertEqual(stats['utf8_bytes'], 19)
            self.assertEqual(stats['o200k_base'], 17)

    def test_reject_wrong_payload_or_transport(self):
        from bench_agent import verify
        rows = [dict(id=str(i), caption='👋 می‌رسیم', reply_to=str(i-1), topic_id='7', media='document')
                for i in range(49, 29, -1)]
        reply = dict(ok=True, meta=dict(transport='ipc'), data=rows)
        verify(reply, 'ipc')
        for altered in [rows[:-1], rows[::-1], [dict(rows[0], caption='👋'), *rows[1:]],
                        [dict(rows[0], reply_to='7'), *rows[1:]]]:
            with self.assertRaises(ValueError):
                verify(dict(reply, data=altered), 'ipc')
        with self.assertRaises(ValueError):
            verify(reply, 'direct')
        with self.assertRaises(ValueError):
            verify(dict(reply, ok=False), 'ipc')
