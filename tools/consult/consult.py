#!/usr/bin/env python3
"""Локальный учёт консультаций и квот. Роль --actor заявляется вызывающим. Аутентификации нет."""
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
TEXT_LIMIT = 500  # в журнале только ссылки и ID, не переписка
PROJECT_MARKS = ('.git', 'AGENTS.md', 'CLAUDE.md')
CLOUD = ('mobile documents', 'cloudstorage', 'icloud', 'dropbox', 'onedrive', 'google drive',
         'googledrive', 'my drive', 'yandex.disk', 'yandexdisk', 'nextcloud', 'box sync')

# Занятые места включают запуски по вопросу и вне вопроса. Открытая сессия места не занимает.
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
        raise Refused(f'неверное время: {text}')
    need(value.tzinfo is not None, f'время без часового пояса: {text}')
    return value.astimezone(dt.timezone.utc)


def stamp(value):
    return value.isoformat(timespec='seconds')


def next_check(now, due, every=CHECK_EVERY):
    """(check_at, это_немедленная_проверка_после_срока)."""
    if due is not None and now >= due:
        return now, True
    planned = now + dt.timedelta(minutes=every)
    return (min(planned, due) if due is not None else planned), False


class Ctx:
    def __init__(self, db, args, now):
        self.db, self.a, self.now = db, args, now
        self.at = stamp(now)
        self.key = None  # (project, task, question, version) для события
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
        need(row, f'неизвестная задача: {root}')
        self.root = root
        return row

    def question(self, key=None):
        key = key or (self.a.project, self.a.task, self.a.question, self.a.version)
        row = self.one('SELECT * FROM question WHERE project_id=? AND task_id=? AND question_id=? '
                       'AND version=?', *key)
        need(row, 'неизвестный вопрос или версия')
        if self.key is None:
            self.key, self.from_state = tuple(key), row['state']
            self.root = row['root_task_id']
        return row

    def attempt(self):
        row = self.one('SELECT * FROM attempt WHERE reservation_id=?', self.a.reservation)
        need(row, f'неизвестная заявка: {self.a.reservation}')
        self.reservation = row['reservation_id']
        return row

    def question_of(self, attempt):
        """Вопрос заявки. У запуска вне вопроса  его нет."""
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
        """Держатель и следующий адресат."""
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
        """Условие перехода вопроса у finish, release, owner-close, end-session."""
        return (q is not None and q['state'] == 'taken' and q['active'] == 1
                and q['reservation_id'] == attempt['reservation_id']
                and not self.answered(attempt['reservation_id']))

    def retry_basis(self):
        """Основание повтора по истории попыток вопроса всех версий, кроме released.

        Идём от последней до версии с полученным ответом или решением. Закрытая
        владельцем попытка и конец без ответа и без сбоя старше сбоя: иначе более поздний сбой
        (например, открытой сессии) снял бы требование разрешения владельца.
        Поздний ответ, разобранный через review-late, правил повтора не снимает.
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
                return 'no_answer'  # не сбой, новый вызов только по разрешению владельца
        return failed

    def children_ended(self, reservation):
        return self.one(
            f"SELECT 1 FROM attempt WHERE parent_reservation_id=? AND {RUNS} AND "
            "(state IN ('reserved','started','unknown') OR "
            "(state='closed_unknown' AND end_confirmed=0))", reservation) is None


def responsible(q):
    """Ответственный за вызов: CTO через CTO, инициатор при прямом."""
    return 'cto' if q['route'] == 'via_cto' else q['initiator']


# --- полномочия: проверяются до выдачи любого результата, включая replayed ---

def roles(*allowed):
    def check(c):
        need(c.a.actor in allowed, f'нет полномочий: {c.a.actor}')
    return check


def by_question(load, *also, boss=True, open_session_qa=False):
    def check(c):
        q = load(c)
        if q is None:  # запуск вне вопроса: ответственный тот, кто его заявил, или CTO
            chiefs = {c.attempt()['initiator'], 'cto'}
        else:
            chiefs = {responsible(q)}
        allowed = set(also) | (chiefs if boss else set())
        # повтор события QA получает прежний результат и после конца сессии
        session = "kind='open_session'" if c.replay else OPEN_SESSION
        if open_session_qa and q and c.qid_rows('attempt', session):
            allowed.add('qa')
        need(c.a.actor in allowed, f'нет полномочий: {c.a.actor}')
    return check


def from_args(c):
    return c.question()


def from_attempt(c):
    return c.question_of(c.attempt())


# --- команды ---

def cmd_init(c):
    need(c.a.limit == c.limit(), f'предел журнала {c.limit()}, его меняет только set-limit')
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
            raise Refused(f'строка бюджета: нужен JSON с id, kind, purpose, count: {text[:80]}')
        values.update({name: line.pop(name, None)
                       for name in ('avatar', 'harness', 'model', 'effort')})
        need(not line, f'лишние поля строки бюджета: {sorted(line)}')
        need(values['kind'] in ('planned', 'reserve'), 'kind: planned или reserve')
        need(type(values['count']) is int and values['count'] >= 0, 'count: целое от 0')
        need(all(type(values[name]) is str and values[name] for name in ('id', 'purpose')),
             'id и purpose: непустые строки')
        need(all(type(values[name]) in (str, type(None))
                 for name in ('avatar', 'harness', 'model', 'effort')), 'пара: строки или null')
        need(values['id'] != 'extra', 'id extra занят исключением')
        need(values['id'] not in seen, f"строка {values['id']} указана дважды")
        seen.add(values['id'])
        c.run('DELETE FROM budget_line WHERE root_task_id=? AND id=?', root, values['id'])
        c.insert('budget_line', project_id=project, root_task_id=root,
                 plan_version=c.a.plan_version, decision_ref=c.a.decision_ref, **values)
    for text in c.a.over_quota or []:
        grant_id, _, limit = text.partition('=')
        need(grant_id and limit.isdecimal() and int(limit) > 0, '--over-quota ID=ПРЕДЕЛ')
        need(c.a.decision_ref, 'over_quota требует --decision-ref')
        c.insert('grant', grant_id=grant_id, project_id=project, root_task_id=root,
                 kind='over_quota', limit=int(limit), used=0, decision_ref=c.a.decision_ref)


INVOLVED = {'true': 1, 'false': 0, 'unknown': None}


def participants(names):

    unknown = sorted(set(names or ()) - set(CREW))
    need(not unknown, f'нет в команде: {unknown}')
    return ','.join(name for name in CREW if not names or name in ('owner', 'cto', *names))


def check_member(c):
    need(c.a.actor in CREW, f'нет полномочий: {c.a.actor} не из команды')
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
        raise Refused('external требует --root-task и --purpose')
    elif a.command == 'grant-retry':
        raise Refused('нужны --question и --version')
    elif getattr(a, 'reservation', None):
        root = c.attempt()['root_task_id']
    elif a.command == 'ack-notice':
        notice = c.one('SELECT root_task_id FROM notice WHERE notice_id=?', a.notice)
        need(notice, 'нет такого уведомления')
        root = notice[0]
    else:
        raise Refused('требуется корневая задача')
    task = c.task(root)
    need(a.actor in task['participants'].split(','), f'нет полномочий: {a.actor} не участник задачи')


def cmd_add_task(c):
    a = c.a
    need(not c.one('SELECT 1 FROM task WHERE root_task_id=?', a.root_task), 'задача уже есть')
    due = stamp(parse_time(a.due_at)) if a.due_at else None
    c.insert('task', root_task_id=a.root_task, project_id=a.project, involved=INVOLVED[a.involved],
             plan_version=a.plan_version, due_at=due, participants=participants(a.participant))
    c.root = a.root_task
    add_lines(c, a.root_task, a.project)
    return {'root_task_id': a.root_task}


def cmd_set_budget(c):
    a = c.a
    task = c.task(a.root_task)
    need(a.plan_version > task['plan_version'], 'нужна новая plan_version')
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
    need(key and all(path_key(row[0]) != key for row in rows), 'путь документа уже занят')


def cmd_open(c):
    a = c.a
    task = c.task(a.root_task)
    need(task['project_id'] == a.project, 'чужой проект')
    check_artifact(c, a.project, a.question_path, False)
    others = c.all('SELECT * FROM question WHERE project_id=? AND task_id=? AND question_id=?',
                   a.project, a.task, a.question)
    need(not any(row['active'] for row in others), 'прежняя версия ещё активна')
    need(all(a.version > row['version'] for row in others), 'версия не новее прежней')
    need(all(row['root_task_id'] == a.root_task for row in others), 'другая корневая задача')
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
    need(q['active'] and q['route'] == 'via_cto', 'вопрос не активен или маршрут прямой')
    target = {'question_at_cto': 'sent_to_qa', 'answer_at_cto': 'sent_to_architect'}.get(q['state'])
    need(target, f"forward из {q['state']} невозможен")
    c.move(q, target)
    return {'state': target}


def require_reviewed(c):

    need(not c.qid_rows('answer', 'late=1 AND reviewed=0'),
         'есть неразобранный поздний ответ (route-late-answer, review-late)')


def require_free(c, q):
    need(not c.qid_rows('attempt', UNFINISHED), 'прежняя попытка вопроса не завершена')
    require_reviewed(c)
    need(not c.one('SELECT 1 FROM answer WHERE project_id=? AND task_id=? AND question_id=? '
                   'AND version=? AND (late=0 OR applied=1)', *c.key), 'есть сохранённый ответ этой версии')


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
    """Право на повтор, общее для reserve и take : (основание, разрешение владельца)."""
    basis = c.retry_basis()
    need(basis or q['state'] == 'sent_to_qa', 'нет основания повтора')
    return basis, retry_permission(
        c, basis, c.recount_retries() == 0,
        dict(zip(('project_id', 'task_id', 'question_id'), c.key), attempt_no=c.next_attempt()))


def retry_permission(c, basis, first, scope):
    """Решение для заявки: ничего, --decision-ref первого повтора или разрешение владельца."""
    a = c.a
    if not basis:
        need(not a.permission, 'это не повтор, разрешение не расходуется')
        return None
    if basis == 'technical_failure' and first:
        need(a.decision_ref, 'первый технический повтор требует --decision-ref')
        need(not a.permission, 'разрешение владельца для первого повтора не расходуется')
        return None
    need(a.permission, 'нужно разрешение владельца (grant-retry, --permission)')
    permission = c.one('SELECT * FROM retry_permission WHERE permission_id=?', a.permission)
    need(permission and permission['used_by'] is None, 'разрешения нет или оно использовано')
    need(all(permission[name] == value for name, value in scope.items()),
         'разрешение выдано на другой вопрос, номер попытки или ключ внешнего запуска')
    return permission


def external_key(a):

    return {'project_id': a.project, 'root_task_id': a.root_task, 'task_id': a.task,
            'purpose': a.purpose, 'avatar': a.avatar}


def external_rows(c, where='1'):
    return c.all("SELECT * FROM attempt WHERE kind='external' AND project_id=? AND root_task_id=? "
                 f'AND task_id=? AND purpose=? AND avatar=? AND {where} ORDER BY rowid DESC',
                 *external_key(c.a).values())


def external_retry(c):
    """ (основание, это_первый_повтор) по попыткам ключа после последней completed.

    Незавершённая попытка основания не даёт, но идущий повтор уже занял единственное право.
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
    """Неиспользованные разрешения с номера since встают подряд со следующего номера попытки."""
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
    need(q['active'] and q['state'] == 'sent_to_qa', f"take из {q['state']} невозможен")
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
    """Строка бюджета или единственное исключение ."""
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
        need(len(free) == 1, f'подходят несколько строк, укажите --line: {free}')
        return free[0], None
    need(total_left == 0, f'нет подходящей строки purpose={purpose} с этой парой, а бюджет задачи '
                          'не исчерпан: согласуйте бюджет')
    need(task['involved'] == 0, 'бюджет исчерпан, владелец вовлечён: нужно согласие (set-budget)')
    need(a.reason, 'исключение требует --reason и уведомления владельца')
    need(approved and eligible, 'исключение требует согласованной пары для этого назначения')
    grant = c.one("SELECT * FROM \"grant\" WHERE root_task_id=? AND kind='extra'",
                  task['root_task_id'])
    if grant is None:
        grant_id = f"extra:{task['root_task_id']}"
        c.insert('grant', grant_id=grant_id, project_id=task['project_id'],
                 root_task_id=task['root_task_id'], kind='extra', limit=1, used=0,
                 decision_ref=a.reason)
    else:
        need(grant['used'] < grant['limit'], 'исключение уже использовано')
        grant_id = grant['grant_id']
    c.run('UPDATE "grant" SET used=used+1 WHERE grant_id=?', grant_id)
    return 'extra', grant_id


