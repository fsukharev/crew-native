"""Синтетические проверки локального журнала."""
import contextlib
import io
import json
import multiprocessing
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import consult  # noqa: E402

SHA = 'a' * 64
RUN = {'avatar': 'qa', 'harness': 'Codex', 'model': 'sol', 'effort': 'medium'}


def line(line_id, purpose, count, kind='planned'):
    return json.dumps({'id': line_id, 'kind': kind, 'purpose': purpose, 'count': count, **RUN})


def argv(db, command, args):
    result = [command, '--db', str(db)]
    for name, value in args.items():
        flag = '--' + name.replace('_', '-')
        if value is True:
            result.append(flag)
        elif isinstance(value, list):
            for item in value:
                result += [flag, str(item)]
        elif value is not None and value is not False:
            result += [flag, str(value)]
    return result


def call(arguments):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = consult.main(arguments)
    return code, json.loads(out.getvalue())


def racer(arguments, gate, results):
    gate.wait(30)
    results.put(call(arguments))


class Base(unittest.TestCase):
    involved = 'true'
    limit = 2  # предел всегда задан явно
    lines = [line('consult', 'consult', 5), line('retry', 'retry', 5, 'reserve')]

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / 'consult.db'
        home = mock.patch.dict(os.environ, HOME=folder.name)
        home.start()
        self.addCleanup(home.stop)
        self.config = Path(folder.name) / '.config/crew/consult.json'
        self.config.parent.mkdir(mode=0o700, parents=True)
        self.config.write_text(json.dumps({'quota-1': str(self.db)}))
        self.config.chmod(0o600)
        self.n = 0
        self.cmd('init', 'cto', limit=self.limit, decision_ref='D-limit')
        self.add_task('T1')

    # --- вызовы ---

    def args(self, actor, event, args):
        args.setdefault('quota_id', 'quota-1')
        if actor:
            self.n += 1
            args.update(actor=actor, event_id=event or f'e{self.n}')
        return args

    def cmd(self, command, actor=None, ok=True, event=None, **args):
        code, out = call(argv(self.db, command, self.args(actor, event, args)))
        self.assertEqual(code, 0 if ok else 2, f'{command}: {out}')
        return out

    def no(self, command, actor=None, **args):
        return self.cmd(command, actor, ok=False, **args)['error']

    def race(self, requests):
        context = multiprocessing.get_context('spawn')
        gate, results = context.Event(), context.Queue()
        processes = [context.Process(target=racer, args=(argv(self.db, c, a), gate, results))
                     for c, a in requests]
        for process in processes:
            process.start()
        gate.set()
        outputs = [results.get(timeout=60) for _ in processes]
        for process in processes:
            process.join(60)
        return outputs

    def add_task(self, task, involved=None, lines=None, **args):
        self.cmd('add-task', 'cto', project='P', root_task=task, plan_version=1,
                 involved=involved or self.involved,
                 line=self.lines if lines is None else lines, **args)

    def q(self, task='T1', qid='Q', version=1):
        return {'project': 'P', 'task': task, 'question': qid, 'version': version}

    def open(self, task='T1', qid='Q', version=1, route='via_cto', forward=True, actor='architect',
             **args):
        self.cmd('open', actor, **self.q(task, qid, version), root_task=task, route=route,
                 question_path=f'q/{qid}.md', **args)
        if route == 'via_cto' and forward:
            self.cmd('forward', 'cto', **self.q(task, qid, version))

    def reserve_args(self, rid, task='T1', qid='Q', version=1, **extra):
        return {**self.q(task, qid, version), 'reservation': rid, 'plan_version': 1,
                'blocker': 'ждём ответ', **RUN, **extra}

    def reserve(self, rid, actor='cto', ok=True, **args):
        return self.cmd('reserve', actor, ok, **self.reserve_args(rid, **args))

    def confirm(self, rid, run_id=None, actor='cto', **args):
        return self.cmd('confirm', actor, reservation=rid, run_id=run_id or f'run-{rid}',
                        harness='Codex', **args)

    def finish(self, rid, outcome='technical_failure', actor='cto', ok=True, **args):
        args.setdefault('children_confirmed', True)
        return self.cmd('finish', actor, ok, reservation=rid, outcome=outcome, evidence='ev',
                        **args)

    def fail_run(self, rid, **args):  # не fail: через него падают проверки unittest
        self.reserve(rid, **args)
        self.confirm(rid)
        self.finish(rid)

    def to_unknown(self, rid, **args):
        self.reserve(rid, **args)
        self.cmd('mark-unknown', 'cto', reservation=rid)

    def release(self, rid):
        return self.cmd('release', 'cto', reservation=rid, evidence='вызова и отложенного нет')

    def owner_close(self, rid, **kwargs):
        return self.cmd('owner-close', 'owner', reservation=rid, decision_ref='D-close',
                        risk_note='возможна двойная работа', basis='нет итога среды', **kwargs)

    def answer(self, rid, version=1, **args):
        return self.cmd('answer', 'qa', reservation=rid, version=version, path=f'a/{rid}.md',
                        fingerprint=SHA, **args)

    def decide(self, task='T1', qid='Q', version=1, **args):
        return self.cmd('decide', 'architect', basis='проверено', **self.q(task, qid, version), **args)

    def grant(self, number, permission='perm', version=1, **args):
        return self.cmd('grant-retry', 'owner', permission=permission, attempt=number,
                        decision_ref='D-retry', **self.q(version=version), **args)

    def confirm_end(self, rid, **args):
        return self.cmd('confirm-end', 'cto', reservation=rid, evidence='конец',
                        children_confirmed=True, **args)

    def status(self, **args):
        return self.cmd('status', **args)

    def sql(self, query, *params):
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            return db.execute(query, params).fetchall()

    def events(self):
        return self.sql('SELECT COUNT(*) FROM event')[0][0]

    def question(self, task='T1', qid='Q', version=1):
        return next(q for q in self.status()['questions'] if
                    (q['task_id'], q['question_id'], q['version']) == (task, qid, version))

    def expect(self, state, holder, attempt, places, spent, **key):
        q, s = self.question(**key), self.status()
        self.assertEqual((q['state'], q['holder'], q['attempt'], s['places']['used'], s['spent']),
                         (state, holder, attempt, places, spent))


