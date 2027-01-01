"""
test_eval_runner.py - `coding-agent eval`: a whole run, and carrying on with a stopped one
(docs/decisions/0008-eval.md, R2-R5, A1, A5). Unit tests only: the sandbox, the model and
the dataset are stand-ins.

Run them like any test:
  uv run pytest tests/test_eval_runner.py -v

Or by hand:
  uv run python tests/test_eval_runner.py             # every test, verbose
  uv run python tests/test_eval_runner.py resume      # only tests whose name matches
  uv run python tests/test_eval_runner.py --list      # list the test names
"""

import json
import sys
from contextlib import contextmanager

import anthropic
import httpx2
import pytest

from coding_agent import __main__, tracing
from coding_agent.eval import dataset, rehearsal, report, runner
from coding_agent.eval.grade import Result
from coding_agent.sandbox import SandboxError

from fakes import EvalSandbox, FakeModel, reply

DONE = reply(text="Done.")
IDS = dataset.pick(dataset.read_ids(), dataset.read_exclusions())
API_ERROR = anthropic.APIConnectionError(request=httpx2.Request("POST", "https://x"))


@pytest.fixture
def runs(tmp_path, monkeypatch):
    """The folder of all runs, with every real boundary replaced."""

    def load_tasks(ids):
        return [
            {
                "instance_id": i,
                "image": f"img/{i}",
                "problem_statement": f"bug {i}",
                "patch": f"fix {i}\n",
            }
            for i in ids
        ]

    def grade(tasks, *_):
        return {t["instance_id"]: Result("resolved") for t in tasks}

    monkeypatch.setattr(report, "grade", grade)
    monkeypatch.setattr(runner, "RUNS", tmp_path)
    monkeypatch.setattr(runner, "Sandbox", EvalSandbox)
    monkeypatch.setattr(runner, "load_tasks", load_tasks)
    monkeypatch.setattr(runner, "docker_running", lambda: True)
    monkeypatch.setattr(runner, "grader_version", lambda: "5.0")
    return tmp_path


def ids_in(path):
    return [json.loads(line)["instance_id"] for line in path.read_text().splitlines()]


def test_a_run_saves_its_settings_fixes_and_logs(runs):
    args = ["--model", "claude-opus-5-6", "--bash-only", "--limit", "2", "--run-id", "r"]
    assert runner.main(args, FakeModel(DONE, DONE)) == 0
    meta = json.loads((runs / "r" / "meta.json").read_text())
    assert (meta["model"], meta["tool_set"], meta["set"]) == ("claude-opus-5-6", "bash", "test")
    assert meta["tasks"] == IDS[:2]
    assert meta["settings"]["workdir"] == "/testbed"
    assert meta["dataset"] == {"name": dataset.DATASET, "revision": dataset.REVISION}
    assert meta["grader"] == "5.0" and meta["agent"]["commit"]
    assert ids_in(runs / "r" / "predictions-1.jsonl") == IDS[:2]
    saved = json.loads((runs / "r" / "trajectories" / "1" / f"{IDS[0]}.json").read_text())
    assert (saved["outcome"], saved["stop_reason"]) == ("recorded", "done")
    assert saved["tools"][0]["input_schema"]["properties"]["timeout"]["default"] == 120


def test_a_finished_run_is_graded_and_a_stopped_one_is_not(runs, capsys):
    first = FakeModel(DONE, KeyboardInterrupt())
    assert runner.main(["--limit", "2", "--run-id", "r"], first) == 1
    assert not (runs / "r" / "report.md").exists()
    assert runner.main(["--run-id", "r"], FakeModel(DONE)) == 0
    assert "2 of 2 resolved (100%)" in capsys.readouterr().out
    assert (runs / "r" / "report.md").exists()


def test_dev_runs_the_development_set(runs):
    assert runner.main(["--dev", "--limit", "1", "--run-id", "r"], FakeModel(DONE)) == 0
    meta = json.loads((runs / "r" / "meta.json").read_text())
    assert (meta["set"], meta["tasks"]) == ("dev", dataset.read_ids(dataset.DEV_TASKS)[:1])