WAITING = 'причина ожидания родителя не снята (resume-parent)'


def check_task(c, task):
    need(task['involved'] is not None, 'вовлечённость владельца неизвестна')
    need(c.a.plan_version == task['plan_version'], 'устаревшая plan_version')


def take_place(c, root):
    """Место в квоте или разовое превышение ."""
    if c.places() < c.limit():
        return None
    grant_id = c.a.over_quota
    need(grant_id, 'нет свободного места в квоте')
    grant = c.one("SELECT * FROM \"grant\" WHERE grant_id=? AND kind='over_quota' AND "
                  'root_task_id=?', grant_id, root)
    need(grant and grant['used'] < grant['limit'], 'over_quota не выдан или исчерпан')
    c.run('UPDATE "grant" SET used=used+1 WHERE grant_id=?', grant_id)
    return grant_id


def parent_id(c):
    a = c.a
    if not a.parent_run_id:
        need(not a.parent_harness, '--parent-harness требует --parent-run-id')
        return None
    rows = c.all('SELECT reservation_id FROM attempt WHERE run_id=? AND (? IS NULL OR harness=?)',
                 a.parent_run_id, a.parent_harness, a.parent_harness)
    need(rows, 'родитель с таким run_id не найден в журнале')
    need(len(rows) == 1, 'неоднозначный родитель: укажите --parent-harness')
    return rows[0][0]


