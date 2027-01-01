"""
__main__.py - the coding-agent command (SPEC.md § How a run works).

  coding-agent [--model ID] [--bash-only] [--trace] "<task>"   (or: python -m coding_agent ...)
  coding-agent eval [options]                                  (eval/runner.py)

The model defaults to config.MODEL (Claude Haiku 5.5, the cheapest); pass
--model claude-opus-5-5 for the strongest. The model gets run_command and the
file tools; --bash-only gives it run_command alone. --trace also sends the run
to Phoenix, a viewer on this computer (tracing.py).

Run it anywhere inside a git repo. Steps: find the repo's top folder, start
the sandbox, copy the repo in, take a baseline, run the loop, review the
diff, save the trajectory, remove the container.
"""

import os
import subprocess
import sys
from importlib.metadata import version as package_version
from pathlib import Path

from coding_agent.agent import Run, run_task, write_trajectory
from coding_agent.config import IMAGE, MODEL, TOOL_SET
from coding_agent.cost import total_cost
from coding_agent.model import Model
from coding_agent.modes import CopyInSetup, ReviewAndApply
from coding_agent.sandbox import Sandbox, SandboxError, find_repo_root
from coding_agent.tracing import OFF, start

USAGE = (
    'usage: coding-agent [--model ID] [--bash-only] [--trace] "<task>"   (run inside a git repo)\n'
    "       coding-agent eval [options]   (measure the agent; see docs/decisions/0008-eval.md)"
)

TRACE_HELP = """Error: --trace needs extra packages. In the coding-agent folder, run:
  uv tool install --editable '.[trace]'   (for the coding-agent command)
  uv sync --extra trace                   (for uv run coding-agent)"""


def parse_args(args):
    """(model name, tool set, trace, task), or None if the command line is wrong."""
    model_name, tool_set, trace = MODEL, TOOL_SET, False
    while args and args[0] in ("--model", "--bash-only", "--trace"):
        if args[0] == "--bash-only":
            tool_set, args = "bash", args[1:]
        elif args[0] == "--trace":
            trace, args = True, args[1:]
        elif len(args) >= 2:
            model_name, args = args[1], args[2:]
        else:
            return None  # --model with no name
    if len(args) != 1 or not args[0].strip() or args[0].startswith("-"):
        return None
    return model_name, tool_set, trace, args[0]


def agent_version(file=__file__):
    """Which coding-agent this is: the commit its code is at, not the target repo's.

    `file` is one of its source files. If git doesn't track it, there is no commit to
    name: installed in some project's .venv, git would answer for that project.
    """
    folder, name = Path(file).parent, Path(file).name

    def git(*args):
        done = subprocess.run(
            ["git", "-C", str(folder), *args], capture_output=True, check=False, text=True
        )
        return done.stdout.strip() if done.returncode == 0 else None

    commit = git("rev-parse", "HEAD") if git("ls-files", "--error-unmatch", name) else None
    changed = git("status", "--porcelain", "--untracked-files=all", "--", "*.py")
    return {
        "package": package_version("coding-agent"),
        "commit": commit,
        "uncommitted_changes": bool(changed) if commit else None,  # in its Python code
    }


def summary(run):
    """The last line about a run (SPEC.md § Output)."""
    cost = total_cost(run.steps)
    return (
        f"Stop: {run.stop_reason} · {run.calls} model calls · {run.seconds:.1f}s · "
        f"{'cost unknown' if cost is None else f'about ${cost:.4f}'} · "
        f"{run.usage['input_tokens']:,} input / {run.usage['output_tokens']:,} output tokens"
    )


def main(argv=None, model=None, image=IMAGE):
    """Returns the exit code: 0 after a run, 1 on a Docker/repo error, 2 on bad usage.

    `model` and `image` are only swapped out by tests.
    """
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["eval"]:
        from coding_agent.eval.runner import main as run_eval  # it imports this module

        return run_eval(argv[1:], model)
    parsed = parse_args(argv)
    if parsed is None:
        print(USAGE, file=sys.stderr)
        return 2
    model_name, tool_set, trace, task = parsed

    try:
        root = find_repo_root()  # How a run works 1: always work from the top folder
    except SandboxError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    # S8: fail before starting Docker. Only checks that a key is set; the SDK
    # reads it from the environment and it goes nowhere else.
    if model is None and not (
        os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")
    ):
        print("Error: set ANTHROPIC_API_KEY to your Anthropic API key.", file=sys.stderr)
        return 1

    setup, finish = CopyInSetup(root, image), ReviewAndApply(root)
    settings = setup.settings
    model = model or Model(model_name, tool_set=tool_set, settings=settings)
    version = agent_version()  # now: applying a diff to coding-agent's own repo changes it
    run, outcome, code = None, "not reviewed", 0
    try:
        tracing = start() if trace else OFF
    except ImportError:
        print(TRACE_HELP, file=sys.stderr)
        return 1
    try:
        # S6: leaving this block removes the container: normally, on an error or on Ctrl+C.
        with Sandbox(setup.image, settings) as sandbox:
            setup.prepare(sandbox)
            print(f"Model: {model_name}")
            run = Run.for_task(
                task, setup.first_message
            )  # held here, so a crash still leaves its history
            with tracing.span("agent", "run", task) as end_span:
                run_task(run, model, sandbox, tracing=tracing, settings=settings)
                end_span(run.stop_reason)
            if run.detail:
                print(run.detail)
            outcome = finish.finish(sandbox.diff())  # D6: every run ends in review
    except SandboxError as e:
        print(f"Error: {e}", file=sys.stderr)
        code = 1
    except KeyboardInterrupt:  # outside the loop (copy-in, diff): nothing to review
        print("\nStopped.")
    finally:
        path = write_trajectory(
            root, task, run, outcome, model_name, model.tool_set, version, settings
        )
        if run:
            print(summary(run))
        print(f"Trajectory: {path}")
        tracing.close()
    return code


if __name__ == "__main__":
    sys.exit(main())