def test_a_stopped_run_resumes_with_only_the_other_tasks(runs, capsys):
    first = FakeModel(DONE, DONE, KeyboardInterrupt())
    assert runner.main(["--limit", "4", "--run-id", "r"], first) == 1
    assert "--run-id r" in capsys.readouterr().out  # says how to carry on
    assert ids_in(runs / "r" / "predictions-1.jsonl") == IDS[:2]

    second = FakeModel(DONE, DONE)  # a third call would fail: no replies left
    assert runner.main(["--run-id", "r"], second) == 0
    assert ids_in(runs / "r" / "predictions-1.jsonl") == IDS[:4]


@pytest.mark.parametrize(
    "different", [["--model", "claude-opus-5-6"], ["--bash-only"], ["--dev"], ["--limit", "3"]]
)
def test_a_run_cant_be_resumed_with_other_options(runs, capsys, different):
    runner.main(["--limit", "2", "--run-id", "r"], FakeModel(DONE, DONE))
    assert runner.main([*different, "--run-id", "r"], FakeModel()) == 1
    assert "another" in capsys.readouterr().err


def test_a_task_that_cant_be_set_up_is_skipped_and_not_retried(runs, monkeypatch):
    class OneMissing(EvalSandbox):
        def __init__(self, image, settings):
            super().__init__(image, settings)
            if image == f"img/{IDS[0]}":
                raise SandboxError("Image not found")

    monkeypatch.setattr(runner, "Sandbox", OneMissing)
    assert runner.main(["--limit", "2", "--run-id", "r"], FakeModel(DONE)) == 0
    [error] = (runs / "r" / "errors.jsonl").read_text().splitlines()
    assert json.loads(error) == {"instance_id": IDS[0], "reason": "Image not found"}
    assert ids_in(runs / "r" / "predictions-1.jsonl") == [IDS[1]]
    assert runner.main(["--run-id", "r"], FakeModel()) == 0


def test_when_docker_stops_the_run_stops_and_blames_no_task(runs, monkeypatch, capsys):
    class Broken(EvalSandbox):
        def exec(self, *argv):
            monkeypatch.setattr(runner, "docker_running", lambda: False)
            raise SandboxError("no daemon")

    monkeypatch.setattr(runner, "Sandbox", Broken)
    assert runner.main(["--limit", "2", "--run-id", "r"], FakeModel()) == 1
    assert "Docker" in capsys.readouterr().err
    assert not (runs / "r" / "errors.jsonl").exists()


def test_when_claude_cant_be_reached_the_run_stops_and_records_nothing(runs, capsys):
    # A wrong key or no credit would otherwise turn every task left into an empty fix.
    assert runner.main(["--limit", "3", "--run-id", "r"], FakeModel(DONE, API_ERROR)) == 1
    assert "API error" in capsys.readouterr().err
    assert ids_in(runs / "r" / "predictions-1.jsonl") == IDS[:1]


@pytest.mark.parametrize(
    "args",
    [
        ["fix it"],
        ["--model"],
        ["--limit", "many"],
        ["--limit", "1", "--instances", "a"],
        ["--max-cost", "lots"],
        ["--max-cost", "nan"],
        ["--run-id", "../elsewhere"],
        ["--run-id", "known-fixes"],  # the known-fix check's folder
    ],
)
def test_a_bad_command_line_shows_the_usage(runs, capsys, args):
    assert runner.main(args, FakeModel()) == 2
    assert "usage" in capsys.readouterr().err
    assert list(runs.iterdir()) == []


# --- cost (R2, R3): each DONE costs $0.0006 -----------------------------------