def run_values(c):
    a = c.a
    return dict(state='reserved', avatar=a.avatar, harness=a.harness, planned_model=a.model,
                planned_effort=a.effort, parent_reservation_id=parent_id(c),
                plan_version=a.plan_version, blocker=a.blocker)


def external_task(c):
    a = c.a
    need(a.question is None and a.version is None,
         'external не связан с вопросом: --question, --version лишние')
    need(a.purpose not in ('consult', 'retry'), 'консультация и повтор только через вопрос')
    task = c.task(a.root_task)
    need(task['project_id'] == a.project, 'чужой проект')
    return task


def reserve_external(c):

    a = c.a
    need(a.root_task and a.purpose, 'external требует --root-task и --purpose')
    task = external_task(c)
    check_task(c, task)
    before = None
    if a.resume_run_id:
        before = c.one(f'SELECT reservation_id, ({OCCUPIED}) AS busy FROM attempt WHERE run_id=? AND harness=? AND '
                       "kind='external' AND root_task_id=?", a.resume_run_id, a.harness, a.root_task)
        need(before, 'возобновляемый запуск не найден в журнале')
        need(not before['busy'], 'возобновляемый запуск ещё занимает место')
        need(not c.one('SELECT 1 FROM continuation WHERE resolved=0 AND parent_reservation_id=?',
                       before['reservation_id']), WAITING)
    # повтор родителя узнаётся по ключу, --resume-run-id лишь ссылка
    need(not external_rows(c, 'reservation_id IN (SELECT parent_reservation_id FROM continuation WHERE '
                              'resolved=0)'), WAITING)
    # конец прежнего запуска неизвестен или он жив; разрешение владельца не тратится
    need(not external_rows(c, "(state='unknown' OR (state='closed_unknown' AND alive=1))"),
         'прежний запуск с этим ключом не завершён')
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
        result['notify_owner'] = 'использовано исключение бюджета'
    return result


