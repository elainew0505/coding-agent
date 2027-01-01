"""
test_eval_grade.py - the task images and the official grader (docs/decisions/0008-eval.md, E2, E3).
Unit tests only: Docker and the grader are stand-ins, so nothing is downloaded or graded.

Run them like any test:
  uv run pytest tests/test_eval_grade.py -v

Or by hand:
  uv run python tests/test_eval_grade.py             # every test, verbose
  uv run python tests/test_eval_grade.py image       # only tests whose name matches
  uv run python tests/test_eval_grade.py --list      # list the test names
"""

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from coding_agent.eval import dataset, grade, images, locked_grader
from coding_agent.eval.grade import Result

TASKS = [{"instance_id": "a-1", "image": "img/a"}, {"instance_id": "b-2", "image": "img/b"}]


def report(**lists):
    """A grader report: every list is empty unless given."""
    names = ["resolved", "unresolved", "empty_patch", "error", "incomplete"]
    names += ["infra_failure", "ambiguous_failure"]
    return {f"{n}_ids": [] for n in names} | {"failure_reasons": {}} | lists


# --- reading the grader's report ---------------------------------------------


@pytest.mark.parametrize(
    ("lists", "expected"),
    [
        ({"resolved_ids": ["a-1"]}, Result("resolved")),
        ({"unresolved_ids": ["a-1"]}, Result("unresolved")),
        ({"empty_patch_ids": ["a-1"]}, Result("empty patch")),
        ({"error_ids": ["a-1"]}, Result("error", "see the grader's log")),
        ({"incomplete_ids": ["a-1"]}, Result("error", "not graded")),
        ({}, Result("error", "not graded")),
    ],
)
def test_each_outcome_is_told_apart(lists, expected):
    assert grade.read_results(report(**lists), ["a-1"]) == {"a-1": expected}


@pytest.mark.parametrize("listed_in", ["unresolved_ids", "error_ids"])
def test_an_infra_failure_is_an_error_not_a_wrong_fix(listed_in):
    found = report(
        **{listed_in: ["a-1"]},
        infra_failure_ids=["a-1"],
        failure_reasons={"a-1": "out_of_memory"},
    )
    assert grade.read_results(found, ["a-1"]) == {"a-1": Result("error", "out_of_memory")}


@pytest.mark.parametrize(
    ("listed_in", "status"), [("unresolved_ids", "unresolved"), ("error_ids", "error")]
)
def test_an_ambiguous_failure_keeps_its_status_and_says_why(listed_in, status):
    found = report(
        **{listed_in: ["a-1"]},
        ambiguous_failure_ids=["a-1"],
        failure_reasons={"a-1": "tests_timed_out"},
    )
    expected = Result(status, "ambiguous: tests_timed_out")
    assert grade.read_results(found, ["a-1"]) == {"a-1": expected}


@pytest.mark.parametrize("status", ["unresolved", "error"])
def test_no_network_is_not_an_infra_failure_because_we_turned_it_off(status):
    found = report(
        **{f"{status}_ids": ["a-1"]},
        infra_failure_ids=["a-1"],
        failure_reasons={"a-1": "network_unreachable"},
    )
    assert grade.read_results(found, ["a-1"]) == {"a-1": Result(status, "network_unreachable")}


# --- running the grader ------------------------------------------------------


def test_known_fixes_are_graded_in_the_run_folder(tmp_path, monkeypatch):
    calls = []

    def grader(args, cwd, check):
        calls.append(args)
        assert [json.loads(line) for line in (Path(cwd) / "tasks.jsonl").open()] == TASKS
        found = report(resolved_ids=["a-1"], unresolved_ids=["b-2"])
        (Path(cwd) / "gold.known-fixes.json").write_text(json.dumps(found))
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(subprocess, "run", grader)
    results = grade.grade_known_fixes(TASKS, tmp_path / "run")
    assert results == {"a-1": Result("resolved"), "b-2": Result("unresolved")}
    [args] = calls
    assert args[:3] == [sys.executable, "-m", "coding_agent.eval.locked_grader"]
    assert args[args.index("--predictions_path") + 1] == "gold"
    ids = args.index("--instance_ids")
    assert args[ids + 1 : ids + 3] == ["a-1", "b-2"]