@pytest.mark.parametrize(
    ("name", "tokens", "stop_reason"),
    [
        ("claude-haiku-5-5", 90_000, "done"),
        ("claude-haiku-5-5", 90_001, "context_full"),  # five times the price above 100,000
        ("claude-opus-5-6", 90_001, "done"),
    ],
)
def test_haiku_stops_before_its_expensive_range(runs, name, tokens, stop_reason):
    model = FakeModel(reply("ls", input_tokens=tokens), DONE)
    model.name = name
    args = ["--model", name, "--limit", "1", "--run-id", "r"]
    assert runner.main(args, model) == 0
    log = json.loads((runs / "r" / "trajectories" / "1" / f"{IDS[0]}.json").read_text())
    assert log["stop_reason"] == stop_reason
    meta = json.loads((runs / "r" / "meta.json").read_text())
    assert meta["settings"]["context_limit"] == (90_000 if "haiku" in name else 150_000)
    [line] = (runs / "r" / "predictions-1.jsonl").read_text().splitlines()
    assert json.loads(line)["model_patch"] == "+fixed\n"


def test_no_new_task_starts_once_the_limit_is_reached(runs, capsys):
    args = ["--limit", "3", "--run-id", "r", "--max-cost", "0.0001"]
    assert runner.main(args, FakeModel(DONE)) == 1  # a second call would fail: no replies left
    assert "--max-cost" in capsys.readouterr().err  # says how to carry on
    assert ids_in(runs / "r" / "predictions-1.jsonl") == IDS[:1]

    assert runner.main(["--run-id", "r"], FakeModel()) == 1  # the run keeps its limit
    assert runner.main(["--run-id", "r", "--max-cost", "1"], FakeModel(DONE, DONE)) == 0
    assert ids_in(runs / "r" / "predictions-1.jsonl") == IDS[:3]


def test_a_task_stopped_by_ctrl_c_still_counts_as_spent(runs):
    args = ["--limit", "1", "--run-id", "r", "--max-cost", "0.001"]
    assert runner.main(args, FakeModel(reply("ls"), KeyboardInterrupt())) == 1
    assert runner.main(["--run-id", "r"], FakeModel(reply("ls"), KeyboardInterrupt())) == 1
    assert runner.main(["--run-id", "r"], FakeModel()) == 1  # $0.0012 by now
    assert not (runs / "r" / "predictions-1.jsonl").exists()


def test_a_model_without_a_known_price_is_refused(runs, capsys):
    assert runner.main(["--model", "mystery", "--limit", "1"], FakeModel()) == 1
    assert "price" in capsys.readouterr().err
    assert list(runs.iterdir()) == []


def test_an_unknown_cost_stops_the_run(runs, capsys):
    """Another model can answer than the one asked (a fallback)."""
    unpriced = DONE.model_copy(update={"model": "mystery"})
    assert runner.main(["--limit", "2", "--run-id", "r"], FakeModel(unpriced)) == 1
    assert "price" in capsys.readouterr().err
    assert ids_in(runs / "r" / "predictions-1.jsonl") == IDS[:1]


# --- starting -----------------------------------------------------------------


def test_an_unknown_task_is_an_error_and_starts_nothing(runs, capsys):
    assert runner.main(["--instances", "nope-1"], FakeModel()) == 1
    assert "nope-1" in capsys.readouterr().err
    assert list(runs.iterdir()) == []


