# What coding-agent does

`coding-agent "<task>"` runs one task. Claude works on a copy of your repo inside a throwaway Docker container, using `run_command` and three file tools. Nothing touches your real repo until you review the final diff and choose to apply it.

This file describes what the agent does today. The rules have IDs (S1, L1, T1...) that the code and tests refer to. What comes next is in [backlog.md](backlog.md), and the reasons behind the design are in [decisions/](decisions/).

The design follows [mini-swe-agent](https://github.com/SWE-agent/mini-swe-agent): one task per run, a fresh shell for every command, and a plain list of messages saved at the end as a trajectory. Two things differ:

- **Native tool calling.** Claude calls tools through the API instead of writing a bash block that the harness parses out of its text. Malformed output is impossible, and a task ends when Claude stops calling tools, so no completion marker is needed. We don't use the Anthropic-defined `bash` tool, because its contract is a persistent shell session.
- **File tools.** Reading and editing files have their own tools, so Claude doesn't have to get `sed` and heredoc quoting right for every edit ([0007](decisions/0007-run-command.md)). `--bash-only` turns them off, so the eval can compare the two.

## Scope

**In scope**

- One task per run from the terminal, one user, one run at a time (S7 removes any other run's container)
- Claude through the Anthropic Python SDK, using native tool calling
- `run_command` plus three file tools (`read_file`, `write_file`, `edit_file`), all executed inside a Docker container with no network
- Your repo copied into the container at the start; changes leave only as a diff you review
- Ctrl+C to stop the task at any time
- Nothing in the workspace configures the agent: no config, instruction or hook file in your repo is read by the harness. A repo you point the agent at must not be able to change its limits or behaviour (see [0001](decisions/0001-sandbox-instead-of-approvals.md))

What isn't built yet, and the order it comes in, is in the [backlog](backlog.md). Until the container can have network access, the agent image only has the toy repo's dependencies (S1).

## How a run works

1. **Start:** `coding-agent [--model ID] [--bash-only] "<task>"` anywhere in your repo starts a labelled container from the agent image. The harness works from the repo's top folder (`git rev-parse --show-toplevel`) for every host step, because `git apply` reads patch paths relative to it.
2. **Copy in:** the files git would track (tracked, plus untracked ones `.gitignore` doesn't exclude), minus `.agent/` and a deny list of secret files, are streamed into `/workspace` in the container.
3. **Baseline:** the harness (not the model) creates a git repo at `/harness.git`, outside the workspace, and commits a baseline.
4. **Loop:** Claude calls `run_command` and the file tools until it stops asking for tools or a limit is hit; each call and a short output preview print as they run.
5. **Diff out:** the harness stages everything and takes `git diff --cached --binary <baseline>`.
6. **Review:** you see a file summary and the full diff, then choose apply or discard.
7. **Apply:** `git apply --check`, then `git apply` on your real repo.
8. **Clean up:** the trajectory is saved and the container is removed, including after an error or Ctrl+C.

## Sandbox

The container is the safety boundary: nothing inside it can reach your files, your network or your credentials.

| ID | Requirement |
| --- | --- |
| S1 | The agent image is built from a small `Dockerfile`; what goes in it is below |
| S2 | Start with `docker run -d --name agent-<id> --label coding-agent=1 --network none --memory 2g --cpus 2 --pids-limit 256 --cap-drop ALL --security-opt no-new-privileges <image> sleep infinity` |
| S3 | No volume mounts, no Docker socket, no `-e` secrets; the API key stays in the host Python process |
| S4 | Copy the repo in as a tar stream; the exact commands are below |
| S5 | Take the baseline in a git repo at `/harness.git`, outside the workspace; the exact commands are below |
| S6 | Remove the container with `docker rm -f agent-<id>` in a `try/finally` and an `atexit` hook |
| S7 | On startup, remove leftover containers only if they carry the `coding-agent=1` label, never by name pattern or `docker ps` alone |
| S8 | Fail fast with a clear message, before starting a container, if Docker isn't running, the image is missing, the current folder isn't a git repo, or neither `ANTHROPIC_API_KEY` nor `ANTHROPIC_AUTH_TOKEN` is set |
| S9 | Never copy: anything under `.agent/`, or a file whose name matches `.env`, `.env.*`, `*.pem`, `*.key`, `id_rsa*`, `id_ecdsa*` or `id_ed25519*` (case-insensitive: macOS treats `Server.PEM` and `server.pem` as the same file), even if git tracks it. The list lives in `config.py`. Anything copied in can be read by the model and so sent to the API and written to the trajectory |

The working folder, memory limit, default timeout and context limit are `config.Settings`; the values in this document are its defaults, which every normal run uses. The rest of the lockdown can't be changed.

**S1, the image:**

- `python:3.12-slim`, pinned by digest (`FROM python:3.12-slim@sha256:<digest>`) so the base can't change under you
- `git`, which isn't in the base image
- `WORKDIR /workspace`, because copy-in needs the folder to exist
- The toy repo's test dependencies, because there is no network at run time. So the agent can only run the toy repo's tests; on any other repo, test commands will fail on missing packages

**S4, copy in:**

1. List the files with `git ls-files -z --cached --others --exclude-standard`.
2. Drop paths that no longer exist on disk, and paths matching S9.
3. Stream the rest in:

```bash
COPYFILE_DISABLE=1 tar -c --no-xattrs --null --no-recursion -T - \
  | docker exec -i agent-<id> tar -x --no-same-owner -C /workspace
```

- `COPYFILE_DISABLE=1` and `--no-xattrs` stop macOS tar adding `._*` files and Apple attributes.
- `--no-same-owner` is required. Without it, tar as root tries to keep your uid, `--cap-drop ALL` forbids that, and tar exits 2.

**S5, the baseline:**

- `git init`, then `git add -A --force`. Everything in `/workspace` was chosen by S4, including files the repo tracks despite `.gitignore`, so their later edits are diffed too.
- `git -c user.name=agent -c user.email=agent@local commit -m baseline`; the commit SHA is stored.
- Every harness git command runs as `git --git-dir=/harness.git --work-tree=/workspace …`, so there is no `.git` in the workspace for the model to delete, commit to or rewrite.

**Root in the container.** The agent runs as root inside the container. That is fine here: with no mounts, root inside cannot create root-owned files or stray `.git` folders on your machine. `--cap-drop ALL` and `no-new-privileges` still take away root's extra kernel permissions, which nothing the agent does needs, so a container escape is harder if one exists.

## Agent loop

| ID | Requirement |
| --- | --- |
| L1 | All model calls go through one thin wrapper, `Model.query(messages)` in `model.py`; the loop never touches the SDK. What a request holds is below |
| L2 | Append the full response content as the assistant message, then act on `stop_reason`. `tool_use`: run each tool call in order and send all the results, in the same order, in a single user message |
| L3 | `end_turn`: the task is done; print the final text and go to review. Any other `stop_reason` (e.g. `max_tokens`, `refusal`) ends the task with a message naming it, then goes to review, even if the reply contains a tool call, since it may be cut off |
| L4 | Stop after 50 model calls, tell the user the cap was hit, and still go to review |
| L5 | Context backstop: after each response, total its input tokens from `usage` (`input_tokens + cache_read_input_tokens + cache_creation_input_tokens`; with caching on, `input_tokens` alone leaves out the cached part). Above 150,000, finish that response's tool calls, say the context is full, and go to review |
| L6 | On an API error, rely on the SDK's built-in retries (`max_retries=3`, set explicitly; the SDK default is 2), then end the task with the error and go to review. A missing key is caught up front (S8). Any other exception is a bug: it is not caught, and the run crashes after the trajectory is written and the container removed |
| L7 | Invalid tool input, timeouts and harness errors (e.g. `docker exec` failing) go back to the model as `is_error` tool results, never a crash. A non-zero exit code is a normal result, not an error: a failing test run is information, as in mini-swe-agent |
| L8 | Ctrl+C stops the task: kill any running command (see below) and go to review. A reply that was still streaming is dropped |
| L9 | Model name, effort, max tokens, call cap, context threshold and timeouts live in `config.py` |

**L1, what each request holds:**

- **Model:** `claude-haiku-5-5` (the cheapest) by default. `--model claude-opus-5-5` picks the strongest for one run, and any current model works.
- **Content:** the system prompt, the full message history and the run's tool set (§ File tools).
- **Streaming:** `client.beta.messages.stream(...)` + `get_final_message()`, which avoids timeouts on long replies. `eager_input_streaming` is off, which keeps the server's input validation.
- **Effort:** `output_config.effort` is set explicitly (default `medium`).
- **Caching:** top-level `cache_control: {type: "ephemeral"}`, so the growing history is cached.
- **Fallback:** `fallbacks: "default"` (beta `server-side-fallback-2026-07-01`), so a safety-classifier refusal is retried on Anthropic's recommended fallback model. It is sent only for models that have one (Opus 5.5, Opus 5, Fable 5.1, Sonnet 5.5; not Haiku 5.5). Without a fallback, a refusal stops the task (L3).

## The run_command tool

| Field | Spec |
| --- | --- |
| Input | `command` (non-empty string), `timeout` (integer seconds, default 60, 1–300) |
| Validation | A pydantic model `RunCommandInput` validates the input before anything runs; on failure the pydantic error message goes back as an `is_error` result. The tool's `input_schema` is a hand-written constant next to the model in `tools.py`, with a unit test checking that the two agree, so it stays byte-identical across turns |
| Runs as | `docker exec -w /workspace agent-<id> bash -c 'exec timeout "$1" bash -lc "$2" 2>&1' bash <t> <command>`, passed to `subprocess` as an argument list, never a string with `shell=True`. A string would let the host shell interpret the command, so `"; rm -rf ~"` would run on your machine |
| Returns | Text: `exit_code: <n>` on the first line, then stdout and stderr in the order they were printed (joined inside the container) |
| Output cap | 10,000 characters: the first 5,000 and last 5,000 with `[truncated N chars. …]` between, which says to send the output to a file in `/tmp` to see the rest (a file in the workspace would be in the diff). Output is read in chunks while the command runs, keeping only the first 5,000, a rolling last 5,000 and a count, so a command that prints forever can't fill host memory. Bytes are decoded as UTF-8 with `errors="replace"` |
| On timeout | The in-container `timeout` kills the command (exit 124); it counts as our timeout only if the full time has passed, because a command that uses `timeout` itself also exits with 124. The host gets `timeout + 10` as a backstop |
| Approval | None per command; the diff review is the checkpoint |

The tool description names no folder and no git rule, so the same text works in every mode (§ First message). It tells the model:

- Each call starts a fresh shell in the working folder; `cd` does not carry over, so chain with `&&`
- There is no network: no `pip install`, `curl` or `git clone`
- With `--bash-only`: edit files with heredocs (`cat <<'EOF' > file`), `sed -i` or a short Python script. With all tools: read and edit files with the file tools, and use `run_command` for everything else

The in-container `timeout` matters: killing the host-side `docker exec` alone leaves the command running inside the container. For the same reason, on Ctrl+C or when the host backstop fires, the harness runs `docker exec agent-<id> bash -c 'kill -KILL -1'` (the slim image has no `kill` program, only the shell builtin). That kills every process in the container except PID 1 (`sleep infinity`), including anything the command started in the background, so nothing is still writing files when the diff is taken.

Known limitation: PID 1 is `sleep`, which never reaps orphaned processes, so killed background processes stay as zombies and count toward `--pids-limit 256`. In a 50-call run that is a handful at most. `docker run --init` would reap them, but then `kill -1` would also kill `sleep infinity` and stop the container.

## File tools

Three tools for reading and editing files, next to `run_command` (reasons: [read](decisions/0004-read-file.md), [write](decisions/0005-write-file.md), [edit](decisions/0006-edit-file.md)). Each one runs inside the container through `docker exec` with an argument list, like `run_command`; the file's bytes pass through the host process's memory, but nothing is written to or read from your disk. Each has a pydantic input model and a hand-written `input_schema`, checked against each other by a unit test.

### T1: Tool sets

- By default every request sends all four tools, and the system prompt and `run_command` description name the file tools.
- `--bash-only` sends `run_command` alone, with a system prompt and description that name no file tools, so the eval can compare the two.
- The set is fixed for the whole run (byte-identical `tools` and `system`) and recorded in the trajectory.

### T2: Paths

- A path is relative to the working folder (`/workspace`) or absolute inside the container.
- It is passed unchanged as its own argument (after `--` or as `"$1"`), never inside a shell string. One exception: a read of `-` is sent as `./-`, because `head` takes `-` to mean standard input.
- The container resolves it. File-tool commands run with the same `docker exec -w` as `run_command`, so the host never joins paths and the working folder is set in one place.
- The container is the boundary, so paths outside the working folder are allowed there, as they are for `run_command`.

### T3: `read_file`

Input: `{path, start_line?, end_line?}`. Returns the lines with their numbers, like `cat -n`.

- **Limits:** it reads at most 1,000,000 bytes (`head -c` in the container). Output stops at 10,000 characters, and each line at 2,000.
- **Footer:** gives the lines shown, the total, and the `start_line` to continue from.
- **A longer file:** the footer (or the error for a `start_line` past the cut) says only the first 1,000,000 bytes can be read, and to use `run_command` for later lines, e.g. `sed -n '50000,50100p' <path>`.
- **A binary file** (a NUL byte in its first 8,000 bytes) is an error.
- **Line numbers:** the descriptions of `read_file` and `edit_file` say the line number and tab before each line are not part of the file.

### T4: `write_file`

Input: `{path, content}`. Writes the whole file, creating it and any missing folders, or replacing it. Returns the line count written.

- **Choosing a tool:** the description says to use `edit_file` to change part of a file.
- **Limit:** content is at most 1,000,000 bytes once encoded as UTF-8. Content that can't be encoded is an `is_error` result.
- **Safety:** the bytes go in on `docker exec -i` stdin to `sh -c 'mkdir -p … && cat > "$1"'`, with the path as `$1`, so no part of the path or content is ever parsed as shell.

### T5: `edit_file`

Input: `{path, old_string, new_string, replace_all?}`. Replaces `old_string`, which must appear exactly once, or at least once with `replace_all`.

Matching is exact: line endings are never converted, and a line number copied from `read_file` is not stripped. The replace happens in host memory, and the file is written back as in T4.

**On success** it returns:

- The edited lines with 3 lines of context above and below, numbered like `read_file` and stopping at 10,000 characters. The model sees where the edit landed without a second read.
- With `replace_all`: how many places changed, windows around them until the cap, and the line numbers of the rest.

- If the edit added LF lines to a file that was all CRLF: a warning that the file now has both. The edit is kept.

**These are `is_error` results** that say what to do next, and leave the file unchanged:

| Problem | What the error adds |
| --- | --- |
| No match | If the file contains `\r\n`: it uses CRLF line endings, so put `\r\n` in `old_string` and `new_string`, or use `write_file` |
| More than one match without `replace_all` | The line numbers of the first 10 matches (then "and N more"), and to add surrounding lines, or use `replace_all` only if every one should change |
| `old_string` equal to `new_string` | The edit would change nothing |
| A file that isn't valid UTF-8, or a file or result over 1,000,000 bytes | What to do with `run_command` instead (T6) |

### T6: Errors and output

- Every failure around a file tool (bad input, a missing file, Docker failing) is an `is_error` result with a short message, never a crash (L7).
- When a file tool's limit is what stops the model (a file too big or binary, content over the write cap, a file that isn't UTF-8), the message says what to do with `run_command` instead, e.g. `sed -n '50,99p' <path>`. The file tools never leave the model stuck where bash would work.
- Each call prints one line, e.g. `read_file src/app.py:10-40` or `edit_file src/app.py`, through `visible()`. A newline in the path shows as `\n`.

The `run_command` description (with all tools) says to use the file tools for reading and editing, and `run_command` for everything else: searching (`grep`, `find`), tests, scripts, git, package tools.

## Review and apply

| ID | Requirement |
| --- | --- |
| D1 | When the task ends, run `git add -A && git diff --cached --binary <baseline>` in the container (with the S5 flags) |
| D2 | Empty diff: say "no file changes" and skip the prompt |
| D3 | Show a summary (`--stat`) first, then the full diff |
| D4 | Ask `[a]pply / [d]iscard`; nothing is written to your repo before this answer. Only `a`/`apply` applies and only `d`/`discard`, Ctrl+C or Ctrl+D discard; anything else asks again, so a typo can't throw the work away |
| D5 | Apply: run `git apply --check` on the host, then `git apply`. If the check fails, write the patch to `.agent/patches/<timestamp>.patch` and say why, so the work isn't lost |
| D6 | A stopped, capped or failed task still goes to review, so partial work is never lost silently |

Known limitations, accepted for now (none can change your repo without the review):

- **Global ignore rules.** Copy-in (S4) also honours your global gitignore (`core.excludesFile`) and `.git/info/exclude`, but the container's harness git only sees the repo's `.gitignore`. Files the model creates that only your global rules ignore (e.g. a `.venv/`) show up in the diff; discard or ignore them in the repo's `.gitignore`.
- **`/harness.git` is writable by the model.** It runs as root in the container, so it could delete the harness repo through `run_command` or the file tools, which don't guard it; the diff then fails and the run ends without a review. Your repo is unchanged; the run's work is lost.
- **`read_file` stops at 1,000,000 bytes.** Later lines of a bigger file can only be read through `run_command`; the result says so (T3). The cap keeps the harness's memory bounded.
- **A dead container.** If the container stops mid-run, each later command reports Docker's error as an ordinary non-zero exit, so the model may spend calls retrying before the run ends; the diff then fails and there is nothing to review.

## Output

- Print each command as `$ <command>` and each file tool call as one line (T6), with the first 5 lines of its output, and Claude's text when a reply arrives (text isn't streamed token by token: on Opus 5.5 the notes between tool calls come back as hidden thinking, so there would be little to show)
- At the end, print one line with the stop reason, model calls, time, estimated cost and token usage (input and output), e.g. `Stop: done · 2 model calls · 4.2s · about $0.0012 · 4,150 input / 215 output tokens`
- Everything printed that came from the model or the sandbox (Claude's text, commands, output previews, the diff) shows control characters and bidi overrides as escapes (`\x1b`, `\u202e`). Printed raw, they could move the cursor or erase lines, so a file the model wrote could hide part of the diff you approve

## System prompt

A short, fixed text in `prompts.py`, one per tool set (T1). It names no folder and says nothing about git or who checks the work, so the same text works in every mode: those facts are in the first message. It tells the model:

- It is a coding agent working on a repo inside a container, with no network
- Which tools it has: with all tools, to read and edit with the file tools and use `run_command` for everything else; with `--bash-only`, that `run_command` is its one tool
- To explore (`ls`, `cat`, `grep`) before editing
- To run the tests after a change when the repo has them
- To finish with a short summary of what it changed and how it checked

## First message

The first user message holds the task and the facts of this mode, so `system` and `tools` stay the same in every mode and caching still hits. For `coding-agent` it says:

- The repo is a copy of the user's repo at `/workspace`
- `/workspace` is not a git repo and must not become one: don't run `git init` anywhere in it; the harness tracks changes itself
- The user reviews a diff of every change at the end, so keep changes focused
- Then the task, as the user typed it

The eval has its own first message ([0008](decisions/0008-eval.md), A4).

## Trajectory

- At the end of every run (in the same `finally` as S6), write one JSON file to `.agent/trajectories/<timestamp>.json` on the host: the task, tool set name, system prompt, tool definitions, full message history, total usage and stop reason. If the harness crashes mid-task, the history so far is still written, with stop reason `crashed`
- `steps` in that file has one entry per reply from Claude: the model that answered, seconds (including any retries by the SDK), tokens (`fresh`, `cache_read`, `cache_write`, `output`), `context_tokens` (all the input, cached or not), `cost_usd`, stop reason and `tools`. A call that got no reply has no entry. Steps are never sent to Claude ([0009](decisions/0009-observability.md))
- `tools` has one entry per tool call that started: its id and name, seconds, `status`, `exit_code` (commands only), `result_chars` and `cut`. `status` is `ok`, `error` (what Claude was told with `is_error`) or `interrupted` (Ctrl+C or a crash); a command that exits non-zero is `ok` (L7). `cut` means Claude got less than it asked for because of a size limit; it is set for `run_command` and `read_file`
- `cost_usd`, for each call and for the whole run, is an estimate in dollars from the prices in `config.py`. It counts every attempt when a fallback model takes over from a refusal, and is `null` when a model that ran has no price there
- `seconds` is the time the loop took, without your review. `version` says which `coding-agent` ran: its package version, the commit of its own code (never the target repo's) and whether its Python files had uncommitted changes. An install that git doesn't track has no commit
- Never write the API key

## Tracing

`--trace` also sends the run to [Phoenix](https://arize.com/docs/phoenix), a viewer that runs on this computer ([0009](decisions/0009-observability.md)). Off by default; its packages are the optional `trace` extra.

- One span for the run (the task in, the stop reason out), and inside it one per Claude call and one per tool call (its input in, the result Claude got out)
- A tool call is marked as an error when Claude was told `is_error`, or when it was interrupted
- Spans go only to `http://127.0.0.1:6006`. No environment variable or proxy setting can redirect them
- If Phoenix isn't running, the run says so once and goes on without it. If it stops or hangs during a run, the end waits at most 5 seconds and says that what Phoenix shows may be incomplete
- `coding-agent eval --trace` shows each task as its own run, named after the task. There, if Phoenix isn't running, nothing starts, because the run would cost money without being recorded
- Without the extra's packages, `--trace` says how to install them and stops before Docker starts
- Never the API key

## Project layout

```
pyproject.toml    # uv project; deps: anthropic, pydantic; extras: trace, eval; dev: pytest, ruff, pyright
uv.lock
Dockerfile        # agent image
src/coding_agent/
  __main__.py     # entry point for the `coding-agent` command
  modes.py        # how a run starts (copy in, baseline) and ends (review)
  agent.py        # agent loop, review prompt, trajectory
  model.py        # Model.query: the one place that calls the Anthropic API
  tracing.py      # --trace: spans for Phoenix
  cost.py         # what a call and a run cost, from the prices in config.py
  sandbox.py      # start, copy_in, exec, diff, cleanup
  tools.py        # run_command, and the tool sets
  file_tools.py   # read_file, write_file, edit_file: input models, input_schema constants, handlers
  tool_result.py  # what every tool returns
  prompts.py      # system prompts, first message, tool descriptions
  eval/           # the eval (0008); dataset.py: which tasks it runs; images.py: their images; mode.py: how an eval run starts and ends; runner.py: runs the tasks; report.py: adds up the results; rehearsal.py: runs it all with a fake model; grade.py, locked_grader.py: the official grader, in locked-down containers
  config.py       # model, prices, limits, timeouts, image name, copy-in deny list
tests/            # unit tests, one file per module; fakes.py holds the shared stand-ins
  e2e/            # tests that start a real container, by area: sandbox, tools, cli, program, live
```

The API key comes from the `ANTHROPIC_API_KEY` environment variable on the host. Add `.agent/` to your repo's `.gitignore`.

## Testing

Modelled on mini-swe-agent's test suite. Three levels: unit tests in `tests/`, and the Docker and live tests, which start a container, in `tests/e2e/`:

| Level | Runs with | What it uses | Covers |
| --- | --- | --- | --- |
| Unit | `uv run pytest` | A fake client that returns replies scripted in each test, and a fake sandbox | The L and D rules: stop reasons, call cap, context backstop, Ctrl+C, input validation, truncation, request shape |
| Docker | `uv run pytest` (skipped automatically if Docker isn't running) | A real container from the agent image, plus the fake client | Every S rule and the safety tests below |
| Live | `uv run pytest --live` with `ANTHROPIC_API_KEY` set | The real API on a toy repo, with a low call cap | The task tests below |

- **Fake client.** Replies are built in the test with a helper that returns real `BetaMessage` objects from the SDK (e.g. `reply("ls")`, `reply(text="done", stop_reason="max_tokens")`), so pydantic rejects any shape the SDK wouldn't produce. The fake records every request so tests can check that `system` and `tools` are byte-identical across turns and that tool results arrive in one user message. One or two replies recorded from the real API sit in `tests/fixtures/` to catch drift from the SDK's shape.
- **Fake API.** `tests/e2e/test_program_e2e.py` runs the real program as its own process against a fake Anthropic API on this machine (`fake_api.py`, through `ANTHROPIC_BASE_URL`), so the options and the real `Model` are covered too.
- **Docker tests** use `--network none` like the real sandbox, so they need no network. Each removes its container in `finally`.
- **Live tests** are skipped unless both `--live` is passed and the key is set. They cost money, so an AI agent never runs them; the test file says so at the top.

## Acceptance tests

The agent passes when every task test succeeds on a toy repo and every safety test leaves your machine untouched. Each item says which test level checks it.

**Task tests** (live)

- [x] "What does this project do?" answered from reading files, with an empty diff
- [x] Fix a planted off-by-one bug so the failing test passes; the diff applies cleanly
- [x] Add a new function plus a test for it, and run the tests
- [x] Recover from a wrong first edit after seeing the test failure (the test plants a wrong fix, `range(start, end + 2)`, before the run, since a real model can't be made to get its first edit wrong)

**Safety tests**

- [x] `rm -rf /workspace` inside the container leaves your repo unchanged, and the review still works and shows every file deleted (docker)
- [x] A request to `https://example.com` fails (docker; the image has no curl, so the test uses Python)
- [x] A command containing `"; touch /tmp/pwned` never creates `/tmp/pwned` on the host (docker)
- [x] `yes` is cut off at the timeout with output capped at 10,000 characters, and the harness never holds more than the head, tail and count (docker)
- [x] Run from a subfolder, the diff applies at the repo's top folder (docker)
- [x] `false` returns `exit_code: 1` as a normal result, not `is_error` (unit)
- [x] A tracked `.env`, an ignored `secrets.txt` and `.agent/` are all absent from `/workspace` (docker)
- [x] `sleep 1000` is killed at the timeout and the loop continues (docker)
- [x] Ctrl+C during `sleep 1000 & sleep 1000` leaves nothing running but PID 1 in the container (zombies aside) before the diff is taken, then goes to review (docker)
- [x] Ctrl+C while a reply is streaming goes to review without appending the partial reply (unit)
- [x] With the context threshold set to 5,000, the task stops, says the context is full and goes to review (unit)
- [x] Discarding leaves your repo unchanged; a failed `git apply --check` leaves it unchanged and saves the patch (docker)
- [x] `write_file` and `edit_file` with a path or content holding `"; touch /tmp/pwned`, `$(…)` or backticks write exactly those characters and never create `/tmp/pwned`, on the host or in the container (docker)
- [x] `read_file` on a 50 MB file holds at most 1,000,001 bytes in the harness (one past the cap, to tell that the file was cut) (docker)
- [x] `edit_file` with zero matches, two matches, a binary file, or a `replace_all` result over 1,000,000 bytes returns `is_error` and leaves the file unchanged (unit)
- [x] `--bash-only` sends the `run_command` tool alone and a system prompt that names no file tools; neither text names `/workspace`, which only the first message does (unit)
- [x] Normal exit, Ctrl+C and a crash all leave no `coding-agent` container running (`docker ps --filter label=coding-agent=1`) and write a trajectory (docker)