def cmd_reserve(c):
    a = c.a
    if a.external:
        return reserve_external(c)
    need(not (a.root_task or a.purpose or a.resume_run_id),
         '--root-task, --purpose, --resume-run-id только вместе с --external')
    q = c.question()
    task = c.task(q['root_task_id'])
    need(q['active'], 'версия неактивна')
    need(q['state'] in ('sent_to_qa', 'retry_pending'), f"reserve из {q['state']} невозможен")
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
    need(attempt['kind'] != 'open_session', 'команда не применяется к открытой сессии')
    need(attempt['state'] in states, f"недопустимо из состояния {attempt['state']}")
    return attempt


def cmd_confirm(c):
    attempt = run_attempt(c, 'reserved', 'unknown')
    c.question_of(attempt)
    need(c.a.harness == attempt['harness'], 'среда не совпадает с заявкой')
    need(attempt['run_id'] in (None, c.a.run_id), 'другой run_id уже записан')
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
    need(attempt['run_id'] is None or a.run_id in (None, attempt['run_id']), 'чужой run_id')
    run_id = attempt['run_id'] or a.run_id
    if a.outcome == 'undetermined':
        # конец не подтверждён, место и расход удерживаются до сверки или owner-close
        c.update_attempt(state='unknown', run_id=run_id, outcome=a.outcome, evidence=a.evidence)
        return {'attempt_state': 'unknown'}
    need(run_id, 'конец подтверждается по run_id (--run-id)')
    need(a.children_confirmed and c.children_ended(attempt['reservation_id']),
         'не подтверждён конец всех дочерних запусков')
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
         'старт уже подтверждён, release запрещён')
    need(not c.one("SELECT 1 FROM event WHERE reservation_id=? AND command IN ('answer','refuse')",
                   attempt['reservation_id']), 'QA ответил по этой заявке: вызов был')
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
            'note': 'вызова не было, решение владельца не израсходовано'}
        if q:  # у внешнего запуска номера попытки нет
            result['permission_returned']['attempt_no'] = move_permissions(
                c, attempt['attempt'])[permission[0]]
    return result


def cmd_answer(c):
    a = c.a
    attempt = c.attempt()
    q = c.question_of(attempt)
    need(q, 'запуск вне вопроса: ответа по вопросу нет')
    need(a.version == attempt['version'], 'версия ответа не совпадает с заявкой')
    need(not c.answered(a.reservation), 'ответ этой попытки уже опубликован')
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
        result['notify_owner'] = 'E3: ответ по released, вызов был: записать late-info'
    return result


