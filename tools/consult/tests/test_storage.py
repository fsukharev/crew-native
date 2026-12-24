"""Synthetic tests for the local consultation log."""
import contextlib
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from unittest import mock

from test_consult import Base, SHA, argv, call, consult, line
from test_decisions import ExternalCase


def query(path, sql):
    with contextlib.closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        return db.execute(sql).fetchall()


class Storage(Base):
    @property
    def backups(self):
        return self.db.parent / 'backups'

    def test_version_checked_before_open(self):
        for version, expected in [((3, 51, 2), 2), ((3, 51, 3), 0)]:
            with mock.patch.object(sqlite3, 'sqlite_version_info', version):
                self.assertEqual(call(argv(self.db, 'status', {'quota_id': 'quota-1'}))[0], expected)
        first = self.sql("SELECT result FROM event WHERE command='init'")[0][0]
        self.assertEqual(json.loads(first)['sqlite_version'], sqlite3.sqlite_version)

    def test_untrusted_binding_and_modes(self):
        self.config.chmod(0o666)
        self.no('status')
        self.config.chmod(0o600)
        self.db.chmod(0o644)
        self.assertTrue(self.status()['warnings'])
        self.assertIn('questions', self.status())
        self.no('set-limit', 'owner', limit=4, decision_ref='D')
        self.db.chmod(0o666)
        with mock.patch.object(sqlite3, 'connect', side_effect=AssertionError):
            self.assertEqual(set(self.status()), {'ok', 'warnings'})
        self.db.chmod(0o600)
        self.config.write_text('{"invalid"')
        self.no('status')
        self.config.write_text(json.dumps({'quota-1': '/invalid\x00path'}))
        self.assertIn('path', self.no('status'))
        self.config.unlink()
        self.no('status')

    def test_hardlink_and_symlink_ancestor(self):
        second = self.db.with_name('linked.db')
        os.link(self.db, second)
        self.no('status')
        second.unlink()
        link = self.db.parent / 'alias'
        link.symlink_to(self.db.parent)
        code, _ = call(argv(link / '.config' / '..' / self.db.name, 'status', {'quota_id': 'quota-1'}))
        self.assertEqual(code, 2)
        code, _ = call(argv(self.config.parent / '../..' / self.db.name, 'status', {'quota_id': 'quota-1'}))
        self.assertEqual(code, 0)

    def test_db_path_through_existing_subdirectory(self):
        sub = self.db.parent / 'sub'
        sub.mkdir()
        args = dict(quota_id='quota-1')
        self.assertEqual(call(argv(sub / '..' / self.db.name, 'status', args)),
                         call(argv(self.db, 'status', args)))
        self.assertEqual(list(sub.iterdir()), [])

    def test_old_schema_refused_before_backup_or_write(self):
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            db.execute('ALTER TABLE attempt RENAME COLUMN parent_reservation_id TO parent_run_id')
        count = self.events()
        copies = sorted(self.backups.iterdir())
        self.assertIn('incompatible database schema', self.no('status'))
        self.assertIn('incompatible database schema', self.no('set-limit', 'owner', limit=3, decision_ref='D'))
        self.assertEqual((self.events(), sorted(self.backups.iterdir())), (count, copies))

    def test_first_init_spelling_and_second_file(self):
        configured = self.db.parent / 'NÉW.db'
        alternate = self.db.parent / 'ne\u0301w.DB'
        self.config.write_text(json.dumps({'new': str(configured)}))
        args = dict(quota_id='new', decision_ref='D', limit=1, event_id='init', actor='cto')
        self.assertEqual(call(argv(alternate, 'init', args))[0], 0)
        self.assertIn(configured.name, os.listdir(self.db.parent))
        if not alternate.exists():
            alternate.touch(mode=0o600)
            self.assertEqual(call(argv(alternate, 'init', args))[0], 2)

    def test_backup_includes_wal_and_rotation_is_scoped(self):
        foreign = self.backups / 'private-daily.db'
        foreign.write_bytes(b'keep')
        with contextlib.closing(sqlite3.connect(self.db)) as reader:
            reader.execute('BEGIN')
            reader.execute('SELECT * FROM event').fetchall()
            self.open()
            before = self.events()
            name = self.cmd('backup', 'cto', event='save')['backup']
            self.assertEqual(query(self.backups / name, 'SELECT count(*) FROM event'), [(before,)])
            self.assertEqual(query(self.backups / name, 'PRAGMA integrity_check'), [('ok',)])
            self.assertEqual(self.cmd('backup', 'cto', event='save')['backup'], name)
        self.assertEqual(len(list(self.backups.glob('*.db'))), 3)
        actual = dt.datetime
        for index in range(1, 9):
            class NextDay(actual):
                @classmethod
                def now(cls, tz=None):
                    return actual.now(tz) + dt.timedelta(days=index)
            with mock.patch.object(consult.dt, 'datetime', NextDay):
                self.cmd('set-limit', 'owner', limit=index, decision_ref='D', now='2000-01-01T00:00:00Z')
        self.assertEqual(len(list(self.backups.glob('*.db'))), 8)
        self.assertTrue(all(p.stat().st_mode & 0o777 == 0o600 for p in self.backups.iterdir() if p != foreign))
        self.assertEqual(foreign.read_bytes(), b'keep')
        self.assertFalse((self.backups / name).exists())

    def test_backup_failure_and_race_before_both_writes(self):
        daily, = self.backups.iterdir()
        daily.unlink()
        before = self.events()
        args = self.args('owner', 'a', dict(limit=4, decision_ref='D'))
        with mock.patch.object(os, 'replace', side_effect=OSError('test publication failure')):
            self.assertEqual(call(argv(self.db, 'set-limit', args))[0], 3)
        self.assertEqual((self.events(), list(self.backups.iterdir())), (before, []))
        other = {**args, 'event_id': 'b'}
        self.assertEqual([c for c, _ in self.race([('set-limit', args), ('set-limit', other)])], [0, 0])
        snap, = self.backups.iterdir()
        self.assertEqual(query(snap, 'SELECT COUNT(*) FROM event'), [(before,)])
        self.assertEqual(self.events(), before + 2)

    def test_snapshot_permissions_and_connection_pragmas(self):
        snap, = self.backups.iterdir()
        snap.chmod(0o644)
        args = argv(self.db, 'backup', self.args('owner', 'maintenance', {}))
        self.assertEqual(call(args)[0], 3)
        snap.chmod(0o600)
        self.assertEqual(call(args)[0], 0)
        for mode in ('ro', 'rw'):
            with contextlib.closing(consult.connect(self.db, mode)) as db:
                self.assertEqual([db.execute('PRAGMA ' + key).fetchone()[0]
                                  for key in ('synchronous', 'fullfsync')], [2, 1])

    def test_membership_on_fixed_roles_and_replay(self):
        self.open(route='direct')
        self.cmd('take', 'qa', reservation='s', event='take', **self.q())
        self.cmd('set-budget', 'cto', root_task='T1', plan_version=2, decision_ref='D',
                 participant=['developer'])
        count = self.events()
        for command, actor, args in [
                ('take', 'qa', dict(reservation='s', event='take', **self.q())),
                ('answer', 'qa', dict(reservation='s', version=1, path='a.md', fingerprint=SHA)),
                ('decide', 'architect', dict(basis='D', **self.q())),
                ('refuse', 'qa', dict(reservation='s', basis='D', **self.q()))]:
            self.assertIn('is not a task participant', self.no(command, actor, **args))
        self.assertEqual(self.events(), count)

    def test_publication_order_normalization_and_race(self):
        self.open()
        self.cmd('take', 'qa', reservation='s', **self.q())
        self.no('answer', 'qa', reservation='s', version=1, path='Q//./q.md', fingerprint=SHA)
        self.open(qid='Q2', route='direct')
        self.cmd('take', 'qa', reservation='s2', **self.q(qid='Q2'))
        temp = self.db.parent / 'finished'
        temp.write_bytes(b'original')
        target = self.db.parent / 'réponse.md'
        os.link(temp, target)
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        args = dict(version=1, path=target.name, fingerprint=digest)
        outputs = self.race([('answer', self.args('qa', None, dict(reservation=rid, **args)))
                             for rid in ('s', 's2')])
        self.assertEqual(sorted(c for c, _ in outputs), [0, 2])
        different = self.db.parent / 'other'
        different.write_bytes(b'different')
        with self.assertRaises(FileExistsError):
            os.link(different, target)
        self.no('open', 'architect', **self.q(qid='Q3'), root_task='T1', route='direct',
                question_path='./RE\u0301PONSE.MD')
        self.assertEqual(hashlib.sha256(target.read_bytes()).hexdigest(), digest)
        self.assertEqual(self.sql('SELECT fingerprint FROM answer'), [(digest,)])


