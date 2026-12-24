---
name: bsa-rules-states
description: "Reverse BA/SA. Extract implemented business rules, calculations and state transitions from code. Check invariants, boundaries, retries and partial outcomes."
---

# Rules and states

Read only authorized sources. Do not run commands, access secrets or transfer data. Identify the snapshot and entity. Use an existing domain map if helpful. A relevant excerpt with context suffices for a single question.

- Locate state changes, including alternate paths, handlers, background operations and storage constraints. Distinguish the object's state from that of a single attempt and that of message delivery.
- For significant state × event pairs, show the condition, effect, next state and evidence. Distinguish explicit rejection, a repeat handled without further effect, an allowed transition and unknown behavior. Leave gaps open even if you expect a particular answer. Check late events, retries, cancellation and recovery where possible.
- Trace units, order of operations, precision and rounding in calculations. Compare results for different ways of splitting the same total. Check just below, at and just above each threshold. For time, establish the reference point and time zone. A constant alone does not establish an approved rule.
- For each material invariant, identify where the system enforces it and where it could fail. Show a minimal sequence that could disprove it. Never present a thought experiment as an executed test.

Return rows of “ID → state and event → condition → effect → source with revision → status” and checks for QA. Use OBSERVED for code facts, INFERRED for hypotheses about intent and DOCUMENTED for written descriptions. CONFIRMED requires a dated decision by an authorized person. Preserve conflicting records and link them with CONFLICT. Distinguish missing data from a proven violation.