def cmd_route_late_answer(c):
    """Передача позднего ответа на проверку . Закрытая версия своего состояния не меняет."""
    q = c.question()
    answer = c.one('SELECT * FROM answer WHERE project_id=? AND task_id=? AND question_id=? AND '
                   'version=? AND attempt=? AND late=1 AND routed=0', *c.key, c.a.attempt)
    need(answer, 'нет неразобранного позднего ответа этой попытки')
    c.run('UPDATE answer SET routed=1 WHERE reservation_id=?', answer['reservation_id'])
    c.reservation = answer['reservation_id']
    if c.a.info_only or not q['active'] or q['state'] not in ('retry_pending', 'sent_to_qa'):
        return {'state': q['state'], 'attempt': answer['attempt'], 'next': 'review-late'}
    target = 'answer_at_cto' if q['route'] == 'via_cto' else 'sent_to_architect'
    c.move(q, target, attempt=answer['attempt'], reservation_id=answer['reservation_id'])
    return {'state': target, 'attempt': answer['attempt']}


def routed_for_decision(c, reservation):
    """Только передача на применение меняет состояние вопроса в событии route-late-answer."""
    return c.one("SELECT 1 FROM event WHERE command='route-late-answer' AND reservation_id=? "
                 "AND from_state != to_state", reservation) is not None


def cmd_review_late(c):
    """Разбор переданного ответа закрытой версии. Через CTO нужны записи CTO, затем архитектора."""
    a = c.a
    q = c.question()
    answer = c.one('SELECT * FROM answer WHERE project_id=? AND task_id=? AND question_id=? AND '
                   'version=? AND attempt=? AND late=1', *c.key, a.attempt)
    need(answer, 'нет позднего ответа этой попытки')
    need(answer['routed'], 'ответ не передан на проверку (route-late-answer)')
    need(not (q['active'] and q['reservation_id'] == answer['reservation_id'] and
              q['state'] in ('sent_to_architect', 'answer_at_cto') and
              routed_for_decision(c, answer['reservation_id'])), 'ответ идёт по маршруту до decide')
    need(not answer['reviewed'], 'ответ уже разобран')
    c.reservation = answer['reservation_id']
    if a.actor == 'cto':
        need(answer['cto_verdict'] is None, 'разбор CTO уже записан')
        c.run('UPDATE answer SET cto_verdict=? WHERE reservation_id=?', a.verdict, c.reservation)
        return {'reviewed': False, 'next': 'review-late (architect)'}
    need(q['route'] != 'via_cto' or answer['cto_verdict'], 'сначала нужен разбор CTO')
    c.run('UPDATE answer SET reviewed=1, verdict=? WHERE reservation_id=?', a.verdict,
          c.reservation)
    return {'reviewed': True, 'verdict': a.verdict}


def cmd_decide(c):
    q = c.question()
    need(q['active'] and q['state'] == 'sent_to_architect', f"decide из {q['state']} невозможен")
    c.insert('decision', author=c.a.actor, at=c.at, basis=c.a.basis, **c.key_fields())
    c.run('UPDATE answer SET applied=1, reviewed=1 WHERE reservation_id=? AND '
          '(late=0 OR ?)',
          q['reservation_id'], routed_for_decision(c, q['reservation_id']))
    c.move(q, 'checked')
    return {'state': 'checked'}


def cmd_refuse(c):
    q = c.question()
    need(q['active'], 'версия неактивна')
    if c.a.actor == 'cto':
        need(q['state'] == 'question_at_cto', 'CTO отказывает только до передачи QA')
        need(not c.a.reservation, 'до передачи QA заявки нет, --reservation лишний')
        target = 'sent_to_architect'
    else:
        need(q['state'] == 'taken', 'QA отказывает только из taken')
        need(c.a.reservation == q['reservation_id'],
             'отказ QA относится к текущей попытке (--reservation)')
        target = 'answer_at_cto' if q['route'] == 'via_cto' else 'sent_to_architect'
    c.move(q, target)
    return {'state': target, 'basis': c.a.basis}


def cmd_cancel(c):
    q = c.question()
    need(q['active'] and q['state'] not in ('checked', 'cancelled', 'closed_unanswered'),
         'версия уже завершена')
    c.move(q, 'cancelled')
    return {'state': 'cancelled', 'basis': c.a.basis}


def cmd_close_unanswered(c):
    q = c.question()
    need(q['active'] and q['state'] == 'retry_pending', 'только из retry_pending')
    require_reviewed(c)
    c.move(q, 'closed_unanswered')
    return {'state': 'closed_unanswered', 'basis': c.a.basis}


def cmd_save_continuation(c):
    a = c.a
    q = c.question()
    need(q['active'], 'версия неактивна')
    need(c.places() >= c.limit(), 'места не заняты, ожидание не требуется')
    parent = parent_id(c)
    where = 'project_id=? AND task_id=? AND question_id=? AND version=?'
    need(not c.one(f'SELECT 1 FROM continuation WHERE {where} AND resolved=0', *c.key),
         'продолжение уже ожидает')
    c.run(f'DELETE FROM continuation WHERE {where} AND resolved=1', *c.key)
    c.insert('continuation', parent_reservation_id=parent, saved_state=a.saved_state,
             waiting_on=a.waiting_on, **c.key_fields())
    return {'saved': True}