class LinksAndRecovery(ExternalCase):
    def test_ambiguous_parent_two_waits(self):
        self.open()
        self.external('A', task='parent1')
        self.confirm('A', run_id='same')
        self.add_task('T2', lines=[json.dumps({**json.loads(line('review', 'review', 5)), 'harness': 'other'})])
        self.external('B', task='parent2', root_task='T2', harness='other')
        self.cmd('confirm', 'cto', reservation='B', run_id='same', harness='other')
        state = dict(parent_run_id='same', saved_state='s', waiting_on='w', **self.q())
        self.denied('ambiguous', 'save-continuation', 'cto', **state)
        self.cmd('save-continuation', 'cto', parent_harness='Codex', **state)
        waiting, = self.question()['continuations']
        self.assertEqual((waiting['parent_reservation_id'], waiting['parent_harness'],
                          waiting['parent_run_id']), ('A', 'Codex', 'same'))
        self.denied('already waiting', 'save-continuation', 'cto', parent_harness='other', **state)
        self.finish('B', 'completed')
        self.denied('ambiguous', 'reserve', 'cto', **self.claim('C', task='child', parent_run_id='same'))
        self.external('C', task='child', parent_run_id='same', parent_harness='Codex')
        self.finish('A', ok=False)
        self.release('C')
        self.cmd('resume-parent', 'cto', **self.q())
        self.external('D', task='child2')
        self.cmd('save-continuation', 'cto', parent_harness='Codex', **state)
        self.release('D')
        self.cmd('resume-parent', 'cto', **self.q())
        self.finish('A')
        self.assertEqual(self.sql("SELECT COUNT(*) FROM event WHERE command IN ('save-continuation','resume-parent')"), [(4,)])

    def test_external_permission_survives_parallel_completion(self):
        self.external('cancel')
        self.external('sibling')
        self.confirm('cancel')
        self.finish('cancel', 'cancelled')
        self.grant_external()
        self.confirm('sibling')
        self.finish('sibling', 'completed')
        self.assertEqual(self.sql('SELECT used_by FROM retry_permission'), [(None,)])
        self.end('cancel2', 'cancelled')
        self.external('again', permission='perm')
        self.assertEqual(self.sql('SELECT used_by FROM retry_permission'), [('again',)])
        self.denied('permission missing or already used', 'reserve', 'cto',
                    **self.claim('duplicate', permission='perm'))

    def test_offline_restore_and_accounting(self):
        snap = self.db.parent / 'backups' / self.cmd('backup', 'owner')['backup']
        self.end('cancel', 'cancelled')
        self.grant_external()
        self.external('unconfirmed', permission='perm')
        self.cmd('mark-unknown', 'cto', reservation='unconfirmed')
        self.end('known', 'completed', task='other')
        # Separate harness log. No evidence that unconfirmed started or ended.
        runtime = {'cancel': ('run-cancel', 'cancelled'), 'known': ('run-known', 'completed')}
        expected = self.status()
        original_inode = self.db.stat().st_ino
        evidence = self.db.parent / 'evidence'
        evidence.mkdir(mode=0o700)
        # After stopping all processes, copy a consistent set of files with no writers.
        for suffix in ('', '-wal', '-shm'):
            source = Path(str(self.db) + suffix)
            if source.exists():
                source.rename(evidence / source.name)
        journal = evidence / self.db.name
        with contextlib.closing(consult.connect(snap, 'ro')) as src:
            # Keep the original file on disk as in a real rollback.
            self.db.touch(mode=0o600)
            with contextlib.closing(consult.connect(self.db, 'rw')) as dst:
                src.backup(dst)
                self.assertEqual(dst.execute('PRAGMA journal_mode=WAL').fetchone()[0], 'wal')
                self.assertEqual(dst.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
        self.assertNotEqual(self.db.stat().st_ino, original_inode)
        events = query(journal, 'SELECT event_id,payload,at FROM event ORDER BY rowid')
        existing = self.sql('SELECT event_id,payload,at FROM event ORDER BY rowid')
        self.assertEqual(events[:len(existing)], existing)
        for event_id, payload, at in events[len(existing):]:
            args = json.loads(payload)
            command = args.pop('command')
            code, result = call(argv(self.db, command, dict(**args, event_id=event_id, now=at)))
            self.assertEqual(code, 0, result)  # The result never triggers a real call.
        runs = self.sql("SELECT reservation_id, run_id, outcome FROM attempt WHERE state='finished'")
        self.assertEqual({rid: (run, outcome) for rid, run, outcome in runs}, runtime)
        self.assertEqual(self.sql("SELECT reservation_id FROM attempt WHERE state='unknown'"),
                         [('unconfirmed',)])
        self.assertEqual(self.status(), expected)
        self.assertEqual(self.totals(), (1, 3, 3))
        self.assertEqual(self.sql('SELECT used_by FROM retry_permission'), [('unconfirmed',)])
        self.assertEqual(self.sql("SELECT state FROM attempt WHERE reservation_id='unconfirmed'"), [('unknown',)])

    def test_switch_quota_after_drain(self):
        self.end('done', 'completed')
        self.assertEqual(self.status()['open_attempts'], [])
        old = self.db
        self.db = old.with_name('next.db')
        temporary = self.config.with_suffix('.tmp')
        temporary.write_text(json.dumps({'new': str(self.db)}))
        temporary.chmod(0o600)
        os.replace(temporary, self.config)
        self.assertEqual(call(argv(old, 'status', dict(quota_id='quota-1')))[0], 2)
        self.cmd('init', 'owner', quota_id='new', limit=2, decision_ref='D')
        self.assertEqual(self.cmd('status', quota_id='new')['spent'], 0)
