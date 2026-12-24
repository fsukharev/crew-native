#!/usr/bin/env python3
"""Track consultations and quotas locally. Callers supply --actor without authentication."""
import argparse
import contextlib
import fcntl
import time
import tempfile
import unicodedata
import datetime as dt
import hashlib
import json
import os
import pathlib
import re
import sqlite3
import stat
import sys

CHECK_EVERY = 10
CREW = ('owner', 'cto', 'analyst', 'architect', 'security', 'developer', 'qa', 'devops')
NOT_INITIATOR = ('owner', 'qa')
TEXT_LIMIT = 500  # Record only references and IDs. Keep conversations out of the log.
PROJECT_MARKS = ('.git', 'AGENTS.md', 'CLAUDE.md')
CLOUD = ('mobile documents', 'cloudstorage', 'icloud', 'dropbox', 'onedrive', 'google drive',
         'googledrive', 'my drive', 'yandex.disk', 'yandexdisk', 'nextcloud', 'box sync')

# Runs with or without a question use slots. An existing session takes no slot.
RUNS = "kind IN ('run','external')"
OCCUPIED = (RUNS + " AND (state IN ('reserved','started','unknown') OR "
            "(state='closed_unknown' AND alive=1))")
OPEN_SESSION = "kind='open_session' AND state IN ('started','unknown')"
UNFINISHED = f"(({OCCUPIED}) OR ({OPEN_SESSION}))"

SCHEMA = """
CREATE TABLE quota (quota_id TEXT PRIMARY KEY, "limit" INTEGER NOT NULL, created_at TEXT NOT NULL,
  db_path TEXT NOT NULL, db_mode TEXT NOT NULL);
CREATE TABLE notice (notice_id INTEGER PRIMARY KEY, event_id TEXT, root_task_id TEXT,
  reservation_id TEXT, text TEXT, at TEXT, acked_by TEXT, acked_at TEXT);
CREATE TABLE task (root_task_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, involved INTEGER,
  plan_version INTEGER NOT NULL, due_at TEXT, participants TEXT NOT NULL);
CREATE TABLE budget_line (project_id TEXT, root_task_id TEXT, id TEXT, kind TEXT, purpose TEXT,
  count INTEGER NOT NULL CHECK (count >= 0), avatar TEXT, harness TEXT, model TEXT, effort TEXT,
  plan_version INTEGER, decision_ref TEXT, PRIMARY KEY (root_task_id, id));
CREATE TABLE "grant" (grant_id TEXT PRIMARY KEY, project_id TEXT, root_task_id TEXT, kind TEXT,
  "limit" INTEGER NOT NULL, used INTEGER NOT NULL, decision_ref TEXT);
CREATE UNIQUE INDEX one_extra ON "grant"(root_task_id) WHERE kind='extra';
CREATE TABLE retry_permission (permission_id TEXT PRIMARY KEY, project_id TEXT, root_task_id TEXT,
  task_id TEXT, question_id TEXT, attempt_no INTEGER, decision_ref TEXT, author TEXT, used_by TEXT,
  purpose TEXT, avatar TEXT);
CREATE TABLE question (project_id TEXT, root_task_id TEXT, task_id TEXT, question_id TEXT,
  version INTEGER, route TEXT, initiator TEXT, state TEXT, holder TEXT, next_recipient TEXT,
  attempt INTEGER, reservation_id TEXT, retry_count INTEGER NOT NULL, retry_basis TEXT,
  check_at TEXT, checked_after_due INTEGER NOT NULL, due_at TEXT, question_path TEXT,
  active INTEGER NOT NULL, PRIMARY KEY (project_id, task_id, question_id, version));
CREATE TABLE attempt (reservation_id TEXT PRIMARY KEY, project_id TEXT, root_task_id TEXT,
  task_id TEXT, kind TEXT, question_id TEXT, version INTEGER, attempt INTEGER, budget_source TEXT,
  purpose TEXT, avatar TEXT, harness TEXT, state TEXT, run_id TEXT, parent_reservation_id TEXT,
  plan_version INTEGER, planned_model TEXT, planned_effort TEXT, outcome TEXT, evidence TEXT,
  decision_ref TEXT, decider TEXT, risk_note TEXT, alive INTEGER NOT NULL DEFAULT 0,
  created_at TEXT, started_at TEXT, finished_at TEXT,
  end_confirmed INTEGER NOT NULL DEFAULT 0, is_retry INTEGER NOT NULL DEFAULT 0,
  blocker TEXT, extra_grant_id TEXT, quota_grant_id TEXT, permission_id TEXT,
  prev_state TEXT, prev_attempt INTEGER, prev_reservation TEXT, prev_basis TEXT,
  initiator TEXT, resumes_reservation_id TEXT);
CREATE UNIQUE INDEX uniq_run ON attempt(harness, run_id) WHERE run_id IS NOT NULL;
CREATE UNIQUE INDEX uniq_attempt ON attempt(project_id, task_id, question_id, version, attempt);
CREATE TABLE answer (project_id TEXT, root_task_id TEXT, task_id TEXT, question_id TEXT,
  attempt INTEGER, reservation_id TEXT, version INTEGER, author TEXT, at TEXT, path TEXT,
  fingerprint TEXT, current INTEGER, late INTEGER, routed INTEGER NOT NULL DEFAULT 0,
  applied INTEGER NOT NULL DEFAULT 0, reviewed INTEGER NOT NULL DEFAULT 0, verdict TEXT,
  cto_verdict TEXT, PRIMARY KEY (project_id, task_id, question_id, attempt));
CREATE TABLE decision (project_id TEXT, root_task_id TEXT, task_id TEXT, question_id TEXT,
  version INTEGER, author TEXT, at TEXT, basis TEXT,
  PRIMARY KEY (project_id, task_id, question_id, version));
CREATE TABLE continuation (project_id TEXT, root_task_id TEXT, task_id TEXT, question_id TEXT,
  version INTEGER, parent_reservation_id TEXT, saved_state TEXT, waiting_on TEXT,
  resolved INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (project_id, task_id, question_id, version));
CREATE TABLE event (event_id TEXT PRIMARY KEY, payload_hash TEXT, command TEXT, result TEXT,
  project_id TEXT, root_task_id TEXT, reservation_id TEXT, task_id TEXT, question_id TEXT,
  version INTEGER, actor TEXT, from_state TEXT, to_state TEXT, route TEXT, holder TEXT,
  next_recipient TEXT, attempt INTEGER, at TEXT, payload TEXT)
"""


class Refused(Exception):
    pass


def need(condition, message):
    if not condition:
        raise Refused(message)


def parse_time(text):
    try:
        value = dt.datetime.fromisoformat(text.replace('Z', '+00:00'))
    except ValueError:
        raise Refused(f'invalid timestamp: {text}')
    need(value.tzinfo is not None, f'timestamp lacks a time zone: {text}')
    return value.astimezone(dt.timezone.utc)


def stamp(value):
    return value.isoformat(timespec='seconds')


def next_check(now, due, every=CHECK_EVERY):
    """Return (check_at, check_immediately_after_deadline)."""
    if due is not None and now >= due:
        return now, True
    planned = now + dt.timedelta(minutes=every)
    return (min(planned, due) if due is not None else planned), False