def cmd_resume_parent(c):

    c.question()
    row = c.one('SELECT * FROM continuation WHERE project_id=? AND task_id=? AND question_id=? '
                'AND version=?', *c.key)
    need(row, 'сохранённого продолжения нет')
    need(not row['resolved'], 'причина ожидания уже снята')
    need(c.places() < c.limit(), 'место не освободилось, причина ожидания не снята')
    c.run('UPDATE continuation SET resolved=1 WHERE project_id=? AND task_id=? AND '
          'question_id=? AND version=?', *c.key)
    parent = c.one('SELECT harness, run_id FROM attempt WHERE reservation_id=?', row['parent_reservation_id'])
    return {'parent_run_id': parent['run_id'], 'parent_harness': parent['harness'], 'saved_state': row['saved_state']}


def grant_external(c):

    a = c.a
    need(a.root_task and a.purpose and a.avatar,
         'external требует --root-task, --purpose и --avatar')
    need(a.attempt is None, 'у внешнего запуска номера попытки нет: --attempt лишний')
    external_task(c)
    basis, first = external_retry(c)
    need(basis and not first, 'разрешение владельца для этого ключа сейчас не требуется')
    key = external_key(a)
    need(not c.one('SELECT 1 FROM retry_permission WHERE used_by IS NULL '
                   'AND project_id=? AND root_task_id=? AND task_id=? AND purpose=? AND avatar=?',
                   *key.values()), 'на этот ключ уже есть разрешение')
    c.insert('retry_permission', permission_id=a.permission, decision_ref=a.decision_ref,
             author=a.actor, used_by=None, **key)
    return {'permission_id': a.permission}


def cmd_grant_retry(c):
    a = c.a
    if a.external:
        return grant_external(c)
    need(not (a.root_task or a.purpose or a.avatar),
         '--root-task, --purpose, --avatar только вместе с --external')
    need(a.question and a.version is not None and a.attempt is not None,
         'нужны --question, --version и --attempt')
    q = c.question()
    need(q['active'], 'версия неактивна')
    need(a.attempt == c.next_attempt(), f'следующий номер попытки: {c.next_attempt()}')
    need(not c.qid_rows('retry_permission', 'used_by IS NULL AND attempt_no=?', a.attempt),
         'на этот номер уже есть разрешение')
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
        # конец известен и остаётся в попытке, владелец снимает вопрос с taken
        c.update_attempt(decision_ref=a.decision_ref, decider=a.actor, risk_note=a.risk_note)
        c.move(q, 'retry_pending', retry_basis='owner_closed_unknown')
        return {'attempt_state': 'finished'}
    need(attempt['state'] == 'unknown', f"недопустимо из состояния {attempt['state']}")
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
    need(started or a.alive or a.not_called, 'нет сведений')
    need(not (a.not_called and (started or a.alive)), 'противоречивые сведения')
    need(attempt['run_id'] is None or a.run_id in (None, attempt['run_id']), 'другой run_id')
    values = {'evidence': a.evidence}
    if a.run_id:
        values['run_id'] = a.run_id
    result = {}
    if attempt['state'] == 'closed_unknown':
        if a.alive:
            values.update(alive=1, end_confirmed=0)
            result['notify_owner'] = 'E3: закрытый процесс жив, место снова занято'
    elif started or a.alive:
        # released → unknown: расход и место возвращаются
        values.update(state='unknown', started_at=c.at, finished_at=None)
        result['notify_owner'] = 'E3: найден старт после released, расход и место возвращены'
        for column in ('extra_grant_id', 'quota_grant_id'):
            if attempt[column]:
                c.run('UPDATE "grant" SET used=used+1 WHERE grant_id=?', attempt[column])
                if c.one('SELECT 1 FROM "grant" WHERE grant_id=? AND used>"limit"',
                         attempt[column]):
                    result['notify_owner'] += f'; превышен предел {attempt[column]}'
        if attempt['permission_id']:
            # вызов по разрешению всё-таки был: разрешение одноразовое, гасим обратно
            taken = c.run('UPDATE retry_permission SET used_by=? WHERE permission_id=? AND '
                          'used_by IS NULL', a.reservation, attempt['permission_id']).rowcount
            if not taken:
                result['notify_owner'] += '; разрешение уже израсходовано другой заявкой'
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
    need(not attempt['end_confirmed'], 'конец уже подтверждён')
    need(a.children_confirmed and c.children_ended(attempt['reservation_id']),
         'не подтверждён конец всех дочерних запусков')
    c.update_attempt(alive=0, end_confirmed=1, evidence=a.evidence, finished_at=c.at)
    return {'attempt_state': 'closed_unknown', 'alive': 0}


