"""
__main__.py - the coding-agent command (SPEC.md § How a run works).

  coding-agent [--model ID] [--bash-only] "<task>"   (or: python -m coding_agent ...)

The model defaults to config.MODEL (Claude Haiku 5.5, the cheapest); pass
--model claude-opus-5-5 for the strongest. The model gets run_command and the
file tools; --bash-only gives it run_command alone.

Run it anywhere inside a git repo. Steps: find the repo's top folder, start
the sandbox, copy the repo in, take a baseline, run the loop, review the
diff, save the trajectory, remove the container.
"""

import os
import sys

from coding_agent.agent import Run, review, run_task, write_trajectory
from coding_agent.config import IMAGE, MODEL, TOOL_SET
from coding_agent.model import Model
from coding_agent.sandbox import Sandbox, SandboxError, find_repo_root

USAGE = 'usage: coding-agent [--model ID] [--bash-only] "<task>"   (run inside a git repo)'


def parse_args(args):
    """(model name, tool set, task), or None if the command line is wrong."""
    model_name, tool_set = MODEL, TOOL_SET
    while args and args[0] in ("--model", "--bash-only"):
        if args[0] == "--bash-only":
            tool_set, args = "bash", args[1:]
        elif len(args) >= 2:
            model_name, args = args[1], args[2:]
        else:
            return None  # --model with no name
    if len(args) != 1 or not args[0].strip() or args[0].startswith("-"):
        return None
    return model_name, tool_set, args[0]


def main(argv=None, model=None, image=IMAGE):
    """Returns the exit code: 0 after a run, 1 on a Docker/repo error, 2 on bad usage.

    `model` and `image` are only swapped out by tests.
    """
    parsed = parse_args(sys.argv[1:] if argv is None else argv)
    if parsed is None:
        print(USAGE, file=sys.stderr)
        return 2
    model_name, tool_set, task = parsed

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

    model = model or Model(model_name, tool_set=tool_set)
    run, outcome, code = None, "not reviewed", 0
    try:
        with Sandbox(image) as sandbox:  # removes the container on exit, error or Ctrl+C (S6)
            report = sandbox.copy_in(root)
            sandbox.baseline()
            print(f"Copied {len(report.copied)} files into {sandbox.name}.")
            if report.skipped_secret:
                print(f"Not copied (secrets or .agent/): {', '.join(report.skipped_secret)}")

            print(f"Model: {model_name}")
            run = Run.for_task(task)  # held here, so a crash still leaves its history
            run_task(run, model, sandbox)
            if run.detail:
                print(run.detail)
            outcome = review(sandbox.diff(), root)  # D6: every run ends in review
    except SandboxError as e:
        print(f"Error: {e}", file=sys.stderr)
        code = 1
    except KeyboardInterrupt:  # outside the loop (copy-in, diff): nothing to review
        print("\nStopped.")
    finally:
        path = write_trajectory(root, task, run, outcome, model_name, model.tool_set)
        if run:
            print(
                f"Stop: {run.stop_reason} · {run.calls} model calls · "
                f"{run.usage['input_tokens']:,} input / {run.usage['output_tokens']:,} output tokens"
            )
        print(f"Trajectory: {path}")
    return code


if __name__ == "__main__":
    sys.exit(main())
