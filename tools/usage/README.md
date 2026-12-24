# Usage reports

[report.py](report.py) reads the existing [usage.py](usage.py) ledger under `.local/usage/`. It prints JSON with totals by project, task, role code and activity, plus a breakdown by run. It can also compare charged runs with the [task plan](../../templates/plan.yaml). It never edits the plan, profiles or ledger.

Run these commands from the repository root after recording the first entry. Use Python 3.10+ on macOS or Linux. A JSON plan needs only the standard library. YAML plans require PyYAML.

```sh
python3 -B tools/usage/report.py --project Demo
python3 -B tools/usage/report.py --project Demo --task DEMO-1 --plan tasks/DEMO-1/plan.yaml
python3 -B -m unittest discover -s tools/usage/tests
```

The task filter includes direct children whose `parent_task_id` matches. Without a plan, `reconciliation` is `null`. The original `usage.py summary` command remains available.

## Try a synthetic case

This example creates a temporary directory. Run the commands in one shell. The first two runs overlap for 20 seconds. The last entry lacks a token measurement and a finish time.

```sh
demo=$(mktemp -d)
demo=$(cd "$demo" && pwd -P)
cat > "$demo/plan.json" <<'JSON'
{
  "project_id": "Demo",
  "task_id": "DEMO-1",
  "budget": {"reserves": [{"id": "retry", "count": 1}]},
  "runs": [{"reservation_id": "review"}, {"harness": "Codex", "run_id": "expected"}]
}
JSON
python3 -B tools/usage/usage.py --root "$demo/logs" record <<'JSON'
{"usage_id":"a","project_id":"Demo","task_id":"DEMO-1","avatar":"qa","activity":"review","harness":"Codex","run_id":"one","reservation_id":"review","budget_source":"planned","started_at":"2026-01-10T10:00:00Z","finished_at":"2026-01-10T10:01:00Z","measurement":"exact","total_tokens":120,"result_status":"finished"}
JSON
python3 -B tools/usage/usage.py --root "$demo/logs" record <<'JSON'
{"usage_id":"b","project_id":"Demo","task_id":"DEMO-1","avatar":"developer","activity":"execution","harness":"Codex","run_id":"two","budget_source":"planned","started_at":"2026-01-10T10:00:40Z","finished_at":"2026-01-10T10:01:40Z","measurement":"estimated","total_tokens":30,"result_status":"finished"}
JSON
python3 -B tools/usage/usage.py --root "$demo/logs" record <<'JSON'
{"usage_id":"c","project_id":"Demo","task_id":"DEMO-1","avatar":"cto","activity":"coordination","harness":"Codex","run_id":"main","budget_source":null,"started_at":"2026-01-10T10:00:00Z","measurement":"unavailable","total_tokens":null,"result_status":"active"}
JSON
python3 -B tools/usage/report.py --root "$demo/logs" --project Demo --task DEMO-1 --plan "$demo/plan.json"
```

| Output | Expected result |
|---|---|
| `charged_runs` | 2. The main session uses no budget slot. |
| `reconciliation` | 2 expected, 1 matched. Run `expected` is missing and `two` is unexpected. The unused reserve stays out of the comparison. |
| `exact_tokens`, `estimated_tokens`, `rows_without_total` | 120 measured, 30 estimated, one entry with no total. |
| `time.active_seconds`, `time.interval_seconds` | 100 seconds of activity, 120 seconds summed across both completed intervals. |
| `time.elapsed_seconds`, `time.rows_without_finish` | 100 seconds between the earliest start and latest end of completed intervals. One entry has no finish time. |

## Prepare the plan

Use `--task` with `--plan`. Set `project_id` and `task_id` to the selected IDs. Include an explicit `runs` list of expected charges for the task and its direct children. Each entry needs a project-specific `reservation_id`, a pair of `harness` and `run_id`, or both. Include both when known. Mark released reservations with `state: released` or `result_status: released`. Leave unused capacity in `budget.reserves` and keep uncharged sessions out of `runs`.

A match confirms that the IDs agree. Check completion and measurement coverage separately. If a charged reservation closes with `closed_unknown`, the report counts it by reservation until a run ID is available. To link it later, add a new `usage_id` with the same reservation and the newly confirmed run ID. Record each measurement once. A separate retry needs its own IDs.

## Interpret coverage and time

- `avatars` uses stable role codes even when display names coincide. `runs` includes uncharged sessions and released reservations with IDs. Inspect each group's `charged_runs` and `usage_ids`. Entries with neither ID appear in `unlinked_usage_ids`.
- `total_tokens` contributes only to the matching measurement category. Missing totals stay unknown. A category with no totals reports `null`. `charged_without_total` counts charged runs with no total in any entry. For a shared measurement, record the aggregate once and leave the other entries unavailable.
- `active_seconds` counts overlapping intervals once and excludes gaps. `elapsed_seconds` includes gaps. `interval_seconds` sums all complete intervals, including overlaps within a run. Only record distinct intervals. Released entries and open intervals contribute no time. With no completed interval all three durations are `null`.

The reader validates the whole ledger before filtering. Repeating an identical normalized `usage_id` has no effect. Conflicting IDs, invalid data and ambiguous links produce an error on stderr, exit code 2 and no report. Missing and unexpected runs appear in a successful report.

Use a physical path to an authorized ledger directory. The reader rejects parent traversal, symlinks in input paths and input files with multiple hard links. On macOS, use `/private/tmp` if `/tmp` is a symlink. The report opens only the supplied plan and the ledger files. It ignores paths embedded in plans.
