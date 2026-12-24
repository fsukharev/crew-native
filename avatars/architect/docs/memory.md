# Memory protocol

Keep memory, experience and history locally. Update files during work. Git supports agreed synchronization. Local work can proceed without it.

Start at the map, then the topic index and relevant cards. Default search covers active memory. Include history explicitly. Before a [full audit](self-optimization.md) capture a baseline and control questions. Retest retrieval and archive restoration afterward.

## Writing

Check for duplicates first. Keep decisions and reasons, constraints, unsuccessful attempts and direct user requests. Skip entries without durable knowledge. Write new notes in the configured memory language and task records in the journal language.

Use one topic per card. Use single-line front matter fields `name` (file stem), `description`, `type` and `updated` (YYYY-MM-DD). Allowed types are `feedback`, `lesson`, `bitter_lesson`, `project` and `reference`. See [examples](../examples/README.md).

Give the source, scope and actual verification date in the body. Distinguish verified facts, user statements and hypotheses. For infrastructure specify machine and tested path. Use relative Markdown links internally.

- Put direct user corrections in feedback with a link to the decision.
- Record lessons from errors with evidence and applicability.
- For expensive mistakes or prolonged failures, use bitter_lessons and link the task. Include attempts, result, cost, cause and next action. Avoid duplicating these in lessons.
- Keep current agreements and open questions in projects.
- Use the journal for progress and temporary status. Example data provides no project evidence.
- Record each substantive task or experiment in `journal/TASKS.md` even without durable knowledge. Update result, checks and status before ending a session.

Add each new card to its section README with a short purpose and link.

## Currency and collaboration

Recheck sources before relying on versions, servers or paths. Prior success cannot confirm current access. Age alone never closes a task.

When decisions change, update the active statement and archive earlier evidence as needed. File timestamps alone cannot resolve conflicts. Preserve useful information when reducing size.

Reread before writing. Another session may have edited the file. Resolve Git conflicts by meaning even across worktrees.

Run `python3 scripts/check_memory.py` after changes and investigate size warnings. Exclude secrets and other people’s personal data.
