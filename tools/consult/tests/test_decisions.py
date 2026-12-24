"""Synthetic tests for the local consultation log."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_consult import SHA, Base, RUN, argv, call, consult, line  # noqa: E402

UNREVIEWED = 'unreviewed late answer'
NO_RIGHTS = 'unauthorized: '


def call_raw(arguments):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = consult.main(arguments)
    return code, out.getvalue()


class Case(Base):
    def snapshot(self):
        tables = [row[0] for row in self.sql("SELECT name FROM sqlite_master WHERE type='table'")]
        return [self.sql(f'SELECT * FROM "{t}" ORDER BY rowid') for t in tables]

    def denied(self, why, command, actor, **args):
        before = self.snapshot()
        self.assertIn(why, self.no(command, actor, **args))
        self.assertEqual(self.snapshot(), before)

    def attempt(self, rid):
        return self.sql('SELECT state, outcome, alive, end_confirmed FROM attempt WHERE '
                        'reservation_id=?', rid)[0]

    def cancel(self, **key):
        self.cmd('cancel', 'cto', basis='x', **self.q(**key))

    def route_late(self, attempt=1, actor='cto', **key):
        return self.cmd('route-late-answer', actor, attempt=attempt, **self.q(**key))

    def review(self, actor, attempt=1, verdict='accepted_info', **key):
        return self.cmd('review-late', actor, attempt=attempt, verdict=verdict, basis='checked',
                        **self.q(**key))


class LateAnswers(Case):


    def test_answer_of_closed_version_blocks_until_reviewed(self):
        # Test answers that arrive before cancellation and after opening a new version.
        for task, answer_first in (('A', True), ('B', False)):
            with self.subTest(answer_first=answer_first):
                self.add_task(task)
                self.open(task)
                self.fail_run(task, task=task)
                spent = self.status()['spent']
                if answer_first:
                    self.answer(task)
                self.cancel(task=task)
                self.open(task, version=2)
                if not answer_first:
                    self.answer(task)
                claim = self.reserve_args(task + '2', task=task, version=2, decision_ref='D')
                self.denied(UNREVIEWED, 'reserve', 'cto', **claim)
                self.assertEqual(self.route_late(task=task)['state'], 'cancelled')
                self.expect('cancelled', None, 1, 0, spent, task=task)
                self.denied(UNREVIEWED, 'reserve', 'cto', **claim)
                self.assertFalse(self.review('cto', task=task)['reviewed'])
                self.denied(UNREVIEWED, 'reserve', 'cto', **claim)
                self.assertTrue(self.review('architect', task=task)['reviewed'])
                self.expect('cancelled', None, 1, 0, spent, task=task)
                self.expect('sent_to_qa', 'qa', None, 0, spent, task=task, version=2)
                # Review clears the block. Retry rules still apply.
                self.denied('requires --decision-ref', 'reserve', 'cto',
                            **{**claim, 'decision_ref': None})
                self.cmd('reserve', 'cto', **claim)
                self.expect('taken', 'qa', 2, 1, spent + 1, task=task, version=2)
                self.release(task + '2')

    def test_review_does_not_replace_owner_permission(self):
        self.open()
        self.to_unknown('r1')
        self.owner_close('r1')
        self.answer('r1')
        self.cancel()
        self.route_late()
        self.review('cto')
        self.review('architect')
        self.open(version=2)
        self.denied('owner permission required', 'reserve', 'cto',
                    **self.reserve_args('r2', version=2, decision_ref='D'))
        self.grant(2, version=2)
        self.reserve('r2', version=2, permission='perm')
        self.expect('taken', 'qa', 2, 1, 2, version=2)

    def late_after_cancel(self, route='via_cto', boss='cto'):
        self.open(route=route)
        self.reserve('r1', actor=boss)
        self.cancel()
        self.answer('r1')
        self.expect('cancelled', None, 1, 1, 1)

    def review_args(self):
        return {'attempt': 1, 'verdict': 'rejected', 'basis': 'b', **self.q()}

    def test_review_order_and_roles_via_cto(self):
        self.late_after_cancel()
        self.denied('answer has not been routed for review', 'review-late', 'cto', **self.review_args())
        self.route_late()
        for actor in ('qa', 'owner'):
            self.denied(NO_RIGHTS + actor, 'review-late', actor, **self.review_args())
        self.denied('CTO review required first', 'review-late', 'architect', **self.review_args())
        self.review('cto')
        self.denied('CTO review already recorded', 'review-late', 'cto', **self.review_args())
        self.review('architect', verdict='rejected')
        for actor in ('cto', 'architect'):
            self.denied('answer already reviewed', 'review-late', actor, **self.review_args())
        answer, = self.question()['answers']
        self.assertEqual([answer[k] for k in ('reviewed', 'verdict', 'cto_verdict', 'applied')],
                         [1, 'rejected', 'accepted_info', 0])
        self.expect('cancelled', None, 1, 1, 1)

    def test_reviewed_information_allows_retry_and_release_restores_current(self):
        self.open()
        self.fail_run('first')
        self.answer('first')
        self.cmd('route-late-answer', 'cto', attempt=1, info_only=True, **self.q())
        self.denied(UNREVIEWED, 'reserve', 'cto', **self.reserve_args('next', decision_ref='D'))
        self.review('cto')
        self.review('architect', verdict='rejected')
        self.denied('requires --decision-ref', 'reserve', 'cto', **self.reserve_args('next'))
        self.reserve('next', decision_ref='D')
        self.assertEqual(self.sql('SELECT current, applied FROM answer'), [(0, 0)])
        self.release('next')
        self.assertEqual(self.sql('SELECT current, applied FROM answer'), [(1, 0)])
        self.expect('retry_pending', 'cto', 1, 0, 1)

    def test_incomplete_planned_pair_waits_for_approval(self):
        partial = json.dumps({**json.loads(line('c', 'consult', 1)), 'effort': None})
        self.add_task('partial', 'true', [partial])
        self.open('partial')
        args = self.reserve_args('x', task='partial')
        self.denied('no matching budget line', 'reserve', 'cto', **args)
        self.cmd('set-budget', 'cto', root_task='partial', plan_version=2, decision_ref='D',
                 line=[line('pair', 'consult', 0)])
        self.cmd('reserve', 'cto', **{**args, 'plan_version': 2})
        self.expect('taken', 'qa', 1, 1, 1, task='partial')

    def test_extra_requires_complete_planned_pair(self):
        no_match = [[], [line('review', 'review', 0)],
                    [json.dumps({**json.loads(line('c', 'consult', 0)), 'model': None})]]
        for index, lines in enumerate(no_match):
            task = f'negative-{index}'
            self.add_task(task, 'false', lines)
            self.open(task)
            self.denied('approved configuration', 'reserve', 'cto',
                        **self.reserve_args(task, task=task, reason='D'))
        self.add_task('extra', 'false', [line('consult', 'consult', 0)])
        self.open('extra')
        for field in ('avatar', 'harness', 'model', 'effort'):
            self.denied('approved configuration', 'reserve', 'cto',
                        **self.reserve_args('x', task='extra', reason='D', **{field: 'other'}))
        self.reserve('ok', task='extra', reason='D')
        self.expect('taken', 'qa', 1, 1, 1, task='extra')

    def test_refusal_can_be_decided_separately_from_late_answer(self):
        for route, sender in [('direct', 'architect'), ('via_cto', 'cto')]:
            for decide_first in (True, False):
                with self.subTest(route=route, decide_first=decide_first):
                    task = f'{route}-{decide_first}'
                    self.add_task(task)
                    self.open(task, route=route)
                    self.cmd('take', 'qa', reservation=task, **self.q(task))
                    self.cmd('refuse', 'qa', reservation=task, basis='refused', **self.q(task))
                    self.answer(task)
                    out = self.cmd('route-late-answer', sender, info_only=True, attempt=1,
                                   **self.q(task))
                    self.assertEqual(out['next'], 'review-late')
                    if route == 'via_cto':
                        self.cmd('forward', 'cto', **self.q(task))
                    if decide_first:
                        self.decide(task)
                        answer, = self.question(task)['answers']
                        self.assertEqual((answer['reviewed'], answer['applied']), (0, 0))
                    if route == 'via_cto':
                        self.review('cto', task=task)
                    self.review('architect', task=task)
                    if not decide_first:
                        self.decide(task)
                    answer, = self.question(task)['answers']
                    self.assertEqual((answer['reviewed'], answer['applied']), (1, 0))

    def test_review_direct_is_architect_only(self):
        self.late_after_cancel('direct', 'architect')
        self.route_late(actor='architect')
        self.denied(NO_RIGHTS + 'cto', 'review-late', 'cto', **self.review_args())
        self.review('architect')
        self.expect('cancelled', None, 1, 1, 1)

    def test_route_from_sent_to_qa_after_release(self):
        # Regression case where a QA answer after release blocked further progress.
        self.open()
        self.reserve('r1')
        self.release('r1')
        self.answer('r1')
        self.denied(UNREVIEWED, 'reserve', 'cto', **self.reserve_args('r2'))
        self.route_late()
        self.expect('answer_at_cto', 'cto', 1, 0, 0)
        self.denied('answer is on its way', 'review-late', 'cto', **self.review_args())
        self.cmd('forward', 'cto', **self.q())
        self.decide()
        self.expect('checked', 'architect', 1, 0, 0)
        self.assertEqual(self.question()['answers'][0]['reviewed'], 1)
        self.open(version=2)
        self.reserve('r2', version=2)
        self.expect('taken', 'qa', 2, 1, 1, version=2)

    def test_routed_answer_of_cancelled_version_still_needs_review(self):
        self.open()
        self.fail_run('r1')
        self.answer('r1')
        self.route_late()
        self.cancel()
        self.open(version=2)
        claim = self.reserve_args('r2', version=2, decision_ref='D')
        self.denied(UNREVIEWED, 'reserve', 'cto', **claim)
        self.review('cto')
        self.review('architect')
        self.cmd('reserve', 'cto', **claim)
        self.expect('taken', 'qa', 2, 1, 2, version=2)

    def test_d6_close_unanswered_waits_for_review(self):
        self.open()
        self.fail_run('r1')
        self.answer('r1')
        self.denied(UNREVIEWED, 'close-unanswered', 'cto', basis='x', **self.q())
        self.expect('retry_pending', 'cto', 1, 0, 1)

    def test_d6_answer_of_older_version(self):
        self.open()
        self.fail_run('r1')
        self.cancel()
        self.open(version=2)
        self.fail_run('r2', version=2, decision_ref='D')
        self.answer('r1')
        args = {'basis': 'x', **self.q(version=2)}
        self.denied(UNREVIEWED, 'close-unanswered', 'owner', **args)
        self.route_late()
        self.review('cto')
        self.review('architect')
        self.cmd('close-unanswered', 'owner', **args)
        self.expect('closed_unanswered', None, 2, 0, 2, version=2)


class NoAnswer(Case):


    CLOSE = {'decision_ref': 'D', 'risk_note': 'r', 'basis': 'b'}
    OWNER = 'owner permission required'

    def owner_only_then_retry(self, spent):
        self.assertEqual(self.question()['retry_basis'], 'owner_closed_unknown')
        self.denied(self.OWNER, 'reserve', 'cto',
                    **self.reserve_args('next', decision_ref='CTO reference'))
        self.grant(2)
        self.reserve('next', permission='perm')
        self.expect('taken', 'qa', 2, 1, spent + 1)

    def test_d3_session_unknown_then_owner_close(self):
        self.open()
        self.cmd('take', 'qa', reservation='s', **self.q())
        self.denied('invalid transition from started', 'owner-close', 'owner', reservation='s',
                    **self.CLOSE)
        self.cmd('end-session', 'qa', reservation='s', outcome='unknown', evidence='e')
        self.assertEqual(self.attempt('s'), ('unknown', 'unknown', 0, 0))
        self.expect('taken', 'qa', 1, 0, 0)
        self.assertEqual([a['reservation_id'] for a in self.status()['open_attempts']], ['s'])
        self.denied(NO_RIGHTS + 'cto', 'owner-close', 'cto', reservation='s', **self.CLOSE)
        self.owner_close('s')
        self.assertEqual(self.attempt('s'), ('closed_unknown', 'unknown', 0, 0))
        self.expect('retry_pending', 'cto', 1, 0, 0)
        self.owner_only_then_retry(0)

    def test_d3_session_unknown_resolved_by_evidence(self):
        self.open()
        self.cmd('take', 'qa', reservation='s', **self.q())
        for outcome in ('unknown', 'failure'):
            self.cmd('end-session', 'qa', reservation='s', outcome=outcome, evidence='e')
        self.expect('retry_pending', 'cto', 1, 0, 0)
        self.assertEqual(self.question()['retry_basis'], 'technical_failure')
        self.denied('session already closed', 'end-session', 'qa', reservation='s',
                    outcome='unknown', evidence='e')

    def test_d3_finish_undetermined_then_owner_close(self):
        self.open()
        self.reserve('r1')
        self.confirm('r1')
        # Unknown child status qualifies as unknown without confirmation.
        self.finish('r1', 'undetermined', children_confirmed=False)
        self.assertEqual(self.attempt('r1'), ('unknown', 'undetermined', 0, 0))
        self.expect('taken', 'qa', 1, 1, 1)
        self.owner_close('r1')
        self.expect('retry_pending', 'cto', 1, 0, 1)
        self.owner_only_then_retry(1)

    def test_d3_undetermined_then_confirm_and_finish(self):
        self.open()
        self.reserve('r1')
        self.confirm('r1')
        self.finish('r1', 'undetermined')
        self.confirm('r1')
        self.assertEqual(self.attempt('r1'), ('started', None, 0, 0))
        self.finish('r1')
        self.expect('retry_pending', 'cto', 1, 0, 1)

    def test_d5_finished_without_answer(self):
        for outcome in ('completed', 'cancelled'):
            with self.subTest(outcome):
                self.setUp()
                self.open()
                self.reserve('r1')
                self.confirm('r1')
                self.finish('r1', outcome)
                self.expect('taken', 'qa', 1, 0, 1)
                self.denied('reserve from taken', 'reserve', 'cto',
                            **self.reserve_args('next', decision_ref='D'))
                self.owner_close('r1')
                # The run has ended, so the attempt stays finished.
                self.assertEqual(self.attempt('r1'), ('finished', outcome, 0, 1))
                self.expect('retry_pending', 'cto', 1, 0, 1)
                self.denied('invalid transition from finished', 'owner-close', 'owner',
                            reservation='r1', **self.CLOSE)
                self.owner_only_then_retry(1)

    def test_d5_session_closed_as_answer_without_answer(self):
        self.open()
        self.cmd('take', 'qa', reservation='s', **self.q())
        self.cmd('end-session', 'qa', reservation='s', outcome='answer', evidence='e')
        self.expect('taken', 'qa', 1, 0, 0)
        self.owner_close('s')
        self.expect('retry_pending', 'cto', 1, 0, 0)
        self.owner_only_then_retry(0)

    def test_d5_answer_after_completed_is_on_time(self):
        self.open()
        self.reserve('r1')
        self.confirm('r1')
        self.finish('r1', 'completed')
        self.assertFalse(self.answer('r1')['late'])
        self.expect('answer_at_cto', 'cto', 1, 0, 1)
        self.denied('invalid transition from finished', 'owner-close', 'owner', reservation='r1',
                    **self.CLOSE)

    def test_d5_technical_failure_is_not_closed_by_owner(self):
        self.open()
        self.fail_run('r1')
        self.denied('invalid transition from finished', 'owner-close', 'owner', reservation='r1',
                    **self.CLOSE)

    def test_d5_answered_and_reviewed_after_cancel_is_not_a_retry(self):
        self.open()
        self.reserve('r1')
        self.confirm('r1')
        self.cancel()
        self.finish('r1', 'completed')
        self.answer('r1')
        self.route_late()
        self.review('cto')
        self.review('architect')
        self.open(version=2)
        self.reserve('r2', version=2)
        self.expect('taken', 'qa', 2, 1, 2, version=2)


class TakeAsRetry(Case):


    def permissions(self):
        return self.sql('SELECT permission_id, attempt_no, used_by FROM retry_permission ORDER BY 1')

    def test_take_after_failure_spends_the_only_retry(self):
        self.open()
        self.fail_run('r1')
        self.cancel()
        self.open(version=2)
        take = {'reservation': 's', **self.q(version=2)}
        self.denied('first technical retry requires --decision-ref', 'take', 'qa', **take)
        self.cmd('take', 'qa', decision_ref='D', **take)
        self.expect('taken', 'qa', 2, 0, 1, version=2)
        self.assertEqual(self.question(version=2)['retry_count'], 1)
        self.cmd('end-session', 'qa', reservation='s', outcome='failure', evidence='e')
        self.denied('owner permission required', 'reserve', 'cto',
                    **self.reserve_args('r3', version=2, decision_ref='D'))
        self.expect('retry_pending', 'cto', 2, 0, 1, version=2)

    def test_take_after_closed_unknown_needs_owner(self):
        self.open()
        self.to_unknown('r1')
        self.owner_close('r1')
        self.cancel()
        self.open(version=2)
        take = {'reservation': 's', **self.q(version=2)}
        self.denied('owner permission required', 'take', 'qa', decision_ref='CTO', **take)
        self.grant(2, version=2)
        self.cmd('take', 'qa', permission='perm', **take)
        self.expect('taken', 'qa', 2, 0, 1, version=2)
        self.assertEqual(self.permissions(), [('perm', 2, 's')])

    def test_first_take_needs_nothing(self):
        self.open()
        self.grant(1)
        self.denied('this is not a retry', 'take', 'qa', reservation='s', permission='perm', **self.q())
        out = self.cmd('take', 'qa', reservation='s', **self.q())
        self.expect('taken', 'qa', 1, 0, 0)
        # The session took this number. The unused permission moved to the next one.
        self.assertEqual(out['permissions_moved'], {'perm': 2})
        self.assertEqual(self.permissions(), [('perm', 2, None)])
        self.cmd('end-session', 'qa', reservation='s', outcome='unknown', evidence='e')
        self.owner_close('s')
        self.reserve('r2', permission='perm')
        self.expect('taken', 'qa', 2, 1, 1)

    def test_take_only_from_sent_to_qa(self):
        self.open()
        self.fail_run('r1')
        self.denied('take from retry_pending', 'take', 'qa', reservation='s', decision_ref='D',
                    **self.q())
        self.expect('retry_pending', 'cto', 1, 0, 1)

    def test_vi12_release_keeps_one_permission_per_number(self):
        self.open()
        self.to_unknown('r1')
        self.owner_close('r1')
        self.grant(2, 'p2')
        self.reserve('r2', permission='p2')
        self.grant(3, 'p3')
        self.assertEqual(self.release('r2')['permission_returned']['attempt_no'], 3)
        self.assertEqual(self.permissions(), [('p2', 3, None), ('p3', 4, None)])
        self.expect('retry_pending', 'cto', 1, 0, 1)
        self.denied('attempt number', 'reserve', 'cto', **self.reserve_args('r3', permission='p3'))
        for rid, permission in (('r3', 'p2'), ('r4', 'p3')):
            self.fail_run(rid, permission=permission)
        self.expect('retry_pending', 'cto', 4, 0, 3)

    def test_vi12_late_start_returns_next_permission(self):
        self.open()
        self.to_unknown('r1')
        self.owner_close('r1')
        self.grant(2, 'p2')
        self.reserve('r2', permission='p2')
        self.grant(3, 'p3')
        self.release('r2')
        self.cmd('late-info', 'cto', reservation='r2', found_start=True, evidence='e')
        self.assertEqual(self.permissions(), [('p2', 3, 'r2'), ('p3', 3, None)])
        self.expect('retry_pending', 'cto', 1, 1, 2)
        self.finish('r2', run_id='late')
        self.reserve('r3', permission='p3')
        self.expect('taken', 'qa', 3, 1, 3)


class Children(Case):


    ENDED = {'evidence': 'e', 'children_confirmed': True}

    def test_d7_confirm_end_for_closed_child_that_is_not_alive(self):
        self.add_task('T2')
        self.open()
        self.reserve('r1')
        self.confirm('r1')
        self.open('T2')
        self.to_unknown('child', task='T2', parent_run_id='run-r1')
        self.owner_close('child')
        self.assertEqual(self.attempt('child'), ('closed_unknown', None, 0, 0))
        finish = {'reservation': 'r1', 'outcome': 'technical_failure', **self.ENDED}
        self.denied('cannot confirm that all child runs', 'finish', 'cto', **finish)
        self.denied('cannot confirm that all child runs', 'confirm-end', 'cto',
                    reservation='child', evidence='e')
        self.confirm_end('child')
        self.assertEqual(self.attempt('child'), ('closed_unknown', None, 0, 1))
        self.expect('retry_pending', 'cto', 1, 1, 2, task='T2')
        self.assertEqual(self.question(task='T2')['retry_basis'], 'owner_closed_unknown')
        self.denied('end already confirmed', 'confirm-end', 'cto', reservation='child',
                    **self.ENDED)
        self.cmd('finish', 'cto', **finish)
        self.expect('retry_pending', 'cto', 1, 0, 2)

    def test_d8_two_waiting_parents_full(self):

        for task in ('P1', 'P2', 'C1', 'C2'):
            self.add_task(task)
            self.open(task)
        for task in ('P1', 'P2'):
            self.reserve(task, task=task)
            self.confirm(task)
        for number in '12':
            self.cmd('save-continuation', 'cto', parent_run_id=f'run-P{number}',
                     saved_state=f'tasks/{number}.md', waiting_on='slot', **self.q('C' + number))
        self.assertEqual((self.status()['places']['used'], self.status()['spent']), (2, 2))
        self.denied('no slot has opened up', 'resume-parent', 'cto', **self.q('C1'))
        self.denied('no free quota slot', 'reserve', 'cto', **self.reserve_args('c0', task='C1'))
        for task in ('P1', 'P2'):
            self.finish(task)
            self.expect('retry_pending', 'cto', 1, 0 if task == 'P2' else 1, 2, task=task)
        again = self.reserve_args('p1', task='P1', decision_ref='D')
        self.denied('parent is still waiting', 'reserve', 'cto', **again)
        for number in '12':  # The children are running and there is no third slot.
            self.reserve('c' + number, task='C' + number, parent_run_id='run-P' + number)
        self.expect('taken', 'qa', 1, 2, 4, task='C2')
        self.denied('no slot has opened up', 'resume-parent', 'cto', **self.q('C1'))
        self.confirm('c1')
        self.answer('c1')
        self.finish('c1', 'completed')
        self.denied('parent is still waiting', 'reserve', 'cto', **again)
        self.denied(NO_RIGHTS + 'qa', 'resume-parent', 'qa', **self.q('C1'))
        out = self.cmd('resume-parent', 'cto', **self.q('C1'))
        self.assertEqual((out['parent_run_id'], out['saved_state']), ('run-P1', 'tasks/1.md'))
        self.denied('wait condition already resolved', 'resume-parent', 'cto', **self.q('C1'))
        self.cmd('reserve', 'cto', **again)
        self.expect('taken', 'qa', 2, 2, 5, task='P1')
        # The second parent waits for its own record.
        self.assertEqual([self.question(task=t)['continuations'][0]['resolved']
                          for t in ('C1', 'C2')], [1, 0])
        self.confirm('c2')
        self.finish('c2', 'completed')
        self.denied('parent is still waiting', 'reserve', 'cto',
                    **self.reserve_args('p2', task='P2', decision_ref='D'))

    def test_d8_unknown_parent_and_missing_continuation(self):
        for task in ('A', 'B'):
            self.add_task(task)
            self.open(task)
            self.reserve(task, task=task)
        self.confirm('A')
        self.open()
        save = {'saved_state': 's', 'waiting_on': 'w', **self.q()}
        self.denied('no parent with this run_id', 'save-continuation', 'cto',
                    parent_run_id='run-typo', **save)
        self.denied('no saved continuation', 'resume-parent', 'cto', **self.q())
        self.cmd('save-continuation', 'cto', parent_run_id='run-A', **save)


class ExternalCase(Case):
    lines = Base.lines + [line('review', 'review', 5)]

    def claim(self, rid, **extra):
        return {'external': True, 'project': 'P', 'task': 'T1', 'root_task': 'T1',
                'reservation': rid, 'plan_version': 1, 'blocker': 'review', 'purpose': 'review',
                **RUN, **extra}

    def external(self, rid, actor='cto', **extra):
        return self.cmd('reserve', actor, **self.claim(rid, **extra))

    def totals(self):
        s = self.status()
        left = next(b['left'] for b in s['budget'] if b['id'] == 'review')
        return s['places']['used'], s['spent'], left

    def left(self, line_id):
        return next(b['left'] for b in self.status()['budget'] if b['id'] == line_id)

    def key(self, **extra):
        return {'external': True, 'project': 'P', 'task': 'T1', 'root_task': 'T1',
                'purpose': 'review', 'avatar': 'qa', 'decision_ref': 'D-owner', **extra}

    def grant_external(self, permission='perm', **extra):
        return self.cmd('grant-retry', 'owner', permission=permission, **self.key(**extra))

    def end(self, rid, outcome, **extra):
        """Track an external run from reservation to outcome."""
        self.external(rid, **extra)
        if outcome == 'closed_unknown':
            self.cmd('mark-unknown', 'cto', reservation=rid)
            return self.owner_close(rid)
        self.confirm(rid)
        return self.finish(rid, outcome)


class External(ExternalCase):


    def test_three_claims_quota_two(self):
        self.open()
        for rid in ('x1', 'x2'):
            out = self.external(rid)
            self.assertEqual((out['call_allowed'], out['budget_source']), (True, 'review'))
        self.assertEqual(self.totals(), (2, 2, 3))
        self.denied('no free quota slot', 'reserve', 'cto', **self.claim('x3'))
        # External runs and questions share the same quota.
        self.denied('no free quota slot', 'reserve', 'cto', **self.reserve_args('r1'))
        self.expect('sent_to_qa', 'qa', None, 2, 2)
        self.confirm('x1')
        self.finish('x1', 'completed')
        self.assertEqual(self.totals(), (1, 2, 3))
        self.external('x3')
        self.assertEqual(self.totals(), (2, 3, 2))

    def test_race_for_last_place(self):
        self.external('x1')
        outputs = self.race([('reserve', self.args('cto', None, self.claim(rid)))
                             for rid in ('x2', 'x3')])
        self.assertEqual(sorted(code for code, _ in outputs), [0, 2])
        self.assertEqual(self.totals(), (2, 2, 3))

    def test_budget_line_by_purpose(self):
        self.denied('no matching budget line for purpose=security', 'reserve', 'cto',
                    **self.claim('x', purpose='security'))
        for purpose in ('consult', 'retry'):
            self.denied('only through a question', 'reserve', 'cto', **self.claim('x', purpose=purpose))
        self.denied('with this configuration', 'reserve', 'cto', **self.claim('x', model='different'))
        self.denied('stale plan_version', 'reserve', 'cto', **self.claim('x', plan_version=2))
        self.add_task('T2', lines=[line('review', 'review', 0)])
        self.denied('budget exhausted with owner involved', 'reserve', 'cto',
                    **self.claim('x', task='T2', root_task='T2'))

    def test_arguments_of_two_forms_do_not_mix(self):
        self.open()
        self.denied('external runs have no question', 'reserve', 'cto',
                    **self.claim('x', question='Q', version=1))
        self.denied('external requires', 'reserve', 'cto', **self.claim('x', root_task=None))
        self.denied('require --external', 'reserve', 'cto',
                    **self.reserve_args('x', purpose='review'))
        self.denied('specify --question and --version', 'reserve', 'cto',
                    **{**self.reserve_args('x'), 'question': None})
        self.assertEqual(self.totals(), (0, 0, 5))

    def test_roles(self):
        for actor in ('owner', 'qa'):
            self.denied(NO_RIGHTS + actor, 'reserve', actor, **self.claim('x'))
        self.external('x', actor='architect')
        self.denied(NO_RIGHTS + 'security', 'mark-unknown', 'security', reservation='x')
        self.confirm('x', actor='architect')
        self.finish('x', 'completed', actor='cto')

    def test_transitions(self):
        self.external('x1')
        self.release('x1')
        self.assertEqual(self.totals(), (0, 0, 5))
        self.cmd('late-info', 'cto', reservation='x1', found_start=True, evidence='e')
        self.assertEqual(self.attempt('x1')[0], 'unknown')
        self.assertEqual(self.totals(), (1, 1, 4))
        self.owner_close('x1')
        self.assertEqual(self.totals(), (0, 1, 4))
        self.cmd('late-info', 'cto', reservation='x1', alive=True, evidence='e')
        self.assertEqual(self.totals(), (1, 1, 4))
        self.confirm_end('x1')
        self.assertEqual(self.attempt('x1'), ('closed_unknown', None, 0, 1))
        self.assertEqual(self.totals(), (0, 1, 4))
        self.grant_external()  # Retrying after closed_unknown leaves the review budget untouched.
        self.external('x2', permission='perm')
        self.cmd('mark-unknown', 'cto', reservation='x2')
        self.finish('x2', 'undetermined')
        self.assertEqual(self.totals(), (1, 2, 4))
        self.denied('external run has no question', 'answer', 'qa', reservation='x2', version=1, path='a',
                    fingerprint=SHA)
        self.assertEqual(self.sql('SELECT DISTINCT project_id, root_task_id, task_id FROM event '
                                  "WHERE reservation_id LIKE 'x%'"), [('P', 'T1', 'T1')])

    def test_replay_never_allows_a_call(self):
        args = self.claim('x1')
        self.assertTrue(self.cmd('reserve', 'cto', event='dup', **args)['call_allowed'])
        again = self.cmd('reserve', 'cto', event='dup', **args)
        self.assertEqual((again['replayed'], again['call_allowed']), (True, False))
        self.assertEqual(self.totals(), (1, 1, 4))

    def test_external_child_holds_parent(self):
        self.open()
        self.reserve('r1')
        self.confirm('r1')
        self.external('x1', parent_run_id='run-r1')
        self.denied('cannot confirm that all child runs', 'finish', 'cto', reservation='r1',
                    outcome='technical_failure', evidence='e', children_confirmed=True)
        self.expect('taken', 'qa', 1, 2, 2)

    def test_external_parent_waits_for_resume(self):
        self.open()
        for rid in ('x1', 'x2'):
            self.external(rid)
            self.confirm(rid)
        self.cmd('save-continuation', 'cto', parent_run_id='run-x1', saved_state='s',
                 waiting_on='slot', **self.q())
        again = self.claim('x3', resume_run_id='run-x1')
        self.denied('still occupies a slot', 'reserve', 'cto', **again)
        self.finish('x1', 'completed')
        self.denied('parent is still waiting', 'reserve', 'cto', **again)
        self.denied('not found in the log', 'reserve', 'cto',
                    **self.claim('x3', resume_run_id='run-missing'))
        self.cmd('resume-parent', 'cto', **self.q())
        self.cmd('reserve', 'cto', **again)
        self.assertEqual(self.totals(), (2, 3, 2))


class ExternalRetry(ExternalCase):


    OWNER = 'owner permission required'

    def test_failure_one_retry_then_owner_once(self):
        self.end('x1', 'technical_failure')
        self.assertEqual((self.totals(), self.left('retry')), ((0, 1, 4), 5))
        self.denied('requires --decision-ref', 'reserve', 'cto', **self.claim('x2'))
        self.denied('not required', 'grant-retry', 'owner', permission='p', **self.key())
        self.end('x2', 'technical_failure', decision_ref='D')
        self.assertEqual((self.totals(), self.left('retry')), ((0, 2, 4), 4))
        self.assertEqual(self.sql("SELECT purpose, budget_source, is_retry FROM attempt WHERE "
                                  "reservation_id='x2'"), [('review', 'retry', 1)])
        self.denied(self.OWNER, 'reserve', 'cto', **self.claim('x3', decision_ref='CTO'))
        self.grant_external()
        self.end('x3', 'technical_failure', permission='perm')
        self.assertEqual((self.totals(), self.left('retry')), ((0, 3, 4), 3))
        self.denied('permission missing or already used', 'reserve', 'cto',
                    **self.claim('x4', permission='perm'))

    def test_closed_unknown_and_cancelled_need_owner(self):
        for number, outcome in enumerate(('closed_unknown', 'cancelled')):
            with self.subTest(outcome):
                task = f'R{number}'
                self.end(task + 'a', outcome, task=task)
                claim = self.claim(task + 'b', task=task)
                self.denied(self.OWNER, 'reserve', 'cto', **{**claim, 'decision_ref': 'CTO'})
                self.grant_external(task, task=task)
                self.cmd('reserve', 'cto', **claim, permission=task)
                self.confirm(task + 'b')
                # A later failure does not waive owner approval.
                self.finish(task + 'b', 'technical_failure')
                self.denied(self.OWNER, 'reserve', 'cto',
                            **self.claim(task + 'c', task=task, decision_ref='CTO'))
        self.assertEqual((self.totals(), self.left('retry')), ((0, 4, 3), 3))

    def test_completed_starts_over(self):
        self.end('x1', 'technical_failure')
        self.end('x2', 'completed', decision_ref='D')
        self.denied('this is not a retry', 'reserve', 'cto', **self.claim('x3', permission='p'))
        self.end('x3', 'technical_failure')
        self.assertEqual((self.totals(), self.left('retry')), ((0, 3, 3), 4))
        self.external('x4', decision_ref='D')  # Reset the count after completed.
        self.assertEqual((self.totals(), self.left('retry')), ((1, 4, 3), 3))

    def test_running_retry_is_the_only_one(self):
        self.end('x1', 'technical_failure')
        self.external('x2', decision_ref='D')
        self.denied(self.OWNER, 'reserve', 'cto', **self.claim('x3', decision_ref='D'))
        self.release('x2')
        self.external('x3', decision_ref='D')
        self.assertEqual((self.totals(), self.left('retry')), ((1, 2, 4), 4))

    def test_two_parallel_failures_need_owner(self):
        for rid in ('x1', 'x2'):
            self.external(rid)
            self.confirm(rid)
        for rid in ('x1', 'x2'):
            self.finish(rid)
        self.denied(self.OWNER, 'reserve', 'cto', **self.claim('x3', decision_ref='D'))

    def test_retry_without_own_line(self):
        self.add_task('N', 'false', [line('review', 'review', 3)])
        key = {'task': 'N', 'root_task': 'N'}
        self.end('x1', 'technical_failure', **key)
        self.denied('no matching budget line for purpose=retry', 'reserve', 'cto',
                    **self.claim('x2', decision_ref='D', reason='r', **key))

    def test_every_field_of_the_key(self):
        lines = [json.dumps({**json.loads(line(f'{purpose}-{avatar}', purpose, 9)), 'avatar': avatar})
                 for purpose in ('review', 'retry', 'security') for avatar in ('qa', 'security')]
        for root in ('K', 'L'):
            self.add_task(root, lines=lines)
        base = {'task': 'K', 'root_task': 'K'}
        self.end('k', 'cancelled', **base)
        for number, change in enumerate(({'task': 'K2'}, {'purpose': 'security'},
                                         {'avatar': 'security'}, {'root_task': 'L'})):
            with self.subTest(change):
                other = {**base, **change}
                self.end(f'o{number}', 'cancelled', **other)  # A different key allows a regular run.
                self.grant_external(f'p{number}', **other)
                self.denied('permission is for a different', 'reserve', 'cto',
                            **self.claim('x', permission=f'p{number}', **base))
        self.grant_external('own', **base)
        self.external('x', permission='own', **base)

    def test_question_and_external_permissions_do_not_mix(self):
        self.open()
        self.to_unknown('r1')
        self.owner_close('r1')
        self.grant(2, 'question')
        self.end('x1', 'cancelled')
        self.grant_external('external')
        wrong = 'permission is for a different'
        self.denied(wrong, 'reserve', 'cto', **self.claim('x2', permission='question'))
        self.denied(wrong, 'reserve', 'cto', **self.reserve_args('r2', permission='external'))
        self.external('x2', permission='external')
        self.reserve('r2', permission='question')
        self.expect('taken', 'qa', 2, 2, 4)

    def test_release_returns_permission_and_late_start_spends_it(self):
        self.end('x1', 'cancelled')
        self.grant_external()
        self.external('x2', permission='perm')
        out = self.release('x2')['permission_returned']
        self.assertEqual((out['permission_id'], 'attempt_no' in out), ('perm', False))
        self.assertEqual((self.totals(), self.left('retry')), ((0, 1, 4), 5))
        self.cmd('late-info', 'cto', reservation='x2', found_start=True, evidence='e')
        self.assertEqual((self.totals(), self.left('retry')), ((1, 2, 4), 4))
        self.owner_close('x2')
        self.denied('permission missing or already used', 'reserve', 'cto',
                    **self.claim('x3', permission='perm'))

    def test_d24_unknown_run_blocks_its_key(self):
        self.external('x1')
        self.cmd('mark-unknown', 'cto', reservation='x1')
        self.denied('unfinished', 'reserve', 'cto', **self.claim('x2', decision_ref='D'))
        self.assertEqual(self.totals(), (1, 1, 4))
        self.external('other', task='different')
        self.release('other')
        self.confirm('x1')  # Reconciliation confirmed it is running. A parallel run is allowed.
        self.external('x2')
        self.assertEqual(self.totals(), (2, 2, 3))

    def test_d24_live_closed_run_keeps_permission(self):
        self.end('x1', 'closed_unknown')
        self.grant_external()
        self.cmd('late-info', 'cto', reservation='x1', alive=True, evidence='e')
        claim = self.claim('x2', permission='perm')
        self.denied('unfinished', 'reserve', 'cto', **claim)
        self.assertEqual(self.sql('SELECT used_by FROM retry_permission'), [(None,)])
        self.confirm_end('x1')
        self.cmd('reserve', 'cto', **claim)
        self.assertEqual((self.totals(), self.left('retry')), ((1, 2, 4), 4))

    def test_released_permission_works_again(self):
        self.end('x1', 'cancelled')
        self.grant_external()
        self.external('x2', permission='perm')
        self.release('x2')
        self.external('x3', permission='perm')
        self.assertEqual((self.totals(), self.left('retry')), ((1, 2, 4), 4))

    def test_grant_arguments_and_roles(self):
        self.end('x1', 'cancelled')
        grant = {'permission': 'perm', **self.key()}
        self.denied(NO_RIGHTS + 'cto', 'grant-retry', 'cto', **grant)
        self.denied('Omit --attempt', 'grant-retry', 'owner', attempt=2, **grant)
        self.denied('external runs have no question', 'grant-retry', 'owner', question='Q', **grant)
        self.denied('external requires', 'grant-retry', 'owner', **{**grant, 'avatar': None})
        self.denied('project mismatch', 'grant-retry', 'owner', **{**grant, 'project': 'X'})
        self.denied('not required', 'grant-retry', 'owner', **{**grant, 'task': 'typo'})
        self.denied('require --external', 'grant-retry', 'owner',
                    **{**grant, 'external': False})
        self.denied('specify --question', 'grant-retry', 'owner', project='P', task='T1',
                    permission='perm', decision_ref='D')
        self.cmd('grant-retry', 'owner', **grant)
        self.denied('permission already exists for this key', 'grant-retry', 'owner',
                    **{**grant, 'permission': 'second'})

    def test_race_for_the_only_retry(self):
        self.end('x1', 'technical_failure')
        outputs = self.race([('reserve', self.args('cto', None, self.claim(rid, decision_ref='D')))
                             for rid in ('x2', 'x3')])
        self.assertEqual(sorted(code for code, _ in outputs), [0, 2])
        self.assertEqual((self.totals(), self.left('retry')), ((1, 2, 4), 4))


class ExternalParent(ExternalCase):


    def test_same_key_waits_without_resume_run_id(self):
        self.open()
        for rid in ('x1', 'x2'):
            self.external(rid)
            self.confirm(rid)
        self.cmd('save-continuation', 'cto', parent_run_id='run-x1', saved_state='s',
                 waiting_on='slot', **self.q())
        self.finish('x1', 'completed')
        waiting = 'parent is still waiting'
        self.denied(waiting, 'reserve', 'cto', **self.claim('x3'))
        self.external('other', task='T1-other')
        self.assertEqual(self.totals(), (2, 3, 2))
        self.finish('x2', 'completed')
        self.denied(waiting, 'reserve', 'cto', **self.claim('x3'))
        self.cmd('resume-parent', 'cto', **self.q())
        self.external('x3')
        self.assertEqual(self.totals(), (2, 4, 1))


class QuotaLimit(ExternalCase):


    limit = 4

    def set_limit(self, limit, actor='owner', **extra):
        return self.cmd('set-limit', actor, limit=limit, decision_ref='D', **extra)

    def used(self):
        places = self.status()['places']
        return places['used'], places['limit']

    def test_five_claims_four_pass(self):
        outputs = self.race([('reserve', self.args('cto', None, self.claim(f'x{n}')))
                             for n in range(5)])
        self.assertEqual(sorted(code for code, _ in outputs), [0, 0, 0, 0, 2])
        self.assertIn('no free quota slot', next(o['error'] for code, o in outputs if code))
        self.assertEqual((self.used(), self.totals()), ((4, 4), (4, 4, 1)))

    def test_four_parents_wait_without_fifth_place(self):
        parents = [f'x{n}' for n in range(4)]
        for number, rid in enumerate(parents):
            self.open(qid=rid)
            if number == 3:
                self.denied('free slots available', 'save-continuation', 'cto', parent_run_id='run-x0',
                            saved_state='s', waiting_on='slot', **self.q(qid='x0'))
            self.external(rid, task=rid)
            self.confirm(rid)
        for rid in parents:
            self.cmd('save-continuation', 'cto', parent_run_id='run-' + rid, saved_state='s',
                     waiting_on='slot', **self.q(qid=rid))
        self.denied('no free quota slot', 'reserve', 'cto',
                    **self.reserve_args('c', qid='x0'))
        self.denied('no slot has opened up', 'resume-parent', 'cto', **self.q(qid='x0'))
        self.assertEqual(self.used(), (4, 4))
        self.finish('x0', 'completed')
        self.cmd('resume-parent', 'cto', **self.q(qid='x0'))
        self.external('again', task='x0')
        self.assertEqual(self.used(), (4, 4))

    def test_lowering_does_not_stop_runs(self):
        for n in range(3):
            self.external(f'x{n}')
        self.assertEqual(self.set_limit(2)['used'], 3)
        self.assertEqual(self.used(), (3, 2))
        for rid, places in (('x0', 2), ('x1', 1)):
            self.denied('no free quota slot', 'reserve', 'cto', **self.claim('new'))
            self.release(rid)
            self.assertEqual(self.used(), (places, 2))
        self.external('new')
        self.assertEqual(self.used(), (2, 2))
        self.set_limit(3)
        self.external('more')
        self.assertEqual(self.used(), (3, 3))

    def test_only_owner_changes_the_limit(self):
        for actor in ('cto', 'qa', 'architect'):
            self.denied(NO_RIGHTS + actor, 'set-limit', actor, limit=5, decision_ref='D')
        for limit in (0, -1):
            self.denied('expected a positive integer', 'set-limit', 'owner', limit=limit, decision_ref='D')
        self.set_limit(5, event='same')
        self.assertTrue(self.set_limit(5, event='same')['replayed'])
        self.assertEqual(self.used(), (0, 5))

    def test_init_again(self):
        self.denied('current quota limit is 4', 'init', 'cto', limit=2, decision_ref='D')
        self.cmd('init', 'cto', limit=4, decision_ref='D')
        self.set_limit(2)
        self.denied('current quota limit is 2', 'init', 'cto', limit=4, decision_ref='D')
        self.assertEqual(self.used(), (0, 2))

    def test_no_defaults(self):
        path = self.db.with_name('new.db')
        full = {'quota_id': 'q', 'actor': 'cto', 'event_id': 'i', 'limit': 4, 'decision_ref': 'D'}
        for name in ('limit', 'decision_ref'):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                consult.main(argv(path, 'init', {**full, name: None}))
        code, out = call(argv(path, 'init', {**full, 'limit': 0}))
        self.assertEqual((code, out['error']), (2, '--limit: expected a positive integer'))
        self.assertFalse(path.exists())


class Location(Case):


    def setUp(self):
        super().setUp()
        self.folder = self.db.parent

    def init(self, path):
        self.config.write_text(json.dumps({'quota-1': str(self.db), 'q': str(path)}))
        return call(argv(path, 'init', {
            'quota_id': 'q', 'actor': 'cto', 'event_id': 'i', 'limit': 2, 'decision_ref': 'D'}))

    def refused(self, reason, path):
        code, out = self.init(path)
        self.assertEqual(code, 2, out)
        self.assertIn(reason, out['error'])
        self.assertFalse(os.path.exists(path))

    def allowed(self, path):
        code, out = self.init(path)
        self.assertEqual(code, 0, out)

    def make(self, *parts):
        folder = self.folder.joinpath(*parts)
        folder.mkdir(parents=True, mode=0o700)
        return folder

    def test_path_and_mode_are_recorded(self):
        self.assertEqual(self.sql('SELECT db_path, db_mode FROM quota'),
                         [(os.path.realpath(self.db), '0o600')])

    def test_files_are_private_whatever_the_umask(self):
        path = self.make('new') / 'q.db'
        old = os.umask(0)
        try:
            self.allowed(path)
            # The second connection keeps -wal and -shm on disk.
            with contextlib.closing(sqlite3.connect(path)) as db:
                db.execute('BEGIN IMMEDIATE')
                modes = {p.name: p.stat().st_mode & 0o777 for p in path.parent.iterdir()}
            self.assertEqual(modes, dict.fromkeys(('q.db', 'q.db-wal', 'q.db-shm'), 0o600))
            self.assertEqual(os.umask(0), 0)  # The original umask is restored.
        finally:
            os.umask(old)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_relative_path_refused(self):
        old = os.getcwd()
        self.addCleanup(os.chdir, old)
        os.chdir(self.folder)
        for command, extra in (('status', {}), ('init', {'actor': 'cto', 'event_id': 'i',
                                                               'limit': 2, 'decision_ref': 'D'})):
            code, out = call(argv('consult.db', command, {'quota_id': 'quota-1', **extra}))
            self.assertEqual(code, 2)
            self.assertIn('expected an absolute path', out['error'])

    def test_copy_and_moved_file_refused(self):
        other = self.make('other') / 'consult.db'
        shutil.copyfile(self.db, other)
        other.chmod(0o600)
        real, self.db = self.db, other
        self.denied('database path differs', 'set-budget', 'cto', root_task='T1',
                    plan_version=2, decision_ref='D', line=self.lines)
        self.assertIn('database path differs', self.no('status'))
        self.assertIn('database path differs', self.no('init', 'cto', limit=2,
                                                               decision_ref='D'))
        self.db = real
        self.cmd('init', 'cto', limit=2, decision_ref='D')

    def test_foreign_writable_folder(self):
        folder = self.make('open')
        for mode in (0o770, 0o707, 0o722):
            folder.chmod(mode)
            self.refused('0700', folder / 'q.db')
        folder.chmod(0o755)
        with mock.patch.object(consult.os, 'getuid', return_value=os.getuid() + 1):
            self.refused('belongs to another user', folder / 'q.db')
        folder.chmod(0o700)
        self.allowed(folder / 'q.db')

    def test_existing_file_open_to_others(self):
        path = self.make('new') / 'q.db'
        path.touch()
        path.chmod(0o644)
        code, out = self.init(path)
        self.assertEqual((code, out['error']), (2, 'database file must have mode 0600'))
        path.chmod(0o600)
        self.allowed(path)

    def test_symlinks_refused(self):
        folder = self.make('real')
        target = self.folder / 'target.db'
        (folder / 'q.db').symlink_to(target)  # dangling symlink
        self.refused('symlink', folder / 'q.db')
        self.assertFalse(target.exists())
        (self.folder / 'link').symlink_to(folder)
        self.refused('symlink', self.folder / 'link' / 'new.db')
        self.allowed(folder / 'new.db')

    def test_project_folder_refused(self):
        for mark in ('.git', 'AGENTS.md', 'CLAUDE.md'):
            root = self.make('project' + mark)
            deep = self.make(root.name, 'a', 'b')
            (root / mark).touch()
            self.refused('inside project', deep / 'q.db')
            (root / mark).unlink()
            self.allowed(deep / 'q.db')
        code = Path(consult.__file__).resolve().parent
        if any((folder / 'AGENTS.md').exists() for folder in code.parents):  # Skip standalone review copies.
            self.refused('inside project', code / 'never.db')

    def test_cloud_folders_refused(self):
        for name in ('Mobile Documents', 'CloudStorage', 'Dropbox (Personal)', 'OneDrive - X',
                     'Google Drive'):
            self.refused('cloud storage directory', self.make(name, 'a') / 'q.db')
        self.refused('missing database directory', self.folder / 'missing' / 'q.db')


class Values(Case):


    def test_free_text_limit(self):
        self.open()
        long, fits = 'é' * 501, 'é' * 500
        self.denied('--blocker: more than 500', 'reserve', 'cto',
                    **self.reserve_args('r1', blocker=long))
        self.denied('--reason: more than 500', 'reserve', 'cto',
                    **self.reserve_args('r1', reason=long))
        self.reserve('r1', blocker=fits)
        self.denied('--evidence: more than 500', 'release', 'cto', reservation='r1', evidence=long)
        self.cmd('mark-unknown', 'cto', reservation='r1')
        close = {'reservation': 'r1', 'decision_ref': 'D', 'risk_note': fits, 'basis': fits}
        for name in ('risk_note', 'basis'):
            self.denied('more than 500', 'owner-close', 'owner', **{**close, name: long})
        self.denied('--saved-state: more than 500', 'save-continuation', 'cto', parent_run_id='r',
                    saved_state=long, waiting_on='w', **self.q())
        self.cmd('owner-close', 'owner', **close)
        self.expect('retry_pending', 'cto', 1, 0, 1)

    def test_paths_are_relative(self):
        self.open()
        self.reserve('r1')
        bad = ('/etc/passwd', '../x', 'a/../../x', 'a/..', '~/x', 'a\\..\\x', 'file:///x')
        for path in bad:
            self.denied('expected a relative path', 'answer', 'qa', reservation='r1', version=1,
                        path=path, fingerprint=SHA)
            self.denied('expected a relative path', 'open', 'architect', root_task='T1',
                        route='direct', question_path=path, **self.q(qid='Q2'))
        self.cmd('answer', 'qa', reservation='r1', version=1, path='a/..b/résumé.md',
                 fingerprint=SHA)
        self.expect('answer_at_cto', 'cto', 1, 1, 1)

    def test_fingerprint_is_sha256(self):
        self.open()
        self.reserve('r1')
        for value in ('sha', 'a' * 63, 'a' * 65, 'g' * 64, 'a' * 64 + '\n'):
            self.denied('expected a SHA-256 digest', 'answer', 'qa', reservation='r1', version=1, path='a',
                        fingerprint=value)
        self.expect('taken', 'qa', 1, 1, 1)
        self.answer('r1')


class Notices(Case):


    def test_notice_stays_in_status_until_acked(self):
        self.open()
        self.reserve('r1')
        self.release('r1')
        self.assertEqual(self.status()['notices'], [])
        self.cmd('late-info', 'cto', reservation='r1', found_start=True, evidence='e')
        notice, = self.status()['notices']
        self.assertIn('E3', notice['text'])
        self.assertEqual((notice['reservation_id'], notice['root_task_id']), ('r1', 'T1'))
        self.expect('sent_to_qa', 'qa', None, 1, 1)
        number = notice['notice_id']
        self.denied(NO_RIGHTS + 'cto', 'ack-notice', 'cto', notice=number)
        self.denied('unknown notice', 'ack-notice', 'owner', notice=number + 1)
        self.cmd('ack-notice', 'owner', event='ack', notice=number)
        self.assertEqual(self.status()['notices'], [])
        self.assertTrue(self.cmd('ack-notice', 'owner', event='ack', notice=number)['replayed'])
        self.denied('already acknowledged', 'ack-notice', 'owner', notice=number)
        self.assertEqual(self.sql('SELECT acked_by FROM notice'), [('owner',)])
        self.expect('sent_to_qa', 'qa', None, 1, 1)

    def test_replay_and_budget_exception(self):
        self.add_task('F', 'false', [line('consult', 'consult', 0)])
        self.open('F')
        args = self.reserve_args('f', task='F', reason='planned budget exhausted')
        for _ in range(2):
            self.cmd('reserve', 'cto', event='same', **args)
        notice, = self.status()['notices']
        self.assertIn('exception', notice['text'])
        self.expect('taken', 'qa', 1, 1, 1, task='F')


class Members(Case):


    def test_unknown_names_refused(self):
        for actor in ('QA', 'owner ', 'mallory'):
            with self.subTest(actor):
                self.denied('is not on the team', 'open', actor, root_task='T1', route='via_cto',
                            question_path='q', **self.q())
        self.open()
        self.expect('sent_to_qa', 'qa', None, 0, 0)

    def test_only_task_participants(self):
        self.no('add-task', 'cto', project='P', root_task='S', plan_version=1, involved='true',
                participant=['mallory'])
        self.add_task('S', participant=['architect', 'qa'])
        asks = {'root_task': 'S', 'route': 'direct', 'question_path': 'q', **self.q('S')}
        self.denied('security is not a task participant', 'open', 'security', **asks)
        self.cmd('open', 'architect', **asks)
        self.cmd('set-budget', 'owner', root_task='S', plan_version=2, decision_ref='D',
                 line=self.lines, participant=['security', 'qa'])
        claim = self.reserve_args('s', task='S', plan_version=2)
        self.denied('architect is not a task participant', 'reserve', 'architect', **claim)
        self.expect('sent_to_qa', 'qa', None, 0, 0, task='S')
        # The owner and CTO are always on the list.
        self.cmd('cancel', 'cto', basis='x', **self.q('S'))
        self.expect('cancelled', None, None, 0, 0, task='S')
        self.cmd('open', 'security', **{**asks, 'version': 2})


class Small(Case):


    def test_vi11_replay_after_end_session(self):
        self.open()
        self.cmd('take', 'qa', reservation='s', **self.q())
        check = {'interval': 5, 'now': '2030-01-01T00:00:00Z', **self.q()}
        first = self.cmd('set-check', 'qa', event='dup', **check)
        self.cmd('end-session', 'qa', reservation='s', outcome='failure', evidence='e')
        again = self.cmd('set-check', 'qa', event='dup', **check)
        self.assertEqual((again['replayed'], again['check_at']), (True, first['check_at']))
        self.denied(NO_RIGHTS + 'qa', 'set-check', 'qa', event='new', **check)
        self.denied(NO_RIGHTS + 'qa', 'set-check', 'qa', event='dup', **{**check, 'interval': 6})
        self.denied(NO_RIGHTS + 'architect', 'set-check', 'architect', event='dup', **check)
        self.expect('retry_pending', 'cto', 1, 0, 0)

    def test_deep_json_is_refused(self):
        deep = '[' * 499
        original = json.loads
        def parse(value):
            if value == deep:
                raise RecursionError
            return original(value)
        with mock.patch.object(consult.json, 'loads', side_effect=parse):
            code, out = call_raw(argv(self.db, 'set-budget', self.args('cto', None, {
                'root_task': 'T1', 'plan_version': 2, 'decision_ref': 'D', 'line': [deep]})))
        self.assertEqual(code, 2)
        self.assertIn('budget line', out)
        self.no('set-budget', 'cto', root_task='T1', plan_version=2, decision_ref='D', line=[deep])

    @unittest.skipIf(os.getuid() == 0, 'root can read everything')
    def test_no_access_is_json_with_code_3(self):
        folder = self.db.parent
        folder.chmod(0)
        self.addCleanup(folder.chmod, 0o700)
        done = subprocess.run(
            [sys.executable, '-B', consult.__file__,
             *argv(self.db, 'status', {'quota_id': 'quota-1'})],
            capture_output=True, text=True, timeout=30, cwd='/')
        self.assertEqual((done.returncode, done.stderr), (3, ''))
        self.assertIn('event_id', json.loads(done.stdout)['retry'])

    def test_busy_base_then_same_event(self):
        self.open()
        args = argv(self.db, 'reserve', self.args('cto', 'busy', self.reserve_args('r1')))
        real = consult.sqlite3.connect

        def impatient(*a, **k):
            return real(*a, **{**k, 'timeout': 0.05})

        with contextlib.closing(sqlite3.connect(self.db, isolation_level=None)) as db:
            db.execute('BEGIN IMMEDIATE')
            with mock.patch.object(consult.sqlite3, 'connect', impatient):
                code, out = call(args)
            self.assertEqual(code, 3, out)
            self.assertIn('same event_id', out['retry'])
            db.execute('ROLLBACK')
        self.expect('sent_to_qa', 'qa', None, 0, 0)
        code, out = call(args)
        self.assertEqual((code, out['replayed'], out['call_allowed']), (0, False, True))
        code, out = call(args)  # The response was lost. A replay cannot trigger another call.
        self.assertEqual((code, out['replayed'], out['call_allowed']), (0, True, False))
        self.expect('taken', 'qa', 1, 1, 1)


if __name__ == '__main__':
    unittest.main()