class Ctx:
    def __init__(self, db, args, now):
        self.db, self.a, self.now = db, args, now
        self.at = stamp(now)
        self.key = None  # event key (project, task, question, version)
        self.from_state = None
        self.reservation = None
        self.root = None
        self.replay = False

    def one(self, sql, *params):
        return self.db.execute(sql, params).fetchone()

    def all(self, sql, *params):
        return self.db.execute(sql, params).fetchall()

    def run(self, sql, *params):
        return self.db.execute(sql, params)

    def insert(self, table, **values):
        columns = ','.join(f'"{name}"' for name in values)
        marks = ','.join('?' * len(values))
        self.run(f'INSERT INTO "{table}" ({columns}) VALUES ({marks})', *values.values())

    def task(self, root):
        row = self.one('SELECT * FROM task WHERE root_task_id=?', root)
        need(row, f'unknown task: {root}')
        self.root = root
        return row

    def question(self, key=None):
        key = key or (self.a.project, self.a.task, self.a.question, self.a.version)
        row = self.one('SELECT * FROM question WHERE project_id=? AND task_id=? AND question_id=? '
                       'AND version=?', *key)
        need(row, 'unknown question or version')
        if self.key is None:
            self.key, self.from_state = tuple(key), row['state']
            self.root = row['root_task_id']
        return row

    def attempt(self):
        row = self.one('SELECT * FROM attempt WHERE reservation_id=?', self.a.reservation)
        need(row, f'unknown reservation: {self.a.reservation}')
        self.reservation = row['reservation_id']
        return row

    def question_of(self, attempt):
        """Get the question for a reservation. External runs have none."""
        if attempt['kind'] == 'external':
            self.root = attempt['root_task_id']
            return None
        return self.question(tuple(attempt[name] for name in
                                   ('project_id', 'task_id', 'question_id', 'version')))

    def update_question(self, **values):
        sets = ','.join(f'{name}=?' for name in values)
        self.run(f'UPDATE question SET {sets} WHERE project_id=? AND task_id=? AND question_id=? '
                 'AND version=?', *values.values(), *self.key)

    def update_attempt(self, **values):
        sets = ','.join(f'{name}=?' for name in values)
        self.run(f'UPDATE attempt SET {sets} WHERE reservation_id=?', *values.values(),
                 self.reservation)

    def move(self, q, state, **extra):
        """Current holder and next recipient."""
        boss = responsible(q)
        holder, recipient = {
            'question_at_cto': ('cto', 'qa'),
            'sent_to_qa': ('qa', 'qa'),
            'taken': ('qa', 'cto' if q['route'] == 'via_cto' else 'architect'),
            'answer_at_cto': ('cto', 'architect'),
            'sent_to_architect': ('architect', 'architect'),
            'checked': ('architect', None),
            'retry_pending': (boss, None),
            'cancelled': (None, None),
            'closed_unanswered': (None, None),
        }[state]
        active = 0 if state in ('checked', 'cancelled', 'closed_unanswered') else q['active']
        if 'attempt' in extra:
            self.run('UPDATE answer SET current=(attempt IS ?) WHERE project_id=? AND task_id=? '
                     'AND question_id=? AND version=?', extra['attempt'], *self.key)
        self.update_question(state=state, holder=holder, next_recipient=recipient, active=active,
                             **extra)

    def key_fields(self):
        q = self.question(self.key)
        return {name: q[name] for name in
                ('project_id', 'root_task_id', 'task_id', 'question_id', 'version')}

    def places(self):
        return self.one(f'SELECT COUNT(*) FROM attempt WHERE {OCCUPIED}')[0]

    def limit(self):
        return self.one('SELECT "limit" FROM quota')[0]

    def qid_rows(self, table, where='1', *params):
        q = self.question(self.key)
        return self.all(f'SELECT * FROM {table} WHERE project_id=? AND task_id=? AND question_id=? '
                        f'AND {where}', q['project_id'], q['task_id'], q['question_id'], *params)

    def next_attempt(self):
        rows = self.qid_rows('attempt')
        return max((row['attempt'] for row in rows), default=0) + 1

    def recount_retries(self):
        count = len(self.qid_rows('attempt', "is_retry=1 AND state!='released'"))
        self.update_question(retry_count=count)
        return count

    def answered(self, reservation):
        return self.one('SELECT 1 FROM answer WHERE reservation_id=?', reservation) is not None

    def on_this_attempt(self, q, attempt):
        """Check whether finish, release, owner-close or end-session may advance the question."""
        return (q is not None and q['state'] == 'taken' and q['active'] == 1
                and q['reservation_id'] == attempt['reservation_id']
                and not self.answered(attempt['reservation_id']))

    def retry_basis(self):
        """Find the reason for retrying across versions, ignoring released attempts.

        Walk back to the last answer or decision. An owner-closed attempt or
        a run that ended without an answer or failure takes precedence over a
later failure, even in an open session. Owner approval still applies.
        Reviewing a late answer with review-late does not waive the retry rules.
        """
        failed = None
        rows = self.qid_rows('attempt', "state!='released'")
        for row in sorted(rows, key=lambda row: row['attempt'], reverse=True):
            version = [row[name] for name in ('project_id', 'task_id', 'question_id', 'version')]
            if self.one('SELECT 1 FROM answer WHERE project_id=? AND task_id=? AND question_id=? '
                        'AND version=? AND (late=0 OR applied=1)', *version):
                break
            if row['state'] == 'closed_unknown':
                return 'owner_closed_unknown'
            if row['outcome'] == 'technical_failure':
                failed = 'technical_failure'
            if self.one('SELECT 1 FROM decision WHERE project_id=? AND task_id=? AND '
                        'question_id=? AND version=?', *version):
                break
            if (row['outcome'] in ('completed', 'cancelled')
                    and not self.answered(row['reservation_id'])):
                return 'no_answer'  # Only the owner can authorize another call.
        return failed

    def children_ended(self, reservation):
        return self.one(
            f"SELECT 1 FROM attempt WHERE parent_reservation_id=? AND {RUNS} AND "
            "(state IN ('reserved','started','unknown') OR "
            "(state='closed_unknown' AND end_confirmed=0))", reservation) is None


def responsible(q):
    """The CTO handles calls routed through the CTO. The initiator handles direct calls."""
    return 'cto' if q['route'] == 'via_cto' else q['initiator']


# --- Check permissions before returning any result, including replays. ---

def roles(*allowed):
    def check(c):
        need(c.a.actor in allowed, f'unauthorized: {c.a.actor}')
    return check


def by_question(load, *also, boss=True, open_session_qa=False):
    def check(c):
        q = load(c)
        if q is None:  # The requester or CTO handles external runs.
            chiefs = {c.attempt()['initiator'], 'cto'}
        else:
            chiefs = {responsible(q)}
        allowed = set(also) | (chiefs if boss else set())
        # QA can replay its event after the session ends.
        session = "kind='open_session'" if c.replay else OPEN_SESSION
        if open_session_qa and q and c.qid_rows('attempt', session):
            allowed.add('qa')
        need(c.a.actor in allowed, f'unauthorized: {c.a.actor}')
    return check


def from_args(c):
    return c.question()


def from_attempt(c):
    return c.question_of(c.attempt())


# --- Commands ---

def cmd_init(c):
    need(c.a.limit == c.limit(), f'current quota limit is {c.limit()}. Only set-limit can change it')
    return {'limit': c.limit(), 'sqlite_version': sqlite3.sqlite_version}


def cmd_set_limit(c):

    c.run('UPDATE quota SET "limit"=?', c.a.limit)
    return {'limit': c.a.limit, 'used': c.places()}


def add_lines(c, root, project):
    seen = set()
    for text in c.a.line or []:
        try:
            line = json.loads(text)
            values = {name: line.pop(name) for name in ('id', 'kind', 'purpose', 'count')}
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            raise Refused(f'budget line requires JSON with id, kind, purpose and count: {text[:80]}')
        values.update({name: line.pop(name, None)
                       for name in ('avatar', 'harness', 'model', 'effort')})
        need(not line, f'unexpected budget line fields: {sorted(line)}')
        need(values['kind'] in ('planned', 'reserve'), 'kind must be planned or reserve')
        need(type(values['count']) is int and values['count'] >= 0, 'count must be a nonnegative integer')
        need(all(type(values[name]) is str and values[name] for name in ('id', 'purpose')),
             'id and purpose must be nonempty strings')
        need(all(type(values[name]) in (str, type(None))
                 for name in ('avatar', 'harness', 'model', 'effort')), 'run configuration fields must be strings or null')
        need(values['id'] != 'extra', 'id extra is reserved for the budget exception')
        need(values['id'] not in seen, f"duplicate budget line ID: {values['id']}")
        seen.add(values['id'])
        c.run('DELETE FROM budget_line WHERE root_task_id=? AND id=?', root, values['id'])
        c.insert('budget_line', project_id=project, root_task_id=root,
                 plan_version=c.a.plan_version, decision_ref=c.a.decision_ref, **values)
    for text in c.a.over_quota or []:
        grant_id, _, limit = text.partition('=')
        need(grant_id and limit.isdecimal() and int(limit) > 0, '--over-quota ID=LIMIT')
        need(c.a.decision_ref, 'over_quota requires --decision-ref')
        c.insert('grant', grant_id=grant_id, project_id=project, root_task_id=root,
                 kind='over_quota', limit=int(limit), used=0, decision_ref=c.a.decision_ref)


INVOLVED = {'true': 1, 'false': 0, 'unknown': None}


def participants(names):

    unknown = sorted(set(names or ()) - set(CREW))
    need(not unknown, f'unknown team members: {unknown}')
    return ','.join(name for name in CREW if not names or name in ('owner', 'cto', *names))


def check_member(c):
    need(c.a.actor in CREW, f'unauthorized: {c.a.actor} is not on the team')
    a = c.a
    if a.command in ('init', 'backup', 'set-limit', 'add-task'):
        return
    if c.root:
        root = c.root
    elif getattr(a, 'root_task', None):
        root = a.root_task
    elif getattr(a, 'question', None):
        root = c.question()['root_task_id']
    elif getattr(a, 'external', False):
        raise Refused('external requires --root-task and --purpose')
    elif a.command == 'grant-retry':
        raise Refused('specify --question and --version')
    elif getattr(a, 'reservation', None):
        root = c.attempt()['root_task_id']
    elif a.command == 'ack-notice':
        notice = c.one('SELECT root_task_id FROM notice WHERE notice_id=?', a.notice)
        need(notice, 'unknown notice')
        root = notice[0]
    else:
        raise Refused('root task required')
    task = c.task(root)
    need(a.actor in task['participants'].split(','), f'unauthorized: {a.actor} is not a task participant')


def cmd_add_task(c):
    a = c.a
    need(not c.one('SELECT 1 FROM task WHERE root_task_id=?', a.root_task), 'task already exists')
    due = stamp(parse_time(a.due_at)) if a.due_at else None
    c.insert('task', root_task_id=a.root_task, project_id=a.project, involved=INVOLVED[a.involved],
             plan_version=a.plan_version, due_at=due, participants=participants(a.participant))
    c.root = a.root_task
    add_lines(c, a.root_task, a.project)
    return {'root_task_id': a.root_task}


