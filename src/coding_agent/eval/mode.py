"""
mode.py - the eval's own start and end of a run (docs/decisions/0008-eval.md, M1-M7, A4, E5, F1).

The project is already in the task's image, so nothing is copied in from your computer. At
the end nobody is asked: the changes are recorded for the grader.

Try it on one development task (free; needs Docker and that task's image):
  uv run python -m coding_agent.eval.mode
"""

import json
from dataclasses import replace

from coding_agent.config import EVAL_CONTEXT_LIMITS, Settings
from coding_agent.prompts import eval_first_message
from coding_agent.sandbox import Sandbox

# The images' own Python is in a conda environment. Without a locale, old Pythons read and
# write files as ASCII, and tests fail for that reason; the grader sets one as well.
ACTIVATE = """\
export LANG=C.UTF-8
source /opt/miniconda3/bin/activate
conda activate testbed"""

# E5: keep only the starting commit and its ancestors, so the fix can't be looked up. The
# official images are already clean; this makes sure. It ends by checking that it worked.
CLEAN_HISTORY = """\
set -euo pipefail
cd "$1"
git remote | xargs -r -n1 git remote remove
git for-each-ref --format='%(refname)' --no-merged HEAD | xargs -r -n1 git update-ref -d
rm -f .git/ORIG_HEAD .git/FETCH_HEAD
git reflog expire --expire=now --all
git gc --quiet --prune=now
test -z "$(git rev-list --all --not HEAD)" || { echo 'later commits are left' >&2; exit 1; }
leftover=$(git ls-files --others --exclude-standard)
test -z "$leftover" || { echo "files that aren't the project's: $leftover" >&2; exit 1; }"""


class ImageSetup:
    """Use the project that is already in a task's image."""

    settings = Settings(workdir="/testbed", setup=ACTIVATE, memory="4g", timeout=120)

    def __init__(self, image):
        self.image = image

    def first_message(self, issue):
        return eval_first_message(issue, self.settings.workdir)

    def prepare(self, sandbox):
        sandbox.exec("bash", "-c", CLEAN_HISTORY, "bash", self.settings.workdir)
        sandbox.baseline(tracked_only=True)


def settings_for(model_name):
    """The eval's settings, with the model's own context limit (R2)."""
    settings = ImageSetup.settings
    limit = EVAL_CONTEXT_LIMITS.get(model_name, settings.context_limit)
    return replace(settings, context_limit=limit)


class RecordPrediction:
    """Add the agent's changes to the file the grader reads, one line per task."""

    def __init__(self, path, instance_id, model_name):
        self.path = path
        self.instance_id = instance_id
        self.model_name = model_name

    def finish(self, diff):
        """Returns the outcome, for the trajectory. No change is recorded as an empty patch."""
        line = json.dumps(
            {
                "instance_id": self.instance_id,
                "model_name_or_path": self.model_name,
                "model_patch": diff.patch.decode("utf-8", errors="replace"),
            }
        )
        with self.path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
        return "recorded"


def demo():
    from coding_agent.eval.dataset import DEV_TASKS, load_tasks, read_ids

    [task] = load_tasks(read_ids(DEV_TASKS)[:1])
    setup = ImageSetup(task["image"])
    with Sandbox(setup.image, setup.settings) as sandbox:
        setup.prepare(sandbox)
        print(f"{task['instance_id']} is ready in {sandbox.name}.")
        for command in ("git log --oneline | head -3", "python --version"):
            print(f"\n$ {command}\n{sandbox.run(command)}")
        print("Changes so far:", sandbox.diff().stat or "none")
        print(f"\n=== First message ===\n{setup.first_message(task['problem_statement'])}")


if __name__ == "__main__":
    demo()