class Acceptance(Base):
    def test_01_race_for_last_place(self):
        self.open()
        outputs = self.race([('reserve', self.args('cto', None, self.reserve_args(rid)))
                             for rid in ('r1', 'r2')])
        self.assertEqual(sorted(code for code, _ in outputs), [0, 2])
        self.expect('taken', 'qa', 1, 1, 1)
        # и гонка двух разных вопросов за последнее место квоты
        for task in ('T2', 'T3'):
            self.add_task(task)
            self.open(task)
        outputs = self.race([('reserve', self.args('cto', None, self.reserve_args(t, task=t)))
                             for t in ('T2', 'T3')])
        self.assertEqual(sorted(code for code, _ in outputs), [0, 2])
        self.assertEqual(self.status()['places']['used'], 2)
        self.assertEqual(self.status()['spent'], 2)

    def test_02_three_claims_quota_two(self):
        for task in ('A', 'B', 'C'):
            self.add_task(task)
            self.open(task)
        outputs = self.race([('reserve', self.args('cto', None, self.reserve_args(t, task=t)))
                             for t in ('A', 'B', 'C')])
        self.assertEqual(sorted(code for code, _ in outputs), [0, 0, 2])
        self.assertEqual((self.status()['places']['used'], self.status()['spent']), (2, 2))
        states = sorted(self.question(task=t)['state'] for t in 'ABC')
        self.assertEqual(states, ['sent_to_qa', 'taken', 'taken'])

    def test_03_last_planned_then_single_exception(self):
        self.add_task('E', 'false', [line('consult', 'consult', 1)])
        for qid in ('Q17', 'Q18', 'Q19'):
            self.open('E', qid)

        def claim(qid, **extra):
            return 'reserve', self.args('cto', None,
                                        self.reserve_args(qid, task='E', qid=qid, **extra))

        outputs = self.race([claim('Q17'), claim('Q18')])
        self.assertEqual(sorted(code for code, _ in outputs), [0, 2])
        winner = next(q for q in ('Q17', 'Q18') if self.question('E', q)['state'] == 'taken')
        self.confirm(winner)
        self.finish(winner, 'completed')
        rest = [q for q in ('Q17', 'Q18', 'Q19') if q != winner]
        outputs = self.race([claim(q, reason='план исчерпан') for q in rest])
        self.assertEqual(sorted(code for code, _ in outputs), [0, 2])
        self.assertEqual((self.status()['places']['used'], self.status()['spent']), (1, 2))
        loser = next(q for q in rest if self.question('E', q)['state'] == 'sent_to_qa')
        error = self.no('reserve', 'cto', **self.reserve_args('again', task='E', qid=loser,
                                                              reason='ещё'))
        self.assertIn('исключение уже использовано', error)
        self.expect('sent_to_qa', 'qa', None, 1, 2, task='E', qid=loser)

    def test_04_n01_retry_has_no_own_line(self):
        self.add_task('N', 'false', [line('consult', 'consult', 1),
                                     line('review', 'review', 1, 'reserve')])
        self.open('N')
        self.fail_run('r1', task='N')
        self.reserve('r2', ok=False, task='N', decision_ref='D', reason='нужен повтор')
        self.expect('retry_pending', 'cto', 1, 0, 1, task='N')
        self.assertEqual(self.status()['grants'], [])

    def test_05_exhausted_budget_free_place(self):
        empty = [line('consult', 'consult', 0)]
        for task, involved in (('Y', 'true'), ('F', 'false'), ('U', 'unknown')):
            self.add_task(task, involved, empty)
            self.open(task)
        self.reserve('y', ok=False, task='Y', reason='x')
        self.expect('sent_to_qa', 'qa', None, 0, 0, task='Y')
        self.reserve('f', task='F', reason='x')
        self.expect('taken', 'qa', 1, 1, 1, task='F')
        self.reserve('u', ok=False, task='U', reason='x')
        self.expect('sent_to_qa', 'qa', None, 1, 1, task='U')
        self.cmd('set-budget', 'owner', root_task='Y', plan_version=2, decision_ref='D-yes',
                 line=[line('consult', 'consult', 1)])
        self.reserve('y2', task='Y', plan_version=2)
        self.expect('taken', 'qa', 1, 2, 2, task='Y')

    def test_06_q2_two_unknown(self):
        self.add_task('T2')
        self.add_task('T3')
        for task, rid in (('T1', 'r1'), ('T2', 'r2')):
            self.open(task)
            self.to_unknown(rid, task=task)
        self.open('T3')
        self.reserve('r3', ok=False, task='T3')
        for free, rid, task in ((1, 'r1', 'T1'), (2, 'r2', 'T2')):
            self.owner_close(rid)
            self.assertEqual(2 - self.status()['places']['used'], free)
            self.expect('retry_pending', 'cto', 1, 2 - free, 2, task=task)
        self.assertEqual(self.status()['spent'], 2)
        self.assertIn('разрешение владельца', self.reserve('r4', ok=False)['error'])
        self.reserve('r4', ok=False, decision_ref='ссылка CTO')

    def test_07a_direct_open_session(self):
        self.open(route='direct')
        self.expect('sent_to_qa', 'qa', None, 0, 0)
        self.cmd('take', 'qa', reservation='s1', **self.q())
        self.expect('taken', 'qa', 1, 0, 0)
        self.answer('s1')
        self.expect('sent_to_architect', 'architect', 1, 0, 0)
        self.decide()
        self.expect('checked', 'architect', 1, 0, 0)

    def test_07b_direct_run(self):
        self.open(route='direct')
        self.reserve('r1', actor='architect')
        self.expect('taken', 'qa', 1, 1, 1)
        self.confirm('r1', actor='architect')
        self.answer('r1')
        self.finish('r1', 'completed', actor='architect')
        self.expect('sent_to_architect', 'architect', 1, 0, 1)
        self.decide()
        self.expect('checked', 'architect', 1, 0, 1)
        self.no('decide', 'architect', basis='второй раз', **self.q())

    def test_08_via_cto_six_states(self):
        self.open(forward=False)
        self.expect('question_at_cto', 'cto', None, 0, 0)
        self.no('take', 'qa', reservation='s', **self.q())
        self.no('reserve', 'cto', **self.reserve_args('early'))
        self.cmd('forward', 'cto', **self.q())
        self.expect('sent_to_qa', 'qa', None, 0, 0)
        self.reserve('r1')
        self.expect('taken', 'qa', 1, 1, 1)
        self.confirm('r1')
        self.answer('r1')
        self.expect('answer_at_cto', 'cto', 1, 1, 1)
        self.cmd('forward', 'cto', **self.q())
        self.expect('sent_to_architect', 'architect', 1, 1, 1)
        self.finish('r1', 'completed')
        self.decide()
        self.expect('checked', 'architect', 1, 0, 1)

    def crash(self, command, actor, **args):
        """Остановка до фиксации: изменения сделаны, событие записать не успели."""
        real = consult.Ctx.insert

        def insert(ctx, table, **values):
            if table == 'event':
                raise KeyboardInterrupt
            real(ctx, table, **values)

        before = self.status()['questions'], self.status()['spent'], self.events()
        with mock.patch.object(consult.Ctx, 'insert', insert), self.assertRaises(KeyboardInterrupt):
            self.cmd(command, actor, **args)
        self.assertEqual((self.status()['questions'], self.status()['spent'], self.events()),
                         before)

    def test_09_cto_stops_before_and_after_each_transfer(self):
        self.open(forward=False)
        self.crash('forward', 'cto', **self.q())
        self.expect('question_at_cto', 'cto', None, 0, 0)
        self.cmd('forward', 'cto', **self.q())
        self.expect('sent_to_qa', 'qa', None, 0, 0)
        self.reserve('r1')
        self.confirm('r1')
        self.answer('r1')
        self.crash('forward', 'cto', **self.q())
        self.expect('answer_at_cto', 'cto', 1, 1, 1)
        self.reserve('r2', ok=False, decision_ref='D')
        self.cmd('forward', 'cto', **self.q())
        self.expect('sent_to_architect', 'architect', 1, 1, 1)
        self.reserve('r2', ok=False, decision_ref='D')

    def test_10_lost_signal(self):
        self.open()
        self.reserve('r1')
        before = self.status(now='2030-01-01T00:00:00Z')
        # сигнала не было: другой участник читает файл и не может вызвать QA второй раз
        self.reserve('r2', ok=False, decision_ref='D')
        self.no('take', 'qa', reservation='s', **self.q())
        self.assertEqual(self.status(now='2030-01-01T00:00:00Z'), before)
        self.expect('taken', 'qa', 1, 1, 1)

    def test_11_duplicate_event(self):
        self.open()
        args = self.reserve_args('r1')
        first = self.cmd('reserve', 'cto', event='dup', **args)
        second = self.cmd('reserve', 'cto', event='dup', **args)
        self.assertEqual((first['replayed'], first['call_allowed']), (False, True))
        self.assertEqual((second['replayed'], second['call_allowed']), (True, False))
        self.assertEqual(second['attempt'], first['attempt'])
        self.no('reserve', 'cto', event='dup', **self.reserve_args('r2'))
        self.expect('taken', 'qa', 1, 1, 1)

    def test_11b_duplicate_on_every_transition(self):
        steps = [
            ('open', 'architect', {**self.q(), 'root_task': 'T1', 'route': 'via_cto',
                                'question_path': 'q'}),
            ('forward', 'cto', self.q()),
            ('reserve', 'cto', self.reserve_args('r1')),
            ('confirm', 'cto', {'reservation': 'r1', 'run_id': 'run', 'harness': 'Codex'}),
            ('answer', 'qa', {'reservation': 'r1', 'version': 1, 'path': 'a', 'fingerprint': SHA}),
            ('forward', 'cto', self.q()),
            ('finish', 'cto', {'reservation': 'r1', 'outcome': 'completed', 'evidence': 'e',
                               'children_confirmed': True}),
            ('decide', 'architect', {**self.q(), 'basis': 'b'})]
        for number, (command, actor, args) in enumerate(steps):
            with self.subTest(command):
                first = self.cmd(command, actor, event=f'd{number}', **args)
                before = self.status(now='2030-01-01T00:00:00Z'), self.events()
                again = self.cmd(command, actor, event=f'd{number}', **args)
                self.assertEqual((first.pop('replayed'), again.pop('replayed')), (False, True))
                self.assertFalse(again.get('call_allowed', False))
                first.pop('call_allowed', None), again.pop('call_allowed', None)
                self.assertEqual(again, first)
                self.assertEqual((self.status(now='2030-01-01T00:00:00Z'), self.events()), before)
        self.expect('checked', 'architect', 1, 0, 1)
        self.assertEqual(self.sql('SELECT COUNT(*) FROM decision'), [(1,)])

    def test_12_stop_after_reserve_and_before_run_id(self):
        self.open()
        self.reserve('r1')
        self.assertEqual(self.status()['places']['by_state'], {'reserved': 1})
        self.reserve('r2', ok=False, decision_ref='D')
        self.confirm('r1')
        self.reserve('r2', ok=False, decision_ref='D')
        self.assertEqual(self.status()['places']['by_state'], {'started': 1})
        self.cmd('mark-unknown', 'cto', reservation='r1')
        self.assertEqual(self.status()['places']['by_state'], {'unknown': 1})
        self.expect('taken', 'qa', 1, 1, 1)

    def test_13_failure_then_one_retry(self):
        self.open()
        self.fail_run('r1')
        self.expect('retry_pending', 'cto', 1, 0, 1)
        self.assertEqual(self.question()['retry_basis'], 'technical_failure')
        self.reserve('r2', ok=False)  # без решения ответственного
        self.fail_run('r2', decision_ref='D-retry')
        self.expect('retry_pending', 'cto', 2, 0, 2)
        self.reserve('r3', ok=False, decision_ref='D')
        self.expect('retry_pending', 'cto', 2, 0, 2)
        self.grant(3)
        self.reserve('r3', permission='perm')
        self.expect('taken', 'qa', 3, 1, 3)

    def test_14_release(self):
        self.open()
        self.reserve('r1')
        self.release('r1')
        self.expect('sent_to_qa', 'qa', None, 0, 0)
        self.fail_run('r2')
        self.reserve('r3', decision_ref='D')
        self.release('r3')
        self.expect('retry_pending', 'cto', 2, 0, 1)

    def test_15_cancel_and_answer_both_orders(self):
        for task, order in (('T1', ('answer', 'cancel')), ('T2', ('cancel', 'answer'))):
            if task != 'T1':
                self.add_task(task)
            self.open(task)
            self.reserve(task, task=task)
            for step in order:
                if step == 'answer':
                    self.answer(task)
                else:
                    self.cmd('cancel', 'cto', basis='отмена', **self.q(task))
            q = self.question(task=task)
            self.assertEqual((q['state'], q['holder'], q['next_recipient']),
                             ('cancelled', None, None))
            self.assertEqual([(a['attempt'], a['applied']) for a in q['answers']], [(1, 0)])
            self.no('decide', 'architect', basis='x', **self.q(task))
        self.assertEqual((self.status()['places']['used'], self.status()['spent']), (2, 2))
        self.assertEqual(self.sql('SELECT COUNT(*) FROM decision'), [(0,)])

    def test_15b_cancel_and_answer_race(self):
        self.open()
        self.reserve('r1')
        outputs = self.race([
            ('answer', self.args('qa', None, {'reservation': 'r1', 'version': 1, 'path': 'a',
                                               'fingerprint': SHA})),
            ('cancel', self.args('cto', None, {**self.q(), 'basis': 'отмена'}))])
        self.assertEqual([code for code, _ in outputs], [0, 0])
        self.expect('cancelled', None, 1, 1, 1)
        answer, = self.question()['answers']
        self.assertEqual((answer['attempt'], answer['applied']), (1, 0))
        self.no('decide', 'architect', basis='x', **self.q())

    def test_16_two_waiting_parents_partial(self):

        for task in ('P1', 'P2', 'C1', 'C2'):
            self.add_task(task)
        for task in ('P1', 'P2'):
            self.open(task)
            self.reserve(task, task=task)
            self.confirm(task)
        for task, parent in (('C1', 'P1'), ('C2', 'P2')):
            self.open(task)
            self.cmd('save-continuation', 'cto', parent_run_id=f'run-{parent}',
                     saved_state='tasks/point.md', waiting_on='место', **self.q(task))
        self.assertEqual((self.status()['places']['used'], self.status()['spent']), (2, 2))
        self.reserve('c1', ok=False, task='C1', parent_run_id='run-P1')
        for parent in ('P1', 'P2'):
            self.finish(parent, 'completed')
        self.reserve('c1', task='C1', parent_run_id='run-P1')
        self.reserve('c2', task='C2', parent_run_id='run-P2')
        self.assertEqual((self.status()['places']['used'], self.status()['spent']), (2, 4))
        for task in ('C1', 'C2'):
            self.assertEqual(len(self.question(task=task)['continuations']), 1)

    def test_17_owner_close_three_cases(self):
        self.add_task('T2')
        self.add_task('T3')
        self.open('T1')
        self.to_unknown('r1')
        self.no('owner-close', 'cto', reservation='r1', decision_ref='D', risk_note='r', basis='b')
        self.owner_close('r1')
        self.expect('retry_pending', 'cto', 1, 0, 1)
        self.assertEqual(self.question()['retry_basis'], 'owner_closed_unknown')
        self.open('T2')
        self.to_unknown('r2', task='T2')
        self.answer('r2')
        self.owner_close('r2')
        self.expect('answer_at_cto', 'cto', 1, 0, 2, task='T2')
        self.open('T3')
        self.to_unknown('r3', task='T3')
        self.cmd('cancel', 'cto', basis='x', **self.q('T3'))
        self.owner_close('r3')
        self.expect('cancelled', None, 1, 0, 3, task='T3')

    def test_18_n14_late_information(self):
        self.open()
        self.to_unknown('r1')
        self.owner_close('r1')
        self.cmd('late-info', 'cto', reservation='r1', run_id='late-run', evidence='среда')
        self.assertEqual(self.sql('SELECT run_id FROM attempt'), [('late-run',)])
        self.expect('retry_pending', 'cto', 1, 0, 1)
        self.cmd('late-info', 'cto', reservation='r1', not_called=True, evidence='среда')
        self.expect('retry_pending', 'cto', 1, 0, 1)
        self.cmd('late-info', 'cto', reservation='r1', alive=True, evidence='среда')
        self.expect('retry_pending', 'cto', 1, 1, 1)

    def test_19_v01_late_answer(self):
        for route, target, holder in (('via_cto', 'answer_at_cto', 'cto'),
                                      ('direct', 'sent_to_architect', 'architect')):
            with self.subTest(route):
                task = route
                self.add_task(task)
                self.open(task, route=route)
                boss = 'cto' if route == 'via_cto' else 'architect'
                self.reserve(task, task=task, actor=boss)
                self.confirm(task, actor=boss)
                self.finish(task, actor=boss)
                spent = self.status()['spent']
                self.assertTrue(self.answer(task)['late'])
                self.expect('retry_pending', boss, 1, 0, spent, task=task)
                self.reserve(task + '2', ok=False, task=task, actor=boss, decision_ref='D')
                self.cmd('route-late-answer', boss, attempt=1, **self.q(task))
                self.expect(target, holder, 1, 0, spent, task=task)
                self.assertEqual(self.question(task=task)['answers'][0]['applied'], 0)
                if route == 'via_cto':
                    self.crash('forward', 'cto', **self.q(task))
                    self.expect('answer_at_cto', 'cto', 1, 0, spent, task=task)
                    self.cmd('forward', 'cto', **self.q(task))
                self.decide(task)
                self.assertEqual(self.question(task=task)['answers'][0]['applied'], 1)

    def test_19b_late_answer_after_retry_reserved(self):
        self.open()
        self.fail_run('r1')
        self.reserve('r2', decision_ref='D')
        self.assertTrue(self.answer('r1')['late'])
        self.expect('taken', 'qa', 2, 1, 2)
        self.confirm('r2')
        self.finish('r2')
        self.expect('retry_pending', 'cto', 2, 0, 2)
        self.grant(3)
        self.reserve('r3', ok=False, permission='perm')
        self.cmd('route-late-answer', 'cto', attempt=1, **self.q())
        self.expect('answer_at_cto', 'cto', 1, 0, 2)

    def check_at(self, **args):
        return self.cmd('set-check', 'cto', **self.q(), **args)['check_at']

    def test_20_n15_due_passed(self):
        self.open(due_at='2030-01-01T12:00:00+00:00', now='2030-01-01T11:00:00Z')
        self.assertEqual(self.question()['check_at'], '2030-01-01T11:10:00+00:00')
        self.assertEqual(self.check_at(now='2030-01-01T11:55:00Z'), '2030-01-01T12:00:00+00:00')
        self.assertEqual(self.check_at(now='2030-01-01T13:00:00Z'), '2030-01-01T13:00:00+00:00')
        self.assertEqual(self.check_at(now='2030-01-01T13:00:00Z'), '2030-01-01T13:10:00+00:00')
        self.expect('sent_to_qa', 'qa', None, 0, 0)

    def test_21_n06_cancelled_and_closed_unanswered(self):
        self.add_task('T2')
        self.open()
        self.reserve('r1')
        self.confirm('r1')
        self.cmd('cancel', 'cto', basis='x', **self.q())
        self.expect('cancelled', None, 1, 1, 1)
        self.open('T2')
        self.fail_run('r2', task='T2')
        self.cmd('close-unanswered', 'cto', basis='хватит', **self.q('T2'))
        self.expect('closed_unanswered', None, 1, 1, 2, task='T2')

    def test_22_empty_or_foreign_base(self):
        missing = self.db.with_name('none.db')
        for path in (missing, self.db.with_name('empty.db')):
            if path != missing:
                path.touch()
            code, out = call(argv(path, 'status', {'quota_id': 'quota-1'}))
            self.assertEqual(code, 2, out)
        self.assertFalse(missing.exists())
        self.assertEqual(self.db.with_name('empty.db').stat().st_size, 0)
        self.assertIn('quota_id', self.no('status', quota_id='other'))
        self.no('init', 'cto', quota_id='other', limit=2, decision_ref='D-limit')
        foreign = self.db.with_name('foreign.db')
        with contextlib.closing(sqlite3.connect(foreign)) as db:
            db.execute('CREATE TABLE x (y)')
        code, _ = call(argv(foreign, 'init', {
            'quota_id': 'q', 'actor': 'cto', 'event_id': 'i', 'limit': 2, 'decision_ref': 'D'}))
        self.assertEqual(code, 2)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            consult.main(['status', '--quota-id', 'quota-1'])  # без --db

    def test_23_restart(self):
        self.open()
        self.reserve('r1')
        arguments = argv(self.db, 'status', {'quota_id': 'quota-1', 'now': '2030-01-01T00:00:00Z'})
        here = call(arguments)[1]
        script = str(Path(consult.__file__))
        fresh = subprocess.run([sys.executable, '-B', script, *arguments],
                               capture_output=True, text=True, timeout=30)
        self.assertEqual(json.loads(fresh.stdout), here)
        self.expect('taken', 'qa', 1, 1, 1)

    def test_25_refuse_three_transitions(self):
        for task, route in (('T1', 'via_cto'), ('T2', 'direct'), ('T3', 'via_cto')):
            if task != 'T1':
                self.add_task(task)
            self.open(task, route=route, forward=task != 'T1')
        self.cmd('refuse', 'cto', basis='вне границ', **self.q('T1'))
        self.expect('sent_to_architect', 'architect', None, 0, 0, task='T1')
        for task, state, holder in (('T2', 'sent_to_architect', 'architect'),
                                    ('T3', 'answer_at_cto', 'cto')):
            self.cmd('take', 'qa', reservation=task, **self.q(task))
            self.cmd('refuse', 'qa', basis='нет данных', reservation=task, **self.q(task))
            self.expect(state, holder, 1, 0, 0, task=task)
        self.cmd('forward', 'cto', **self.q('T3'))
        self.decide('T3')

    def test_26_authority_and_version_before_result(self):
        self.open()
        self.cmd('reserve', 'cto', event='x', **self.reserve_args('r1'))
        count = self.events()
        self.no('reserve', 'cto', event='x', **self.reserve_args('r9'))   # подмена данных
        self.no('reserve', 'qa', event='x', **self.reserve_args('r1'))   # чужая роль
        self.no('confirm', 'architect', reservation='r1', run_id='z', harness='Codex')
        self.no('answer', 'architect', reservation='r1', version=1, path='p', fingerprint=SHA)
        self.no('answer', 'qa', reservation='r1', version=2, path='p', fingerprint=SHA)
        self.no('forward', 'cto', **self.q(version=2))
        self.no('decide', 'architect', basis='x', **self.q())  # не его ход
        self.assertEqual(self.events(), count)
        self.expect('taken', 'qa', 1, 1, 1)
        # действительно старая версия: закрыта, рядом активна новая
        self.cmd('cancel', 'cto', basis='новая редакция', **self.q())
        self.open(version=2)
        count = self.events()
        self.no('reserve', 'cto', **self.reserve_args('old'))
        self.no('take', 'qa', reservation='old', **self.q())
        self.no('forward', 'cto', **self.q())
        self.no('cancel', 'cto', basis='x', **self.q())
        self.assertEqual(self.events(), count)
        self.expect('sent_to_qa', 'qa', None, 1, 1, version=2)

    def test_27_taken_by_live_session(self):
        self.open()
        self.cmd('take', 'qa', reservation='s1', **self.q())
        self.reserve('r1', ok=False)
        self.expect('taken', 'qa', 1, 0, 0)

    def test_28_over_quota(self):
        for task in ('A', 'B', 'C', 'D'):
            self.add_task(task, over_quota=[f'over-{task}=1'], decision_ref='D-over')
            self.open(task)
        self.reserve('a', task='A')
        self.reserve('b', task='B')
        self.reserve('c', ok=False, task='C')
        self.reserve('c', ok=False, task='C', over_quota='over-D')  # чужой грант
        self.reserve('c', task='C', over_quota='over-C')
        self.expect('taken', 'qa', 1, 3, 3, task='C')
        self.open('C', 'Q2')
        self.reserve('c2', ok=False, task='C', qid='Q2', over_quota='over-C')
        self.assertEqual([g['used'] for g in self.status()['grants']], [0, 0, 1, 0])

    def test_29_rollback_and_uniqueness(self):
        for task in ('A', 'B'):
            self.add_task(task)
            self.open(task)
            self.reserve(task, task=task)
        self.add_task('E', 'false', [line('consult', 'consult', 0)])
        self.open('E')
        before = self.status(now='2030-01-01T00:00:00Z'), self.events()
        self.reserve('e', ok=False, task='E', reason='x')  # квота: исключение тоже откатывается
        self.assertEqual((self.status(now='2030-01-01T00:00:00Z'), self.events()), before)
        self.confirm('A', 'same')
        self.no('confirm', 'cto', reservation='B', run_id='same', harness='Codex')
        self.assertEqual(self.status()['places']['by_state'], {'reserved': 1, 'started': 1})

    def test_30_s02_from_unknown(self):
        for task in ('T2', 'T3'):
            self.add_task(task)
        self.open('T1')
        self.to_unknown('r1')
        self.confirm('r1')
        self.assertEqual(self.status()['places']['by_state'], {'started': 1})
        self.open('T2')
        self.reserve('child', task='T2', parent_run_id='run-r1')
        self.finish('r1', ok=False)
        self.finish('r1', ok=False, children_confirmed=False)
        self.assertEqual(self.status()['places']['used'], 2)
        self.release('child')
        self.cmd('mark-unknown', 'cto', reservation='r1')
        self.finish('r1')
        self.expect('retry_pending', 'cto', 1, 0, 1)
        self.open('T3')
        self.to_unknown('r3', task='T3')
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.cmd('release', 'cto', reservation='r3')  # без доказательства
        self.release('r3')
        self.expect('sent_to_qa', 'qa', None, 0, 1, task='T3')

    def closed_alive(self):
        self.open()
        self.to_unknown('r1')
        self.owner_close('r1')
        self.cmd('late-info', 'cto', reservation='r1', alive=True, evidence='жив')

    def test_31_qs2_alive_closed_unknown(self):
        self.closed_alive()
        self.expect('retry_pending', 'cto', 1, 1, 1)
        self.confirm_end('r1')
        self.expect('retry_pending', 'cto', 1, 0, 1)
        self.assertEqual(self.question()['retry_basis'], 'owner_closed_unknown')

    def test_32_qs3_permission_and_live_process(self):
        self.closed_alive()
        self.grant(2)
        self.reserve('r2', ok=False, permission='perm')
        self.assertEqual(self.sql('SELECT used_by FROM retry_permission'), [(None,)])
        self.confirm_end('r1')
        self.reserve('r2', permission='perm')
        self.expect('taken', 'qa', 2, 1, 2)

    def test_33_qs1_one_time_permission(self):
        self.open()
        self.to_unknown('r1')
        self.owner_close('r1')
        self.no('grant-retry', 'cto', permission='p', attempt=2, decision_ref='D', **self.q())
        self.reserve('r2', ok=False, decision_ref='ссылка CTO')
        self.grant(2)
        self.reserve('r2', permission='perm')
        returned = self.release('r2')['permission_returned']
        self.assertEqual(returned['attempt_no'], 3)
        self.expect('retry_pending', 'cto', 1, 0, 1)
        self.reserve('r3', permission='perm')
        self.expect('taken', 'qa', 3, 1, 2)
        self.confirm('r3')
        self.finish('r3')
        self.reserve('r4', ok=False, permission='perm')

    def test_34_new_version(self):
        self.open()
        self.fail_run('r1')
        self.no('open', 'architect', root_task='T1', route='via_cto', question_path='q',
                **self.q(version=2))
        self.fail_run('r2', decision_ref='D')
        self.cmd('cancel', 'cto', basis='новая редакция', **self.q())
        self.open(version=2)
        self.reserve('r3', ok=False, version=2, decision_ref='D')
        self.grant(3, version=2)
        self.reserve('r3', version=2, permission='perm')
        self.expect('taken', 'qa', 3, 1, 3, version=2)
        # после closed_unknown новая версия тоже подчиняется правилам повтора
        self.add_task('T2')
        self.open('T2')
        self.to_unknown('u', task='T2')
        self.owner_close('u')
        self.cmd('cancel', 'cto', basis='x', **self.q('T2'))
        self.open('T2', version=2)
        self.reserve('u2', ok=False, task='T2', version=2, decision_ref='D')

    def test_34b_after_answer_not_a_retry(self):
        self.open()
        self.reserve('r1')
        self.confirm('r1')
        self.answer('r1')
        self.finish('r1', 'completed')
        self.cmd('forward', 'cto', **self.q())
        self.decide()
        self.open(version=2)
        self.reserve('r2', version=2)
        self.expect('taken', 'qa', 2, 1, 2, version=2)
        self.assertEqual(self.question(version=2)['retry_count'], 0)

    def end_session(self, rid, outcome, actor='qa', **args):
        args.setdefault('evidence', 'подтверждение')
        return self.cmd('end-session', actor, reservation=rid, outcome=outcome, **args)

    def test_34c_empty_session_does_not_erase_failure(self):
        self.open()
        self.fail_run('r1')
        self.cmd('cancel', 'cto', basis='x', **self.q())
        self.open(version=2)
        self.no('take', 'qa', reservation='s', **self.q(version=2))  # это повтор
        self.cmd('take', 'qa', reservation='s', decision_ref='D', **self.q(version=2))
        self.end_session('s', 'answer')  # ответ так и не опубликован
        self.cmd('cancel', 'cto', basis='x', **self.q(version=2))
        self.open(version=3)
        self.reserve('r3', ok=False, version=3)
        # повтор истрачен сессией , конец без ответа решает владелец
        self.assertIn('нужно разрешение владельца',
                      self.reserve('r3', ok=False, version=3, decision_ref='D')['error'])
        self.grant(3, version=3)
        self.reserve('r3', version=3, permission='perm')
        self.expect('taken', 'qa', 3, 1, 2, version=3)

    def test_35_open_session(self):
        self.open()
        self.cmd('take', 'qa', reservation='s1', **self.q())
        self.expect('taken', 'qa', 1, 0, 0)
        self.no('mark-unknown', 'cto', reservation='s1')
        self.no('owner-close', 'owner', reservation='s1', decision_ref='D', risk_note='r',
                basis='b')
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.end_session('s1', 'failure', evidence=None)
        self.expect('taken', 'qa', 1, 0, 0)
        self.end_session('s1', 'failure')
        self.expect('retry_pending', 'cto', 1, 0, 0)
        self.reserve('r2', decision_ref='D')
        self.expect('taken', 'qa', 2, 1, 1)

    def test_35b_unknown_end_needs_owner(self):
        self.open()
        self.cmd('take', 'qa', reservation='s1', **self.q())
        self.end_session('s1', 'unknown')
        self.expect('taken', 'qa', 1, 0, 0)
        self.cmd('cancel', 'cto', basis='x', **self.q())
        self.open(version=2)
        self.reserve('r2', ok=False, version=2, decision_ref='D')
        self.owner_close('s1')  # до закрытия владельцем попытка не завершена
        self.expect('cancelled', None, 1, 0, 0)
        self.assertIn('нужно разрешение владельца',
                      self.reserve('r2', ok=False, version=2, decision_ref='D')['error'])
        self.grant(2, version=2)
        self.reserve('r2', version=2, permission='perm')

    def test_35c_open_session_blocks_new_version(self):
        self.open()
        self.cmd('take', 'qa', reservation='s1', **self.q())
        self.cmd('cancel', 'cto', basis='x', **self.q())
        self.open(version=2)
        self.reserve('r2', ok=False, version=2)
        self.end_session('s1', 'failure')
        self.expect('cancelled', None, 1, 0, 0)

    def test_36_cancelled_changes_only_attempt(self):
        for task in ('T2', 'T3'):
            self.add_task(task)
        for task, rid in (('T1', 'f'), ('T2', 'l')):
            self.open(task)
            self.reserve(rid, task=task)
            self.cmd('cancel', 'cto', basis='x', **self.q(task))
        self.confirm('f')
        self.finish('f')
        self.release('l')
        self.open('T3')
        self.to_unknown('c', task='T3')
        self.cmd('cancel', 'cto', basis='x', **self.q('T3'))
        self.owner_close('c')
        for task in ('T1', 'T2', 'T3'):
            self.expect('cancelled', None, 1, 0, 2, task=task)

    def test_37_two_tasks_one_base(self):
        self.add_task('T2', over_quota=['ov=1'], decision_ref='D')
        self.add_task('T3')
        self.no('add-task', 'cto', project='P', root_task='T2', plan_version=1, involved='true')
        for task in ('T1', 'T2', 'T3'):
            self.open(task)
        self.reserve('a', task='T1')
        self.reserve('b', task='T3')
        self.cmd('set-budget', 'cto', root_task='T1', plan_version=2, decision_ref='D2',
                 line=[line('consult', 'consult', 3)])
        left = {(b['root_task_id'], b['id']): b['left'] for b in self.status()['budget']}
        self.assertEqual(left['T1', 'consult'], 2)
        spent = self.status()['spent']
        self.assertEqual(spent, 2)
        self.reserve('c', ok=False, task='T2')
        self.reserve('c', task='T2', over_quota='ov')
        self.expect('taken', 'qa', 1, 3, 3, task='T2')

    def test_38_release_and_retry_counter(self):
        self.open()
        self.fail_run('r1')
        self.reserve('r2', decision_ref='D')
        self.release('r2')
        self.assertEqual(self.question()['retry_count'], 0)
        self.reserve('r3', decision_ref='D')
        self.expect('taken', 'qa', 3, 1, 2)
        self.confirm('r3')
        self.no('release', 'cto', reservation='r3', evidence='x')
        self.cmd('mark-unknown', 'cto', reservation='r3')
        self.no('release', 'cto', reservation='r3', evidence='x')

    def late_start(self, rid, **args):
        return self.cmd('late-info', 'cto', reservation=rid, found_start=True, evidence='старт',
                        **args)

    def test_39_late_info_for_released(self):
        self.open()
        self.reserve('r1')
        self.release('r1')
        out = self.late_start('r1')
        self.assertIn('E3', out['notify_owner'])
        self.assertEqual(out['attempt_state'], 'unknown')
        self.expect('sent_to_qa', 'qa', None, 1, 1)
        self.no('take', 'qa', reservation='s', **self.q())
        self.reserve('r2', ok=False)
        self.finish('r1', run_id='late')
        self.expect('sent_to_qa', 'qa', None, 0, 1)

    def test_39b_late_start_spends_permission_again(self):
        self.open()
        self.to_unknown('r1')
        self.owner_close('r1')
        self.grant(2)
        self.reserve('r2', permission='perm')
        self.release('r2')
        self.late_start('r2')
        self.finish('r2', run_id='late')
        self.reserve('r3', ok=False, permission='perm')
        self.expect('retry_pending', 'cto', 1, 0, 2)

    def test_40_set_check_and_overdue_after_restart(self):
        self.open(due_at='2030-01-01T12:00:00+00:00', now='2030-01-01T13:00:00Z')
        self.assertEqual(self.question()['check_at'], '2030-01-01T13:00:00+00:00')
        self.assertEqual(self.check_at(now='2030-01-01T13:00:00Z', interval=5),
                         '2030-01-01T13:05:00+00:00')
        self.reserve('r1')
        self.answer('r1')
        overdue = self.status(now='2030-01-02T00:00:00Z')['overdue']
        self.assertEqual(len(overdue['check_at']), 1)
        self.assertEqual(len(overdue['due_at']), 1)
        self.assertEqual(self.question()['answers'][0]['path'], 'a/r1.md')

    def test_41_slice_matches_history_and_numbers(self):
        def check():
            q = self.question()
            last = self.sql('SELECT to_state, holder, next_recipient, attempt FROM event WHERE '
                            "question_id='Q' AND version=1 ORDER BY rowid DESC LIMIT 1")[0]
            self.assertEqual(last, (q['state'], q['holder'], q['next_recipient'], q['attempt']))

        self.open(forward=False)
        check()
        for step in (lambda: self.cmd('forward', 'cto', **self.q()), lambda: self.reserve('r1'),
                     lambda: self.release('r1'), lambda: self.reserve('r2'),
                     lambda: self.confirm('r2'), lambda: self.finish('r2')):
            step()
            check()
        self.assertEqual(self.question()['attempt'], 2)
        history = [row[0] for row in self.sql(
            "SELECT to_state FROM event WHERE question_id='Q' ORDER BY rowid")]
        self.assertEqual(history, ['question_at_cto', 'sent_to_qa', 'taken', 'sent_to_qa',
                                   'taken', 'taken', 'retry_pending'])