def cmd_set_budget(c):
    a = c.a
    task = c.task(a.root_task)
    need(a.plan_version > task['plan_version'], 'a newer plan_version is required')
    c.run('UPDATE task SET plan_version=? WHERE root_task_id=?', a.plan_version, a.root_task)
    if a.involved:
        c.run('UPDATE task SET involved=? WHERE root_task_id=?', INVOLVED[a.involved], a.root_task)
    if a.participant:
        c.run('UPDATE task SET participants=? WHERE root_task_id=?', participants(a.participant),
              a.root_task)
    add_lines(c, a.root_task, task['project_id'])
    return {'plan_version': a.plan_version}


def path_key(value):
    return '/'.join(unicodedata.normalize('NFC', part).casefold()
                    for part in re.split(r'[/\\\\]', value) if part not in ('', '.'))


def check_artifact(c, project, value, include_questions):
    rows = c.all('SELECT path FROM answer WHERE project_id=?', project)
    if include_questions:
        rows += c.all('SELECT question_path FROM question WHERE project_id=?', project)
    key = path_key(value)
    need(key and all(path_key(row[0]) != key for row in rows), 'document path already in use')


def cmd_open(c):
    a = c.a
    task = c.task(a.root_task)
    need(task['project_id'] == a.project, 'project mismatch')
    check_artifact(c, a.project, a.question_path, False)
    others = c.all('SELECT * FROM question WHERE project_id=? AND task_id=? AND question_id=?',
                   a.project, a.task, a.question)
    need(not any(row['active'] for row in others), 'previous version is still active')
    need(all(a.version > row['version'] for row in others), 'version must be newer than the previous version')
    need(all(row['root_task_id'] == a.root_task for row in others), 'root task mismatch')
    due_text = a.due_at or task['due_at']
    due = parse_time(due_text) if due_text else None
    check, immediate = next_check(c.now, due)
    if a.check_at and not immediate:
        check = min(filter(None, [parse_time(a.check_at), due]))
    state = 'question_at_cto' if a.route == 'via_cto' else 'sent_to_qa'
    c.insert('question', project_id=a.project, root_task_id=a.root_task, task_id=a.task,
             question_id=a.question, version=a.version, route=a.route, initiator=a.actor,
             state=state, holder='cto' if a.route == 'via_cto' else 'qa', next_recipient='qa',
             attempt=None, reservation_id=None, retry_count=0, retry_basis=None,
             check_at=stamp(check), checked_after_due=int(immediate),
             due_at=stamp(due) if due else None, question_path=a.question_path, active=1)
    c.key = (a.project, a.task, a.question, a.version)
    c.recount_retries()
    return {'state': state, 'check_at': stamp(check)}


def cmd_forward(c):
    q = c.question()
    need(q['active'] and q['route'] == 'via_cto', 'question is inactive or uses direct routing')
    target = {'question_at_cto': 'sent_to_qa', 'answer_at_cto': 'sent_to_architect'}.get(q['state'])
    need(target, f"cannot forward from {q['state']}")
    c.move(q, target)
    return {'state': target}


def require_reviewed(c):

    need(not c.qid_rows('answer', 'late=1 AND reviewed=0'),
         'unreviewed late answer (route-late-answer, review-late)')


def require_free(c, q):
    need(not c.qid_rows('attempt', UNFINISHED), 'previous attempt for this question is unfinished')
    require_reviewed(c)
    need(not c.one('SELECT 1 FROM answer WHERE project_id=? AND task_id=? AND question_id=? '
                   'AND version=? AND (late=0 OR applied=1)', *c.key), 'this version already has a saved answer')


def new_attempt(c, q, kind, **values):
    number = c.next_attempt()
    c.reservation = c.a.reservation
    c.insert('attempt', reservation_id=c.a.reservation, kind=kind, attempt=number,
             created_at=c.at, prev_state=q['state'], prev_attempt=q['attempt'],
             prev_reservation=q['reservation_id'], prev_basis=q['retry_basis'],
             **c.key_fields(), **values)
    c.move(q, 'taken', attempt=number, reservation_id=c.a.reservation)
    return number


def retry_right(c, q):
    """Return the retry basis and owner permission for both reserve and take."""
    basis = c.retry_basis()
    need(basis or q['state'] == 'sent_to_qa', 'no reason to retry')
    return basis, retry_permission(
        c, basis, c.recount_retries() == 0,
        dict(zip(('project_id', 'task_id', 'question_id'), c.key), attempt_no=c.next_attempt()))


def retry_permission(c, basis, first, scope):
    """Determine whether the reservation needs a first-retry decision reference or owner permission."""
    a = c.a
    if not basis:
        need(not a.permission, 'this is not a retry. No permission will be used')
        return None
    if basis == 'technical_failure' and first:
        need(a.decision_ref, 'first technical retry requires --decision-ref')
        need(not a.permission, 'the first retry does not use owner permission')
        return None
    need(a.permission, 'owner permission required (grant-retry, --permission)')
    permission = c.one('SELECT * FROM retry_permission WHERE permission_id=?', a.permission)
    need(permission and permission['used_by'] is None, 'permission missing or already used')
    need(all(permission[name] == value for name, value in scope.items()),
         'permission is for a different question, attempt number or external run key')
    return permission


def external_key(a):

    return {'project_id': a.project, 'root_task_id': a.root_task, 'task_id': a.task,
            'purpose': a.purpose, 'avatar': a.avatar}


def external_rows(c, where='1'):
    return c.all("SELECT * FROM attempt WHERE kind='external' AND project_id=? AND root_task_id=? "
                 f'AND task_id=? AND purpose=? AND avatar=? AND {where} ORDER BY rowid DESC',
                 *external_key(c.a).values())


def external_retry(c):
    """Return (basis, first_retry) for this key since the last completed run.

    An unfinished run cannot justify a retry. A retry in progress has used the one allowance.
    """
    failures, retried, owner = 0, False, False
    for row in external_rows(c, "state!='released'"):
        if row['state'] == 'finished' and row['outcome'] == 'completed':
            break
        retried = retried or bool(row['is_retry'])
        owner = owner or row['state'] == 'closed_unknown' or (
            row['state'] == 'finished' and row['outcome'] == 'cancelled')
        failures += row['state'] == 'finished' and row['outcome'] == 'technical_failure'
    if owner:
        return 'owner_only', False
    return ('technical_failure' if failures else None), failures == 1 and not retried


def spend_permission(c, permission):
    if permission:
        c.run('UPDATE retry_permission SET used_by=? WHERE permission_id=?', c.a.reservation,
              permission['permission_id'])


def move_permissions(c, since):
    """Renumber unused permissions from since onward, starting at the next attempt number."""
    rows = c.qid_rows('retry_permission', 'used_by IS NULL AND attempt_no>=?', since)
    numbers = {}
    for number, row in enumerate(sorted(rows, key=lambda row: row['attempt_no']),
                                 c.next_attempt()):
        c.run('UPDATE retry_permission SET attempt_no=? WHERE permission_id=?', number,
              row['permission_id'])
        numbers[row['permission_id']] = number
    return numbers


def cmd_take(c):
    q = c.question()
    need(q['active'] and q['state'] == 'sent_to_qa', f"cannot take from {q['state']}")
    require_free(c, q)
    basis, permission = retry_right(c, q)
    number = new_attempt(
        c, q, 'open_session', state='started', avatar='qa', started_at=c.at,
        is_retry=int(bool(basis)), permission_id=c.a.permission,
        decision_ref=c.a.decision_ref or (permission and permission['decision_ref']))
    spend_permission(c, permission)
    c.recount_retries()
    result = {'state': 'taken', 'attempt': number}
    moved = move_permissions(c, number)
    if moved:
        result['permissions_moved'] = moved
    return result


def choose_budget(c, task, purpose):
    """Choose a budget line or apply the one-time exception."""
    a = c.a
    free, total_left = [], 0
    lines = c.all('SELECT * FROM budget_line WHERE root_task_id=?', task['root_task_id'])
    fields = ('avatar', 'harness', 'model', 'effort')
    approved = any(line['purpose'] == purpose and all(line[k] == getattr(a, k) for k in fields)
                   for line in lines)
    eligible = False
    for line in lines:
        used = c.one(f"SELECT COUNT(*) FROM attempt WHERE root_task_id=? AND {RUNS} AND "
                     "budget_source=? AND state!='released'", task['root_task_id'], line['id'])[0]
        left = max(0, line['count'] - used)
        total_left += left
        if line['purpose'] == purpose and a.line in (None, line['id']) and all(
                line[k] in (None, getattr(a, k)) for k in fields):
            eligible = True
            if left and approved:
                free.append(line['id'])
    if free:
        need(len(free) == 1, f'multiple budget lines match. Specify --line: {free}')
        return free[0], None
    need(total_left == 0, f'no matching budget line for purpose={purpose} with this configuration. '
                          'The task still has funds. Get approval for a revised budget')
    need(task['involved'] == 0, 'budget exhausted with owner involved. Get approval (set-budget)')
    need(a.reason, 'a budget exception requires --reason and a notice to the owner')
    need(approved and eligible, 'a budget exception requires an approved configuration for this purpose')
    grant = c.one("SELECT * FROM \"grant\" WHERE root_task_id=? AND kind='extra'",
                  task['root_task_id'])
    if grant is None:
        grant_id = f"extra:{task['root_task_id']}"
        c.insert('grant', grant_id=grant_id, project_id=task['project_id'],
                 root_task_id=task['root_task_id'], kind='extra', limit=1, used=0,
                 decision_ref=a.reason)
    else:
        need(grant['used'] < grant['limit'], 'budget exception already used')
        grant_id = grant['grant_id']
    c.run('UPDATE "grant" SET used=used+1 WHERE grant_id=?', grant_id)
    return 'extra', grant_id


