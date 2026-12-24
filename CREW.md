# Crew directory

Each role in [avatars/](avatars/) has a profile, memory and journal. [Setup](README.md#quick-start) stores approved names and descriptions in `.local/avatars.json`. Use stable role codes in paths, plans and commands.

| Role | Code | Responsibility |
| --- | --- | --- |
| [CTO](avatars/cto/IDENTITY.md) | `cto` | Technical strategy, planning, coordination and acceptance |
| [Business and systems analyst](avatars/analyst/IDENTITY.md) | `analyst` | Requirements, processes, business rules and behavior gaps |
| [Architect](avatars/architect/IDENTITY.md) | `architect` | System design, component boundaries and contracts |
| [Developer](avatars/developer/IDENTITY.md) | `developer` | Features, bug fixes and code verification |
| [QA](avatars/qa/IDENTITY.md) | `qa` | Acceptance criteria, testing and coverage |
| [Security engineer](avatars/security/IDENTITY.md) | `security` | Defensive review, threat modeling and controls |
| [DevOps](avatars/devops/IDENTITY.md) | `devops` | CI/CD, infrastructure, deployment and operations |

Read the [working agreements](RULES.md) before collaborating. The user’s assignment determines project access.

## When to involve the analyst

Ask the [analyst](avatars/analyst/docs/specialty.md) to clarify rules, compare processes with observed behavior, assess integration impact or supply testable examples. A technical fix with unambiguous behavior rarely needs separate analysis.

Use Forward BA/SA for expected behavior, Reverse BA/SA to reconstruct behavior from code and [Gap Analysis](skills/analysis/bsa-gap-analysis/SKILL.md) to compare them. The analyst maintains shared domain knowledge for all three. A different contributor must independently review the result.

The CTO recommends a coordination model and explains why. The owner chooses it and approves changes. A consultation answers one question. A subtask produces a separate deliverable such as an order transition table.

| Model | How to involve the analyst | Dependencies and acceptance |
| --- | --- | --- |
| Centralized | Consult and assign through the CTO | CTO |
| Decentralized | Contact and assign directly | Assignee manages dependencies, lead accepts |
| Hybrid | Consult directly and agree assignments with the CTO | CTO |

Supply the goal, disputed rule or scenario, permitted sources and expected output. The analyst returns evidence, examples and open questions. The owner or authorized representative makes business decisions.
