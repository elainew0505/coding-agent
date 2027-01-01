"""
modes.py - the two ends of a run (docs/decisions/0003-setup-and-finish-modes.md).

A Setup gives the image, the settings and the first message, and gets the code ready in
the sandbox. A Finish decides what happens to the changes. Everything between them is the same in every mode.
These two are a normal run's; the eval has its own.

Try it from inside a git repo (needs Docker; it makes a small change, then asks you):
  uv run --project ~/code/coding-agent python -m coding_agent.modes
"""

import sys

from coding_agent.agent import review
from coding_agent.config import IMAGE, NORMAL
from coding_agent.prompts import first_message
from coding_agent.sandbox import Sandbox, SandboxError, find_repo_root


class CopyInSetup:
    """Copy your repo into the sandbox, and take the baseline its changes are measured from."""

    settings = NORMAL
    first_message = staticmethod(first_message)

    def __init__(self, root, image=IMAGE):
        self.root = root
        self.image = image

    def prepare(self, sandbox, out=print):
        report = sandbox.copy_in(self.root)
        sandbox.baseline()
        out(f"Copied {len(report.copied)} files into {sandbox.name}.")
        if report.skipped_secret:
            out(f"Not copied (secrets or .agent/): {', '.join(report.skipped_secret)}")


class ReviewAndApply:
    """Show you the changes, and apply them to your repo only if you say so."""

    def __init__(self, root):
        self.root = root

    def finish(self, diff):
        """Returns the outcome, for the trajectory."""
        return review(diff, self.root)


def demo():
    root = find_repo_root()
    setup = CopyInSetup(root)
    with Sandbox(setup.image, setup.settings) as sandbox:
        setup.prepare(sandbox)
        sandbox.run("echo 'demo change' > MODES_DEMO.txt")
        print("Outcome:", ReviewAndApply(root).finish(sandbox.diff()))


if __name__ == "__main__":
    try:
        demo()
    except SandboxError as e:
        sys.exit(f"Error: {e}")
