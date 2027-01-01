# How it fits together

You give `coding-agent` one task. Claude works on a copy of your repo in a locked Docker container, and you decide whether to keep the changes.

```
 coding-agent "Fix the failing test"
        │
        ▼
 __main__.py          reads the command and runs these steps in order
        │
        ├─ 1. COPY IN   sandbox.py    starts the container and copies your repo into it
        │
        ├─ 2. WORK      agent.py      repeats until Claude is done or hits a limit:
        │                 ├─ model.py                  asks Claude what to do next
        │                 └─ tools.py, file_tools.py   do it, inside the container
        │
        ├─ 3. REVIEW    agent.py      shows you the diff: apply or discard
        │
        └─ 4. SAVE      agent.py      writes every step to .agent/trajectories/
```

| Part | What it does | Why it's built this way |
|---|---|---|
| **Sandbox** (`sandbox.py`) | The locked container: no network, and none of your folders or keys. The only way out is the diff you approve | [0001](decisions/0001-sandbox-instead-of-approvals.md), [0002](decisions/0002-copy-in-diff-out.md) |
| **Start and end of a run** (`modes.py`) | A normal run copies your repo in, and ends by asking you. The eval will have its own two ends around the same middle | [0003](decisions/0003-setup-and-finish-modes.md) |
| **Agent loop** (`agent.py`, `model.py`) | Sends the conversation to Claude, runs the tools it asks for, and sends back the results | [SPEC.md](SPEC.md) § Agent loop |
| **Tools** (`tools.py`, `file_tools.py`) | Run a command; read, write or edit a file | [0004](decisions/0004-read-file.md), [0005](decisions/0005-write-file.md), [0006](decisions/0006-edit-file.md), [0007](decisions/0007-run-command.md) |
| **Text and settings** (`prompts.py`, `config.py`) | What Claude is told; limits and prices | |
| **Observability** (`cost.py`, `tracing.py`) | Time, tokens and cost of each step; `--trace` shows a run in Phoenix, also for `coding-agent eval` | [0009](decisions/0009-observability.md) |
| **The eval** (`eval/`), being built | Tests the agent on 50 real GitHub issues. `coding-agent eval` runs many tasks: open each one's image, let the agent work, record the fix. The official grader checks the fixes. A run stops at a spending limit, and a finished one gets a report. 12 issues are for improving the agent and 34 for measuring it; 4 are left out because their tests need the internet | [0008](decisions/0008-eval.md) |

Planned next: skills and subagents. See the [backlog](backlog.md).

# The documents

| Read | To find out |
|---|---|
| [backlog.md](backlog.md) | What's done, what's in progress, and what comes next. Start here |
| [SPEC.md](SPEC.md) | What the agent does today: the exact rules the code follows |
| [decisions/](decisions/) | Why it was built that way: one note per feature or big decision |
| [ai-decisions/](ai-decisions/) | The smaller choices the AI made on its own, without asking, so they can be checked and changed |
| [archive/](archive/) | The plan and task list for the first version |

When a feature is picked up, it gets a note in `decisions/`. Its rules go into `SPEC.md` before the code is written, and it moves to "Done" in the backlog when it's finished.
