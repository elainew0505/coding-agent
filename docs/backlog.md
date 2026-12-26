# Backlog

What's done, what's next, and ideas for later. When something is picked up, it gets a numbered note in [decisions/](decisions/) for its design, linked from here.

## Done

| Feature | Note | Where | Date |
|---|---|---|---|
| **The first version (MVP):** one task per run in a Docker sandbox; you review the diff | [0001](decisions/0001-sandbox-instead-of-approvals.md), [0002](decisions/0002-copy-in-diff-out.md) | PR #7 | 2026-11-02 |
| **File tools:** `read_file`, `write_file`, `edit_file`, and `--bash-only` to turn them off | [0004](decisions/0004-file-tools.md) | PR #11 | 2026-12-26 |
| **Tidying the repo:** test folders, one note per feature, `docs/`, `file_tools.py` | | PR #12 | 2026-12-26 |

## Now

**Comparing each tool with the CodeCrafters agent**, one at a time, and fixing what's worth fixing:

- [x] `read_file`: warn that line numbers aren't part of the file
- [ ] `write_file`
- [ ] `edit_file`
- [ ] `run_command`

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
| A bigger limit for `read_file` than 10,000 characters | Fewer calls on medium-sized files, but the context fills faster. The eval should pick the number ([0004](decisions/0004-file-tools.md)) |
| Suggest the closest match when `edit_file` finds none; check syntax after an edit | Left out of [0004](decisions/0004-file-tools.md) until the eval shows how often edits fail |
