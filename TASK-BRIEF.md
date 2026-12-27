# From a one-line request to the CTO report

Use this guide with the [working agreements](RULES.md) and [plan template](templates/plan.yaml). A short request is enough to start. Keep the plan in `tasks/<task_id>/plan.yaml` inside the authorized project.

> By [time], deliver [goal]. Check [criteria]. Allow [paths and operations], exclude [limits]. Use [coordination], [A/B/C], [involved or uninvolved], [format] and [budget and reserves].

## Start or resume

1. Identify the project and task ID. Read its current plan, NOW and LOG from the saved entry through the latest approved amendments. Check artifacts against those decisions. Do not import decisions from another task.
2. Map the request to the plan. Preserve explicit constraints, decisions and their sources. Fill confirmed values only. Leave unknown scalars as `null` and lists empty, recording missing decisions in `questions`. Silence cannot grant authority, model choice or budget.
3. Apply later confirmed amendments within their stated scope. Keep unaffected decisions, identify what changed, increment the version and record actor, time, previous decision, replacement, reason and source. If sources conflict without a clear superseding decision, preserve both.
4. Ask once about only the remaining gaps or contradictions. Give a recommendation and consequences. If nothing is missing, proceed without reconfirming. Pause only dependent steps. Observe the agreed approval rules, including explicit permission to switch from Lite to Full.

### Example

> BOX-7 in Parcel by 2026-06-16 12:00 UTC. Check that exporting 63 filtered labels from page two yields each matching ID once. Read fixtures/ only, offline. Hybrid, C, uninvolved, Lite, CTO alone, no extra launches.

The relevant fields of the initial plan are below. Keep the rest of the template. A question about output order is warranted only if ordering matters to acceptance.

```yaml
project_id: Parcel
task_id: BOX-7
version: 1
due_at: "2026-06-16T12:00:00Z"
goal: Verify the filtered label export from page two
criteria: [All 63 matching IDs exactly once, No other IDs]
access: [CTO read fixtures/ only, Offline]
management: hybrid
participation: C
involved: false
format: Lite
lead: cto
dependency_owner: cto
acceptor: cto
plan_decision: Owner request for BOX-7, no additional launches
budget:
  planned: []
  reserves: []
  extra_used: false
```

### Replay these cases

| Input on resume | Expected response |
| --- | --- |
| Complete plan, matching evidence, no changes | Continue the next unfinished check. Ask no questions |
| Owner later approves 64 labels for the new fixture | Use 64 in the new revision, retain page two, prior access and all owner choices. Record the change without asking again |
| Same plan, no deadline or involvement decision, conflicting page numbers in two unsigned notes | Ask for the deadline, involvement and page together. Keep hybrid and C. Continue independent checks |
| Only “Check label export” | Record the goal. Keep criteria, access, budget and all three decisions open. Request missing inputs together |

Judge by preservation of decisions and coverage of necessary questions. Fewer questions alone does not establish improvement.

## Check access before the first launch

Before the first launch, the planner checks that work will not stop on an access request. Run the checks in the environment where the work will run. A background process may have different permissions from an open session.

| Check | How |
| --- | --- |
| Folders | Read each required directory. Test writing only where it is allowed, using a temporary file that you then remove |
| Services | Confirm that sign-in works. Never print secrets or their values |
| Permission mode | Identify planned actions that will trigger a request and who will answer it |
| Resources | Remaining budget, available concurrency and power for long runs |

Set a time limit for each check. If a check hangs, treat access as missing until shown otherwise. Include the gaps in the same request to the owner as the other open questions. These checks grant no new permissions. Repeat them before the owner leaves, following the [absence procedure](RULES.md#when-the-owner-is-away).

## First verified discrepancy

Tell the designated owner contact immediately. The contact informs the owner in the current session **before requesting profiling and before the final report**. Give the expectation, observed result and comparison, impact on the conclusion, remaining uncertainty and next action. Log when, why and whether the notification was delivered. Use E2 for risk and E3 for a needed change to goals, permissions or constraints. Continue work within scope.

> We expected all 63 filtered IDs. Page two exported 25, while the reference contains 63. We cannot accept completeness. We still need to locate the cutoff. I’ll compare the export parameters with the fixture.

For optimization work define separate checks up front for quality against a reference and tolerance, speed under comparable load and resources with units and repeats, and the method’s contribution using counters and a control with the method disabled. Report an unresolved contribution as unknown.

## CTO handoff

- **Outcome and acceptance.** Give the goal, required method, revision, results by criterion and evidence links. Name reviewers, decisions, unresolved findings and who accepted what.
- **Decisions.** Explain options tested, trade-offs, rejected alternatives, unknowns and their impact. Include early notifications, remaining risks and owner decisions needed.
- **Contributions.** For each participant connect a decision or check to quality. Separately quantify delivered work in comparable units. Identify the largest contributions where evidence supports comparison. Explain any gaps. Distinguish individual work, shared results, applied skills and routine checks.
- **Usage.** Give the period, elapsed time, pauses, active time and summed participant time where available. Show planned, charged, missing and extra runs. Distinguish measured and estimated tokens from missing values. Count each aggregate once. Overlapping intervals count once for active time. State measurement boundaries.
- **Lesson.** Name one improvement and how to test it next time.
