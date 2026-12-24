# Choosing a team

The CTO recommends the smallest team that can deliver the result **and every required check**. The owner selects the coordination model. Use the [directory](CREW.md), [working agreements](RULES.md) and [plan](templates/plan.yaml). On resume, honor the existing choice.

## Decide before launching

1. Name the deliverable, acceptance test, available reference, access and important failure modes. Identify the accountable assignee. A specialist can often answer a bounded question without taking a separate subtask.
2. Evaluate review for every output and the combined result. Require an independent reviewer whenever the owner or project requires one, an error would be costly, security or data loss is at stake, an architectural decision is significant, logic is complex, uncertainty is material, a serious error recurs or parts may be incompatible. Recheck if the risks change.
3. Give every additional participant a concrete deliverable or a named risk to check, with evidence, handoff and access limits. Record authors and a qualified independent reviewer in each applicable work item. Use a separate role in a clean session. Neither an author nor a coauthor can review that result independently.
4. Compare viable coordination options. Estimate context transfer, approval rounds, waiting on dependencies, duplicated reading, integration time and tokens. Distinguish elapsed time from participant time and label unknowns. Express any assumed savings as estimates until measured.
5. Record the recommendation, rationale, dependencies, planned runs and reserves in the plan. Reuse existing decisions. A staffing proposal grants no launch rights. If budget or access cannot cover required review, keep acceptance open, flag the shortfall and seek a decision. Cost or speed cannot waive review.

| Model | When it helps | Cost to include |
| --- | --- | --- |
| Centralized | One shared decision or tightly coupled changes | Context and replies routed through CTO, approval queues and integration |
| Decentralized | Independent outputs with clear interfaces and a designated lead | Repeated context, direct coordination, divergence and reconciliation by the lead |
| Hybrid | Specialists can resolve questions directly but dependencies cross roles | Initial joint plan, assignment approvals, direct consultations, waiting and CTO integration |

Use Lite for one accountable assignee, including consultation or independent review when needed. Use Full for distinct deliverables. Switching from Lite to Full requires a CTO recommendation and explicit owner approval.

## Two decisions to replay

### A short calculation with a reference

The owner asks how many full cartons hold 144 items at 12 per carton. The verified packing list says 12 cartons. The task is low risk and no review trigger applies.

Recommend **one assignee, Lite**, with the CTO handling the calculation directly under centralized coordination if the owner chooses it. Divide 144 by 12, check the zero remainder and compare with the reference. No additional launches. Sending the packing list to a second role would add context tokens, waiting and reconciliation for a check already covered by the reference.

### A migration could discard records

A developer will migrate a synthetic inventory table. Two legacy keys may collapse into one. The row count alone could hide a missing item replaced by a duplicate.

Recommend **developer plus independent QA, with the CTO coordinating** under hybrid coordination. The developer supplies the migration, rollback procedure and before/after fixtures. In a clean session QA independently compares the full ID and quantity sets, exercises a key collision and verifies rollback restores the baseline. Record the reviewer and evidence before acceptance. Keep production access outside the assignment.

Allow for two launches if both specialists need new sessions. Budget for the fixture handoff, duplicate reads, QA waiting for a stable revision, CTO integration and any approved recheck. Direct clarification shortens the route for fixture questions. The CTO keeps the revision and acceptance decision together. A solo run would save tokens but would leave the data loss risk without the required independent check.
