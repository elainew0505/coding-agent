# coding-agent

[![Checks](https://github.com/elainew0505/coding-agent/actions/workflows/checks.yml/badge.svg?branch=main)](https://github.com/elainew0505/coding-agent/actions/workflows/checks.yml)

A minimal coding agent, modelled on [mini-swe-agent](https://github.com/SWE-agent/mini-swe-agent). You give it one task. Claude works on a **copy** of your repo inside a locked-down Docker container, using a bash command and three file tools (read, write, edit). When it's done you see the diff, and nothing touches your repo unless you choose to apply it.

**[How it fits together](docs/README.md)** shows the architecture on one page, with links to the detailed rules, the reasons behind each design choice, and what comes next.

## Install

You need Docker Desktop (running), [uv](https://docs.astral.sh/uv/), git, and an Anthropic API key.

```bash
git clone <this repo> ~/code/coding-agent
cd ~/code/coding-agent
uv sync

# The agent image. This step needs the network; the agent itself never has it.
docker build -t coding-agent:toy .

export ANTHROPIC_API_KEY=sk-ant-...   # read from the environment only
```

To type `coding-agent` in any folder, install it as a command (it runs the code in this folder, so edits take effect without reinstalling):

```bash
uv tool install --editable .          # undo with: uv tool uninstall coding-agent
```

Or skip that and run it through uv each time: `uv run --project ~/code/coding-agent coding-agent "<task>"`.

Add `.agent/` to the `.gitignore` of any repo you use it on. That's where its trajectories and saved patches go.

## Run

From anywhere inside a git repo:

```bash
coding-agent "Some tests fail. Find the bug and fix it."
coding-agent --model claude-opus-5-5 "Refactor the parser and keep the tests passing."
coding-agent --bash-only "Some tests fail. Find the bug and fix it."
```

- **Model:** Claude Haiku 5.5 (`claude-haiku-5-5`) by default, the cheapest. Pass `--model claude-opus-5-5` for the strongest; it's about 40 times the price, and it retries a safety-classifier refusal on a fallback model, which Haiku can't.
- **Tools:** Claude gets `run_command` and three file tools (`read_file`, `write_file`, `edit_file`). `--bash-only` gives it `run_command` alone, so you can compare the two.
- **While it works** you see each command as `$ <command>` and each file tool call as a line like `edit_file src/app.py`, with a few lines of output, and Claude's messages.
- **At the end** you see a summary of the changed files, then the full diff, then `[a]pply / [d]iscard?`. `a` applies; `d`, Ctrl+C or Ctrl+D discards; anything else asks again. Control characters in the diff (which could hide lines on screen) are shown as escapes like `\x1b`. If the diff no longer applies (you changed the same lines meanwhile), the patch is saved to `.agent/patches/` instead.
- **Ctrl+C** during the task stops it and still takes you to the review, so partial work isn't lost.
- **Limits:** 50 model calls, a 60-second default per command (300 at most), and a context backstop. All settings are in [`src/coding_agent/config.py`](src/coding_agent/config.py).
- **Every run** is saved as JSON in `.agent/trajectories/`: the task, every message and command, the outcome, and the time, tokens and estimated cost of each step. The last line of a run shows the totals.

This MVP's image only contains what the toy repo's (`~/code/toy-repo`) tests need (pytest). On other repos, Claude can read and edit code, but test commands that need other packages will fail.

### Try the sandbox for free

No API key, no cost: a scripted demo copies the current repo into the sandbox, runs its tests, makes a change, and asks you to apply or discard it.

```bash
cd ~/code/toy-repo
uv run --project ~/code/coding-agent python -m coding_agent.sandbox
```

### See a run step by step (optional)

`--trace` also sends a run to [Phoenix](https://arize.com/docs/phoenix), a free viewer that runs on your own computer. It shows each call to Claude and each tool call: what went in, what came out, the time and the tokens.

Install the extra packages, and start Phoenix once (about a 330 MB download):

```bash
cd ~/code/coding-agent
uv tool install --editable '.[trace]'

docker run -d --name phoenix -p 127.0.0.1:6006:6006 \
  -v phoenix-data:/data -e PHOENIX_WORKING_DIR=/data \
  -e PHOENIX_ALLOW_EXTERNAL_RESOURCES=false \
  -e PHOENIX_ENABLE_AUTH=false \
  -e PHOENIX_DISABLE_AGENT_ASSISTANT=true \
  -e OPENSSL_armcap=0 \
  arizephoenix/phoenix:23.3.0
```

Then add `--trace` to a run, and open <http://localhost:6006>:

```bash
coding-agent --trace "Some tests fail. Find the bug and fix it."
```

- **Start and stop:** `docker stop phoenix` and `docker start phoenix`. If it isn't running, the agent says so and works as usual.
- **Privacy:** runs hold your code. They go only to your computer and stay there until you delete them, but there is no login, so any program on your computer can read them. To delete everything: `docker rm -f phoenix && docker volume rm phoenix-data`.
- **Cost:** looking is free. **Replaying a Claude call in Phoenix is a new, paid call**, and needs an API key entered there: use a separate key with a low spending limit. It resends that one call; it doesn't run the tools or continue the run.

## Measure it on real bugs (optional)

`coding-agent eval` measures how good the agent is. It gives the agent real GitHub issues from Django and Sphinx, taken from [SWE-bench Verified](https://www.swebench.com), and grades each fix with the official grader, which runs the project's own tests.

| Set | Tasks | For |
|---|---|---|
| Development (`--dev`) | 12 | Trying ideas and finding out why the agent fails |
| Test (the default) | 34 | Measuring. Don't tune the agent on these, or the score stops meaning anything |

**Set up once.** This downloads the tasks' Docker images (about 25 GB for both sets) and checks that every task's known fix passes here. It doesn't call Claude:

```bash
cd ~/code/coding-agent
uv tool install --editable '.[eval]'    # with tracing too: '.[trace,eval]'
uv run --extra eval python -m coding_agent.eval.grade --known-fixes --dev
uv run --extra eval python -m coding_agent.eval.grade --known-fixes
```

**Run it.** This calls Claude, so it costs money:

```bash
coding-agent eval --dev --limit 1       # one development task, to try it
coding-agent eval --dev                 # all 12
coding-agent eval --max-cost 2          # the test set, with a $2 limit
```

- **Options:** `--model` and `--bash-only` work as in a normal run. `--instances ID,...` picks tasks by name.
- **See each step:** add `--trace` to view every task in [Phoenix](#see-a-run-step-by-step-optional), which must be running (`docker start phoenix`). It can't be added to a run afterwards.
- **Cost:** no new task starts once the run has cost about `--max-cost` dollars ($5 unless you say otherwise). The last task can go a little over.
- **Stop and carry on:** Ctrl+C stops the run and shows the command to carry on, `coding-agent eval --run-id <run id>`. Finished tasks aren't run or paid for again.
- **One at a time:** starting any other `coding-agent` run, or the Docker tests, removes the eval's container.

**Read the result** in `runs/<run id>/report.md`, written when every task is done. Each task ends as one of these:

| Result | Meaning |
|---|---|
| Resolved | The bug is fixed and nothing else broke |
| Unresolved | The fix is wrong, or broke something |
| Empty patch | The agent changed nothing |
| Error | The task couldn't be run or graded. Not the agent's failure, but it still counts in the total |

The same folder has every fix and the full log of each task. To check the whole eval for free, with a fake model that writes the known fixes: `uv run --extra eval python -m coding_agent.eval.rehearsal known-fixes`.

Compare scores only with other runs of this eval: it's a small part of SWE-bench, and a difference of 2 or 3 tasks can be luck. [0008](docs/decisions/0008-eval.md) explains the design.

## Security model, in plain terms

The container is the safety boundary; there are no per-command approval prompts ([0001](docs/decisions/0001-sandbox-instead-of-approvals.md), [0002](docs/decisions/0002-copy-in-diff-out.md)).

- **It works on a copy.** Your repo is copied in at the start. No folder of your Mac is mounted, so nothing Claude runs can touch your files, even `rm -rf /`.
- **What's copied:** only files git would track. Ignored files are not copied, and neither are `.agent/` or anything named like a secret (`.env`, `.env.*`, `*.pem`, `*.key`, SSH keys), even if git tracks it. Anything that *is* copied can be read by Claude and so is sent to the API and saved in the trajectory.
- **No network** inside the container, no Docker socket, no API key (it stays in the host process), and limits on memory, CPU and processes. The container is removed at the end, even after an error or Ctrl+C.
- **The only way changes reach your repo is the diff you approve.** That makes the review your one checkpoint: read the whole diff before applying, including binary files and new symlinks (`new file mode 120000`), and be wary of changes to files that run automatically, like `.envrc`, `Makefile`, `package.json` scripts, `.vscode/` or CI workflows.
- **Nothing in your repo configures the agent.** A repo you point it at can't change its limits or behaviour.
- **Disk:** the container has no disk limit, so keep Docker Desktop's disk size (Settings → Resources) below your free space.

## Develop

```bash
uv run pytest                   # unit + Docker tests; no network, no cost
uv run pytest --ignore tests/e2e  # unit tests only: a few seconds, no Docker
uv run ruff check . && uv run ruff format .
uv run pyright
```

GitHub runs all of these on every pull request, and scans the whole history for leaked keys with [Gitleaks](https://github.com/gitleaks/gitleaks) ([`checks.yml`](.github/workflows/checks.yml)).

Docker tests are in `tests/e2e/`. They are skipped (with the reason) if Docker isn't running or the image isn't built. Every test file can also be run by hand, e.g. `uv run python tests/e2e/test_sandbox_e2e.py network ctrl` (only tests whose names match) or `--list`.

**Live tests call the real API and cost money** (a few cents on Haiku). Only run them yourself, never through an AI agent:

```bash
uv run pytest --live tests/e2e/test_live.py -v
```

They clone `~/code/toy-repo` (or `$TOY_REPO`) into a temp folder, so the toy repo itself is never changed. The first live run records one real reply to `tests/fixtures/reply.json`; commit it, and a normal `uv run pytest` then checks that our fake replies still match the real SDK's shape.
