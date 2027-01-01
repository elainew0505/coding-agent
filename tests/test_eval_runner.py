"""
test_eval_runner.py - `coding-agent eval`: a whole run, and carrying on with a stopped one
(docs/decisions/0008-eval.md, R4, R5, A1, A5). Unit tests only: the sandbox, the model and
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

import anthropic
import httpx2
import pytest

from coding_agent import __main__
from coding_agent.eval import dataset, runner
from coding_agent.sandbox import SandboxError

from fakes import EvalSandbox, FakeModel, reply

DONE = reply(text="Done.")
IDS = dataset.pick(dataset.read_ids(), dataset.read_exclusions())
API_ERROR = anthropic.APIConnectionError(request=httpx2.Request("POST", "https://x"))


@pytest.fixture
def runs(tmp_path, monkeypatch):
    """The folder of all runs, with every real boundary replaced."""

    def load_tasks(ids):
        return [{"instance_id": i, "image": f"img/{i}", "problem_statement": "bug"} for i in ids]

    monkeypatch.setattr(runner, "RUNS", tmp_path)
    monkeypatch.setattr(runner, "Sandbox", EvalSandbox)
    monkeypatch.setattr(runner, "load_tasks", load_tasks)
    monkeypatch.setattr(runner, "docker_running", lambda: True)
    monkeypatch.setattr(runner, "grader_version", lambda: "5.0")
    return tmp_path


def ids_in(path):
    return [json.loads(line)["instance_id"] for line in path.read_text().splitlines()]


def test_a_run_saves_its_settings_fixes_and_logs(runs):
    args = ["--model", "m", "--bash-only", "--limit", "2", "--run-id", "r"]
    assert runner.main(args, FakeModel(DONE, DONE)) == 0
    meta = json.loads((runs / "r" / "meta.json").read_text())
    assert (meta["model"], meta["tool_set"], meta["set"]) == ("m", "bash", "test")
    assert meta["tasks"] == IDS[:2]
    assert meta["settings"]["workdir"] == "/testbed"
    assert meta["dataset"] == {"name": dataset.DATASET, "revision": dataset.REVISION}
    assert meta["grader"] == "5.0" and meta["agent"]["commit"]
    assert ids_in(runs / "r" / "predictions-1.jsonl") == IDS[:2]
    saved = json.loads((runs / "r" / "trajectories" / "1" / f"{IDS[0]}.json").read_text())
    assert (saved["outcome"], saved["stop_reason"]) == ("recorded", "done")
    assert saved["tools"][0]["input_schema"]["properties"]["timeout"]["default"] == 120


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
    "different", [["--model", "other"], ["--bash-only"], ["--dev"], ["--limit", "3"]]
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
        ["--run-id", "../elsewhere"],
        ["--run-id", "known-fixes"],  # the known-fix check's folder
    ],
)
def test_a_bad_command_line_shows_the_usage(runs, capsys, args):
    assert runner.main(args, FakeModel()) == 2
    assert "usage" in capsys.readouterr().err
    assert list(runs.iterdir()) == []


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


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["--list"]:
        sys.exit(pytest.main([__file__, "--collect-only", "-q"]))
    selection = ["-k", " or ".join(args)] if args else []
    sys.exit(pytest.main([__file__, "-v", *selection]))
