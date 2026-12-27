# Crew working agreements

[Directory](CREW.md) · Level 2. Participants make decisions and control launches. [Tools](tools/README.md) help track work locally.

## Starting decisions

The owner makes three independent choices. Record all three in the plan and check them on resume. There are no defaults. The CTO explains the recommendation and obtains the owner’s agreement before switching coordination models.

| Model | Planning and dependencies | Consulting and assigning | Acceptance and owner contact |
| --- | --- | --- | --- |
| Centralized | CTO | CTO routes questions, answers and assignments and initiates calls | CTO |
| Decentralized | Assignee | Direct, initiated by requester | Lead assignee |
| Hybrid | Plan jointly with CTO, who manages dependencies | Requester consults directly and agrees assignments with CTO | CTO |

**Planning participation.** A requires approval of the plan and each expansion. B requires approval of the first complete plan and permits revisions within scope. C lets the team plan independently within scope.

**Session involvement** governs AI model approval and budget overruns. Ask explicitly. Neither silence nor A/B/C settles this choice.

**Format.** Lite has one accountable contributor who may consult and request review. Full has separate subtasks, contributors and deliverables. Switching from Lite to Full always requires a CTO recommendation and explicit owner agreement.

The planner saves the [plan](templates/plan.yaml) at `tasks/<task_id>/plan.yaml` in the agreed project directory. Include ID, goal, version, criteria, all three choices, format, responsibilities, lead, dependencies, reviewer and acceptor. Record access boundaries, deadlines, budget by purpose, planned models and effort, decisions and rationale. Maintain transition history, open questions and result links.

Under decentralized coordination, the owner’s original assignee leads. If several were named without a lead, they choose one of their number and record agreement before READY. Escalate disagreement to the owner via E3. For replacement, record why, when and who takes over. Authors and coauthors cannot independently review their own output in any model.

## Skills and access

Assess skill needs for each task and subtask. Ask a [curator](skills/README.md) when a skill was requested, a procedure is mandatory, mistakes would be costly, work is complex or uncertain, routine guidance falls short, a suitable verified skill exists or a previous attempt failed. Otherwise follow the practice guide. Record why and reassess when conditions change.

The curator checks data, mandatory procedures, fit and cost and selects the smallest adequate set. Reuse verified inputs. Security must review the exact version and conditions before use. Report gaps to the curator. The CTO tracks needs across the team.

Read colleagues’ memory only within authorized directories and task scope. The card owner sets visibility on creation and review. Personal, ambiguous and unlabeled entries are `private`. For `project`, require membership and access to the specified project. For `crew`, require read permission. Separate mixed content. Skip searches of others’ memory when permission cannot be verified.

For closed projects, agree on the exact project, participants, permitted material and exchange location. Technical readability can exceed authorization. Respect project and environment restrictions. Keep correspondence through acceptance, then retain the decision, source and run records. Agree on deletion separately.

## Consultation and recovery

1. Check the authorized collection. Record the source and date of a current, verifiable answer. Ask only for missing information. If reading is prohibited, use the permitted consultation route.
2. Record project, task, question ID and version, initiator, recipient, route, dependency, check deadline and minimal context. Return the answer along the same route. The initiator verifies it and records a decision once per current version.
3. After recording, you may send a marker and ID to a confirmed running session. Check files at startup, on resume and before dependent steps. A lost signal never justifies a second launch. Do not automatically restart stopped sessions.
4. A fallback launch requires a blocker, an unclaimed question, explicit launch authority, an agreed model and effort, budget and capacity. Reserve the attempt first. If the recipient has claimed or answered the question, do not call again. Authority never transfers automatically.
5. After restart or at the check deadline, the launcher checks the answer and attempt. Verify any answer even after failure. Wait for ongoing work. Close a confirmed completed attempt without an answer only after checking nested agents, recording the reason. Escalate unknown status via E3 without retrying. A timer, closed window or missing run ID proves nothing about completion.
6. Only a confirmed technical failure without a result permits the launcher to authorize **one retry** on the same question. Recheck the blocker and every launch condition. Keep the question ID and record the next attempt number and reason. Further attempts require a separate owner decision. Retain late answers under their original attempt without applying them automatically.

On a CTO route, the CTO receives both question and answer first. For example, QA takes a question only after CTO forwarding and the architect verifies the response only after the CTO routes it back. Record current holder and next recipient at each handoff. Recover from the last confirmed handoff.

If all background slots are occupied and each participant needs a nested call, save the question and resume point, notify the dependency owner of the wait and end background work. Release capacity only on confirmed completion. A new launch to resume requires fresh accounting and authority.

