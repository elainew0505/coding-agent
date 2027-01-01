# Backlog

What's done, what's next, and ideas for later. When something is picked up, it gets a numbered note in [decisions/](decisions/) for its design, linked from here.

## Done

| Feature | Note | Where | Date |
|---|---|---|---|
| **The first version (MVP):** one task per run in a Docker sandbox; you review the diff | [0001](decisions/0001-sandbox-instead-of-approvals.md), [0002](decisions/0002-copy-in-diff-out.md) | PR #7 | 2026-11-02 |
| **File tools:** `read_file`, `write_file`, `edit_file`, and `--bash-only` to turn them off | [0004](decisions/0004-read-file.md), [0005](decisions/0005-write-file.md), [0006](decisions/0006-edit-file.md), [0007](decisions/0007-run-command.md) | PR #11 | 2026-12-26 |
| **Tidying the repo:** test folders, one note per feature, `docs/`, `file_tools.py` | | PR #12 | 2026-12-26 |
| **Reviewing each tool:** output order and timeouts in `run_command`, clearer descriptions | [0004](decisions/0004-read-file.md), [0005](decisions/0005-write-file.md), [0006](decisions/0006-edit-file.md), [0007](decisions/0007-run-command.md) | PR #13 | 2026-12-26 |
| **Automatic checks on GitHub** for every pull request | | `.github/workflows/checks.yml` | 2026-12-26 |
| **Observability:** the time, tokens and cost of every step, and `--trace` to view a run in Phoenix. Not tried yet: `--trace` with a real run, and a replay | [0009](decisions/0009-observability.md) | PR #15 | 2026-12-28 |
| **Secret scan:** GitHub blocks pushes that contain a key it recognizes (a repo setting), and Gitleaks scans the whole history | | `.github/workflows/checks.yml` | 2026-12-28 |

## Now

**The eval:** Tasks 1 to 11 of 12 are done: the grader works on the Mac, and the 50 tasks are split into 12 to improve the agent on and 38 to measure it, 4 of them excluded because their tests need the internet. The other 46 known fixes pass. The sandbox and model take their settings from the caller. A run is split into Setup and Finish (`modes.py`). The eval's own Setup opens a task's image in our sandbox and removes any later git history. The eval has its own first message. The grader's containers are locked down too. `coding-agent eval` runs many tasks and can carry on after a stop, with a spending limit. The real Haiku has solved one development task (`django-12262`, about $0.003). A finished run is graded and gets a report. With a fake model that writes the known fixes, all 46 tasks are resolved; with one that does nothing, all 46 are empty. The first real run on the development set resolved 6 of 12; the failures are explained in `0008` § The first development run. Next: improve the agent on the development set, then Task 12's run on the test set. [0008](decisions/0008-eval.md) § Tasks

## Next

| Feature | What it is | To decide first |
|---|---|---|
| **Skills** | Saved instructions in a `SKILL.md`, run by typing `/name` or picked by Claude. Ported from the CodeCrafters repo | Where they load from. `SPEC.md` says nothing in the target repo may configure the agent; `~/.coding-agent/skills/` would keep that rule |
| **Subagents** | An `Agent` tool that hands a task to a fresh conversation and gets a report back. Ported from the CodeCrafters repo | How a subagent shares the parent's container, limits and cost |
| **Research: memory and long-running tasks** | How the agent can keep working past one context window (history summaries), resume a stopped run, go past 50 model calls, and remember useful facts between runs. The result is a decision note, not code. After the eval, which shows how often runs hit these limits | What may be remembered, and where it's stored. Nothing in the target repo may configure the agent, and saved notes could carry injected instructions into later runs |

## Later

| Feature | Notes |
|---|---|
| Follow-up tasks in one session, todo lists, project instruction files | Phase 2 |
| Branch and commit on your repo, network access per command, auto-approve rules | Phase 3 |
| MCP, a full-screen terminal interface | Phase 4 |
| Bigger limits than 10,000 characters for `read_file` and command output | Fewer calls on medium-sized files, but the context fills faster. The eval should pick the number ([0004](decisions/0004-read-file.md)) |
| Save long command output to a file in the container, so Claude can read the middle | Today the middle is lost, and Claude has to run the command again |
| Refuse to edit or replace a file Claude hasn't read, or that changed since | Stops Claude overwriting something it never saw. Needs memory between tool calls. A smaller step: `write_file` says whether it created or replaced the file |
| Let Claude undo its changes to one file | It has no git in the workspace, so it can't restore the original. You can only apply or discard the whole diff |
| Finish a write completely or not at all | An interrupted write can leave a half-written file, but only in the copy |
| Let `read_file` show images | For screenshots and diagrams; today they're refused as binary |
| Several edits in one `edit_file` call | Fewer calls when one file needs many small changes |
| Suggest the closest match when `edit_file` finds none; check syntax after an edit | Left out of [0006](decisions/0006-edit-file.md) until the eval shows how often edits fail |
