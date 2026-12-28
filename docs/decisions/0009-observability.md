# 0009: See what each step did and cost

- **Status:** accepted; implemented, except trying Phoenix with a real run and a replay (Task 7), skipped for now
- **Date:** 2026-12-26; decisions made while building added 2026-12-27 and 2026-12-28
- **Rules:** [SPEC.md](../SPEC.md) § Output, § Trajectory and § Tracing
- **Code:** `src/coding_agent/agent.py`, `cost.py`, `tracing.py`, `__main__.py`; prices in `config.py`
- **Tests:** `tests/test_agent.py`, `tests/test_cost.py`, `tests/test_tracing.py`, `tests/test_main.py`, `tests/e2e/test_program_e2e.py`
- **Comes before:** the eval ([0008](0008-eval.md)), because details that aren't recorded during a paid run are lost

A run used to save every message and the total tokens. You could see what Claude did, but not which step was slow, expensive or failed. Two things change:

1. **Every run saves the details of each step** in its trajectory file.
2. **`coding-agent --trace "<task>"` also sends the run to Phoenix,** a free viewer that runs on your own computer.

## What every run saves

| For each | Recorded |
|---|---|
| **Call to Claude** | The model that answered, seconds, tokens (fresh, cache read, cache write, output), context size, cost, stop reason |
| **Tool call** | Tool, seconds, whether it was ok, an error or interrupted, exit code for commands, size of the result, whether it was cut |
| **Run** | Total seconds and cost, and the version of `coding-agent` (git commit, and whether there were uncommitted changes) |

It goes in a new `steps` list, one entry per call to Claude with its tool calls inside. The messages stay exactly as they were sent. The line at the end of a run also gains the time and cost.

## What Phoenix shows

Each run is a tree of steps, called spans. Open one to see what went in, what came out, its time and its tokens:

```
Run: "Fix the failing test"        we add this
├─ Claude call 1                   automatic
├─ run_command: grep -rn "range"   we add this
├─ Claude call 2                   automatic
└─ edit_file: calc/ranges.py       we add this
```

- Claude calls come from the add-on `openinference-instrumentation-anthropic`, which covers the streaming call we use.
- The run and tool spans are ours, in `tracing.py`. Failed tool calls are marked as errors.

**Replay:** Phoenix can send one Claude call again, with a different prompt or model. It can't run the tools again or continue the run. Looking is free, but **a replay is a paid call to Claude** and needs an API key entered in Phoenix. Use a separate key with a low spending limit.

## Starting Phoenix

```bash
docker run -d --name phoenix -p 127.0.0.1:6006:6006 \
  -v phoenix-data:/data -e PHOENIX_WORKING_DIR=/data \
  -e PHOENIX_ALLOW_EXTERNAL_RESOURCES=false \
  -e PHOENIX_ENABLE_AUTH=false \
  -e PHOENIX_DISABLE_AGENT_ASSISTANT=true \
  -e OPENSSL_armcap=0 \
  arizephoenix/phoenix:23.3.0
```

Then open `http://localhost:6006`. Stop it with `docker stop phoenix`, and start it again with `docker start phoenix`. The image is about a 330 MB download. Checked on 2026-12-28 on an M4 Mac with Docker Desktop 4.36: only this computer can open the page, and saved runs survive a restart.

## Questions decided

