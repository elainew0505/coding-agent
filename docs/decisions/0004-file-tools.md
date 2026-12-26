# 0004: Add read, write and edit tools next to run_command

- **Status:** accepted; implemented. Changes the "bash is the only tool" choice in `SPEC.md`'s introduction, modelled on mini-swe-agent; what `run_command` does is unchanged.
- **Date:** 2026-11-03; finished 2026-12-26
- **Commits:** `485b539` (PR [#11](https://github.com/elainew0505/coding-agent/pull/11), which holds the individual commits)
- **Spec:** `SPEC.md` § File tools (T1–T6), § First message
- **Code:** `src/coding_agent/file_tools.py` (the tools), `tools.py` (`TOOL_SETS`), `sandbox.py` (`read_bytes`, `write_bytes`), `prompts.py`
- **Tests:** `tests/test_file_tools.py`, `tests/test_tools.py`; in a container, `tests/e2e/test_tools_e2e.py` and `tests/e2e/test_program_e2e.py`

## Context

The MVP gives Claude one tool, `run_command`, and the tool description tells it to edit files with heredocs, `sed -i` or a short Python script. That keeps the harness tiny, but every edit depends on the model getting shell quoting right, and a wrong `sed` expression can silently change the wrong lines. Reading a file with `cat` also returns it without line numbers, capped at the head and tail, so the middle of a long file is cut out.

`SPEC-Phase1.md` had deferred a structured `edit_file` tool until the eval showed bash edits failing. The user chose to add the tools now, behind a switch, so the eval measures them instead of being their precondition.

## Options

1. **Keep bash only, with better tips in the tool description.** No new code; the model still has to quote every edit.
2. **Anthropic's text editor tool** (`str_replace_based_edit_tool`): view, create, str_replace, insert, a contract Claude is trained on. Its schema is Anthropic's, not ours.
3. **Custom tools, like `run_command`:** `read_file`, `write_file` and `edit_file` (exact-string replace), each with a pydantic model and a hand-written schema.
4. **Helper scripts in the image** (SWE-agent style), called through `run_command`. They'd have to be copied into every SWE-bench image too.

## Decision

Option 3, as specified in `SPEC.md` § File tools (T1–T6):

- On by default; `--bash-only` sends `run_command` alone, and the tool set is recorded, so `eval-compare` can compare them.
- `edit_file` replaces an exact string that must appear once (or with `replace_all`), the most common shape in coding agents and robust to lines shifting.
- The read and replace logic runs in host memory: the harness reads bytes with `docker exec … head -c`, and writes them back on `docker exec -i` stdin. Only `head`, `cat` and `sh` are needed in the container, so the tools work the same in the agent image and every SWE-bench image, and the logic is unit-testable without Docker.

## Questions decided

| Question | Decision | Why |
|---|---|---|
| What does `edit_file` return? | The edited lines with 3 lines of context each side | Claude can spot a wrong place or bad indentation without a second read, and it stays cheap |
| What if `old_string` appears more than once? | An error with the line numbers of the first 10 matches | "More than one match" alone makes Claude guess which one it meant |
| What if a file is too big, binary or not UTF-8? | An error that says what to do with `run_command` instead | The file tools never leave Claude stuck where bash would work |
| What if a file is too long to show at once? | Show the first part, and end with the lines shown and where to continue | Claude gets something useful from the first call. The CodeCrafters agent refuses instead, because a cut result can pass for the whole file; the closing line answers that. Check in the eval's trajectories that Claude doesn't overlook it |
| What if Claude copies `read_file`'s line numbers into an edit? | Both descriptions warn that they aren't part of the file; `edit_file` doesn't strip them | Stripping is a guess that could damage real text starting with a number and a tab. Added after comparing with the CodeCrafters agent |
| How does Claude ask for part of a file? | First and last line, both included | It matches how the footer reports a result ("lines 1-273"). The CodeCrafters agent takes a first line and a count, which suits "found it at 412, show the next 40"; both work, so there was no reason to switch |
| Why does reading stop at the first 1,000,000 bytes? | It keeps the harness's memory bounded, because the file is held there | Files that big are rare in a repo, and the footer says how to read later lines with `run_command` |
| Why does a result stop at 10,000 characters? | No reason was recorded; it is the same size as `run_command`'s output cap | Probably too small: a 1,000-line file (about 37,000 characters with its line numbers) took 4 reads, against 1 in the CodeCrafters agent, whose limit is 100,000 bytes. Bigger reads fill the context faster, so the eval decides |
| Is the write limit in characters or bytes? | Bytes, after UTF-8 encoding | Bytes are what is actually written |
| How does the loop find the right tool? | `tools.call(name, input)`, on a registry per tool set, bound to the sandbox once | No if-chain in the loop, and a tool outside the set is refused |
| Where do the facts about `/workspace` and git go? | In the first message, not the system prompt | The eval can use the same prompts with its own first message |

## Consequences

- The model gets three more tools to choose from, and the system prompt and `run_command` description now differ between tool sets. Each set is still fixed for a run, so prompt caching keeps hitting.
- New attack surface: model-chosen paths and file contents. They're always separate arguments or stdin bytes, never shell text, with tests that try `"; touch /tmp/pwned"`, `$(…)` and backticks. Sizes are capped (1,000,000 bytes per file, 10,000 characters of output) so the harness's memory stays bounded.
- File bytes pass through the host process's memory, but never your disk: the no-mounts rule from [0002](0002-copy-in-diff-out.md) still holds.
- The eval measures the agent with the tools, and `--bash-only` runs show whether they help. If they don't, the switch makes removing them easy.
- Searching stays with `run_command` (`grep`, `find`): it already has the timeout, output cap and kill-on-stop, and dedicated search tools can be added later if the eval shows a need.
- More code in `tools.py` to maintain: three input models, schemas and handlers.
- Left out for now, to revisit after the first eval run: a closest-match suggestion when `edit_file` finds no match (it needs a similarity search), and post-edit syntax or lint checks (they need tools in every task image, and the container has no network). The CRLF hint and the line numbers of non-unique matches cover the common cases; the trajectories, which hold every tool result, will show how often an edit fails and whether more is needed.

## `read_file` compared with the CodeCrafters agent

Checked on 2026-12-26 against every point in that repo's note, `notes/decisions/005-read-line-numbers-and-ranges.md`. The choices that already have a row in "Questions decided" aren't repeated.

| Point in its note | `read_file` | Why |
|---|---|---|
| Limit the result or the file? | The result, plus the 1,000,000-byte stop | A big file stays readable in parts, and asking for a huge range can't get around the limit |
| What counts toward the limit? | The numbered lines; not the footer | The line numbers cost context too |
| Limit in bytes or characters? | Characters for the result, bytes for the file | Characters are only a rough guide to cost for non-English text; the result limit is small enough for that not to matter |
| Number every read, or only parts? | Every read | One format, and Claude always knows where it is |
| How are lines counted? | From 1, split only on `\n` | The numbers agree with `grep -n`, so a search result can be passed straight in |
| A range past the end of the file | Shows the lines that exist | It usually means "the rest" |
| A start past the end, below 1, or after the end line | An error that says what is wrong | Claude can correct it in one step |
| An empty file | `(empty file)` | It can't be mistaken for a failed call |
| One very long line | Cut at 2,000 characters, with its length. That repo returns an error | The rest of the file still shows |
| Windows line endings | The `\r` is kept. That repo hides it | `edit_file` matches exactly, so Claude needs to see it |
| Text that isn't UTF-8 | Shown, with `�` for what can't be decoded. That repo returns an error | Most of the file is still useful, and `edit_file` refuses to change it |
| Should searching be part of reading? | No, use `grep` through `run_command` | Finding and fetching are different jobs |

Known limitations, all shared with that repo: the output doesn't show whether the file ends with a newline; an invisible marker at the start of some Windows files (a BOM) shows up in line 1; and each call has its own limit, so many reads in one turn can still add up.

## `write_file` compared with the CodeCrafters agent

Checked on 2026-12-26. That repo has no note for its Write tool; the points come from its code, its Edit note (`004-edit-tool.md`) and its backlog.

| Point | `write_file` | Why |
|---|---|---|
| Which tool for a small change? | The description points to `edit_file` | Rewriting a whole file to change one line is slower, and Claude can alter other lines by accident. Added after this comparison |
| The folder doesn't exist | Created. That repo returns an error | The error only costs a second call; a mistyped folder shows up in the diff |
| The file already exists | Replaced, and the description says so. Its permissions are kept, so a script stays executable | One tool both creates and replaces |
| What Claude hears back | The number of lines written | A quick check that all the content arrived |
| Text encoding and line endings | Always UTF-8, and written exactly as given. That repo uses the computer's default encoding | The same result on every machine |
| Safe if interrupted halfway? | No, the same as that repo | Only the copy in the container can be left half-written, and the diff shows it. In the backlog |

## Review notes

What the review before PR #11 found:

| Finding | Resolution |
|---|---|
| A command with a NUL byte, or one too long for the OS, crashed the run and lost its work. Already there before the file tools | `Sandbox.run()` raises `SandboxError`, which goes back to Claude as an error result |
| `read_file` on a file named `-` read standard input and said the file was empty | The path is sent as `./-` |
| The README, `SPEC.md` L1 and this note's status still described the agent before the file tools | Updated |

While tidying the tests afterwards: ignoring `--bash-only` or `--model` failed no test. `tests/e2e/test_program_e2e.py` now covers both.

## What the first real runs showed

Two Haiku 5.5 runs on the toy repo, 2026-12-26. One run each is too few to conclude anything:

- With all tools, Claude fixed the bug with `edit_file`, but read the code with `cat`, although the prompt says to use `read_file`. Check this in the eval's trajectories.
- With `--bash-only`, only `run_command` was sent. The bug was already fixed by then, so this run made no edit.