WAITING = 'parent is still waiting (resume-parent)'


def check_task(c, task):
    need(task['involved'] is not None, 'owner involvement is unknown')
    need(c.a.plan_version == task['plan_version'], 'stale plan_version')


def take_place(c, root):
    """Use a quota slot or a one-time allowance to exceed the quota."""
    if c.places() < c.limit():
        return None
    grant_id = c.a.over_quota
    need(grant_id, 'no free quota slot')
    grant = c.one("SELECT * FROM \"grant\" WHERE grant_id=? AND kind='over_quota' AND "
                  'root_task_id=?', grant_id, root)
    need(grant and grant['used'] < grant['limit'], 'over_quota was never granted or has been exhausted')
    c.run('UPDATE "grant" SET used=used+1 WHERE grant_id=?', grant_id)
    return grant_id


def parent_id(c):
    a = c.a
    if not a.parent_run_id:
        need(not a.parent_harness, '--parent-harness requires --parent-run-id')
        return None
    rows = c.all('SELECT reservation_id FROM attempt WHERE run_id=? AND (? IS NULL OR harness=?)',
                 a.parent_run_id, a.parent_harness, a.parent_harness)
    need(rows, 'no parent with this run_id in the log')
    need(len(rows) == 1, 'ambiguous parent. Specify --parent-harness')
    return rows[0][0]


def run_values(c):
    a = c.a
    return dict(state='reserved', avatar=a.avatar, harness=a.harness, planned_model=a.model,
                planned_effort=a.effort, parent_reservation_id=parent_id(c),
                plan_version=a.plan_version, blocker=a.blocker)


def external_task(c):
    a = c.a
    need(a.question is None and a.version is None,
         'external runs have no question. Omit --question and --version')
    need(a.purpose not in ('consult', 'retry'), 'consultation and retry are available only through a question')
    task = c.task(a.root_task)
    need(task['project_id'] == a.project, 'project mismatch')
    return task


def reserve_external(c):

    a = c.a
    need(a.root_task and a.purpose, 'external requires --root-task and --purpose')
    task = external_task(c)
    check_task(c, task)
    before = None
    if a.resume_run_id:
        before = c.one(f'SELECT reservation_id, ({OCCUPIED}) AS busy FROM attempt WHERE run_id=? AND harness=? AND '
                       "kind='external' AND root_task_id=?", a.resume_run_id, a.harness, a.root_task)
        need(before, 'run to resume was not found in the log')
        need(not before['busy'], 'run to resume still occupies a slot')
        need(not c.one('SELECT 1 FROM continuation WHERE resolved=0 AND parent_reservation_id=?',
                       before['reservation_id']), WAITING)
    # The key identifies a parent retry. --resume-run-id is only a reference.
    need(not external_rows(c, 'reservation_id IN (SELECT parent_reservation_id FROM continuation WHERE '
                              'resolved=0)'), WAITING)
    # Keep owner permission unused while the previous run is live or its end is unknown.
    need(not external_rows(c, "(state='unknown' OR (state='closed_unknown' AND alive=1))"),
         'previous run for this key is unfinished')
    basis, first = external_retry(c)
    permission = retry_permission(c, basis, first, external_key(a))
    source, extra_grant = choose_budget(c, task, 'retry' if basis else a.purpose)
    quota_grant = take_place(c, a.root_task)
    c.reservation = a.reservation
    c.insert('attempt', reservation_id=a.reservation, kind='external', project_id=a.project,
             root_task_id=a.root_task, task_id=a.task, initiator=a.actor, created_at=c.at,
             budget_source=source, purpose=a.purpose, is_retry=int(bool(basis)),
             decision_ref=a.decision_ref or (permission and permission['decision_ref']),
             permission_id=a.permission, extra_grant_id=extra_grant, quota_grant_id=quota_grant,
             resumes_reservation_id=before['reservation_id'] if before else None, **run_values(c))
    spend_permission(c, permission)
    return claimed({'attempt_state': 'reserved', 'budget_source': source}, extra_grant)


def claimed(result, extra_grant):
    result['call_allowed'] = True
    if extra_grant:
        result['notify_owner'] = 'budget exception used'
    return result


def cmd_reserve(c):
    a = c.a
    if a.external:
        return reserve_external(c)
    need(not (a.root_task or a.purpose or a.resume_run_id),
         '--root-task, --purpose and --resume-run-id require --external')
    q = c.question()
    task = c.task(q['root_task_id'])
    need(q['active'], 'inactive version')
    need(q['state'] in ('sent_to_qa', 'retry_pending'), f"cannot reserve from {q['state']}")
    check_task(c, task)
    require_free(c, q)

    need(not c.qid_rows('attempt', 'reservation_id IN (SELECT parent_reservation_id FROM continuation WHERE '
                        'resolved=0)'), WAITING)
    basis, permission = retry_right(c, q)
    purpose = 'retry' if basis else 'consult'
    source, extra_grant = choose_budget(c, task, purpose)
    quota_grant = take_place(c, q['root_task_id'])
    number = new_attempt(
        c, q, 'run', budget_source=source, purpose=purpose, is_retry=int(bool(basis)),
        decision_ref=a.decision_ref or (permission and permission['decision_ref']),
        extra_grant_id=extra_grant, quota_grant_id=quota_grant, permission_id=a.permission,
        **run_values(c))
    spend_permission(c, permission)
    c.recount_retries()
    return claimed({'state': 'taken', 'attempt': number, 'budget_source': source}, extra_grant)


def run_attempt(c, *states):
    attempt = c.attempt()
    need(attempt['kind'] != 'open_session', 'command does not apply to an open session')
    need(attempt['state'] in states, f"invalid transition from {attempt['state']}")
    return attempt


def cmd_confirm(c):
    attempt = run_attempt(c, 'reserved', 'unknown')
    c.question_of(attempt)
    need(c.a.harness == attempt['harness'], 'harness differs from the reservation')
    need(attempt['run_id'] in (None, c.a.run_id), 'a different run_id is already on record')
    c.update_attempt(state='started', run_id=c.a.run_id, outcome=None,
                     started_at=attempt['started_at'] or c.at)
    return {'attempt_state': 'started'}


def cmd_mark_unknown(c):
    attempt = run_attempt(c, 'reserved', 'started')
    c.question_of(attempt)
    c.update_attempt(state='unknown')
    return {'attempt_state': 'unknown'}


def cmd_finish(c):
    a = c.a
    attempt = run_attempt(c, 'started', 'unknown')
    q = c.question_of(attempt)
    need(attempt['run_id'] is None or a.run_id in (None, attempt['run_id']), 'run_id mismatch')
    run_id = attempt['run_id'] or a.run_id
    if a.outcome == 'undetermined':
        # Keep the slot and charge until reconciliation or owner-close confirms the outcome.
        c.update_attempt(state='unknown', run_id=run_id, outcome=a.outcome, evidence=a.evidence)
        return {'attempt_state': 'unknown'}
    need(run_id, 'specify --run-id to confirm the end of the run')
    need(a.children_confirmed and c.children_ended(attempt['reservation_id']),
         'cannot confirm that all child runs have ended')
    move = c.on_this_attempt(q, attempt) and a.outcome == 'technical_failure'
    c.update_attempt(state='finished', run_id=run_id, outcome=a.outcome, evidence=a.evidence,
                     finished_at=c.at, end_confirmed=1)
    if move:
        c.move(q, 'retry_pending', retry_basis='technical_failure')
    return {'attempt_state': 'finished'}


def cmd_release(c):
    a = c.a
    attempt = run_attempt(c, 'reserved', 'unknown')
    q = c.question_of(attempt)
    need(attempt['run_id'] is None and attempt['started_at'] is None,
         'start already confirmed. Cannot release')
    need(not c.one("SELECT 1 FROM event WHERE reservation_id=? AND command IN ('answer','refuse')",
                   attempt['reservation_id']), 'QA answered this reservation, so the call took place')
    move = c.on_this_attempt(q, attempt)
    c.update_attempt(state='released', evidence=a.evidence, finished_at=c.at)
    for column in ('extra_grant_id', 'quota_grant_id'):
        if attempt[column]:
            c.run('UPDATE "grant" SET used=used-1 WHERE grant_id=?', attempt[column])
    if move:
        c.move(q, attempt['prev_state'], attempt=attempt['prev_attempt'],
               reservation_id=attempt['prev_reservation'], retry_basis=attempt['prev_basis'])
    result = {'attempt_state': 'released'}
    if q:
        c.recount_retries()
    permission = c.one('SELECT permission_id FROM retry_permission WHERE used_by=?',
                       attempt['reservation_id'])
    if permission:
        c.run('UPDATE retry_permission SET used_by=NULL WHERE permission_id=?', permission[0])
        result['permission_returned'] = {
            'permission_id': permission[0],
            'note': 'no call took place. Owner approval remains unused'}
        if q:  # External runs have no attempt number.
            result['permission_returned']['attempt_no'] = move_permissions(
                c, attempt['attempt'])[permission[0]]
    return result