| Question | Decision | Why |
|---|---|---|
| Which viewer? | Phoenix, instead of building our own | It shows more than a text timeline, can replay a call, and there is no viewer to maintain |
| Does it cost anything? | No. Only the free version you run yourself, with no account | It has no paid features. The hosted products aren't used |
| Where does the data go? | Only to this computer. The address is fixed to `127.0.0.1` in the code, and environment variables and proxy settings are ignored | Traces hold your code. Before this, `HTTP_PROXY` alone sent them to another address: a test showed it |
| Can Phoenix itself reach the internet? | It makes no requests of its own (`PHOENIX_ALLOW_EXTERNAL_RESOURCES=false`), and only this computer can open its page (`127.0.0.1`) | This also turns off its usage analytics. A replay still calls Claude |
| Does Phoenix ask for a login? | No (`PHOENIX_ENABLE_AUTH=false`) | Only this computer can open it. Phoenix skips the login by itself when it runs outside Docker; inside, it can't tell, and it refused our runs |
| Is Phoenix's AI assistant on? | No (`PHOENIX_DISABLE_AGENT_ASSISTANT=true`) | We don't use it, and it comes with a bash tool |
| Why `OPENSSL_armcap=0`? | Without it, Phoenix crashes at startup on an M4 Mac (exit code 132) | Its encryption library uses a chip instruction that doesn't work in Docker there. The setting makes it use plain code, which is slower but works the same |
| Do we need Phoenix at all? | No, but we keep it as an option | The agent and the eval work without it. It makes it easier to see why a run failed |
| On by default? | No, only with `--trace` | Normal runs don't change |
| Which packages? | `opentelemetry-exporter-otlp-proto-http` and `openinference-instrumentation-anthropic`, as an optional `trace` extra. Not `arize-phoenix-otel`, which Task 5 started with | The normal command keeps only `anthropic` and `pydantic`. `arize-phoenix-otel` only saved some setup, and it takes its address and headers from environment variables. Without it there are 18 added packages, not 22: `pip-audit` found no known vulnerabilities, and none runs code when installed (2026-12-27). Phoenix itself stays in its container |
| Are we tied to Phoenix? | No. Both packages use OpenTelemetry, the open standard for spans | Another viewer could replace it by changing mostly `tracing.start()`. Replay would be lost |
| What if Phoenix isn't running? | The run says so once and carries on. If Phoenix stops or hangs later, the end waits at most 5 seconds, then says what it shows may be incomplete | Viewing must never break the work. The packages' own behaviour was a 7-second wait and raw errors |
| Why still save steps in the file? | The eval's report and spending limit read them | They must work with Phoenix off |
| Which cost is right? | Ours, from a price table in `config.py`, for the model that actually answered. An unknown model shows as unknown, never $0 | The API returns tokens, not dollars. Above 100,000 input tokens Haiku charges five times more for the whole call, and we haven't confirmed that Phoenix handles that |
| What if a model refuses and another takes over? | Add up every attempt, each at its own model's prices | Both can be billed, but the reply's main token counts leave out the refused one |
| Is a failing test run an error? | No. Its status is `ok`, with the exit code beside it | The command worked, and Claude is told the same (L7). A timeout or bad input is an error |
| When is a result "cut"? | When Claude got less than it asked for because of a size limit | Reading lines 1–40 on request isn't a loss; hitting the limit is |
| What does a stopped run keep? | Every finished step, and the tool call that was running, as `interrupted` | The entry is added before the call starts, so Ctrl+C or a crash can't lose it |
| What does the run's time cover? | Claude and the tools, not your review | Otherwise it would measure how fast you read |
| Which version is recorded? | The commit of `coding-agent`'s own code, read before the run. None if git doesn't track that code | Installed inside another project, git would name that project's commit. Applying a diff could change it during the run |