class Review(Base):
    """Дефекты, найденные на code review: каждый тест падал до исправления."""

    def test_owner_permission_survives_later_failure(self):
        # неизвестный исход, затем сбой открытой сессии: повтор всё равно решает владелец
        self.open()
        self.to_unknown('r1')
        self.owner_close('r1')
        self.cmd('cancel', 'cto', basis='x', **self.q())
        self.open(version=2)
        self.no('take', 'qa', reservation='s', decision_ref='ссылка CTO', **self.q(version=2))
        self.grant(2, 'for-take', version=2)
        self.cmd('take', 'qa', reservation='s', permission='for-take', **self.q(version=2))
        self.cmd('end-session', 'qa', reservation='s', outcome='failure', evidence='e')
        self.expect('retry_pending', 'cto', 2, 0, 1, version=2)
        self.reserve('r3', ok=False, version=2, decision_ref='ссылка CTO')
        self.reserve('r3', ok=False, version=2, permission='for-take')
        self.grant(3, version=2)
        self.reserve('r3', version=2, permission='perm')
        self.expect('taken', 'qa', 3, 1, 2, version=2)

    def test_owner_permission_survives_unknown_session(self):
        self.open()
        self.cmd('take', 'qa', reservation='s1', **self.q())
        self.cmd('end-session', 'qa', reservation='s1', outcome='unknown', evidence='e')
        self.cmd('cancel', 'cto', basis='x', **self.q())
        self.open(version=2)
        self.no('take', 'qa', reservation='s2', **self.q(version=2))  # s1 не завершена
        self.owner_close('s1')
        self.no('take', 'qa', reservation='s2', decision_ref='ссылка CTO', **self.q(version=2))
        self.grant(2, version=2)
        self.cmd('take', 'qa', reservation='s2', permission='perm', **self.q(version=2))
        self.cmd('end-session', 'qa', reservation='s2', outcome='failure', evidence='e')
        self.reserve('r3', ok=False, version=2, decision_ref='ссылка CTO')
        self.expect('retry_pending', 'cto', 2, 0, 0, version=2)

    def test_owner_permission_after_late_start(self):
        self.open()
        self.reserve('r1')
        self.release('r1')
        self.reserve('r2')
        self.confirm('r2')
        self.cmd('late-info', 'cto', reservation='r1', found_start=True, evidence='e')
        self.owner_close('r1')
        self.finish('r2')
        self.reserve('r3', ok=False, decision_ref='ссылка CTO')
        self.expect('retry_pending', 'cto', 2, 0, 2)

    def test_budget_line_needs_real_id(self):
        # id null не считался расходом: count=1 пропускал любое число запусков
        good = json.loads(line('x', 'consult', 1))
        for broken in ({'id': None}, {'id': 1}, {'id': ['x']}, {'id': ''}, {'purpose': None},
                       {'model': ['sol']}):
            self.no('add-task', 'cto', project='P', root_task='N', plan_version=1,
                    involved='true', line=[json.dumps({**good, **broken})])
        self.no('add-task', 'cto', project='P', root_task='N', plan_version=1, involved='true',
                line=[line('x', 'consult', 1), line('x', 'consult', 9)])
        self.assertEqual({b['root_task_id'] for b in self.status()['budget']}, {'T1'})

    def test_release_refused_after_qa_replied(self):
        self.add_task('T2')
        for task, rid in (('T1', 'r1'), ('T2', 'r2')):
            self.open(task)
            self.reserve(rid, task=task)
        self.answer('r1')
        self.cmd('refuse', 'qa', basis='нет данных', reservation='r2', **self.q('T2'))
        for rid in ('r1', 'r2'):
            self.no('release', 'cto', reservation=rid, evidence='вызова нет')
        self.assertEqual((self.status()['places']['used'], self.status()['spent']), (2, 2))

    def test_answer_for_released_reports_owner(self):
        self.open()
        self.reserve('r1')
        self.release('r1')
        out = self.answer('r1')
        self.assertTrue(out['late'])
        self.assertIn('late-info', out['notify_owner'])
        self.reserve('r2', ok=False)

    def test_decide_does_not_apply_unrouted_late_answer(self):
        self.open(route='direct')
        self.cmd('take', 'qa', reservation='s', **self.q())
        self.cmd('refuse', 'qa', basis='нет данных', reservation='s', **self.q())
        self.assertTrue(self.answer('s')['late'])
        self.decide()
        self.assertEqual(self.question()['answers'][0]['applied'], 0)

    def test_refuse_of_old_attempt(self):
        self.open()
        self.fail_run('r1')
        self.reserve('r2', decision_ref='D')
        for reservation in ('r1', None):
            self.no('refuse', 'qa', basis='поздно', reservation=reservation, **self.q())
        self.expect('taken', 'qa', 2, 1, 2)
        self.cmd('refuse', 'qa', basis='нет данных', reservation='r2', **self.q())
        self.expect('answer_at_cto', 'cto', 2, 1, 2)

    def test_clarification_after_routed_late_answer(self):
        self.open()
        self.fail_run('r1')
        self.reserve('r2', decision_ref='D')
        self.answer('r1')
        self.confirm('r2')
        self.finish('r2')
        self.answer('r2')
        self.cmd('route-late-answer', 'cto', attempt=1, **self.q())
        self.assertEqual([(a['attempt'], a['current']) for a in self.question()['answers']],
                         [(1, 1), (2, 0)])
        self.cmd('forward', 'cto', **self.q())
        self.decide()
        self.assertEqual([a['applied'] for a in self.question()['answers']], [1, 0])
        self.open(version=2)
        # второй поздний ответ (r2) никто не разбирал, вызов ждёт разбора
        self.assertIn('неразобранный поздний ответ', self.reserve('r3', ok=False, version=2)['error'])
        self.cmd('route-late-answer', 'cto', attempt=2, **self.q())
        for actor in ('cto', 'architect'):
            self.cmd('review-late', actor, attempt=2, verdict='rejected', basis='b', **self.q())
        self.reserve('r3', version=2)  # уточнение после ответа, не повтор
        self.expect('taken', 'qa', 3, 1, 3, version=2)

    def test_late_start_reports_exceeded_grant(self):
        self.add_task('E', 'false', [line('consult', 'consult', 0)])
        self.open('E')
        self.reserve('r1', task='E', reason='x')
        self.release('r1')
        self.reserve('r2', task='E', reason='x')
        out = self.cmd('late-info', 'cto', reservation='r1', found_start=True, evidence='e')
        self.assertIn('extra:E', out['notify_owner'])

    def test_bad_values_refused_without_traceback(self):
        self.open()
        budget = {'root_task': 'T1', 'plan_version': 2, 'decision_ref': 'D'}
        count = self.events()
        for command, args in (
                ('set-check', {**self.q(), 'interval': 10 ** 12}),
                ('set-check', {**self.q(), 'now': '0001-01-01T00:00:00+14:00'}),
                ('set-check', self.q(version=10 ** 20)),
                ('set-budget', {**budget, 'over_quota': ['g=²']}),
                ('set-budget', {**budget, 'line': [line('z', 'p', 10 ** 30)]}),
                ('cancel', {**self.q(), 'basis': '\udc80'}),
                ('cancel', {**self.q(), 'basis': '  '})):
            with self.subTest(command, args=args):
                self.no(command, 'cto', **args)
        self.assertEqual(self.events(), count)

    def test_output_survives_terminal_encoding(self):
        arguments = argv(self.db, 'status', {'quota_id': 'чужая'})
        done = subprocess.run([sys.executable, '-B', consult.__file__, *arguments],
                              capture_output=True, timeout=30,
                              env={**os.environ, 'PYTHONIOENCODING': 'ascii'})
        self.assertEqual((done.returncode, done.stderr), (2, b''))
        self.assertFalse(json.loads(done.stdout)['ok'])

    def test_refused_init_leaves_no_file(self):
        path = self.db.with_name('new.db')
        code, _ = call(argv(path, 'init', {
            'quota_id': 'q', 'actor': 'qa', 'event_id': 'i', 'limit': 2, 'decision_ref': 'D'}))
        self.assertEqual((code, path.exists()), (2, False))

    def test_history_keeps_overwritten_fields(self):
        # attempt хранит последнее доказательство, прежние остаются в событиях
        self.open()
        self.fail_run('r1')
        self.reserve('r2', decision_ref='D-retry')
        self.cmd('mark-unknown', 'cto', reservation='r2')
        self.owner_close('r2')
        self.cmd('late-info', 'cto', reservation='r2', not_called=True, evidence='новое')
        history = {command: json.loads(payload) for command, payload in self.sql(
            "SELECT command, payload FROM event WHERE reservation_id='r2'")}
        self.assertEqual(history['reserve']['decision_ref'], 'D-retry')
        self.assertEqual(history['owner-close']['basis'], 'нет итога среды')