def cmd_answer(c):
    a = c.a
    attempt = c.attempt()
    q = c.question_of(attempt)
    need(q, 'external run has no question to answer')
    need(a.version == attempt['version'], 'answer version differs from the reservation')
    need(not c.answered(a.reservation), 'answer already published for this attempt')
    check_artifact(c, q['project_id'], a.path, True)
    on_time = (q['state'] == 'taken' and q['active'] == 1
               and q['reservation_id'] == a.reservation)
    c.insert('answer', attempt=attempt['attempt'], reservation_id=a.reservation, author=a.actor,
             at=c.at, path=a.path, fingerprint=a.fingerprint,
             current=int(q['attempt'] == attempt['attempt']), late=int(not on_time),
             **c.key_fields())
    if on_time:
        c.move(q, 'answer_at_cto' if q['route'] == 'via_cto' else 'sent_to_architect')
    result = {'late': not on_time}
    if attempt['state'] == 'released':
        result['notify_owner'] = 'E3: an answer to a released reservation confirms a call. Record late-info'
    return result


def cmd_route_late_answer(c):
    """Route a late answer for review. A closed version keeps its state."""
    q = c.question()
    answer = c.one('SELECT * FROM answer WHERE project_id=? AND task_id=? AND question_id=? AND '
                   'version=? AND attempt=? AND late=1 AND routed=0', *c.key, c.a.attempt)
    need(answer, 'no unreviewed late answer for this attempt')
    c.run('UPDATE answer SET routed=1 WHERE reservation_id=?', answer['reservation_id'])
    c.reservation = answer['reservation_id']
    if c.a.info_only or not q['active'] or q['state'] not in ('retry_pending', 'sent_to_qa'):
        return {'state': q['state'], 'attempt': answer['attempt'], 'next': 'review-late'}
    target = 'answer_at_cto' if q['route'] == 'via_cto' else 'sent_to_architect'
    c.move(q, target, attempt=answer['attempt'], reservation_id=answer['reservation_id'])
    return {'state': target, 'attempt': answer['attempt']}


def routed_for_decision(c, reservation):
    """Only routing an answer for use changes the question state in route-late-answer."""
    return c.one("SELECT 1 FROM event WHERE command='route-late-answer' AND reservation_id=? "
                 "AND from_state != to_state", reservation) is not None


def cmd_review_late(c):
    """Review a routed answer to a closed version. On the CTO route the CTO reviews first, then the architect."""
    a = c.a
    q = c.question()
    answer = c.one('SELECT * FROM answer WHERE project_id=? AND task_id=? AND question_id=? AND '
                   'version=? AND attempt=? AND late=1', *c.key, a.attempt)
    need(answer, 'no late answer for this attempt')
    need(answer['routed'], 'answer has not been routed for review (route-late-answer)')
    need(not (q['active'] and q['reservation_id'] == answer['reservation_id'] and
              q['state'] in ('sent_to_architect', 'answer_at_cto') and
              routed_for_decision(c, answer['reservation_id'])), 'answer is on its way to decide')
    need(not answer['reviewed'], 'answer already reviewed')
    c.reservation = answer['reservation_id']
    if a.actor == 'cto':
        need(answer['cto_verdict'] is None, 'CTO review already recorded')
        c.run('UPDATE answer SET cto_verdict=? WHERE reservation_id=?', a.verdict, c.reservation)
        return {'reviewed': False, 'next': 'review-late (architect)'}
    need(q['route'] != 'via_cto' or answer['cto_verdict'], 'CTO review required first')
    c.run('UPDATE answer SET reviewed=1, verdict=? WHERE reservation_id=?', a.verdict,
          c.reservation)
    return {'reviewed': True, 'verdict': a.verdict}


def cmd_decide(c):
    q = c.question()
    need(q['active'] and q['state'] == 'sent_to_architect', f"cannot decide from {q['state']}")
    c.insert('decision', author=c.a.actor, at=c.at, basis=c.a.basis, **c.key_fields())
    c.run('UPDATE answer SET applied=1, reviewed=1 WHERE reservation_id=? AND '
          '(late=0 OR ?)',
          q['reservation_id'], routed_for_decision(c, q['reservation_id']))
    c.move(q, 'checked')
    return {'state': 'checked'}


def cmd_refuse(c):
    q = c.question()
    need(q['active'], 'inactive version')
    if c.a.actor == 'cto':
        need(q['state'] == 'question_at_cto', 'CTO may refuse only before forwarding to QA')
        need(not c.a.reservation, 'no reservation exists before forwarding to QA. Omit --reservation')
        target = 'sent_to_architect'
    else:
        need(q['state'] == 'taken', 'QA may refuse only from taken')
        need(c.a.reservation == q['reservation_id'],
             'QA must refuse the current attempt (--reservation)')
        target = 'answer_at_cto' if q['route'] == 'via_cto' else 'sent_to_architect'
    c.move(q, target)
    return {'state': target, 'basis': c.a.basis}


def cmd_cancel(c):
    q = c.question()
    need(q['active'] and q['state'] not in ('checked', 'cancelled', 'closed_unanswered'),
         'version already closed')
    c.move(q, 'cancelled')
    return {'state': 'cancelled', 'basis': c.a.basis}


def cmd_close_unanswered(c):
    q = c.question()
    need(q['active'] and q['state'] == 'retry_pending', 'allowed only from retry_pending')
    require_reviewed(c)
    c.move(q, 'closed_unanswered')
    return {'state': 'closed_unanswered', 'basis': c.a.basis}


def cmd_save_continuation(c):
    a = c.a
    q = c.question()
    need(q['active'], 'inactive version')
    need(c.places() >= c.limit(), 'free slots available. No need to wait')
    parent = parent_id(c)
    where = 'project_id=? AND task_id=? AND question_id=? AND version=?'
    need(not c.one(f'SELECT 1 FROM continuation WHERE {where} AND resolved=0', *c.key),
         'continuation is already waiting')
    c.run(f'DELETE FROM continuation WHERE {where} AND resolved=1', *c.key)
    c.insert('continuation', parent_reservation_id=parent, saved_state=a.saved_state,
             waiting_on=a.waiting_on, **c.key_fields())
    return {'saved': True}


def cmd_resume_parent(c):

    c.question()
    row = c.one('SELECT * FROM continuation WHERE project_id=? AND task_id=? AND question_id=? '
                'AND version=?', *c.key)
    need(row, 'no saved continuation')
    need(not row['resolved'], 'wait condition already resolved')
    need(c.places() < c.limit(), 'no slot has opened up. Keep waiting')
    c.run('UPDATE continuation SET resolved=1 WHERE project_id=? AND task_id=? AND '
          'question_id=? AND version=?', *c.key)
    parent = c.one('SELECT harness, run_id FROM attempt WHERE reservation_id=?', row['parent_reservation_id'])
    return {'parent_run_id': parent['run_id'], 'parent_harness': parent['harness'], 'saved_state': row['saved_state']}


def grant_external(c):

    a = c.a
    need(a.root_task and a.purpose and a.avatar,
         'external requires --root-task, --purpose and --avatar')
    need(a.attempt is None, 'external runs have no attempt number. Omit --attempt')
    external_task(c)
    basis, first = external_retry(c)
    need(basis and not first, 'owner permission is not required for this key now')
    key = external_key(a)
    need(not c.one('SELECT 1 FROM retry_permission WHERE used_by IS NULL '
                   'AND project_id=? AND root_task_id=? AND task_id=? AND purpose=? AND avatar=?',
                   *key.values()), 'permission already exists for this key')
    c.insert('retry_permission', permission_id=a.permission, decision_ref=a.decision_ref,
             author=a.actor, used_by=None, **key)
    return {'permission_id': a.permission}


def cmd_grant_retry(c):
    a = c.a
    if a.external:
        return grant_external(c)
    need(not (a.root_task or a.purpose or a.avatar),
         '--root-task, --purpose and --avatar require --external')
    need(a.question and a.version is not None and a.attempt is not None,
         'specify --question, --version and --attempt')
    q = c.question()
    need(q['active'], 'inactive version')
    need(a.attempt == c.next_attempt(), f'next attempt number: {c.next_attempt()}')
    need(not c.qid_rows('retry_permission', 'used_by IS NULL AND attempt_no=?', a.attempt),
         'permission already exists for this attempt number')
    c.insert('retry_permission', permission_id=a.permission, project_id=q['project_id'],
             root_task_id=q['root_task_id'], task_id=q['task_id'], question_id=q['question_id'],
             attempt_no=a.attempt, decision_ref=a.decision_ref, author=a.actor, used_by=None)
    return {'permission_id': a.permission, 'attempt_no': a.attempt}


