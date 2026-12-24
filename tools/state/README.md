# Check local task state

After updating your log and current state, run the checker from the repository root.

```sh
python3 -B tools/state/check.py
```

Use Python 3.10 or later. A new installation with no tasks needs only the standard library. To check local YAML plans or run the tests, install PyYAML 6 in your Python environment.

```sh
python3 -m pip install 'PyYAML>=6,<7'
python3 -B -m unittest discover -s tools/state/tests
```

The checker reads local state and makes no changes or network requests. It accepts the English and original Russian setup files, including an empty initial log and registry. It reports the source of each inconsistency. If another session is writing, rerun the check once the update finishes. Correct the log by appending a new entry and update the latest link in NOW.md.

| Exit code | Meaning |
|---|---|
| 0 | No inconsistencies found within the checks below. Review any `INFO unchecked-link` notes separately. |
| 1 | At least one inconsistency. Check the ID, file and line or log anchor in the error. |
| 2 | An input file could not be read, a dependency was missing or the command was invalid. |

## Example

In TASKS.md, use one row per ID. Start IDs with an uppercase project code and add one or more hyphenated parts, such as `ORD-1` or `ORD-EXPORT-1`.

```md
| ID | Project | Task | Materials |
|---|---|---|---|
| ORD-1 | Orders | Export filtered orders | [Plan](tasks/ORD-1/plan.yaml) |
```

Copy the [plan template](../../templates/plan.yaml) to the linked path and set `task_id: ORD-1`. To compare the whole task with the log, add an optional top-level `status: IN_PROGRESS`. Individual `work` items have independent statuses. A missing or null overall status produces an informational note.

Append a unique heading and record to LOG.md. Keep the overall status in the first sentence on the first nonblank line after the heading. Write details and individual work updates below it.

```md
## ORD-1-start

2026-01-01 · ORD-1 · cto · IN_PROGRESS.
Confirmed the filters. Next, check how pagination affects the export.
```

In NOW.md, make the first log entry link above the sections point to the last heading in LOG.md. Start each active line with an ID. Use the existing section heading, either `## In progress` or `## В работе`.

```md
# Current state

Latest [entry](LOG.md#ord-1-start)

## In progress

- ORD-1 · developer · [plan](tasks/ORD-1/plan.yaml)
```

## What the checker covers

- NOW.md may contain at most 2,000 UTF-8 bytes. Each active ID must be registered and still open. When one task closes, remove only its ID from the active list and keep the other sessions’ work.
- Each log entry uses a unique `## ID-suffix` heading. The second field between centered dots identifies the task. A comma-separated list shares one status. Without that field the longest registered ID at the beginning of the heading applies. The last explicit status for each ID wins in append order. The legacy label `Выполнено` means `DONE`.
- A task is closed at `DONE`, `FAILED` or `CANCELLED`. Other valid stages are `PLANNED`, `READY`, `IN_PROGRESS`, `IN_REVIEW` and `IN_ACCEPTANCE`. The last overall log status takes precedence for the active list. If none exists, the checker uses the plan status.
- The checker reads local `tasks/**/plan.yaml` files with a safe YAML loader. It checks task IDs, duplicate plans and overall status against the log. For `tasks/<ID>/plan.yaml`, the directory must match the task. It does not require a local plan for an externally managed task.
- Use inline Markdown links on one line in NOW.md and TASKS.md. The checker verifies log anchors and existence of local plans and results. It does not open result files, validate anchors in other documents, parse reference links or assess whether a result meets its acceptance criteria. URLs, paths outside the installation and symlinks are reported as unchecked. Use regular files for the three state documents.
