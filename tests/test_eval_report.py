"""
test_eval_report.py - what an eval run's results add up to (docs/decisions/0008-eval.md,
Output). Unit tests only: the run is made up, and the grader is a stand-in.

Run them like any test:
  uv run pytest tests/test_eval_report.py -v

Or by hand:
  uv run python tests/test_eval_report.py             # every test, verbose
  uv run python tests/test_eval_report.py cost        # only tests whose name matches
  uv run python tests/test_eval_report.py --list      # list the test names
"""

import json
import sys

import pytest

from coding_agent.eval import report
from coding_agent.eval.grade import Result

PATCH = "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1,2 +1,2 @@\n same\n--- old\n+new\n"
GRADES = {
    "a-1": Result("resolved"),
    "b-2": Result("unresolved", "ambiguous: tests_timed_out"),
    "c-3": Result("empty patch"),
    "d-4": Result("error", "out_of_memory"),
}


def step(context, cost):
    tokens = {"fresh": 10, "cache_read": context - 30, "cache_write": 20, "output": 5}
    return {"tokens": tokens, "context_tokens": context, "cost_usd": cost}


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """A finished run of five tasks: one of each result, and one that never started."""
    steps = {
        "a-1": [step(100, 0.01), step(300, 0.02)],
        "b-2": [step(200, 0.03)] * 4,
        "c-3": [step(500, 0.01)],
        "d-4": [step(400, 0.02)] * 3,
        "e-5": [],
    }
    seconds = {"a-1": 10.0, "b-2": 40.0, "c-3": 20.0, "d-4": 30.0, "e-5": 0.0}
    stops = {"b-2": "call_cap", "e-5": "crashed"}
    meta = {"set": "dev", "model": "m", "tool_set": "all", "tasks": list(steps)}
    meta |= {"settings": {"context_limit": 90_000}, "grader": "5.0"}
    meta |= {"agent": {"commit": "abcdef1234567", "uncommitted_changes": False}}
    (tmp_path / "meta.json").write_text(json.dumps(meta))
    logs = tmp_path / "trajectories" / "1"
    logs.mkdir(parents=True)
    for i, taken in steps.items():
        costs = round(sum(s["cost_usd"] for s in taken), 8)
        log = {"calls": len(taken), "seconds": seconds[i], "stop_reason": stops.get(i, "done")}
        (logs / f"{i}.json").write_text(json.dumps({**log, "cost_usd": costs, "steps": taken}))

    def write(name, lines):
        (tmp_path / name).write_text("".join(json.dumps(line) + "\n" for line in lines))

    write("tasks.jsonl", [{"instance_id": i} for i in steps])
    patches = {"a-1": PATCH, "b-2": PATCH, "c-3": "", "d-4": PATCH}
    write("predictions-1.jsonl", [{"instance_id": i, "model_patch": p} for i, p in patches.items()])
    write("errors.jsonl", [{"instance_id": "e-5", "reason": "no image | gone\n"}])

    def grade(tasks, harness, predictions, model_name, run_id):
        assert [t["instance_id"] for t in tasks] == list(GRADES)  # never the one without a fix
        assert (harness, predictions.name) == (tmp_path / "harness", "predictions-1.jsonl")
        assert (model_name, run_id) == ("m", tmp_path.name)
        return GRADES

    monkeypatch.setattr(report, "grade", grade)
    return tmp_path


def test_results_json_has_a_row_per_task(folder):
    report.write_report(folder)
    saved = json.loads((folder / "results.json").read_text())
    assert (saved["run_id"], saved["set"], saved["model"]) == (folder.name, "dev", "m")
    rows = {row["instance_id"]: row for row in saved["tasks"]}
    assert list(rows) == ["a-1", "b-2", "c-3", "d-4", "e-5"]
    assert rows["a-1"] == {
        "instance_id": "a-1",
        "status": "resolved",
        "reason": "",
        "calls": 2,
        "tokens": {"fresh": 20, "cache_read": 340, "cache_write": 40, "output": 10},
        "max_context": 300,
        "cost_usd": 0.03,
        "seconds": 10.0,
        "stop_reason": "done",
        "patch_lines": 2,  # one removed and one added, not the headers
    }


def test_an_error_is_never_shown_as_the_agents_failure(folder):
    report.write_report(folder)
    rows = json.loads((folder / "results.json").read_text())["tasks"]
    found = {row["instance_id"]: (row["status"], row["reason"]) for row in rows}
    assert found["b-2"] == ("unresolved", "ambiguous: tests_timed_out")
    assert found["d-4"] == ("error", "out_of_memory")
    assert found["e-5"] == ("error", "no image | gone\n")
    text = (folder / "report.md").read_text()
    assert "| Error, not the agent's failure | 2 | d-4, e-5 |" in text
    assert "no image \\| gone |" in text  # can't break the table


def test_the_figures_are_right(folder):
    assert (
        report.write_report(folder) == "1 of 5 resolved (20%), 1 unresolved, 1 empty patch, 2 error"
    )
    text = (folder / "report.md").read_text()
    assert "**1 of 5 tasks resolved (20%)**" in text  # errors count in the total
    assert "| Empty patch | 1 | c-3 |" in text
    assert "| Cost | about $0.2200, $0.0440 per task |" in text
    # Medians are of the 4 tasks that ran: calls 1, 2, 3, 4 and seconds 10 to 40.
    assert "| Calls per task | median 2.5 |" in text
    assert "| Time per task | median 25 s |" in text
    assert "| Fullest context | 500 at most, median 350, of 90,000 allowed |" in text
    assert "| Why tasks stopped | 3 done, 1 call_cap, 1 crashed |" in text
    assert "development set" in text and "abcdef1" in text


def test_the_cost_of_stopped_attempts_is_shown_too(folder):
    lines = [{"cost_usd": 0.22}, {"cost_usd": 0.05}]  # the second: a task stopped by Ctrl+C
    (folder / "costs.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))
    report.write_report(folder)
    assert "about $0.2700 with stopped attempts" in (folder / "report.md").read_text()


def test_an_unknown_cost_is_shown_as_unknown(folder):
    path = folder / "trajectories" / "1" / "a-1.json"
    path.write_text(json.dumps(json.loads(path.read_text()) | {"cost_usd": None}))
    report.write_report(folder)
    assert "| Cost | unknown |" in (folder / "report.md").read_text()


def test_an_unfinished_run_gets_no_report(folder):
    (folder / "errors.jsonl").unlink()
    with pytest.raises(ValueError, match="1 task"):
        report.write_report(folder)
    assert not (folder / "report.md").exists()


def test_when_no_task_could_start_nothing_is_graded(folder, monkeypatch):
    (folder / "predictions-1.jsonl").unlink()
    errors = [{"instance_id": i, "reason": "no image"} for i in [*GRADES, "e-5"]]
    (folder / "errors.jsonl").write_text("".join(json.dumps(e) + "\n" for e in errors))
    monkeypatch.setattr(report, "grade", None)  # calling it would fail
    assert report.write_report(folder) == "0 of 5 resolved (0%), 5 error"


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["--list"]:
        sys.exit(pytest.main([__file__, "--collect-only", "-q"]))
    selection = ["-k", " or ".join(args)] if args else []
    sys.exit(pytest.main([__file__, "-v", *selection]))