def cmd_owner_close(c):
    a = c.a
    attempt = c.attempt()
    q = c.question_of(attempt)
    move = c.on_this_attempt(q, attempt)
    if move and attempt['state'] == 'finished' and attempt['outcome'] in ('completed', 'cancelled'):
        # Preserve the known end in the attempt while the owner moves the question out of taken.
        c.update_attempt(decision_ref=a.decision_ref, decider=a.actor, risk_note=a.risk_note)
        c.move(q, 'retry_pending', retry_basis='owner_closed_unknown')
        return {'attempt_state': 'finished'}
    need(attempt['state'] == 'unknown', f"invalid transition from {attempt['state']}")
    c.update_attempt(state='closed_unknown', alive=0, decision_ref=a.decision_ref, decider=a.actor,
                     risk_note=a.risk_note, evidence=a.basis, finished_at=c.at)
    if move:
        c.move(q, 'retry_pending', retry_basis='owner_closed_unknown')
    return {'attempt_state': 'closed_unknown'}


def cmd_late_info(c):
    a = c.a
    attempt = run_attempt(c, 'closed_unknown', 'released')
    q = c.question_of(attempt)
    started = bool(a.run_id or a.found_start)
    need(started or a.alive or a.not_called, 'no information supplied')
    need(not (a.not_called and (started or a.alive)), 'conflicting information')
    need(attempt['run_id'] is None or a.run_id in (None, attempt['run_id']), 'run_id mismatch')
    values = {'evidence': a.evidence}
    if a.run_id:
        values['run_id'] = a.run_id
    result = {}
    if attempt['state'] == 'closed_unknown':
        if a.alive:
            values.update(alive=1, end_confirmed=0)
            result['notify_owner'] = 'E3: a closed process is still running and occupies a slot again'
    elif started or a.alive:
        # Restore the charge and slot when moving from released to unknown.
        values.update(state='unknown', started_at=c.at, finished_at=None)
        result['notify_owner'] = 'E3: found evidence of a start after release. Restored the charge and slot'
        for column in ('extra_grant_id', 'quota_grant_id'):
            if attempt[column]:
                c.run('UPDATE "grant" SET used=used+1 WHERE grant_id=?', attempt[column])
                if c.one('SELECT 1 FROM "grant" WHERE grant_id=? AND used>"limit"',
                         attempt[column]):
                    result['notify_owner'] += f'. Exceeded limit for {attempt[column]}'
        if attempt['permission_id']:
            # The authorized call took place. Mark the one-time permission as used again.
            taken = c.run('UPDATE retry_permission SET used_by=? WHERE permission_id=? AND '
                          'used_by IS NULL', a.reservation, attempt['permission_id']).rowcount
            if not taken:
                result['notify_owner'] += '. Another reservation already used this permission'
            if q:
                move_permissions(c, c.next_attempt())
    c.update_attempt(**values)
    if q:
        c.recount_retries()
    attempt = c.attempt()
    result.update(attempt_state=attempt['state'], alive=attempt['alive'])
    return result


def cmd_confirm_end(c):
    a = c.a
    attempt = run_attempt(c, 'closed_unknown')
    c.question_of(attempt)
    need(not attempt['end_confirmed'], 'end already confirmed')
    need(a.children_confirmed and c.children_ended(attempt['reservation_id']),
         'cannot confirm that all child runs have ended')
    c.update_attempt(alive=0, end_confirmed=1, evidence=a.evidence, finished_at=c.at)
    return {'attempt_state': 'closed_unknown', 'alive': 0}


def cmd_end_session(c):
    a = c.a
    attempt = c.attempt()
    need(attempt['kind'] == 'open_session', 'expected an open session')
    need(attempt['state'] in ('started', 'unknown'), 'session already closed')
    q = c.question_of(attempt)
    if a.outcome == 'unknown':
        c.update_attempt(state='unknown', outcome='unknown', evidence=a.evidence)
        return {'attempt_state': 'unknown'}
    outcome = {'answer': 'completed', 'failure': 'technical_failure'}
    move = c.on_this_attempt(q, attempt) and a.outcome == 'failure'
    c.update_attempt(state='finished', outcome=outcome[a.outcome], evidence=a.evidence,
                     finished_at=c.at, end_confirmed=1)
    if move:
        c.move(q, 'retry_pending', retry_basis='technical_failure')
    return {'attempt_state': 'finished'}


def cmd_set_check(c):
    a = c.a
    q = c.question()
    need(q['active'], 'inactive version')
    need(a.interval > 0, 'interval must be positive')
    due_text = a.due_at or q['due_at']
    due = parse_time(due_text) if due_text else None
    checked = q['checked_after_due'] if not a.due_at else 0
    if due is not None and c.now >= due and checked:
        check, immediate = c.now + dt.timedelta(minutes=a.interval), True
    else:
        check, immediate = next_check(c.now, due, a.interval)
    c.update_question(check_at=stamp(check), checked_after_due=int(immediate),
                      due_at=stamp(due) if due else None)
    return {'check_at': stamp(check)}


def cmd_ack_notice(c):
    row = c.one('SELECT * FROM notice WHERE notice_id=?', c.a.notice)
    need(row, 'unknown notice')
    need(row['acked_at'] is None, 'notice already acknowledged')
    c.root, c.reservation = row['root_task_id'], row['reservation_id']
    c.run('UPDATE notice SET acked_by=?, acked_at=? WHERE notice_id=?', c.a.actor, c.at,
          c.a.notice)
    return {'notice_id': c.a.notice}


def status(c):
    questions = []
    overdue = {'check_at': [], 'due_at': []}
    for q in c.all('SELECT * FROM question ORDER BY project_id, task_id, question_id, version'):
        item = dict(q)
        item['answers'] = [dict(row) for row in c.all(
            'SELECT attempt, path, fingerprint, current, late, routed, applied, reviewed, verdict, '
            'cto_verdict FROM answer WHERE project_id=? AND task_id=? AND question_id=? AND version=? ORDER BY attempt',
            q['project_id'], q['task_id'], q['question_id'], q['version'])]
        item['continuations'] = [dict(row) for row in c.all(
            'SELECT w.parent_reservation_id, p.run_id AS parent_run_id, p.harness AS parent_harness, '
            'w.saved_state, w.waiting_on, w.resolved FROM continuation w '
            'JOIN attempt p ON p.reservation_id=w.parent_reservation_id '
            'WHERE w.project_id=? AND w.task_id=? AND w.question_id=? AND w.version=?',
            q['project_id'], q['task_id'], q['question_id'], q['version'])]
        questions.append(item)
        for name in overdue:
            if q['active'] and q[name] and parse_time(q[name]) <= c.now:
                overdue[name].append({key: q[key] for key in
                                      ('project_id', 'task_id', 'question_id', 'version', name)})
    budget = [dict(row) for row in c.all(
        'SELECT b.root_task_id, b.id, b.purpose, b.count, MAX(0, b.count - (SELECT COUNT(*) FROM '
        "attempt a WHERE a.root_task_id=b.root_task_id AND a.kind!='open_session' AND a.budget_source=b.id "
        "AND a.state!='released')) AS left FROM budget_line b ORDER BY 1, 2")]
    states = {row[0]: row[1] for row in c.all(
        f'SELECT state, COUNT(*) FROM attempt WHERE {OCCUPIED} GROUP BY state')}
    spent = c.one(f"SELECT COUNT(*) FROM attempt WHERE {RUNS} AND state!='released'")[0]
    return {'questions': questions, 'places': {'used': c.places(), 'limit': c.limit(),
                                               'by_state': states},
            'spent': spent, 'budget': budget,
            'grants': [dict(row) for row in c.all('SELECT * FROM "grant" ORDER BY grant_id')],
            'open_attempts': [dict(row) for row in c.all(
                f'SELECT * FROM attempt WHERE {UNFINISHED} ORDER BY created_at, reservation_id')],
            'notices': [dict(row) for row in c.all(
                'SELECT notice_id, root_task_id, reservation_id, text, at FROM notice WHERE '
                'acked_at IS NULL ORDER BY notice_id')],
            'overdue': overdue}


# --- Argument parsing ---

