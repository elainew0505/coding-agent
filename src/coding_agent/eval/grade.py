"""
grade.py - run the official grader and read its report (docs/decisions/0008-eval.md, E3).

The known-fix check grades the projects' own fixes. Each should be resolved; one that
isn't can't be graded fairly here, so it belongs in evals/exclusions.txt with a reason.

  uv run python -m coding_agent.eval.grade --known-fixes [--dev] [id ...]   # free
  uv run python -m coding_agent.eval.grade   # a demo on a made-up report

--dev checks the development set instead of the test tasks. With ids, only those.
"""

import json
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from coding_agent.eval.dataset import (
    DEV_TASKS,
    load_tasks,
    pick,
    read_exclusions,
    read_ids,
    write_tasks,
)
from coding_agent.eval.images import pull_missing

KNOWN_FIXES = Path("runs/known-fixes")  # git-ignored
WORKERS = 4  # tasks graded at the same time


@dataclass
class Result:
    status: str  # "resolved", "unresolved", "empty patch" or "error"
    reason: str = ""


def read_results(report, ids):
    """{id: Result} from the grader's report.

    An "infra failure" (such as no memory left) is an error: the fix wasn't tested
    properly. An "ambiguous failure" (such as a timeout) could be the fix's fault, so it
    keeps the grader's status. The grader lists both under unresolved or error as well.
    """
    return {i: _result(report, i) for i in ids}


def _result(report, instance_id):
    reason = report["failure_reasons"].get(instance_id, "")
    if instance_id in report["resolved_ids"]:
        return Result("resolved")
    if instance_id in report["empty_patch_ids"]:
        return Result("empty patch")
    # locked_grader.py turns the network off, so "network_unreachable" says nothing is broken.
    if instance_id in report["infra_failure_ids"] and reason != "network_unreachable":
        return Result("error", reason)
    if instance_id in report["ambiguous_failure_ids"]:
        reason = f"ambiguous: {reason}"
    if instance_id in report["unresolved_ids"]:
        return Result("unresolved", reason)
    if instance_id in report["error_ids"]:
        return Result("error", reason or "see the grader's log")
    return Result("error", "not graded")


def grade_known_fixes(tasks, folder):
    """Grade each task's own fix instead of an agent's."""
    return grade(tasks, folder, "gold", "gold", "known-fixes")


def grade(tasks, folder, predictions, model_name, run_id):
    """Grade the fixes in the `predictions` file ("gold": the known ones); {id: Result}.

    The grader's logs stay in `folder`, and it skips tasks that already have a result
    there, so a stopped check can carry on."""
    folder.mkdir(parents=True, exist_ok=True)
    write_tasks(folder / "tasks.jsonl", tasks)
    ids = [task["instance_id"] for task in tasks]
    report = folder / f"{model_name.replace('/', '__')}.{run_id}.json"
    report.unlink(missing_ok=True)  # so a crash can't be mistaken for the last run's result
    if predictions != "gold":
        predictions = str(predictions.resolve())  # the grader runs in another folder
    args = [sys.executable, "-m", "coding_agent.eval.locked_grader"]
    args += ["--dataset_name", "tasks.jsonl", "--predictions_path", predictions]
    args += ["--run_id", run_id, "--max_workers", str(WORKERS), "--instance_ids", *ids]
    done = subprocess.run(args, cwd=folder, check=False)  # it writes its logs where it runs
    if not report.exists():
        raise RuntimeError(f"The grader wrote no report (exit code {done.returncode}).")
    return read_results(json.loads(report.read_text("utf-8")), ids)


def show(results):
    for instance_id, result in results.items():
        if result.status != "resolved":
            print(f"  {instance_id}: {result.status} {result.reason}".rstrip())
    counts = Counter(result.status for result in results.values())
    print(", ".join(f"{count} {status}" for status, count in counts.items()))


def demo():
    """Read a made-up report with one task of each kind (no Docker, no grader)."""
    names = ["resolved", "unresolved", "empty_patch", "error", "infra_failure", "ambiguous_failure"]
    lists = {f"{name}_ids": [name] for name in names}
    lists["unresolved_ids"] += ["infra_failure", "ambiguous_failure"]
    reasons = {"infra_failure": "out_of_memory", "ambiguous_failure": "tests_timed_out"}
    show(read_results({**lists, "failure_reasons": reasons}, names))


def main(args):
    if not args:
        return demo()
    if args[0] != "--known-fixes":
        sys.exit("Usage: python -m coding_agent.eval.grade [--known-fixes [--dev] [id ...]]")
    dev, instances = "--dev" in args, [a for a in args[1:] if a != "--dev"]
    try:
        # A broken development task is replaced, not excluded, so that list has no exclusions.
        ids, excluded = (read_ids(DEV_TASKS), {}) if dev else (read_ids(), read_exclusions())
        tasks = load_tasks(pick(ids, excluded, instances=instances or None))
        pull_missing(tasks)
        results = grade_known_fixes(tasks, KNOWN_FIXES)
    except (ValueError, RuntimeError) as e:
        sys.exit(f"Error: {e}")
    show(results)
    sys.exit(any(result.status != "resolved" for result in results.values()))


if __name__ == "__main__":
    main(sys.argv[1:])
