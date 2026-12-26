# 0007: `run_command`

- **Status:** accepted. The tool is from the first version; the file tools were added beside it in PR [#11](https://github.com/elainew0505/coding-agent/pull/11)
- **Rules:** [SPEC.md](../SPEC.md) § The run_command tool, § File tools (T1)
- **Code:** `src/coding_agent/tools.py`, `sandbox.py`, `prompts.py`
- **Tests:** `tests/test_tools.py`, `tests/e2e/test_program_e2e.py`

## Why it isn't the only tool

With `run_command` alone, every edit depends on Claude getting shell quoting right, and a wrong `sed` can silently change the wrong lines. `cat` also shows no line numbers, and loses the middle of a long file.

| Option | Decision |
|---|---|
| Keep bash only, with better tips | No: Claude still has to quote every edit |
| Anthropic's ready-made text editor tool | No: its format is Anthropic's, not ours |
| Helper scripts in the image | No: they would have to go into every eval image |
| **Our own `read_file`, `write_file` and `edit_file`** | **Yes** |

## Questions decided

| Question | Decision | Why |
|---|---|---|
| Can the file tools be turned off? | Yes, with `--bash-only`, and each run records which tools it had | The eval can show whether they help. If they don't, they are easy to remove |
| Should searching have its own tool? | No, use `grep` and `find` here | It already has a timeout and an output limit. Add one if the eval shows a need |
| How does the loop find the right tool? | `tools.call(name, input)`, on a list of tools fixed for the run | No if-chain in the loop, and a tool outside the list is refused |
| Where do the facts about `/workspace` and git go? | In the first message, not the system prompt | The eval can use the same prompts with its own first message |
| What if there is too much output? | Keep the first and last 5,000 characters, and say how to see the rest | The start shows what ran, the end how it finished. It isn't refused, because the command already ran and may not be safe to repeat |
| Where should Claude save long output? | In `/tmp` | A file in the workspace would show up in your diff |
| In what order do output and errors come back? | As printed: joined inside the container | Docker sends them separately, so an error could appear next to the wrong step |
| How do we know that our time limit stopped a command? | Exit code 124, and the full time has passed | A command that uses `timeout` itself also exits with 124, and Claude was told it ran for 60 seconds |
| Is a failing command an error? | No, the exit code is a normal result | A failing test is information, not a problem with the tool |
| What if a command can't be started, e.g. it is too long? | An error goes back to Claude | It used to crash the run and lose its work. Found in review |