def cmd_end_session(c):
    a = c.a
    attempt = c.attempt()
    need(attempt['kind'] == 'open_session', 'это не открытая сессия')
    need(attempt['state'] in ('started', 'unknown'), 'сессия уже закрыта')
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
    need(q['active'], 'версия неактивна')
    need(a.interval > 0, 'интервал должен быть положительным')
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
    need(row, 'нет такого уведомления')
    need(row['acked_at'] is None, 'уведомление уже подтверждено')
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


# --- разбор аргументов ---

def build_parser():
    parser = argparse.ArgumentParser(prog='consult', allow_abbrev=False)
    sub = parser.add_subparsers(dest='command', required=True)

    def command(name, handler, auth, *specs, event=True):
        p = sub.add_parser(name, allow_abbrev=False)
        p.add_argument('--db', required=True)
        p.add_argument('--quota-id', required=True)
        p.add_argument('--now', help='время с поясом, для тестов и сверки')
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
        need(c.a.question and c.a.version is not None, 'нужны --question и --version')
        return boss(c)

    def reviewer(c):
        allowed = ('architect', 'cto') if c.question()['route'] == 'via_cto' else ('architect',)
        need(c.a.actor in allowed, f'нет полномочий: {c.a.actor}')

    def opener(c):
        need(c.a.actor not in NOT_INITIATOR, f'нет полномочий: {c.a.actor}')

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
                need(text.strip(), f'пустое значение {flag}')
                need(name == 'db' or len(text) <= TEXT_LIMIT,
                     f'{flag}: больше {TEXT_LIMIT} символов, нужны ссылка или ID')
    need(getattr(args, 'limit', None) is None or args.limit > 0, '--limit: целое от 1')
    for name in ('path', 'question_path'):
        value = getattr(args, name, None)
        if value is not None:
            need(not value.startswith(('/', '~', '\\')) and ':' not in value
                 and '..' not in re.split(r'[/\\]', value),
                 f'--{name.replace("_", "-")}: нужен относительный путь без ..')
    fingerprint = getattr(args, 'fingerprint', None)
    need(fingerprint is None or re.fullmatch('[0-9a-fA-F]{64}', fingerprint),
         '--fingerprint: нужен sha256, 64 hex')


