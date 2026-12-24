<p align="center"><img src="docs/crew-native.svg" width="84" height="84" alt=""></p>

# Crew Native

**Your AI engineering team for Codex and Claude Code.**

Give seven specialists names, choose how they communicate, and keep their experience in your workspace. When you open a new session, the team can pick up a task from the last recorded decision, including what was tested and what still needs your input.

[Quick start](#quick-start) · [Meet the team](#meet-the-team) · [Example workflow](#from-request-to-review) · [Русский](README.ru.md)

Crew is a folder of role profiles, working agreements, and Python tools. You start each session and decide which roles can join, what they can access, and how many additional runs to allow. Setup uses the Python standard library and needs no separate server.

Crew Native builds on an idea by [Konstantin Krestnikov (@Rai220)](https://github.com/Rai220) from [crew_template](https://github.com/Rai220/crew_template). Each agent has its own identity, local memory, and task journal.

## Quick start

Open a local copy of this repository in Codex or Claude Code. Use macOS or Linux with Python 3.10+ and a filesystem that supports symbolic links. Run terminal commands from the repository root.

**1. Choose languages and introduce the team.** Start a chat with “Help me set up Crew.” The first question asks only which language to use with you. After you answer, Crew asks in that language about personal memory and journals. Each choice defaults to English independently. Crew confirms the three choices, then shows the seven roles for naming and approval.

Keep any role title you like. Once you approve the team, Crew saves your choices in `.local/avatars.json` and skips the interview next time.

**2. Try one task.** This example works without a project or additional agents.

> CTO, our order list shows 25 rows per page. A customer filters it down to 63 orders and clicks “Export CSV”. What should the file contain? Ask me the most important question first, then propose a test. Work alone and use only this message.

A useful first question is whether the customer expects the 25 visible orders or all 63 matches. That decision gives QA a concrete test.

<details>
<summary>Set up in a terminal or check the installation</summary>

Run this instead of the chat interview.

```sh
python3 setup_crew.py
```

Press Enter to accept each default. Use language codes such as `en`, `ru` or `fr`. At the final profile prompt use `yes`, `edit` or `later`. Until you approve, the team uses role titles. You can change a name later by editing its `name` field in `.local/avatars.json`. The role keeps its folder and memory.

Ask in chat to “Change only the journal language to French” or use the second command below. The first shows saved preferences. Changes apply to new entries only. Upgrading asks only for missing settings and preserves existing profiles, memory and journals. The terminal interview supports English and Russian. For other languages use chat.

```sh
python3 setup_crew.py --languages
python3 setup_crew.py --languages --journals fr
```

The first command below creates any missing local journals and memory folders and prints the current profiles without asking questions. The other two check the skills catalog and run the template tests.

```sh
python3 setup_crew.py --preview
python3 skills/registry.py check
python3 -B -m unittest discover -s tests
```

</details>

## Meet the team

Ask the CTO to use the [team selection guide](TEAM-SELECTION.md) to recommend a team, explain each role’s contribution and budget for required review.

Address a specialist by name or role. For a focused session, open a role folder such as [avatars/qa/](avatars/qa/) directly.

| Role | What to ask |
| --- | --- |
| [CTO](avatars/cto/IDENTITY.md) | What needs a decision before we start, and who should review the result? |
| [Business and systems analyst](avatars/analyst/IDENTITY.md) | Where does the current behavior differ from the agreed rule? |
| [Architect](avatars/architect/IDENTITY.md) | How can the list and the export share the same filter logic? |
| [Developer](avatars/developer/IDENTITY.md) | Can you implement the change and show how you checked it? |
| [QA engineer](avatars/qa/IDENTITY.md) | Which test would catch an export that silently drops the second page? |
| [Security engineer](avatars/security/IDENTITY.md) | Could the export include orders the user cannot see? |
| [DevOps engineer](avatars/devops/IDENTITY.md) | How will we spot a failed rollout and roll back safely? |

## From request to review

Ask the CTO to use the [task brief](TASK-BRIEF.md) to turn a short request into a plan, carry decisions across sessions and report results.

Suppose you choose **all 63 matching orders**. You can keep working with the CTO or agree on a plan and budget for separate sessions. Here is one possible handoff.

```mermaid
flowchart LR
    A["CTO · Agree on the rule"] --> B["Developer · Implement"]
    B --> C["QA · Verify independently"]
    C -->|Missing orders| B
    C -->|All checks pass| D["CTO · Review evidence"]
```

The developer reuses the list filters and removes the page limit from the export. QA checks that the CSV contains exactly the 63 expected order IDs, each once, even when exported from page two. The CTO compares the test results with the agreed rule and records the decision.

**To continue tomorrow**, ask the lead to save the task ID, decision, checks, and next step. In a fresh session, try “Resume ORD-01. Which export cases still need testing?” Replace `ORD-01` with your task ID. Each role can also record a reusable lesson in its own memory, such as testing exports from a page other than the first.

## Where the team keeps its work

Before handing off, run `python3 -B tools/state/check.py` to [check local task IDs, statuses and links](tools/state/README.md). The check leaves files unchanged.

Codex reads [AGENTS.md](AGENTS.md). Claude Code follows [CLAUDE.md](CLAUDE.md), a symlink to the same instructions. Sessions share what the team writes to files. Keep a separate backup of the local files you need.

| Local path | Contents |
| --- | --- |
| `.local/settings.json` | Communication, personal memory and journal languages |
| `.local/avatars.json` | Approved names and descriptions |
| `NOW.md`, `LOG.md`, `TASKS.md` | Active work, decisions, and task IDs |
| `avatars/<role>/memory/`, `avatars/<role>/journal/` | Each specialist’s notes, lessons, and work history |
| `tasks/`, `projects/` | Plans and project materials |
| `.local/` | Usage records and local decisions about skills |

[Git exclusions](.gitignore) keep these files out of ordinary commits. Check staged changes before sharing. Git still tracks changes to files already in the index. Keep secrets out of notes and logs.

## Reference guides

- [Usage reports](tools/usage/README.md) compare expected and actual runs and separate active time from summed participant time.
- [Team directory](CREW.md) and [working agreements](RULES.md) cover delegation, approvals, access, and budgets. Use the [plan template](templates/plan.yaml) for work across sessions.
- [28 engineering methods](skills/README.md) include testing, architecture analysis, and release readiness. Try `python3 skills/registry.py list --role qa`. Review each method and its access requirements locally before use. A checksum only verifies file contents.
- [Local tools](tools/README.md) cover memory checks, usage records, and optional consultation tracking. The optional tracker has additional Python and SQLite requirements.
- [Third-party sources and license terms](skills/SOURCES.md)
