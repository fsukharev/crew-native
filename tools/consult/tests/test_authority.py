"""Synthetic tests for the local consultation log."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_consult import Base, RUN  # noqa: E402

NO_RIGHTS = 'unauthorized: '


class Authority(Base):
    def snapshot(self):
        tables = ('attempt', 'question', 'answer', 'retry_permission', 'budget_line', 'task',
                  '"grant"', 'event')
        return (self.status(now='2030-01-01T00:00:00Z'),
                [self.sql(f'SELECT * FROM {t} ORDER BY 1, 2') for t in tables])

    def denied(self, reason, command, actor, **args):
        before = self.snapshot()
        self.assertIn(reason, self.no(command, actor, **args))
        self.assertEqual(self.snapshot(), before)

    def failed_run(self, rid):
        self.reserve(rid)
        self.confirm(rid)
        self.finish(rid)

    # --- Wrong role ---

    def test_forward_other_role(self):
        self.open(forward=False)
        for actor in ('architect', 'qa', 'owner'):
            with self.subTest(actor):
                self.denied(NO_RIGHTS + actor, 'forward', actor, **self.q())
        self.expect('question_at_cto', 'cto', None, 0, 0)
        self.cmd('forward', 'cto', **self.q())
        self.expect('sent_to_qa', 'qa', None, 0, 0)

    def test_decide_other_role(self):
        self.open(route='direct')
        self.cmd('take', 'qa', reservation='s1', **self.q())
        self.answer('s1')
        self.expect('sent_to_architect', 'architect', 1, 0, 0)
        for actor in ('cto', 'qa', 'owner'):
            with self.subTest(actor):
                self.denied(NO_RIGHTS + actor, 'decide', actor, basis='x', **self.q())
        self.expect('sent_to_architect', 'architect', 1, 0, 0)
        self.decide()
        self.expect('checked', 'architect', 1, 0, 0)

    def test_take_other_role(self):
        self.open()
        for actor in ('cto', 'architect', 'owner'):
            with self.subTest(actor):
                self.denied(NO_RIGHTS + actor, 'take', actor, reservation='s1', **self.q())
        self.expect('sent_to_qa', 'qa', None, 0, 0)
        self.cmd('take', 'qa', reservation='s1', **self.q())
        self.expect('taken', 'qa', 1, 0, 0)

    def test_cancel_other_role(self):
        self.open()
        for actor in ('qa', 'architect'):
            with self.subTest(actor):
                self.denied(NO_RIGHTS + actor, 'cancel', actor, basis='x', **self.q())
        self.expect('sent_to_qa', 'qa', None, 0, 0)
        self.cmd('cancel', 'cto', basis='x', **self.q())
        self.expect('cancelled', None, None, 0, 0)

    def test_close_unanswered_other_role(self):
        self.open()
        self.failed_run('r1')
        for actor in ('architect', 'qa'):
            with self.subTest(actor):
                self.denied(NO_RIGHTS + actor, 'close-unanswered', actor, basis='x', **self.q())
        self.expect('retry_pending', 'cto', 1, 0, 1)
        self.cmd('close-unanswered', 'owner', basis='x', **self.q())
        self.expect('closed_unanswered', None, 1, 0, 1)

    # --- Transitions from invalid states ---

    def test_close_unanswered_only_from_retry_pending(self):
        self.open()
        self.reserve('r1')
        self.denied('only from retry_pending', 'close-unanswered', 'owner', basis='x', **self.q())
        self.expect('taken', 'qa', 1, 1, 1)
        self.confirm('r1')
        self.finish('r1')
        self.cmd('close-unanswered', 'owner', basis='x', **self.q())

    def test_route_late_answer_only_from_retry_pending(self):
        self.open()
        self.reserve('r1')
        self.release('r1')
        self.answer('r1')  # Late answer after release while the question is in sent_to_qa.
        self.expect('sent_to_qa', 'qa', None, 0, 0)
        self.assertEqual(self.sql('SELECT late, routed FROM answer'), [(1, 0)])

        self.add_task('T2')
        self.open('T2')
        self.fail_run('t1', task='T2')
        self.reserve('t2', task='T2', decision_ref='D')
        self.answer('t1')
        self.expect('taken', 'qa', 2, 1, 2, task='T2')
        self.cmd('route-late-answer', 'cto', attempt=1, **self.q('T2'))
        for actor in ('cto', 'architect'):
            self.cmd('review-late', actor, attempt=1, verdict='accepted_info', basis='x', **self.q('T2'))
        self.expect('taken', 'qa', 2, 1, 2, task='T2')
        self.assertEqual(self.sql("SELECT reviewed, applied FROM answer WHERE reservation_id='t1'"), [(1, 0)])
        self.cmd('route-late-answer', 'cto', attempt=1, **self.q())
        self.expect('answer_at_cto', 'cto', 1, 1, 2)
        self.assertEqual(self.sql("SELECT routed FROM answer WHERE reservation_id='r1'"), [(1,)])

    def test_route_late_answer_needs_unrouted_answer(self):
        self.open()
        self.failed_run('r1')
        self.denied('no unreviewed late answer', 'route-late-answer', 'cto',
                    attempt=1, **self.q())
        self.answer('r1')
        self.denied('no unreviewed late answer', 'route-late-answer', 'cto',
                    attempt=2, **self.q())
        self.cmd('route-late-answer', 'cto', attempt=1, **self.q())
        self.expect('answer_at_cto', 'cto', 1, 0, 1)
        self.denied('no unreviewed late answer', 'route-late-answer', 'cto',
                    attempt=1, **self.q())

    # --- Plan and owner involvement ---

    def test_stale_plan_version(self):
        self.open()
        for version in (0, 2):
            with self.subTest(version):
                self.denied('stale plan_version', 'reserve', 'cto',
                            **self.reserve_args('r1', plan_version=version))
        self.expect('sent_to_qa', 'qa', None, 0, 0)
        self.reserve('r1')
        self.expect('taken', 'qa', 1, 1, 1)

    def test_stale_plan_version_after_set_budget(self):
        self.open()
        self.cmd('set-budget', 'owner', root_task='T1', plan_version=2, decision_ref='D',
                 line=self.lines)
        self.denied('stale plan_version', 'reserve', 'cto',
                    **self.reserve_args('r1', plan_version=1))
        self.reserve('r1', plan_version=2)

    def test_set_budget_needs_new_version(self):
        for version in (0, 1):
            with self.subTest(version):
                self.denied('a newer plan_version is required', 'set-budget', 'owner', root_task='T1',
                            plan_version=version, decision_ref='D',
                            line=[self.lines[0].replace('"count": 5', '"count": 9')])
        self.assertEqual(self.status()['budget'][0]['count'], 5)
        self.cmd('set-budget', 'owner', root_task='T1', plan_version=2, decision_ref='D',
                 line=[self.lines[0].replace('"count": 5', '"count": 9')])
        self.assertEqual(self.status()['budget'][0]['count'], 9)

    def test_set_budget_other_role(self):
        for actor in ('architect', 'qa'):
            with self.subTest(actor):
                self.denied(NO_RIGHTS + actor, 'set-budget', actor, root_task='T1',
                            plan_version=2, decision_ref='D', line=self.lines)
        self.cmd('set-budget', 'cto', root_task='T1', plan_version=2, decision_ref='D',
                 line=self.lines)

    def test_involved_unknown_alone_blocks_reserve(self):
        self.add_task('U', 'unknown')  # The full budget is available to rule out other reasons for refusal.
        self.open('U')
        self.denied('owner involvement is unknown', 'reserve', 'cto',
                    **self.reserve_args('u', task='U'))
        self.expect('sent_to_qa', 'qa', None, 0, 0, task='U')
        self.cmd('set-budget', 'owner', root_task='U', plan_version=2, involved='true',
                 decision_ref='D', line=self.lines)
        self.reserve('u', task='U', plan_version=2)
        self.expect('taken', 'qa', 1, 1, 1, task='U')

    def test_budget_pair_is_checked_while_budget_remains(self):
        self.open()
        for name, value in (('model', 'different'), ('effort', 'high'), ('harness', 'Cursor'),
                            ('avatar', 'architect')):
            with self.subTest(name):
                self.denied('with this configuration', 'reserve', 'cto',
                            **self.reserve_args('r1', **{name: value}))
        self.expect('sent_to_qa', 'qa', None, 0, 0)
        self.reserve('r1', **RUN)

    # --- Harness and run_id ---

    def test_confirm_other_harness(self):
        self.open()
        self.reserve('r1')
        self.denied('harness differs from the reservation', 'confirm', 'cto', reservation='r1',
                    run_id='run-r1', harness='Cursor')
        self.assertEqual(self.sql('SELECT state, run_id FROM attempt'), [('reserved', None)])
        self.confirm('r1')
        self.assertEqual(self.sql('SELECT state, run_id FROM attempt'), [('started', 'run-r1')])

    def test_confirm_other_run_id_after_start(self):
        self.open()
        self.reserve('r1')
        self.confirm('r1')
        self.cmd('mark-unknown', 'cto', reservation='r1')
        self.denied('a different run_id is already on record', 'confirm', 'cto', reservation='r1',
                    run_id='run-other', harness='Codex')
        self.confirm('r1')

    def test_finish_other_run_id(self):
        self.open()
        self.reserve('r1')
        self.confirm('r1')
        self.denied('run_id mismatch', 'finish', 'cto', reservation='r1', outcome='technical_failure',
                    evidence='ev', run_id='run-other', children_confirmed=True)
        self.assertEqual(self.sql('SELECT state, outcome FROM attempt'), [('started', None)])
        self.expect('taken', 'qa', 1, 1, 1)
        self.finish('r1', run_id='run-r1')
        self.expect('retry_pending', 'cto', 1, 0, 1)

    # --- QA in an open session ---

    def closed_run_with_second_version(self):
        """The owner closed r1. Version 1 was cancelled and version 2 has an open session s1."""
        self.open()
        self.to_unknown('r1')
        self.owner_close('r1')

    def test_qa_late_info_and_set_check_only_with_open_session(self):
        self.closed_run_with_second_version()
        self.denied(NO_RIGHTS + 'qa', 'late-info', 'qa', reservation='r1', evidence='e',
                    not_called=True)
        self.denied(NO_RIGHTS + 'qa', 'set-check', 'qa', interval=5, **self.q())
        self.cmd('cancel', 'cto', basis='x', **self.q())
        self.open(version=2)
        self.denied('owner permission required', 'take', 'qa', reservation='s1',
                    **self.q(version=2))
        self.grant(2, version=2)
        self.cmd('take', 'qa', reservation='s1', permission='perm', **self.q(version=2))
        self.cmd('late-info', 'qa', reservation='r1', evidence='e', not_called=True)
        self.cmd('set-check', 'qa', interval=5, **self.q(version=2))
        self.cmd('end-session', 'qa', reservation='s1', outcome='failure', evidence='e')
        self.denied(NO_RIGHTS + 'qa', 'set-check', 'qa', interval=5, **self.q(version=2))

    def test_qa_confirm_end_only_with_open_session(self):
        self.closed_run_with_second_version()
        self.cmd('late-info', 'cto', reservation='r1', alive=True, evidence='alive')
        self.denied(NO_RIGHTS + 'qa', 'confirm-end', 'qa', reservation='r1', evidence='e',
                    children_confirmed=True)
        self.assertEqual(self.sql('SELECT alive, end_confirmed FROM attempt'), [(1, 0)])

    def test_qa_confirm_end_with_open_session(self):
        self.closed_run_with_second_version()
        self.cmd('cancel', 'cto', basis='x', **self.q())
        self.open(version=2)
        self.denied('owner permission required', 'take', 'qa', reservation='s1',
                    **self.q(version=2))
        self.grant(2, version=2)
        self.cmd('take', 'qa', reservation='s1', permission='perm', **self.q(version=2))
        self.cmd('late-info', 'qa', reservation='r1', alive=True, evidence='alive')
        self.cmd('confirm-end', 'qa', reservation='r1', evidence='e', children_confirmed=True)
        self.assertEqual(self.sql("SELECT alive, end_confirmed FROM attempt WHERE kind='run'"),
                         [(0, 1)])

    # --- open ---

    def test_open_conflicts(self):
        self.add_task('T2')
        self.open()
        self.denied('previous version is still active', 'open', 'architect', root_task='T1',
                    route='via_cto', question_path='q', **self.q(version=2))
        self.cmd('cancel', 'cto', basis='x', **self.q())
        self.denied('version must be newer than the previous version', 'open', 'architect', root_task='T1',
                    route='via_cto', question_path='q', **self.q(version=1))
        self.denied('root task mismatch', 'open', 'architect', root_task='T2',
                    route='via_cto', question_path='q', **self.q(version=2))
        self.denied('project mismatch', 'open', 'architect', root_task='T1', route='via_cto',
                    question_path='q', **{**self.q(version=2), 'project': 'X'})
        for actor in ('qa', 'owner'):
            self.denied(NO_RIGHTS + actor, 'open', actor, root_task='T1', route='via_cto',
                        question_path='q', **self.q(version=2))
        self.open(version=2)


if __name__ == '__main__':
    unittest.main()