## Models, limits and usage

The initiator recommends an available model and effort based on complexity and cost of error. Record purpose, verification, pairing and rationale. Respect the agreed approval process and budget.

| Owner | Model and effort | After plan and reserves run out |
| --- | --- | --- |
| Involved | Approves pairs with the plan and each new or changed pair separately | Prior approval for every overrun |
| Uninvolved | Initiator works within approved parameters and obtains prior approval for deviations | One additional launch per task at no extra charge, with reason recorded and owner notified. Obtain approval for the next |

If involvement is unknown or additional payment is needed, ask before exceeding budget. The exception cannot authorize a second retry and applies only after the entire task budget is spent. If another allocation has capacity, pause the affected step and agree on budget.

- **Task budget** equals planned launches plus explicit reserves. Give each reserve a purpose. Keep technical retries separate from review reserves. Count every actual launch once, including failed and nested calls. Restarting a session preserves usage. Reading a card, notifying someone or getting a reply from an open session consumes no new launch.
- **Concurrency.** Agree a shared background limit across sessions on the same quota, including nested calls. Obtain owner agreement to exceed it.
- **Tokens.** Track by project, task, role, activity and run. Distinguish planned and actual settings. Record an aggregate only once. Label measurements `exact`, estimates `estimated` and missing values `unavailable` with `null`.

## Status and blockers

The planner creates `PLANNED`. The dependency owner confirms `READY`. The assignee sets `IN_PROGRESS` and, after self-check, submits for `IN_REVIEW` or directly for `IN_ACCEPTANCE` when review is neither required nor planned. The reviewer submits for acceptance. Reviewer or acceptor may return work to `IN_PROGRESS` with reasons. The acceptor confirms `DONE` or `FAILED` when permitted options are exhausted. The owner cancels the original task. The planner can cancel a subtask within authority (`CANCELLED`). Record actor, time, both stages and reason.

Track blockers separately. The stage or dependency owner records cause, affected work, assignee and resolution condition. The stage owner verifies resolution and clears the blocker. Continue independent work. Break circular waits and refer them to the dependency owner.

- E1 — resolve within scope and record the result.
- E2 — notify the owner of schedule, quality or cross-task risks and actions taken.
- E3 — have the designated contact request an owner decision with impact, evidence, options and recommendation. Pause the dependent step. Silence grants no permission.

### When the owner is away

This mode starts and ends only when the owner says so, for example “I’m leaving” and “I’m back”. Silence does not start it. Authority, budget, concurrency limits and acceptance rules stay the same. The designated contact from the [coordination table](#starting-decisions) collects questions for the owner.

1. **Before the owner leaves.** Go through the plan for the absence and find steps that need the owner’s permission, decision or acceptance. [Check access](TASK-BRIEF.md#check-access-before-the-first-launch). Collect everything missing in one request with a recommendation. State what will continue and what will stop without an answer.
2. **During the absence.** If a step is refused or needs the owner’s answer, stop that step. Do not work around the refusal through another tool, session or participant. Record the ID, step, reason, dependent work and decision needed. Continue independent work that is already authorized. If none remains, save the resume point and end your own background runs.
3. **After the owner returns.** Give the owner one list of stopped steps. For each, state what it needs, what it delays and what you recommend. After the decision, check that the step is still needed in the current state before running it. A refused step never resumes by itself.

Turn on automatic refusal of permission requests only when the owner asks for it. Restore the previous setting after the owner returns.

## Review and acceptance

Assess independent review for each part and the combined result during planning. Require it for owner or project mandates, costly errors, security impact, data loss risk, significant architecture decisions, complex logic, substantial uncertainty, repeated material errors or potential integration incompatibility.

The acceptor appoints a qualified nonauthor. A different role reviews independently in a clean session. Record version, criteria checked, evidence and limits. For each finding, record ID, severity, author, reviewer, expectation, observation, impact, recommendation and status history. The author fixes it and the independent reviewer confirms.

Return `CHANGES_REQUIRED` for rework. Keep `INCONCLUSIVE` in review. Acceptance requires self-check and all required reviews at `PASSED` or `PASSED_WITH_COMMENTS` on the current version. Open Critical or Major findings and missing mandatory evidence block acceptance. Give deferred Minor findings a reason, owner and next step. Suggestions are advisory.

The acceptor checks criteria, evidence and compatibility of required parts. Accept the combined result separately. Record ID, version, name, time, decision, grounds and residual risks.
