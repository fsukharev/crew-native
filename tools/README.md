# Local tools

Run `python3 setup_crew.py` from the repository root first. Usage tracking requires Unix and the Python standard library. These tools run locally without network access or model calls.

Use the permanent [role codes](../CREW.md) in plans, the `avatar` field and the `--actor` argument. In the consultation workflow, `qa` receives the question and `architect` reviews the answer. The code `owner` refers to the owner.

## Memory

From the role directory, run `python3 scripts/check_memory.py` to check local links and file structure. Search your own memory with `python3 scripts/memory_query.py "topic"`. Use `--scope history` to search the journal and archive. Check your access rights before reading another role’s files.

## Usage tracking

The `record` command in [usage.py](usage/usage.py) reads a single JSON object from standard input and saves it under `.local/usage/` by default. To choose a different directory, pass `--root` before the command name. Record metadata only. Reuse the same `usage_id` when resubmitting a record. For unknown usage, set `"measurement": "unavailable", "total_tokens": null`.

```sh
python3 -B -m unittest discover -s tools/usage/tests
python3 tools/usage/usage.py record --help
```

After the first record, run `python3 tools/usage/usage.py summary --project "$PROJECT_ID"` to see a summary. The [tests with synthetic data](usage/tests/test_usage.py) show the record format and how to handle retries.

## Consultations and quotas

[consult.py](consult/consult.py) is an optional SQLite tracker. Use Python 3.14 with SQLite 3.51.3 or later. You can check your environment and run the tests without creating a permanent log.

```sh
python3.14 -c 'import sqlite3; print(sqlite3.sqlite_version)'
python3.14 -B -m unittest discover -s tools/consult/tests
python3.14 -IB tools/consult/consult.py --help
```

Keep the database in a dedicated private directory outside repositories and synced folders. Set permissions to `0700` for the directory and `0600` for the database. The user configuration file `~/.config/crew/consult.json` holds a JSON object mapping each quota name to an absolute database path. Check for existing settings and preserve them. Give each quota its own path.

Pass `--db` and `--quota-id` with every command. Use `init` to create a database with the agreed limit, `status` to inspect it and `add-task` to record a decision and its budget lines. Each change requires a unique event ID and a role. See each command’s `--help` for arguments and the [tests](consult/tests/test_consult.py) for working examples with temporary databases.

The tracker trusts callers to identify their own roles. Use it only in a trusted local environment. Before starting a run, check for `call_allowed: true` in a fresh `reserve` response. A replay gives no new permission. Record the start with `confirm`. Once the run has ended and you have checked its child processes, close the attempt with `finish`. If the state is unclear, compare the log with the actual process first. The tracker never starts or stops a worker.
