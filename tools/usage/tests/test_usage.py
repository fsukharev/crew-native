import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import usage


class LedgerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Path(folder.name)
        self.row = dict(project_id='P', task_id='T', avatar='qa', activity='consultation',
                        harness='Codex', started_at='2020-12-21T23:30:00Z',
                        budget_source='consult', result_status='finished', measurement='exact')

    def record(self, key, run, amount, **extra):
        return usage.record(self.store, {**self.row, 'usage_id': key, 'run_id': run,
                                         'total_tokens': amount, **extra})

    def test_protocol_example_duplicate_and_conflict(self):
        self.record('u1', 'demo1', 120, reservation_id='slot1')
        self.record('u2', 'demo2', 560, reservation_id='slot2')
        self.record('u3', 'demo2', 80, reservation_id='slot2', activity='self_check')
        self.assertTrue(self.record('u2', 'demo2', 560, reservation_id='slot2')['replayed'])
        with self.assertRaisesRegex(ValueError, 'usage_id'):
            self.record('u2', 'demo2', 999, reservation_id='slot2')
        report = usage.summary(self.store, 'P', 'T')
        self.assertEqual((report['records'], report['charged_runs'], report['exact_tokens']), (3, 2, 760))

    def test_closed_unknown_late_id_and_root_session(self):
        self.record('missing', None, None, reservation_id='r', result_status='closed_unknown',
                    measurement='unavailable')
        self.assertEqual(usage.summary(self.store, 'P', 'T')['charged_runs'], 1)
        self.record('found', 'runtime-1', 10, reservation_id='r', measurement='estimated')
        self.record('main', 'main-1', 0, avatar='cto', budget_source=None, activity='coordination')
        self.record('unused', None, None, reservation_id='unused', result_status='released',
                    measurement='unavailable')
        report = usage.summary(self.store, 'P', 'T')
        self.assertEqual((report['charged_runs'], report['exact_tokens'], report['estimated_tokens'],
                          report['rows_without_total']), (1, 0, 10, 2))
        self.assertIsNone(report['avatars']['qa']['exact_tokens'])

    def test_conflicting_reservation_refused_before_publication(self):
        self.record('first', 'run-a', 100, reservation_id='slot')
        path = self.store/'qa'/'2020-12.jsonl'
        before = path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'разными запусками'):
            self.record('second', 'run-b', 200, reservation_id='slot', task_id='other')
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(usage.summary(self.store, 'P', None)['exact_tokens'], 100)

    def test_concurrent_cli_delivery(self):
        command = [sys.executable, '-B', str(ROOT / 'usage.py'), '--root', str(self.store), 'record']
        workers = [subprocess.Popen(command, text=True, stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(6)]
        for i, proc in enumerate(workers):
            proc.stdin.write(json.dumps(dict(self.row, usage_id='id'+str(i % 3), total_tokens=1,
                                             run_id='run-'+str(i % 3))))
            proc.stdin.close()
        results = []
        for proc in workers:
            self.assertEqual(proc.wait(timeout=10), 0)
            with proc.stdout, proc.stderr:
                results.append(json.loads(proc.stdout.read())['replayed'])
        self.assertEqual(sorted(results), [False]*3 + [True]*3)
        self.assertEqual(usage.summary(self.store, 'P', 'T')['exact_tokens'], 3)

    def test_unknown_is_not_zero_or_an_estimate(self):
        for value in (0, 1, -1, True):
            with self.assertRaises(ValueError):
                self.record('bad', 'run', value, measurement='unavailable')
        self.record('estimate', 'one', 12, measurement='estimated')
        self.record('missing', 'two', None, measurement='unavailable')
        s = usage.summary(self.store, 'P', None)
        self.assertEqual((s['exact_tokens'], s['estimated_tokens'], s['rows_without_total']), (None, 12, 1))