def metadata(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def ancestors(path):
    """Все компоненты до системного корня. Разрешаем три штатные ссылки Darwin."""
    need(path.is_absolute(), 'нужен абсолютный путь')
    aliases = {pathlib.Path('/' + name): pathlib.Path('/private') / name
               for name in ('tmp', 'var', 'etc')}
    for folder in reversed(path.parents):
        info = metadata(folder)
        need(info, 'каталога базы нет или отсутствует каталог настроек')
        if stat.S_ISLNK(info.st_mode):
            need(folder != path.parent and folder in aliases and info.st_uid == 0
                 and folder.resolve() == aliases[folder], 'символьная ссылка в пути')
            ancestors(aliases[folder] / 'entry')
            continue
        need(stat.S_ISDIR(info.st_mode), 'ожидался каталог')
        if folder == path.parent:
            continue
        need(info.st_uid in (0, os.getuid()), 'каталог принадлежит другому пользователю')
        sticky = (folder.resolve() in (pathlib.Path('/tmp').resolve(), pathlib.Path('/private/tmp'))
                  and info.st_uid == 0 and info.st_mode & stat.S_ISVTX)
        need(not info.st_mode & 0o022 or sticky, 'предок каталога доступен на запись группе или прочим')


def plain(info, what):
    need(stat.S_ISREG(info.st_mode), f'{what}: символьная ссылка или не обычный файл')
    need(info.st_uid == os.getuid(), f'{what} принадлежит другому пользователю')
    need(info.st_nlink == 1, f'{what}: жёсткая ссылка')


def configured_path(quota):
    config = pathlib.Path.home() / '.config/crew/consult.json'
    ancestors(config)
    directory = config.parent.stat()
    need(directory.st_uid == os.getuid() and not directory.st_mode & 0o022,
         'недоверенный каталог настроек')
    info = metadata(config)
    need(info, 'нет настроек quota_id')
    plain(info, 'файл настроек')
    need(not info.st_mode & 0o022, 'настройки доступны на запись группе или прочим')
    try:
        mapping = json.loads(config.read_text(encoding='utf-8'))
    except (ValueError, RecursionError) as error:
        raise Refused('неверный JSON настроек') from error
    need(isinstance(mapping, dict) and isinstance(mapping.get(quota), str),
         'нет сопоставления quota_id')
    need('\x00' not in mapping[quota], 'некорректный путь в настройках')
    return pathlib.Path(mapping[quota])


def check_location(path):
    ancestors(path)
    real = path.resolve()
    need(not any(part.lower().startswith(CLOUD) for part in real.parts), 'облачный каталог')
    home = pathlib.Path.home().resolve()
    for folder in real.parents:
        if folder == home or folder in home.parents:
            break
        need(not any((folder / mark).exists() for mark in PROJECT_MARKS),
             f'каталог базы внутри проекта {folder}')
    directory = path.parent.stat()
    need(directory.st_uid == os.getuid(), 'каталог базы принадлежит другому пользователю')
    info = metadata(path)
    if info:
        plain(info, 'файл базы')
    return directory, info


def binding(args):
    path = pathlib.Path(args.db)
    need(path.is_absolute(), '--db: нужен абсолютный путь')
    config = configured_path(args.quota_id)
    directory, chosen = check_location(config)
    _, specified = check_location(path) if path != config else (directory, chosen)
    if specified or chosen:
        need(chosen and specified and os.path.samestat(chosen, specified),
             'путь базы не совпадает с настройками')
    else:
        need(args.command == 'init', 'базы нет, её создаёт только init')
        need(path.parent.samefile(config.parent) and path_key(path.name) == path_key(config.name),
             'путь базы не совпадает с настройками')
    warnings = []
    if stat.S_IMODE(directory.st_mode) != 0o700:
        warnings.append('каталог базы должен иметь режим 0700')
    if chosen and stat.S_IMODE(chosen.st_mode) != 0o600:
        warnings.append('файл базы должен иметь режим 0600')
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
                    raise TimeoutError('таймаут ожидания пишущей команды')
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
        raise OSError('небезопасный каталог backups')
    prefix = hashlib.sha256(json.dumps([quota['db_path'], quota['quota_id']]).encode()).hexdigest()
    syntax = re.compile(prefix + r'-(\d{8})T\d{12}Z-(daily|[0-9a-f]{64})\.db')
    copies = sorted(p for p in directory.iterdir() if syntax.fullmatch(p.name))
    for copy in copies:
        info = copy.lstat()
        if not (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1):
            raise OSError('небезопасный файл в наборе резервных копий')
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
                    raise OSError('снимок не переведён в автономный файл')
                if [r[0] for r in dest.execute('PRAGMA integrity_check')] != ['ok']:
                    raise OSError('снимок не прошёл integrity_check')
            os.replace(temp, target)
        finally:
            # Apple SQLite может сохранять -shm даже после успешного перехода в DELETE.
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
    need(sqlite3.sqlite_version_info >= (3, 51, 3), 'требуется SQLite 3.51.3 или новее')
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
            need(checked == path, 'сопоставление изменилось')
        with contextlib.closing(connect(path, 'rwc' if init else 'ro' if read else 'rw')) as db:
            c = Ctx(db, args, now)
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master")}
            fresh = init and not tables
            if fresh:
                need(db.execute('PRAGMA journal_mode=WAL').fetchone()[0] == 'wal',
                     'файловая система не поддерживает WAL')
            else:
                need('quota' in tables, 'пустая или чужая база')
                need(any(row[1] == 'parent_reservation_id' for row in db.execute('PRAGMA table_info(attempt)')),
                     'несовместимая схема базы: требуется v3.5')
                quota = c.one('SELECT * FROM quota WHERE quota_id=?', args.quota_id)
                need(quota, 'чужой quota_id')
                recorded = pathlib.Path(quota['db_path'])
                _, info = check_location(recorded)
                need(info and path.samefile(recorded), 'путь базы не совпадает с записанным при init')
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
        need(seen['payload_hash'] == digest, 'event_id уже использован с другими данными')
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


RETRY = ('повторите ту же команду с тем же event_id; если reserve вернулся с replayed, вызова по '
         'нему нет: сверьте заявку и сделайте release с доказательствами')


def main(argv=None):
    args = build_parser().parse_args(argv)
    mask = os.umask(0o077)  # база, -wal и -shm только для своего пользователя
    try:
        output, code = {'ok': True, **execute(args)}, 0
    except (Refused, sqlite3.IntegrityError) as error:
        output, code = {'ok': False, 'error': str(error)}, 2
    except (OverflowError, UnicodeError) as error:
        output, code = {'ok': False, 'error': f'недопустимое значение: {error}'}, 2
    except (sqlite3.Error, OSError) as error:
        name = 'sqlite' if isinstance(error, sqlite3.Error) else 'среда'
        output, code = {'ok': False, 'error': f'{name}: {error}', 'retry': RETRY}, 3
    finally:
        os.umask(mask)
    print(json.dumps(output, ensure_ascii=False))
    return code


if __name__ == '__main__':
    # вывод не должен падать после COMMIT из-за кодировки терминала
    sys.stdout.reconfigure(encoding='utf-8', errors='backslashreplace')
    sys.exit(main())
