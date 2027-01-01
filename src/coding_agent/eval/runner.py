"""
runner.py - run the agent on the eval's tasks (docs/decisions/0008-eval.md).

So far: one task, from opening its image to recording the fix.
"""

from coding_agent.agent import Run, run_task
from coding_agent.eval.mode import ImageSetup
from coding_agent.sandbox import Sandbox


def run_one(task, model, finish, out=print):
    """Let the agent work on one task, and hand its changes to `finish`, whatever made it
    stop (A5). Returns the Run."""
    setup = ImageSetup(task["image"])
    with Sandbox(setup.image, setup.settings) as sandbox:
        setup.prepare(sandbox)
        run = Run.for_task(task["problem_statement"], setup.first_message)
        run_task(run, model, sandbox, out=out, settings=setup.settings)
        finish.finish(sandbox.diff())
    return run
