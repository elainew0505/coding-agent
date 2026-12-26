# Backlog

What's done, what's next, and ideas for later. When something is picked up, it gets a numbered note in [decisions/](decisions/) for its design, linked from here.

## Done

| Feature | Note | Where | Date |
|---|---|---|---|
| **The first version (MVP):** one task per run in a Docker sandbox; you review the diff | [0001](decisions/0001-sandbox-instead-of-approvals.md), [0002](decisions/0002-copy-in-diff-out.md) | PR #7 | 2026-11-02 |
| **File tools:** `read_file`, `write_file`, `edit_file`, and `--bash-only` to turn them off | [0004](decisions/0004-file-tools.md) | PR #11 | 2026-12-26 |

## Now

**Tidying the repo**, with no change in what the agent does:

- [x] Tests: unit tests in `tests/`, tests that start a container in `tests/e2e/`
- [x] Notes: one note per feature, this backlog, and every document in `docs/`
- [x] Code: the file tools have their own module, `file_tools.py`

## Next

| Feature | What it is | To decide first |
|---|---|---|
| **Skills** | Saved instructions in a `SKILL.md`, run by typing `/name` or picked by Claude. Ported from the CodeCrafters repo | Where they load from. `SPEC.md` says nothing in the target repo may configure the agent; `~/.coding-agent/skills/` would keep that rule |
| **Subagents** | An `Agent` tool that hands a task to a fresh conversation and gets a report back. Ported from the CodeCrafters repo | How a subagent shares the parent's container, limits and cost |

## Later

| Feature | Notes |
|---|---|
| **The eval** (`coding-agent eval`, Phase 1): 50 SWE-bench tasks, with pass rate and cost | Fully planned: [0005](decisions/0005-eval.md), [SPEC-Phase1.md](SPEC-Phase1.md) |
| Follow-up tasks in one session, todo lists, project instruction files, history summaries | Phase 2 |
| Branch and commit on your repo, network access per command, auto-approve rules | Phase 3 |
| MCP, session resume, a full-screen terminal interface | Phase 4 |
| Suggest the closest match when `edit_file` finds none; check syntax after an edit | Left out of [0004](decisions/0004-file-tools.md) until the eval shows how often edits fail |
