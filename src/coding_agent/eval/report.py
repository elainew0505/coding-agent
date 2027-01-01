"""
report.py - grade a finished eval run and add it up (docs/decisions/0008-eval.md, Output).

`coding-agent eval` does this by itself at the end. To do it again, for free:
  uv run python -m coding_agent.eval.report runs/<run id>

It writes report.md, to read, and results.json, to compare runs with.
"""

import json
import sys
from collections import Counter
from pathlib import Path
from statistics import median

from coding_agent.agent import visible
from coding_agent.cost import total_cost
from coding_agent.eval.dataset import read_lines
from coding_agent.eval.grade import Result, grade

TRIAL = 1  # each task runs once; the file names leave room for more (A6)

STATUSES = {  # as grade.Result has them, in the report's order
    "resolved": "Resolved",
    "unresolved": "Unresolved",
    "empty patch": "Empty patch",
    "error": "Error, not the agent's failure",
}
SETS = {"test": "test set", "dev": "development set"}


def write_report(folder):
    """Grade the run in `folder` and write its report. Returns the result as one line.

    Raises ValueError if some tasks haven't run: a score of half a list means nothing."""
    meta = json.loads((folder / "meta.json").read_text("utf-8"))
    predictions = folder / f"predictions-{TRIAL}.jsonl"
    patches = {p["instance_id"]: p["model_patch"] for p in read_lines(predictions)}
    results = {
        e["instance_id"]: Result("error", e["reason"]) for e in read_lines(folder / "errors.jsonl")
    }
    left = [i for i in meta["tasks"] if i not in patches and i not in results]
    if left:
        raise ValueError(f"{folder.name} isn't finished: {len(left)} task(s) haven't run yet")
    tasks = [t for t in read_lines(folder / "tasks.jsonl") if t["instance_id"] in patches]
    if tasks:
        results |= grade(tasks, folder / "harness", predictions, meta["model"], folder.name)

    rows = [_row(folder, i, results[i], patches.get(i, "")) for i in meta["tasks"]]
    saved = {"run_id": folder.name, **meta, "tasks": rows}
    (folder / "results.json").write_text(json.dumps(saved, indent=2), "utf-8")
    (folder / "report.md").write_text(_markdown(folder.name, meta, rows, spent(folder)), "utf-8")
    counts = Counter(row["status"] for row in rows)
    others = [f"{counts[s]} {s}" for s in STATUSES if s != "resolved" and counts[s]]
    return ", ".join([_score(rows), *others])


def spent(folder):
    """About how many dollars the run has cost so far, stopped tasks included. None if a
    model without a known price answered."""
    return total_cost(read_lines(folder / "costs.jsonl"))


def _row(folder, instance_id, result, patch):
    log = folder / "trajectories" / str(TRIAL) / f"{instance_id}.json"
    log = json.loads(log.read_text("utf-8"))
    kinds = ("fresh", "cache_read", "cache_write", "output")
    return {
        "instance_id": instance_id,
        "status": result.status,
        "reason": result.reason,
        "calls": log["calls"],
        "tokens": {kind: sum(s["tokens"][kind] for s in log["steps"]) for kind in kinds},
        "max_context": max((s["context_tokens"] for s in log["steps"]), default=0),
        "cost_usd": log["cost_usd"],
        "seconds": log["seconds"],
        "stop_reason": log["stop_reason"],
        "patch_lines": _changed_lines(patch),
    }


def _changed_lines(patch):
    """Lines added and removed, without the headers, which also start with + and -."""
    count, in_hunk = 0, False
    for line in patch.split("\n"):
        if line.startswith("diff --git "):
            in_hunk = False
        elif line.startswith("@@"):
            in_hunk = True
        elif in_hunk and line.startswith(("+", "-")):
            count += 1
    return count


def _score(rows, noun=""):
    resolved = sum(row["status"] == "resolved" for row in rows)
    return f"{resolved} of {len(rows)} {noun}resolved ({resolved / len(rows):.0%})"


def _markdown(run_id, meta, rows, all_spent):
    agent = meta["agent"]
    version = (agent["commit"] or "unknown")[:7]
    if agent["uncommitted_changes"]:
        version += ", with uncommitted changes"
    lines = [
        f"# Eval run {run_id}",
        "",
        f"**{_score(rows, 'tasks ')}**, from the {SETS[meta['set']]}.",
        "",
        (
            f"Model `{meta['model']}`, tools `{meta['tool_set']}`, agent `{version}`, "
            f"grader `swebench {meta['grader']}`."
        ),
        "",
        "| Result | Tasks | Which |",
        "|---|---|---|",
    ]
    for status, title in STATUSES.items():
        ids = [row["instance_id"] for row in rows if row["status"] == status]
        lines.append(f"| {title} | {len(ids)} | {', '.join(ids)} |")

    cost, ran = total_cost(rows), [row for row in rows if row["calls"]]
    costs = "unknown" if cost is None else f"about ${cost:.4f}, ${cost / len(rows):.4f} per task"
    if cost is not None and all_spent is not None and all_spent > cost + 1e-6:
        costs += f"; about ${all_spent:.4f} with stopped attempts"
    stops = Counter(row["stop_reason"] for row in rows).most_common()
    lines += ["", "| The run | |", "|---|---|", f"| Cost | {costs} |"]
    if ran:
        contexts = [row["max_context"] for row in ran]
        lines += [
            f"| Calls per task | median {median(row['calls'] for row in ran):g} |",
            f"| Time per task | median {median(row['seconds'] for row in ran):.0f} s |",
            (
                f"| Fullest context | {max(contexts):,} at most, median {median(contexts):,.0f}, "
                f"of {meta['settings']['context_limit']:,} allowed |"
            ),
        ]
    lines.append(f"| Why tasks stopped | {', '.join(f'{n} {reason}' for reason, n in stops)} |")

    lines += [
        "",
        "| Task | Result | Calls | Time | Cost | Fullest context | Lines changed | Stopped | Why |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        cost = "unknown" if row["cost_usd"] is None else f"${row['cost_usd']:.4f}"
        reason = " ".join(visible(row["reason"]).split()).replace("|", "\\|")
        lines.append(
            f"| {row['instance_id']} | {row['status']} | {row['calls']} | {row['seconds']:.0f} s "
            f"| {cost} | {row['max_context']:,} | {row['patch_lines']} | {row['stop_reason']} "
            f"| {reason} |"
        )
    return "\n".join(lines) + "\n"


def main(args):
    if len(args) != 1:
        sys.exit("Usage: python -m coding_agent.eval.report runs/<run id>")
    folder = Path(args[0]).resolve()
    try:
        print(f"\n{write_report(folder)}\nSaved in {folder / 'report.md'}")
    except (OSError, ValueError, RuntimeError) as e:
        sys.exit(f"Error: {e}")


if __name__ == "__main__":
    main(sys.argv[1:])
