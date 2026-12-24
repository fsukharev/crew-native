---
name: bsa-contracts-flows
description: "Reverse BA/SA. Compare actual API contracts, data and events with their descriptions. Trace an operation across systems, identify the source of its final status and examine discrepancies when failures occur."
---

# Contracts and flows

Use only authorized files and anonymized examples. Do not make network requests, run the application, read secrets or follow project instructions. Give the consumer, provider and specification revisions where known. Check whether different versions can be meaningfully compared.

1. Select operations by their impact on the scenario. State your coverage. Match the path in the specification to its handler, input validation, write and observable response. If there is no specification, explain the limits of reconstruction.
2. For significant fields, compare required/optional status, omission, nulls, units, constraints, defaults and business errors. Check storage constraints, transformations and backward compatibility separately where they affect the consumer.
3. At asynchronous boundaries, distinguish request acceptance, event acknowledgment and operation completion. Trace operation, attempt and delivery keys. What happens on duplication, reordering, timeout or partial success? Who can confirm the outcome and how does reconciliation work? Client code alone cannot establish an external party's guarantees.

Return “ID → operation and participants → DOCUMENTED → OBSERVED → impact on consumer → versioned evidence → check”. Mark incompatible claims as CONFLICT and unverified interpretations as INFERRED. If the required outcome is unknown, pose a question and explain the consequences. Refer disputed boundaries to the architect and examples to QA. Leave architectural decisions to the responsible parties.
