"""
dataset.py - the tasks an eval runs (docs/decisions/0008-eval.md, E1, E3, E4, E6).

Which tasks is decided by the files in evals/: tasks.txt lists the 38 test ids,
dev-tasks.txt the 12 to improve the agent on, and exclusions.txt the test ids every run
leaves out, with the reason. What each task is comes
from the official SWE-bench Verified dataset. The agent and the grader both read the
file that write_tasks() makes, so they can't disagree about a task.

Loading the dataset needs the `eval` extra, and the internet the first time.
Try it: uv run python -m coding_agent.eval.dataset
"""

import json
from pathlib import Path
from typing import cast

DATASET = "SWE-bench/SWE-bench_Verified"
REVISION = "78f471bf655a3137b2e8a75af1501690ec009ec3"  # pinned, so tasks can't change between runs
EVALS = Path(__file__).parents[3] / "evals"  # in the repo: the eval runs from a checkout
DEV_TASKS = EVALS / "dev-tasks.txt"  # the development set (E6); tasks.txt is the test set


def read_ids(path=EVALS / "tasks.txt"):
    lines = (line.strip() for line in path.read_text("utf-8").splitlines())
    return [line for line in lines if line and not line.startswith("#")]


def read_exclusions(path=EVALS / "exclusions.txt"):
    """{instance_id: reason}. Raises ValueError for a line without a reason."""
    exclusions = {}
    for number, line in enumerate(path.read_text("utf-8").splitlines(), start=1):
        if not line.strip() or line.startswith("#"):
            continue
        instance_id, _, reason = (part.strip() for part in line.partition("#"))
        if not reason:
            raise ValueError(f"{path.name} line {number}: {instance_id} needs a reason after '#'")
        exclusions[instance_id] = reason
    return exclusions


def pick(ids, exclusions, instances=None, limit=None):
    """The ids to run, in the order of `ids`: all but the excluded ones, or only `instances`,
    or only the first `limit`. Raises ValueError for an id that can't be run."""
    if unknown := [i for i in [*exclusions, *(instances or [])] if i not in ids]:
        raise ValueError(f"Not in the task list: {', '.join(unknown)}")
    if excluded := [f"{i} ({exclusions[i]})" for i in instances or [] if i in exclusions]:
        raise ValueError(f"Excluded: {', '.join(excluded)}")
    if limit is not None and limit < 1:
        raise ValueError("The limit must be at least 1")
    picked = [i for i in ids if i not in exclusions and (instances is None or i in instances)]
    return picked[:limit]


def load_tasks(ids, rows=None):
    """The dataset's row for each id, with every field the grader needs. `rows` replaces
    the real dataset in tests."""
    if rows is None:
        from datasets import load_dataset  # pyright: ignore[reportMissingImports]

        rows = cast(list[dict], load_dataset(DATASET, split="test", revision=REVISION))
    by_id = {row["instance_id"]: dict(row) for row in rows}
    if missing := [i for i in ids if i not in by_id]:
        raise ValueError(f"Not in {DATASET}: {', '.join(missing)}")
    return [by_id[i] for i in ids]


def read_lines(path):
    """The JSON objects in `path`, one per line. None yet if there's no such file."""
    lines = path.read_text("utf-8").splitlines() if path.exists() else []
    return [json.loads(line) for line in lines]


def write_tasks(path, tasks):
    """One JSON object per line. Everything but ASCII is escaped (json's default), because the
    grader splits lines on characters like U+2028, which issue texts can contain."""
    path.write_text("".join(json.dumps(task) + "\n" for task in tasks), "utf-8")


def demo():
    """Load the real tasks (free; about 2 MB the first time) and show what there is."""
    import tempfile
    from collections import Counter

    ids, exclusions = read_ids(), read_exclusions()
    tasks = load_tasks(pick(ids, exclusions))
    print(f"{len(tasks)} tasks, {len(exclusions)} excluded")
    for name, count in Counter(task["repo"] for task in tasks).items():
        print(f"  {name}: {count}")
    path = Path(tempfile.mkdtemp()) / "tasks.jsonl"
    write_tasks(path, tasks)
    print(f"Task file: {path} ({path.stat().st_size:,} bytes)")


if __name__ == "__main__":
    demo()