class Guards(Base):


    CHILDREN = 'не подтверждён конец всех дочерних запусков'

    def denied(self, reason, command, actor, **args):
        """Отказ именно по этой причине, база не изменилась."""
        def snapshot():
            return self.status(now='2030-01-01T00:00:00Z'), self.events()

        before = snapshot()
        self.assertIn(reason, self.no(command, actor, **args))
        self.assertEqual(snapshot(), before)

    def finish_args(self, rid, outcome='technical_failure', confirmed=True):
        return {'reservation': rid, 'outcome': outcome, 'evidence': 'ev',
                'children_confirmed': confirmed}

    def attempt(self, rid):
        return self.sql('SELECT state, outcome, alive, end_confirmed FROM attempt WHERE '
                        'reservation_id=?', rid)[0]

    def closed_with_run_id(self, alive):
        """r1 с известным run-r1 закрыта владельцем."""
        self.open()
        self.reserve('r1')
        self.confirm('r1')
        self.cmd('mark-unknown', 'cto', reservation='r1')
        self.owner_close('r1')
        if alive:
            self.cmd('late-info', 'cto', reservation='r1', alive=True, evidence='жив')

    def test_finish_needs_children_flag_without_children(self):
        self.open()
        self.reserve('r1')
        self.confirm('r1')
        for state in ('started', 'unknown'):
            with self.subTest(state):
                if state == 'unknown':
                    self.cmd('mark-unknown', 'cto', reservation='r1')
                self.denied(self.CHILDREN, 'finish', 'cto',
                            **self.finish_args('r1', confirmed=False))
                self.assertEqual(self.attempt('r1'), (state, None, 0, 0))
                self.expect('taken', 'qa', 1, 1, 1)
        self.finish('r1')
        self.assertEqual(self.attempt('r1'), ('finished', 'technical_failure', 0, 1))
        self.expect('retry_pending', 'cto', 1, 0, 1)

    def test_confirm_end_needs_children_flag_without_children(self):
        self.closed_with_run_id(alive=True)
        self.denied(self.CHILDREN, 'confirm-end', 'cto', reservation='r1', evidence='конец')
        self.assertEqual(self.attempt('r1'), ('closed_unknown', None, 1, 0))
        self.expect('retry_pending', 'cto', 1, 1, 1)
        self.confirm_end('r1')
        self.assertEqual(self.attempt('r1'), ('closed_unknown', None, 0, 1))
        self.expect('retry_pending', 'cto', 1, 0, 1)

    def test_confirm_end_blocked_by_open_child(self):
        self.closed_with_run_id(alive=True)
        self.add_task('T2')
        self.open('T2')
        self.reserve('child', task='T2', parent_run_id='run-r1')
        steps = (('reserved', lambda: None),
                 ('started', lambda: self.confirm('child')),
                 ('unknown', lambda: self.cmd('mark-unknown', 'cto', reservation='child')))
        for state, step in steps:
            with self.subTest(state):
                step()
                self.assertEqual(self.attempt('child')[0], state)
                self.denied(self.CHILDREN, 'confirm-end', 'cto', reservation='r1',
                            evidence='конец', children_confirmed=True)
                self.assertEqual(self.attempt('r1'), ('closed_unknown', None, 1, 0))
                self.expect('retry_pending', 'cto', 1, 2, 2)
        self.finish('child', 'completed')
        self.confirm_end('r1')
        self.expect('retry_pending', 'cto', 1, 0, 2)
        self.assertEqual(self.question()['retry_basis'], 'owner_closed_unknown')

    def test_finish_blocked_by_closed_unknown_child(self):
        self.add_task('T2')
        self.open()
        self.reserve('r1')
        self.confirm('r1')
        self.open('T2')
        self.to_unknown('child', task='T2', parent_run_id='run-r1')
        self.owner_close('child')
        # место дочерней свободно, но конец процесса не подтверждён
        self.assertEqual(self.attempt('child'), ('closed_unknown', None, 0, 0))
        self.denied(self.CHILDREN, 'finish', 'cto', **self.finish_args('r1'))
        self.assertEqual(self.attempt('r1'), ('started', None, 0, 0))
        self.expect('taken', 'qa', 1, 1, 2)
        self.cmd('late-info', 'cto', reservation='child', alive=True, evidence='жив')
        self.denied(self.CHILDREN, 'finish', 'cto', **self.finish_args('r1'))
        self.expect('taken', 'qa', 1, 2, 2)
        self.confirm_end('child')
        self.finish('r1')
        self.expect('retry_pending', 'cto', 1, 0, 2)

    def test_permission_of_another_question(self):
        # разрешения на тот же номер 2, отличается ровно одна часть ключа вопроса
        self.cmd('add-task', 'cto', project='P2', root_task='R2', plan_version=1, involved='true',
                 line=self.lines)
        keys = {'question': self.q(qid='Q2'), 'task': self.q('T-other'),
                'project': {**self.q(), 'project': 'P2'}}
        self.open()
        self.to_unknown('r1')
        self.owner_close('r1')
        for part, key in keys.items():
            self.cmd('open', 'architect', root_task='R2' if part == 'project' else 'T1',
                     route='direct', question_path='q', **key)
            self.cmd('reserve', 'architect', **{**self.reserve_args(part), **key})
            self.cmd('mark-unknown', 'architect', reservation=part)
            self.owner_close(part)
            self.cmd('grant-retry', 'owner', permission=part, attempt=2, decision_ref='D', **key)
        for part in keys:
            with self.subTest(part):
                self.denied('разрешение выдано на другой вопрос', 'reserve', 'cto',
                            **self.reserve_args('r2', permission=part))
        self.assertEqual(self.sql('SELECT DISTINCT used_by FROM retry_permission'), [(None,)])
        q, s = self.sql("SELECT state, holder, attempt FROM question WHERE project_id='P' AND "
                        "task_id='T1' AND question_id='Q'")[0], self.status()
        self.assertEqual((q, s['places']['used'], s['spent']),
                         (('retry_pending', 'cto', 1), 0, 4))
        self.grant(2)
        self.reserve('r2', permission='perm')
        self.assertEqual((self.status()['places']['used'], self.status()['spent']), (1, 5))

    def test_permission_of_another_attempt_number(self):
        self.open()
        self.fail_run('r1')
        self.grant(2, 'old')
        # первый повтор разрешения не расходует, номер 2 занят
        self.fail_run('r2', decision_ref='D')
        self.denied('номер попытки', 'reserve', 'cto',
                    **self.reserve_args('r3', permission='old'))
        self.expect('retry_pending', 'cto', 2, 0, 2)
        self.grant(3, 'new')
        self.reserve('r3', permission='new')
        self.expect('taken', 'qa', 3, 1, 3)
        self.assertEqual(self.sql('SELECT permission_id, used_by FROM retry_permission ORDER BY 1'),
                         [('new', 'r3'), ('old', None)])

    def test_grant_retry_only_for_next_number(self):
        self.open()
        self.to_unknown('r1')
        self.owner_close('r1')
        for number in (1, 3):
            with self.subTest(number):
                self.denied('следующий номер попытки: 2', 'grant-retry', 'owner', permission='p',
                            attempt=number, decision_ref='D', **self.q())
        self.assertEqual(self.sql('SELECT COUNT(*) FROM retry_permission'), [(0,)])
        self.expect('retry_pending', 'cto', 1, 0, 1)
        self.grant(2)
        self.assertEqual(self.sql('SELECT question_id, attempt_no, used_by FROM retry_permission'),
                         [('Q', 2, None)])

    def finished_without_answer(self, outcome, attempt, places):
        """Итог без сбоя и ответа: меняется только попытка, та же версия вызова не даёт."""
        self.open()
        self.reserve('r1')
        self.confirm('r1')
        self.finish('r1', outcome)
        self.assertEqual(self.attempt('r1'), attempt)
        self.expect('taken', 'qa', 1, places, 1)
        self.assertIsNone(self.question()['retry_basis'])
        self.denied('reserve из taken', 'reserve', 'cto',
                    **self.reserve_args('r2', decision_ref='D'))

    def test_finish_undetermined_needs_owner(self):
        # попытка unknown, место удерживается до решения владельца
        self.finished_without_answer('undetermined', ('unknown', 'undetermined', 0, 0), 1)
        self.cmd('cancel', 'cto', basis='x', **self.q())
        self.open(version=2)
        self.denied('прежняя попытка вопроса не завершена', 'reserve', 'cto',
                    **self.reserve_args('r2', version=2, decision_ref='ссылка CTO'))
        self.owner_close('r1')
        self.denied('нужно разрешение владельца', 'reserve', 'cto',
                    **self.reserve_args('r2', version=2, decision_ref='ссылка CTO'))
        self.expect('sent_to_qa', 'qa', None, 0, 1, version=2)
        self.grant(2, version=2)
        self.reserve('r2', version=2, permission='perm')
        self.expect('taken', 'qa', 2, 1, 2, version=2)

    def test_finish_cancelled_is_not_a_failure(self):
        self.finished_without_answer('cancelled', ('finished', 'cancelled', 0, 1), 0)
        self.cmd('cancel', 'cto', basis='x', **self.q())
        self.open(version=2)  # и в новой версии решает владелец
        self.denied('нужно разрешение владельца', 'reserve', 'cto',
                    **self.reserve_args('r2', version=2, decision_ref='ссылка CTO'))
        self.expect('sent_to_qa', 'qa', None, 0, 1, version=2)
        self.grant(2, version=2)
        self.reserve('r2', version=2, permission='perm')
        self.expect('taken', 'qa', 2, 1, 2, version=2)


if __name__ == '__main__':
    unittest.main()
