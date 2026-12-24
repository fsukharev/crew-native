"""Track Crew usage metadata in usage/<avatar>/YYYY-MM.jsonl."""
import argparse
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import sys
import tempfile

AVATARS = ('cto', 'developer', 'architect', 'qa', 'security', 'analyst', 'devops')
ACTIVITIES = set('planning coordination consultation research execution self_check review rework '
                 're_review acceptance troubleshooting self_optimization'.split())
TOKEN_FIELDS = ('input_tokens', 'output_tokens', 'cached_tokens', 'reasoning_tokens', 'total_tokens')
IDENTITY = ('usage_id', 'project_id', 'task_id', 'avatar', 'activity', 'harness', 'result_status')
OPTIONAL = ('parent_task_id', 'run_id', 'reservation_id', 'question_id', 'parent_run_id',
            'budget_source', 'planned_model', 'planned_effort', 'model', 'reasoning_effort')


def instant(value):
    if not isinstance(value, str):
        raise ValueError('expected a timestamp with a time zone')
    value = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if value.utcoffset() is None:
        raise ValueError('time zone required')
    return value


def normalize(raw):
    if not isinstance(raw, dict):
        raise ValueError('expected a JSON object')
    required = {*IDENTITY, 'started_at', 'measurement'}
    allowed = required | set(OPTIONAL + TOKEN_FIELDS) | {'finished_at', 'skills', 'attempt'}
    if required - raw.keys() or raw.keys() - allowed:
        raise ValueError('missing required field or unknown key')
    row = {**dict.fromkeys(OPTIONAL + TOKEN_FIELDS), 'attempt': None, 'skills': [],
           'finished_at': None, **raw}
    if any(not isinstance(row[k], str) or not row[k].strip() for k in IDENTITY):
        raise ValueError('empty identifier or activity')
    if row['avatar'] not in AVATARS or row['activity'] not in ACTIVITIES:
        raise ValueError('unknown avatar or activity')
    if any(row[k] is not None and (not isinstance(row[k], str) or not row[k].strip()) for k in OPTIONAL):
        raise ValueError('reference or parameter must be a nonempty string or null')
    if not isinstance(row['skills'], list) or any(not isinstance(v, str) or not v.strip() for v in row['skills']):
        raise ValueError('skills must be a list of IDs')
    if row['attempt'] is not None and (type(row['attempt']) is not int or row['attempt'] < 1):
        raise ValueError('attempt number must be a positive integer')
    start = instant(row['started_at'])
    if row['finished_at'] is not None and instant(row['finished_at']) < start:
        raise ValueError('finish time precedes start time')
    counts = [row[k] for k in TOKEN_FIELDS if row[k] is not None]
    if any(type(v) is not int or v < 0 for v in counts):
        raise ValueError('token count must be a nonnegative integer or null')
    measurement = row['measurement']
    if measurement not in ('unavailable', 'exact', 'estimated') or (measurement == 'unavailable') == bool(counts):
        raise ValueError('token counts conflict with measurement')
    return row


@contextmanager
def locked(root, write):
    if write:
        root.mkdir(parents=True, exist_ok=True)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        yield
    finally:
        os.close(fd)


def month(row):
    return instant(row['started_at']).astimezone(timezone.utc).strftime('%Y-%m')


def load(root):
    records = {}
    for avatar in AVATARS:
        for path in sorted((root / avatar).glob('????-??.jsonl')):
            with path.open(encoding='utf-8') as stream:
                for number, line in enumerate(stream, 1):
                    row = normalize(json.loads(line))
                    if row['avatar'] != avatar or month(row) != path.stem:
                        raise ValueError(f'{path.name}, line {number}: wrong avatar or month')
                    if records.setdefault(row['usage_id'], row) != row:
                        raise ValueError(f'conflicting usage_id in {path.name}, line {number}')
    return records


def record(root, raw):
    row = normalize(raw)
    with locked(root, True):
        records = load(root)
        old = records.get(row['usage_id'])
        if old is not None:
            if old != row:
                raise ValueError('usage_id already used with different data')
            return {'replayed': True}
        records[row['usage_id']] = row
        reservation_runs(records.values())
        directory = root / row['avatar']
        directory.mkdir(exist_ok=True)
        path = directory / (month(row) + '.jsonl')
        # Replace the file only after writing the full line so interruptions preserve earlier records.
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as output:
            temp = Path(output.name)
        try:
            with temp.open('wb') as output:
                if path.exists():
                    previous = path.read_bytes()
                    output.write(previous)
                    if previous and not previous.endswith(b'\n'):
                        output.write(b'\n')
                output.write((json.dumps(row, ensure_ascii=False) + '\n').encode())
                output.flush()
                os.fsync(output.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    return {'replayed': False}


def reservation_runs(rows):
    # Link any run_id discovered later to the original reservation before counting runs.
    linked = {}
    for row in rows:
        if row['reservation_id'] and row['run_id']:
            key = (row['project_id'], row['reservation_id'])
            run = (row['harness'], row['run_id'])
            if linked.setdefault(key, run) != run:
                raise ValueError('one reservation links to different runs')
    return linked


def totals(rows):
    linked = reservation_runs(rows)
    runs = set()
    tokens = defaultdict(list)
    for row in rows:
        tokens[row['measurement']].append(row['total_tokens'])
        if not row['budget_source'] or row['result_status'] == 'released':
            continue
        key = (row['project_id'], row['reservation_id'])
        if row['run_id']:
            runs.add(('run', row['harness'], row['run_id']))
        elif row['reservation_id'] and row['result_status'] == 'closed_unknown':
            if key in linked:
                runs.add(('run', *linked[key]))
            else:
                runs.add(('reservation', *key))
    def measured(kind):
        known = [n for n in tokens[kind] if n is not None]
        return sum(known) if known else None
    return {'records': len(rows), 'charged_runs': len(runs),
            'exact_tokens': measured('exact'), 'estimated_tokens': measured('estimated'),
            'rows_without_total': sum(n is None for values in tokens.values() for n in values)}


def summary(root, project, task):
    with locked(root, False):
        rows = [r for r in load(root).values() if r['project_id'] == project
                and (task is None or task in (r['task_id'], r['parent_task_id']))]
    result = {'project_id': project, 'task_id': task, **totals(rows)}
    for label, field in [('avatars', 'avatar'), ('activities', 'activity'), ('tasks', 'task_id')]:
        groups = defaultdict(list)
        for row in rows:
            groups[row[field]].append(row)
        result[label] = {name: totals(group) for name, group in sorted(groups.items())}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[2] / '.local' / 'usage')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('record', help='read one JSON object from stdin')
    report = sub.add_parser('summary')
    report.add_argument('--project', required=True)
    report.add_argument('--task')
    args = parser.parse_args()
    try:
        result = (record(args.root, json.load(sys.stdin)) if args.command == 'record'
                  else summary(args.root, args.project, args.task))
    except (ValueError, OSError) as exc:
        print(json.dumps({'error': str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
