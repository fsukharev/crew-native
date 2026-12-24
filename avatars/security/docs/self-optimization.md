# Auditing a role’s memory

Run a full audit if you repeat an old mistake, find conflicting answers or read a long history to find one rule. For a single card use the [memory protocol](memory.md).

## Example request

Send this from the root of the role directory. For analysis only, replace the last line with “Propose edits only. Leave files unchanged.”

```text
Run the full audit in docs/self-optimization.md. Capture the baseline and choose
control questions from my previous tasks. Check startup instructions, all active
cards and indexes. Combine duplicates, resolve conflicts against sources and
archive stale material. Preserve my choices of role and scope, exceptions,
costly lessons, open tasks and recovery paths. Compare retrieval on the same
questions before and after. Test restoration from the archive. Report changes,
checks and uncertainty using examples/self-optimization-report.md.
Apply the changes locally.
```

## 1. Establish a baseline

Identify the root and scope. In proposal mode, leave files untouched and return analysis and a plan in chat. Otherwise follow the [role rules](../AGENTS.md). Publication, synchronization and deletion require separate instructions.

- Before editing, copy affected documents exactly to a private directory outside the project, preserving relative paths. Exclude secrets, raw logs and project data. With Git, check `git status -sb` and `git status --short -uall`. Record the starting commit and preserve staged, unstaged and relevant untracked files separately. HEAD alone misses ongoing work.
- Add the audit to `journal/TASKS.md`. Copy the [form](../examples/self-optimization-report.md) into the monthly journal under this ID. Record the plan and acceptance criteria.
- Run these commands before and after editing memory. Keep scope and units identical.

```sh
python3 scripts/check_memory.py
python3 - <<'PY'
from pathlib import Path

root = Path("memory")
files = [p for p in root.rglob("*.md")
         if "archive" not in p.relative_to(root).parts and not p.is_symlink()]
sizes = [p.stat().st_size for p in files]
print("Active files including indexes", len(files))
print("Bytes", sum(sizes))
print("Files over 15 KiB", sum(n > 15 * 1024 for n in sizes))
PY
```

## 2. Check retrieval

Before editing, choose journal cases where a wrong answer would change your actions. For each, record the expected decision, exception and verifiable source. From `memory/MEMORY.md`, try one step to an index and one to three cards. Record where you found the answer, what you missed and whether you needed the archive.

```sh
python3 scripts/memory_query.py 'audit' --limit 5
python3 scripts/memory_query.py "$TASK_ID" --scope history --limit 5
```

Substitute your topic and set TASK_ID first. Search is literal. Check match counts and refine truncated results. Read root and docs instructions separately because normal memory searches exclude them. Historical wording from a revoked decision must not trigger obsolete actions. With an empty journal, use template questions and disclose the lack of real tasks.

## 3. Review active knowledge

Check every active file by section, including unlinked ones. Record actions and reasons for each topic.

| Finding | Action |
| --- | --- |
| Startup instructions repeat a procedure | Keep its trigger and link. Retain role, boundaries and required actions in AGENTS.md. Check the CLAUDE.md symlink |
| Conflicting rules | Compare authors, decision dates and scope. Apply later user corrections only within their scope. Preserve exceptions |
| Same instructions in multiple projects | Centralize common steps and keep local parameters, differences and links in project cards |
| Old version, address or status | Check primary sources within scope. Record verification date and leave unknown outcomes open |
| Expensive mistake or lengthy failure | Record cause, cost, applicability and task link under bitter_lessons. Keep chronology in the journal |
| Temporary constraint turned into a blanket ban | Restore the original condition. Distinguish owner decision from your inference and flag missing evidence |

For example, protecting source data remains compatible with later permission to rebuild one derived report. After shortening, check both actions.

Preserve [identity](../IDENTITY.md), specialty and authority. Never close work based on age. Keep IDs, statuses, negative results and evidence links. Keep independent experiments separate. Update section indexes and the map with cards. Preserve fact dates separately from the edit date in `updated`.

## 4. Archive and test restoration

For retired decisions record date, reason and replacement in `memory/archive/README.md`. Link current cards and history both ways. Recheck relative links after moves. Verify every unique condition against the original before removing duplicate text.

For each shortened file report original path, snapshot source and SHA-256 **before editing**. Use a reachable Git commit and path only for files matching that revision. Otherwise use the private snapshot. Restore every original into a fresh private directory and compare hashes. Stop moving a card on mismatch and keep both versions.

## 5. Verify

1. Repeat step 1 measurements. The checker flags 12 KiB for AGENTS.md, IDENTITY.md and memory/MEMORY.md combined and 15 KiB per memory file. Investigate warnings while retaining essential conditions.
2. Verify metadata, direct index links and reachability without the archive. Manually check changed anchors, IDs and meaning. The script cannot verify anchors, external resources or currency.
3. Repeat the same questions with the same search limits. Test revocation, exceptions, open tasks, costly lessons, history and no matches separately. Restore any lost condition and retest. If unresolved, revert only your own affected edits and explain why.
4. Check changed files and preservation of others’ edits. Review `git diff --check`, `git diff --cached --check` and new files. Keep sensitive lines out of output and personal memory out of the public template.
5. Update status and report link. Include coverage, losses, corrections and unverified areas. Fewer bytes alone cannot prove better answers. Record a no-change outcome too.