Prices are from [Anthropic's pricing page](https://platform.claude.com/docs/en/about-claude/pricing), checked on 2026-12-26. The cost is an estimate; the bill is what counts.

Phoenix: [licence](https://arize.com/docs/phoenix/self-hosting/license) (Elastic 2.0: free to use, but not to sell as a hosted service), [privacy](https://arize.com/docs/phoenix/self-hosting/security/privacy), [replay](https://arize.com/docs/phoenix/prompt-engineering/overview-prompts/span-replay).

## Limitations

- A shortened preview from `edit_file` isn't marked as cut: the edit itself is complete.
- When a model refuses before writing anything, [only some kinds of refusal are billed](https://platform.claude.com/docs/en/build-with-claude/refusals-and-fallback/server-side-fallback/pricing). We count them all, so the estimate can be slightly high. Haiku has no fallback, so this doesn't affect it.
- A call stopped before its reply finished isn't counted, though it may be billed.
- Phoenix has no login here, so any program on this computer can read the traces.
- Phoenix keeps traces until you delete them.
- The API client retries failed requests itself, so a slow call may include a retry.
- The trajectory is written when the run ends, even after a crash or Ctrl+C. Force-quitting the program (`kill -9`) still loses it.
- Replay hasn't been tried with our tools and Claude's thinking.

**Not included:** alerts, Phoenix's own evaluations, and comparing runs, which the eval covers.

## Tasks

One commit each, approved before it starts, test first. Every task also has to pass all tests, `pyright` and `ruff`, and update `SPEC.md` in the same commit.

```
1 Claude calls ──┬── 2 Tool calls
                 └── 3 Cost ── 4 Version and summary line      ← the eval needs these

5 Send runs to Phoenix ── 6 Never break a run ── 7 Try it for real
```

The two rows don't depend on each other. The top row goes first, because the eval needs it.

### A. What every run saves (no new packages)

✅ **Task 1: Time and tokens of each Claude call** done in `8e2e2f1` (needs nothing; small)

The loop adds one entry to `steps` per reply.

- [x] Each entry has the model that answered, seconds, the four token counts, context size and stop reason
- [x] Steps finished before Ctrl+C, an API error or a crash are in the saved file
- [x] The messages sent to Claude are the same as before

Files: `agent.py`, `tests/test_agent.py`, `tests/test_main.py`. Check: `uv run pytest tests/test_agent.py tests/test_main.py`

✅ **Task 2: Time and result of each tool call** done in `a3d03b5` (needs 1; medium)

Today the loop gets only text and an error flag back, so `ToolResult` also has to carry the exit code and whether the result was cut. Neither is sent to Claude as a new field.

- [x] Each tool call is inside its step, with its name, seconds, error flag and result size, and the exit code for commands
- [x] A cut result is marked as cut, for long command output and for `read_file`
- [x] A command stopped by Ctrl+C is recorded as interrupted

Files: `tool_result.py`, `sandbox.py`, `tools.py`, `file_tools.py`, `agent.py` and their tests. Check: `uv run pytest`, with Docker running

✅ **Task 3: Cost** done in `73a5ba6` (needs 1; small)

- [x] The cost is right for known token counts, including Haiku just below and above 100,000 input tokens
- [x] It uses the prices of the model that answered; an unknown model gives an unknown cost for the call and the run
- [x] What a fallback reply reports for the refused attempt is checked in the API docs, and handled or listed under Limitations

Files: `config.py`, a new `cost.py`, `agent.py`, `tests/test_cost.py`. Check: `uv run pytest tests/test_cost.py tests/test_agent.py`

✅ **Task 4: Version and the summary line** done in `102a7c5` (needs 3; small)

- [x] The file has the total seconds and cost, and the commit of `coding-agent` itself, not of the repo it is working on
- [x] Uncommitted changes are noted, and an install without git gives the package version
- [x] The line at the end of a run shows time and cost

Files: `__main__.py`, `agent.py`, `tests/test_main.py`, `README.md`. Check: `uv run pytest tests/test_main.py`

**Review A**

- [x] Look at a saved file from a fake run together
- [x] **(user)** One cheap real run, compared with the Claude Console: the same 7,496 tokens in and 490 out (2026-12-27, Haiku). Our estimate was $0.0007; the dollar amount itself wasn't compared

### B. Viewing runs in Phoenix

✅ **Task 5: Send runs to Phoenix** done in `3ed698e` (needs nothing; medium)

Audit the new packages before adding them. Tests catch the spans in memory, using the local fake API in `tests/fake_api.py`, so they need neither Phoenix nor the internet.

- [x] A fake run with `--trace` gives the tree above, with failed tool calls marked as errors
- [x] A plain `uv sync` installs nothing new; `uv sync --extra trace` adds the two packages, and GitHub's unit test job installs them (the Docker job doesn't, to prove they are optional)
- [x] The API key is in no span

Files: a new `tracing.py`, `agent.py`, `__main__.py`, `pyproject.toml`, `.github/workflows/checks.yml`, `tests/test_tracing.py`. Check: `uv run pytest tests/test_tracing.py`

✅ **Task 6: `--trace` never breaks a run or leaves the computer** done in `2d9c318` (needs 5; small)

- [x] With Phoenix off, the run finishes normally, says so once, and ends at most 5 seconds later
- [x] Without the packages, `--trace` explains how to install them, before Docker starts
- [x] Runs go to this computer even when environment variables name another address

Files: `tracing.py`, `__main__.py`, `tests/test_tracing.py`. Check: `uv run pytest tests/test_tracing.py`

**Task 7: Try it for real** built; the real run with `--trace` is skipped for now (needs 6; small)

- [x] The start command works, only this computer can open the page, and a fake run shows up with the right tree and tokens
- [x] The README explains starting Phoenix, `--trace` and what a replay costs
- [ ] **(user)** One cheap real run looks right, and one Claude call can be replayed

Files: `README.md`, this note. Check: open `http://localhost:6006`

**Review B:** every box is ticked, then open the pull request.

## Risks

| Risk | What we do |
|---|---|
| Sending to a stopped Phoenix makes every step slow | Task 6 sets a limit. Send in the background, with a short timeout |
| The add-on doesn't fit our version of the `anthropic` package | Task 5 finds out first. If so, we create the Claude spans ourselves |
| Replay loses Claude's thinking or our tools | Task 7 tries one. Viewing doesn't depend on it |
| Measuring changes what Claude sees | Tasks 1 and 2 compare the messages sent before and after |