def test_recorded_fixes_are_graded_from_their_file(tmp_path, monkeypatch):
    """The report's name comes from the model and the run, as the grader makes it."""
    recorded = tmp_path / "predictions-1.jsonl"

    def grader(args, cwd, check):
        assert args[args.index("--predictions_path") + 1] == str(recorded.resolve())
        found = report(resolved_ids=["a-1"], empty_patch_ids=["b-2"])
        (Path(cwd) / "org__model.run-1.json").write_text(json.dumps(found))
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(subprocess, "run", grader)
    results = grade.grade(TASKS, tmp_path / "harness", recorded, "org/model", "run-1")
    assert results == {"a-1": Result("resolved"), "b-2": Result("empty patch")}


def test_an_old_report_is_never_read_when_the_grader_crashes(tmp_path, monkeypatch):
    (tmp_path / "gold.known-fixes.json").write_text(json.dumps(report(resolved_ids=["a-1"])))
    crash = subprocess.CompletedProcess([], 1)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: crash)
    with pytest.raises(RuntimeError, match="exit code 1"):
        grade.grade_known_fixes(TASKS, tmp_path)


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ([], dataset.pick(dataset.read_ids(), dataset.read_exclusions())),
        (["--dev"], dataset.read_ids(dataset.DEV_TASKS)),
        (["--dev", "django__django-11790"], ["django__django-11790"]),
    ],
)
def test_the_known_fix_check_runs_on_either_list(monkeypatch, args, expected):
    graded = []

    def grader(tasks, folder):
        graded.extend(tasks)
        return {i: Result("resolved") for i in tasks}

    monkeypatch.setattr(grade, "load_tasks", lambda ids: ids)
    monkeypatch.setattr(grade, "pull_missing", lambda tasks: None)
    monkeypatch.setattr(grade, "grade_known_fixes", grader)
    with pytest.raises(SystemExit) as stopped:
        grade.main(["--known-fixes", *args])
    assert not stopped.value.code
    assert graded == expected


def test_every_container_of_the_grader_is_locked_down():
    # What swebench itself asks for can't win: here, an extra permission and the network.
    created = []
    fake = SimpleNamespace(
        create=lambda self, image, command=None, **kwargs: created.append(kwargs)
    )
    locked_grader.lock_down(fake)
    fake.create(None, "img/a", cap_add=["SYS_ADMIN"], network_mode="bridge", name="n")
    [kwargs] = created
    assert kwargs["network_mode"] == "none"
    assert kwargs["cap_add"] == [] and kwargs["cap_drop"] == ["ALL"]
    assert kwargs["security_opt"] == ["no-new-privileges"]
    assert kwargs["name"] == "n"  # the rest is left alone


# --- the images --------------------------------------------------------------


class FakeDocker:
    """Answers the three docker commands images.py uses."""

    def __init__(self, have=(), free_gb=100, pull_error=""):
        self.have, self.free_gb, self.pull_error = set(have), free_gb, pull_error
        self.pulled = []

    def __call__(self, args, **kwargs):
        code, out, err = 0, "", ""
        if args[1:3] == ["image", "inspect"]:
            code = 0 if args[-1] in self.have else 1
        elif args[1] == "pull":
            assert args[2:4] == ["--platform", "linux/amd64"]
            code, err = (1, self.pull_error) if self.pull_error else (0, "")
            self.pulled.append(args[-1])
        elif args[1] == "run":
            assert "none" in args  # the check needs no network
            free = int(self.free_gb * 1e9 / 1024)
            out = f"Filesystem 1024-blocks Used Available Capacity Mounted on\noverlay 9 9 {free} 9% /\n"
        else:
            raise AssertionError(args)
        return subprocess.CompletedProcess(args, code, out, err)


def test_only_missing_images_are_downloaded(monkeypatch):
    docker = FakeDocker(have=["img/a"])
    monkeypatch.setattr(subprocess, "run", docker)
    images.pull_missing(TASKS, out=lambda line: None)
    assert docker.pulled == ["img/b"]


def test_no_image_is_downloaded_when_docker_is_nearly_full(monkeypatch):
    docker = FakeDocker(free_gb=images.MIN_FREE_GB - 1)
    monkeypatch.setattr(subprocess, "run", docker)
    with pytest.raises(RuntimeError, match="9 GB free"):
        images.pull_missing(TASKS, out=lambda line: None)
    assert docker.pulled == []


def test_a_failed_download_says_which_image_and_why(monkeypatch):
    monkeypatch.setattr(subprocess, "run", FakeDocker(pull_error="no such host"))
    with pytest.raises(RuntimeError, match="img/a.*no such host"):
        images.pull_missing(TASKS, out=lambda line: None)


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["--list"]:
        sys.exit(pytest.main([__file__, "--collect-only", "-q"]))
    selection = ["-k", " or ".join(args)] if args else []
    sys.exit(pytest.main([__file__, "-v", *selection]))