def test_without_a_key_nothing_starts(runs, monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    assert runner.main(["--limit", "1"]) == 1
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err
    assert list(runs.iterdir()) == []


def test_the_command_passes_its_options_on(runs):
    args = ["eval", "--dev", "--limit", "1", "--run-id", "r"]
    assert __main__.main(args, model=FakeModel(DONE)) == 0
    assert (runs / "r" / "predictions-1.jsonl").exists()


# --- --trace ------------------------------------------------------------------


class FakeTracing:
    """Records the run spans, and the tool calls inside them, as (kind, name, output)."""

    def __init__(self):
        self.spans, self.closed = [], 0

    @contextmanager
    def span(self, kind, name, given):
        yield lambda output, error=None: self.spans.append((kind, name, output))

    def close(self):
        self.closed += 1


def test_trace_shows_each_task_as_its_own_run(runs, monkeypatch):
    viewer = FakeTracing()
    monkeypatch.setattr(tracing, "start", lambda: viewer)
    model = FakeModel(reply("ls"), DONE, DONE)
    assert runner.main(["--trace", "--limit", "2", "--run-id", "r"], model) == 0
    assert [(kind, name) for kind, name, _ in viewer.spans] == [
        ("tool", "run_command"),
        ("agent", IDS[0]),  # closes after the tool call inside it
        ("agent", IDS[1]),
    ]
    assert viewer.spans[1][2] == "done"
    assert viewer.closed == 1


def test_trace_is_off_unless_asked_for(runs, monkeypatch):
    monkeypatch.setattr(tracing, "start", None)  # calling it would fail
    assert runner.main(["--limit", "1", "--run-id", "r"], FakeModel(DONE)) == 0


def test_a_stopped_trace_is_sent_and_carries_on_with_trace(runs, monkeypatch, capsys):
    viewer = FakeTracing()
    monkeypatch.setattr(tracing, "start", lambda: viewer)
    args = ["--trace", "--limit", "1", "--run-id", "r"]
    assert runner.main(args, FakeModel(KeyboardInterrupt())) == 1
    assert viewer.closed == 1
    assert "--run-id r --trace" in capsys.readouterr().out


def test_trace_without_phoenix_stops_before_it_costs_anything(runs, monkeypatch, capsys):
    monkeypatch.setattr(tracing, "start", lambda: tracing.OFF)
    assert runner.main(["--trace", "--limit", "1", "--run-id", "r"], FakeModel()) == 1
    assert "docker start phoenix" in capsys.readouterr().err
    assert list(runs.iterdir()) == []


def test_trace_without_its_packages_says_how_to_get_both_extras(runs, monkeypatch, capsys):
    def start():
        raise ImportError

    monkeypatch.setattr(tracing, "start", start)
    assert runner.main(["--trace", "--limit", "1", "--run-id", "r"], FakeModel()) == 1
    err = capsys.readouterr().err
    assert "'.[trace,eval]'" in err and "--extra trace --extra eval" in err
    assert list(runs.iterdir()) == []


# --- the rehearsal: a fake model on every task --------------------------------


def test_the_rehearsal_writes_each_tasks_own_known_fix(runs):
    assert rehearsal.main(["known-fixes", "--limit", "2", "--run-id", "fake-r"]) == 0
    for i, other in (IDS[:2], IDS[1::-1]):
        log = json.loads((runs / "fake-r" / "trajectories" / "1" / f"{i}.json").read_text())
        [call] = [b for m in log["messages"][1:] for b in m["content"] if b["type"] == "tool_use"]
        assert f"fix {i}\n" in call["input"]["command"]
        assert f"fix {other}\n" not in call["input"]["command"]
    saved = json.loads((runs / "fake-r" / "results.json").read_text())
    assert saved["model"] == "fake-known-fixes"  # never mistaken for a real run


def test_the_rehearsal_fails_if_any_task_ends_differently(runs, monkeypatch, capsys):
    args = ["nothing", "--limit", "2", "--run-id"]
    assert rehearsal.main([*args, "fake-1"]) == 1  # the stand-in grader says "resolved"
    assert IDS[0] in capsys.readouterr().out
    empty = {i: Result("empty patch") for i in IDS}
    monkeypatch.setattr(report, "grade", lambda *_: empty)
    assert rehearsal.main([*args, "fake-2"]) == 0


def test_the_fake_model_cant_be_used_in_a_normal_run(runs, capsys):
    """Not even after a rehearsal in the same program."""
    rehearsal.main(["nothing", "--limit", "1", "--run-id", "fake-r"])
    for name in ("fake-known-fixes", "fake-nothing"):
        assert runner.main(["--model", name, "--limit", "1", "--run-id", "r"], FakeModel()) == 1
    assert "price" in capsys.readouterr().err
    assert not (runs / "r").exists()


@pytest.mark.parametrize("args", [[], ["haiku"], ["nothing", "--model", "claude-opus-5-6"]])
def test_a_bad_rehearsal_command_line_shows_the_usage(runs, capsys, args):
    assert rehearsal.main(args) == 2
    assert "Usage" in capsys.readouterr().err


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["--list"]:
        sys.exit(pytest.main([__file__, "--collect-only", "-q"]))
    selection = ["-k", " or ".join(args)] if args else []
    sys.exit(pytest.main([__file__, "-v", *selection]))