def build_parser():
    parser = argparse.ArgumentParser(prog='consult', allow_abbrev=False)
    sub = parser.add_subparsers(dest='command', required=True)

    def command(name, handler, auth, *specs, event=True):
        p = sub.add_parser(name, allow_abbrev=False)
        p.add_argument('--db', required=True)
        p.add_argument('--quota-id', required=True)
        p.add_argument('--now', help='timestamp with time zone for tests and reconciliation')
        if event:
            p.add_argument('--event-id', required=True)
            p.add_argument('--actor', required=True)
        for spec in specs:
            if isinstance(spec, str):
                spec = (spec, {'required': True})
            flag, options = spec
            p.add_argument(flag, **options)
        p.set_defaults(handler=handler, auth=auth)

    def optional(flag, **options):
        return flag, options

    switch = {'action': 'store_true'}
    question = ['--project', '--task', '--question', ('--version', {'required': True, 'type': int})]
    reservation = '--reservation'
    budget = [('--plan-version', {'required': True, 'type': int}),
              optional('--line', action='append'), optional('--over-quota', action='append'),
              optional('--participant', action='append')]
    boss = by_question(from_args)
    attempt_boss = by_question(from_attempt)

    def claimant(c):
        if c.a.external:
            return opener(c)
        need(c.a.question and c.a.version is not None, 'specify --question and --version')
        return boss(c)

    def reviewer(c):
        allowed = ('architect', 'cto') if c.question()['route'] == 'via_cto' else ('architect',)
        need(c.a.actor in allowed, f'unauthorized: {c.a.actor}')

    def opener(c):
        need(c.a.actor not in NOT_INITIATOR, f'unauthorized: {c.a.actor}')

    limit = ('--limit', {'required': True, 'type': int})
    command('init', cmd_init, roles('owner', 'cto'), limit, '--decision-ref')
    command('backup', cmd_backup, roles('owner', 'cto'))
    command('set-limit', cmd_set_limit, roles('owner'), limit, '--decision-ref')
    command('add-task', cmd_add_task, roles('owner', 'cto'), '--project', '--root-task',
            ('--involved', {'required': True, 'choices': list(INVOLVED)}), *budget,
            optional('--due-at'), optional('--decision-ref'))
    command('set-budget', cmd_set_budget, roles('owner', 'cto'), '--root-task', *budget,
            optional('--involved', choices=list(INVOLVED)), '--decision-ref')
    command('open', cmd_open, opener, *question, '--root-task',
            ('--route', {'required': True, 'choices': ['direct', 'via_cto']}), '--question-path',
            optional('--due-at'), optional('--check-at'))
    command('forward', cmd_forward, roles('cto'), *question)
    command('take', cmd_take, roles('qa'), *question, reservation,
            optional('--decision-ref'), optional('--permission'))
    command('end-session', cmd_end_session, by_question(from_attempt, 'qa'), reservation,
            ('--outcome', {'required': True, 'choices': ['answer', 'failure', 'unknown']}),
            '--evidence')
    command('reserve', cmd_reserve, claimant, '--project', '--task', optional('--question'),
            optional('--version', type=int), optional('--external', **switch),
            optional('--root-task'), optional('--purpose'), optional('--resume-run-id'),
            reservation, '--avatar', '--harness',
            '--model', '--effort', ('--plan-version', {'required': True, 'type': int}),
            '--blocker', optional('--line'), optional('--decision-ref'), optional('--permission'),
            optional('--reason'), optional('--over-quota'), optional('--parent-run-id'), optional('--parent-harness'))
    command('confirm', cmd_confirm, attempt_boss, reservation, '--run-id', '--harness')
    command('mark-unknown', cmd_mark_unknown, attempt_boss, reservation)
    command('finish', cmd_finish, attempt_boss, reservation,
            ('--outcome', {'required': True, 'choices': [
                'completed', 'technical_failure', 'cancelled', 'undetermined']}),
            '--evidence', optional('--run-id'), optional('--children-confirmed', **switch))
    command('release', cmd_release, attempt_boss, reservation, '--evidence')
    command('answer', cmd_answer, roles('qa'), reservation,
            ('--version', {'required': True, 'type': int}), '--path', '--fingerprint')
    command('route-late-answer', cmd_route_late_answer,
            by_question(from_args, open_session_qa=True), *question, optional('--info-only', **switch),
            ('--attempt', {'required': True, 'type': int}))
    command('review-late', cmd_review_late, reviewer, *question,
            ('--attempt', {'required': True, 'type': int}),
            ('--verdict', {'required': True, 'choices': ['accepted_info', 'rejected']}), '--basis')
    command('decide', cmd_decide, roles('architect'), *question, '--basis')
    command('refuse', cmd_refuse, roles('cto', 'qa'), *question, '--basis',
            optional('--reservation'))
    command('cancel', cmd_cancel, by_question(from_args, 'owner', 'cto'), *question, '--basis')
    command('close-unanswered', cmd_close_unanswered, by_question(from_args, 'owner'), *question,
            '--basis')
    command('save-continuation', cmd_save_continuation, boss, *question, '--parent-run-id',
            optional('--parent-harness'), '--saved-state', '--waiting-on')
    command('resume-parent', cmd_resume_parent, boss, *question)
    command('grant-retry', cmd_grant_retry, roles('owner'), '--project', '--task',
            optional('--question'), optional('--version', type=int),
            optional('--attempt', type=int), optional('--external', **switch),
            optional('--root-task'), optional('--purpose'), optional('--avatar'),
            '--permission', '--decision-ref')
    command('owner-close', cmd_owner_close, roles('owner'), reservation, '--decision-ref',
            '--risk-note', '--basis')
    command('late-info', cmd_late_info, by_question(from_attempt, open_session_qa=True),
            reservation, '--evidence', optional('--run-id'), optional('--found-start', **switch),
            optional('--alive', **switch), optional('--not-called', **switch))
    command('confirm-end', cmd_confirm_end, by_question(from_attempt, open_session_qa=True),
            reservation, '--evidence', optional('--children-confirmed', **switch))
    command('set-check', cmd_set_check, by_question(from_args, open_session_qa=True), *question,
            optional('--due-at'), optional('--interval', type=int, default=CHECK_EVERY))
    command('ack-notice', cmd_ack_notice, roles('owner'),
            ('--notice', {'required': True, 'type': int}))
    command('status', None, None, event=False)
    return parser


def event_payload(args):
    data = {name: value for name, value in vars(args).items()
            if name not in ('db', 'event_id', 'now', 'handler', 'auth')}
    return json.dumps(data, sort_keys=True, ensure_ascii=False)


def check_values(args):

    for name, value in vars(args).items():
        flag = '--' + name.replace('_', '-')
        for text in value if isinstance(value, list) else [value]:
            if isinstance(text, str):
                need(text.strip(), f'empty value for {flag}')
                need(name == 'db' or len(text) <= TEXT_LIMIT,
                     f'{flag}: more than {TEXT_LIMIT} characters. Supply a reference or ID')
    need(getattr(args, 'limit', None) is None or args.limit > 0, '--limit: expected a positive integer')
    for name in ('path', 'question_path'):
        value = getattr(args, name, None)
        if value is not None:
            need(not value.startswith(('/', '~', '\\')) and ':' not in value
                 and '..' not in re.split(r'[/\\]', value),
                 f'--{name.replace("_", "-")}: expected a relative path without ..')
    fingerprint = getattr(args, 'fingerprint', None)
    need(fingerprint is None or re.fullmatch('[0-9a-fA-F]{64}', fingerprint),
         '--fingerprint: expected a SHA-256 digest of 64 hexadecimal digits')


def metadata(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def ancestors(path):
    """Check every component up to the filesystem root. Allow three standard Darwin symlinks."""
    need(path.is_absolute(), 'expected an absolute path')
    aliases = {pathlib.Path('/' + name): pathlib.Path('/private') / name
               for name in ('tmp', 'var', 'etc')}
    for folder in reversed(path.parents):
        info = metadata(folder)
        need(info, 'missing database directory or configuration directory')
        if stat.S_ISLNK(info.st_mode):
            need(folder != path.parent and folder in aliases and info.st_uid == 0
                 and folder.resolve() == aliases[folder], 'symlink in path')
            ancestors(aliases[folder] / 'entry')
            continue
        need(stat.S_ISDIR(info.st_mode), 'expected a directory')
        if folder == path.parent:
            continue
        need(info.st_uid in (0, os.getuid()), 'directory belongs to another user')
        sticky = (folder.resolve() in (pathlib.Path('/tmp').resolve(), pathlib.Path('/private/tmp'))
                  and info.st_uid == 0 and info.st_mode & stat.S_ISVTX)
        need(not info.st_mode & 0o022 or sticky, 'a parent directory allows group or other users to write')


def plain(info, what):
    need(stat.S_ISREG(info.st_mode), f'{what}: symlink or non-regular file')
    need(info.st_uid == os.getuid(), f'{what} belongs to another user')
    need(info.st_nlink == 1, f'{what}: hard link')


def configured_path(quota):
    config = pathlib.Path.home() / '.config/crew/consult.json'
    ancestors(config)
    directory = config.parent.stat()
    need(directory.st_uid == os.getuid() and not directory.st_mode & 0o022,
         'untrusted configuration directory')
    info = metadata(config)
    need(info, 'missing quota_id configuration')
    plain(info, 'configuration file')
    need(not info.st_mode & 0o022, 'group or other users can write to the configuration file')
    try:
        mapping = json.loads(config.read_text(encoding='utf-8'))
    except (ValueError, RecursionError) as error:
        raise Refused('invalid configuration JSON') from error
    need(isinstance(mapping, dict) and isinstance(mapping.get(quota), str),
         'no mapping for quota_id')
    need('\x00' not in mapping[quota], 'invalid path in configuration')
    return pathlib.Path(mapping[quota])


def check_location(path):
    ancestors(path)
    real = path.resolve()
    need(not any(part.lower().startswith(CLOUD) for part in real.parts), 'cloud storage directory')
    home = pathlib.Path.home().resolve()
    for folder in real.parents:
        if folder == home or folder in home.parents:
            break
        need(not any((folder / mark).exists() for mark in PROJECT_MARKS),
             f'database directory inside project {folder}')
    directory = path.parent.stat()
    need(directory.st_uid == os.getuid(), 'database directory belongs to another user')
    info = metadata(path)
    if info:
        plain(info, 'database file')
    return directory, info


def binding(args):
    path = pathlib.Path(args.db)
    need(path.is_absolute(), '--db: expected an absolute path')
    config = configured_path(args.quota_id)
    directory, chosen = check_location(config)
    _, specified = check_location(path) if path != config else (directory, chosen)
    if specified or chosen:
        need(chosen and specified and os.path.samestat(chosen, specified),
             'database path differs from the configuration')
    else:
        need(args.command == 'init', 'missing database. Only init can create it')
        need(path.parent.samefile(config.parent) and path_key(path.name) == path_key(config.name),
             'database path differs from the configuration')
    warnings = []
    if stat.S_IMODE(directory.st_mode) != 0o700:
        warnings.append('database directory must have mode 0700')
    if chosen and stat.S_IMODE(chosen.st_mode) != 0o600:
        warnings.append('database file must have mode 0600')
    unsafe = directory.st_mode & 0o022 or (chosen and chosen.st_mode & 0o022)
    if args.command != 'status':
        need(not warnings, ', '.join(warnings))
    return config, warnings, unsafe


@contextlib.contextmanager
def writer_lock(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError('timed out waiting for another writer')
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)


def connect(path, mode):
    uri = pathlib.Path(path).resolve().as_uri() + '?mode=' + mode
    db = sqlite3.connect(uri, uri=True, isolation_level=None, timeout=30)
    try:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA synchronous=FULL')
        db.execute('PRAGMA fullfsync=1')
        return db
    except BaseException:
        db.close()
        raise


def backup_snapshot(c, quota, manual):
    directory = pathlib.Path(quota['db_path']).parent / 'backups'
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    if not (stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o700):
        raise OSError('unsafe backups directory')
    prefix = hashlib.sha256(json.dumps([quota['db_path'], quota['quota_id']]).encode()).hexdigest()
    syntax = re.compile(prefix + r'-(\d{8})T\d{12}Z-(daily|[0-9a-f]{64})\.db')
    copies = sorted(p for p in directory.iterdir() if syntax.fullmatch(p.name))
    for copy in copies:
        info = copy.lstat()
        if not (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1):
            raise OSError('unsafe file in backup set')
    now = dt.datetime.now(dt.timezone.utc)
    day = now.strftime('%Y%m%d')
    tag = hashlib.sha256(c.a.event_id.encode()).hexdigest() if manual else 'daily'
    existing = next((p for p in copies if (p.name.endswith('-' + tag + '.db') if manual
                     else syntax.fullmatch(p.name)[1] == day)), None)
    if existing is None:
        name = f'{prefix}-{now:%Y%m%dT%H%M%S%f}Z-{tag}.db'
        target = directory / name
        fd, temp = tempfile.mkstemp(dir=directory, prefix='.consult-backup-')
        os.close(fd)
        try:
            with contextlib.closing(connect(temp, 'rw')) as dest:
                c.db.backup(dest)
                if dest.execute('PRAGMA journal_mode=DELETE').fetchone()[0] != 'delete':
                    raise OSError('could not make the snapshot self-contained')
                if [r[0] for r in dest.execute('PRAGMA integrity_check')] != ['ok']:
                    raise OSError('snapshot failed integrity_check')
            os.replace(temp, target)
        finally:
            # Apple SQLite may retain -shm even after switching to DELETE successfully.
            for suffix in ('-wal', '-shm', '-journal', ''):
                pathlib.Path(temp + suffix).unlink(missing_ok=True)
        copies = sorted([*copies, target])
        existing = target
    for old in copies[:-7]:
        old.unlink()
    return existing.name


def cmd_backup(c):
    return {'backup': c.snapshot}


def execute(args):
    need(sqlite3.sqlite_version_info >= (3, 51, 3), 'SQLite 3.51.3 or later required')
    now = parse_time(args.now) if args.now else dt.datetime.now(dt.timezone.utc)
    init = args.command == 'init'
    read = args.command == 'status'
    check_values(args)
    if init:
        args.auth(Ctx(None, args, now))
    path, warnings, unsafe = binding(args)
    if unsafe:
        return {'warnings': warnings}
    lock = contextlib.nullcontext() if read else writer_lock(path.parent)
    with lock:
        if not read:
            checked, _, _ = binding(args)
            need(checked == path, 'mapping changed')
        with contextlib.closing(connect(path, 'rwc' if init else 'ro' if read else 'rw')) as db:
            c = Ctx(db, args, now)
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master")}
            fresh = init and not tables
            if fresh:
                need(db.execute('PRAGMA journal_mode=WAL').fetchone()[0] == 'wal',
                     'filesystem does not support WAL')
            else:
                need('quota' in tables, 'database is empty or unrelated')
                need(any(row[1] == 'parent_reservation_id' for row in db.execute('PRAGMA table_info(attempt)')),
                     'incompatible database schema. Version 3.5 required')
                quota = c.one('SELECT * FROM quota WHERE quota_id=?', args.quota_id)
                need(quota, 'quota_id mismatch')
                recorded = pathlib.Path(quota['db_path'])
                _, info = check_location(recorded)
                need(info and path.samefile(recorded), 'database path differs from the path recorded by init')
                if not read:
                    seen = authorize(c)
                    if not seen:
                        c.snapshot = backup_snapshot(c, quota, args.command == 'backup')
            db.execute('BEGIN' if read else 'BEGIN IMMEDIATE')
            if fresh:
                for statement in SCHEMA.split(';'):
                    db.execute(statement)
                c.insert('quota', quota_id=args.quota_id, limit=args.limit, created_at=c.at,
                         db_path=str(path.resolve()), db_mode=oct(stat.S_IMODE(path.stat().st_mode)))
            if read:
                result = {**status(c), 'warnings': warnings}
            else:
                result = apply_event(c)
            db.execute('COMMIT')
            return result


def authorize(c):
    args = c.a
    payload = event_payload(args)
    digest = hashlib.sha256(payload.encode()).hexdigest()
    seen = c.one('SELECT * FROM event WHERE event_id=?', args.event_id)
    c.replay = bool(seen) and seen['payload_hash'] == digest
    args.auth(c)
    if c.replay and seen['root_task_id']:
        c.root = seen['root_task_id']
    check_member(c)
    if seen:
        need(seen['payload_hash'] == digest, 'event_id already used with different data')
    return seen


def apply_event(c):
    args = c.a
    seen = authorize(c)
    payload = event_payload(args)
    digest = hashlib.sha256(payload.encode()).hexdigest()
    if seen:
        result = json.loads(seen['result'])
        if 'call_allowed' in result:
            result['call_allowed'] = False
        result['replayed'] = True
        return result
    result = args.handler(c)
    result['replayed'] = False
    q = c.question(c.key) if c.key else None
    row = dict(event_id=args.event_id, payload_hash=digest, payload=payload, command=args.command,
               result=json.dumps(result, ensure_ascii=False), root_task_id=c.root,
               reservation_id=c.reservation or getattr(args, 'reservation', None),
               actor=args.actor, at=c.at, from_state=c.from_state)
    if q:
        row.update({name: q[name] for name in
                    ('project_id', 'task_id', 'question_id', 'version', 'route', 'holder',
                     'next_recipient', 'attempt')}, to_state=q['state'])
    elif c.reservation:
        attempt = c.one('SELECT project_id, task_id, state FROM attempt WHERE reservation_id=?',
                        c.reservation)
        row.update(project_id=attempt['project_id'], task_id=attempt['task_id'],
                   to_state=attempt['state'])
    c.insert('event', **row)
    if 'notify_owner' in result:
        c.insert('notice', event_id=args.event_id, root_task_id=c.root, at=c.at,
                 reservation_id=row['reservation_id'], text=result['notify_owner'])
    return result


RETRY = ('retry the same command with the same event_id. If reserve returns replayed, do not '
         'make a call. Check the reservation and run release with evidence')


def main(argv=None):
    args = build_parser().parse_args(argv)
    mask = os.umask(0o077)  # Only the current user can access the database, -wal and -shm.
    try:
        output, code = {'ok': True, **execute(args)}, 0
    except (Refused, sqlite3.IntegrityError) as error:
        output, code = {'ok': False, 'error': str(error)}, 2
    except (OverflowError, UnicodeError) as error:
        output, code = {'ok': False, 'error': f'invalid value: {error}'}, 2
    except (sqlite3.Error, OSError) as error:
        name = 'sqlite' if isinstance(error, sqlite3.Error) else 'environment'
        output, code = {'ok': False, 'error': f'{name}: {error}', 'retry': RETRY}, 3
    finally:
        os.umask(mask)
    print(json.dumps(output, ensure_ascii=False))
    return code


if __name__ == '__main__':
    # Avoid terminal encoding errors after COMMIT.
    sys.stdout.reconfigure(encoding='utf-8', errors='backslashreplace')
    sys.exit(main())
