"""
test_cli_e2e.py - the whole coding-agent command, in a real container, with a
scripted model in place of Claude, so it costs nothing.

Run them like any test:
  uv run pytest tests/e2e/test_cli_e2e.py -v

Or by hand:
  uv run python tests/e2e/test_cli_e2e.py             # every test, verbose
  uv run python tests/e2e/test_cli_e2e.py ctrl        # only tests whose name matches
  uv run python tests/e2e/test_cli_e2e.py --list      # list the test names
"""

import json
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

from coding_agent.__main__ import main
from coding_agent.sandbox import LABEL

sys.path.insert(0, str(Path(__file__).parents[1]))  # tests/, so this also runs by hand
from fakes import BROKEN, FIXED, FakeModel, answering, reply

BUGGY_LINE = "return list(range(start, end))"  # the toy repo's planted off-by-one
FIXED_LINE = "return list(range(start, end + 1))"


def only_trajectory(repo):
    """The one trajectory a run wrote, as a dict."""
    [trajectory] = (repo / ".agent" / "trajectories").iterdir()
    return json.loads(trajectory.read_text())


def no_containers_left():
    left = subprocess.run(
        ["docker", "ps", "-aq", "--filter", f"label={LABEL}"],
        capture_output=True,
        text=True,
        check=False,
    )
    return left.stdout.strip() == ""


def test_end_to_end_with_a_scripted_model(image, repo, monkeypatch):
    """The whole command, run from a subfolder, with a fake model playing Claude."""
    monkeypatch.chdir(repo / "sub")
    monkeypatch.setattr("builtins.input", answering("a"))
    model = FakeModel(reply("sed -i 's/a - b/a + b/' app.py"), reply(text="Fixed add()."))

    assert main(["fix add"], model=model, image=image) == 0

    assert (repo / "app.py").read_text() == FIXED
    data = only_trajectory(repo)
    assert (data["stop_reason"], data["outcome"]) == ("done", "applied")
    assert data["model"] == "claude-haiku-5-5"  # the default
    assert no_containers_left()


def test_the_file_tools_fix_the_toy_bug_end_to_end(image, toy_repo, monkeypatch, capsys):
    """The default tool set on the real toy repo: read, edit, run its tests, apply (T1, T5)."""
    monkeypatch.chdir(toy_repo)
    monkeypatch.setattr("builtins.input", answering("a"))
    path = "calc/ranges.py"
    before = (toy_repo / path).read_text()
    edit = {"path": path, "old_string": BUGGY_LINE, "new_string": FIXED_LINE}
    model = FakeModel(
        reply(("read_file", {"path": path})),
        reply(("edit_file", edit)),
        reply("python -m pytest -q"),
        reply(text="Fixed the off-by-one."),
        tool_set="all",
    )

    assert main(["fix the failing test"], model=model, image=image) == 0

    assert (toy_repo / path).read_text() == before.replace(BUGGY_LINE, FIXED_LINE) != before
    data = only_trajectory(toy_repo)
    assert (data["stop_reason"], data["outcome"]) == ("done", "applied")
    results = [m["content"][0] for m in data["messages"][2::2]]
    assert not any(r["is_error"] for r in results)
    assert results[2]["content"].startswith("exit_code: 0")  # the repo's tests now pass
    assert f"edit_file {path}\n" in capsys.readouterr().out
    assert no_containers_left()


def test_the_trajectory_records_the_set_the_model_used(image, repo, monkeypatch):
    monkeypatch.chdir(repo)
    monkeypatch.setattr("builtins.input", answering("d"))
    model = FakeModel(reply(text="Nothing to do."), tool_set="all")
    assert main(["look"], model=model, image=image) == 0
    assert only_trajectory(repo)["tool_set"] == "all"


def test_ctrl_c_mid_task_still_reviews_and_cleans_up(image, repo, monkeypatch):
    monkeypatch.chdir(repo)
    monkeypatch.setattr("builtins.input", answering("d"))
    model = FakeModel(reply("sed -i 's/a - b/a + b/' app.py"), KeyboardInterrupt())

    assert main(["fix add"], model=model, image=image) == 0

    assert (repo / "app.py").read_text() == BROKEN  # discarded at the review
    data = only_trajectory(repo)
    assert (data["stop_reason"], data["outcome"]) == ("interrupted", "discarded")
    assert no_containers_left()


def test_trace_opens_a_span_around_the_run_and_closes_tracing(image, repo, monkeypatch):
    seen = []

    class Recorder:  # stands in for tracing.Tracing, so this needs no extra packages
        @contextmanager
        def span(self, kind, name, given):
            seen.append(("open", kind, name, given))
            yield lambda output, error=None: seen.append(("finish", name))

        def close(self):
            seen.append(("close",))

    monkeypatch.chdir(repo)
    monkeypatch.setattr("coding_agent.__main__.start", Recorder)
    assert (
        main(["--trace", "look"], model=FakeModel(reply("ls"), reply(text="Done.")), image=image)
        == 0
    )
    assert seen == [
        ("open", "agent", "run", "look"),
        ("open", "tool", "run_command", {"command": "ls"}),
        ("finish", "run_command"),
        ("finish", "run"),
        ("close",),
    ]


def test_crash_mid_task_still_cleans_up_and_keeps_the_history(image, repo, monkeypatch):
    monkeypatch.chdir(repo)
    model = FakeModel(reply("ls"), RuntimeError("bug in the harness"))

    with pytest.raises(RuntimeError):
        main(["fix add"], model=model, image=image)

    assert (repo / "app.py").read_text() == BROKEN
    data = only_trajectory(repo)
    assert (data["stop_reason"], data["outcome"]) == ("crashed", "not reviewed")
    assert len(data["messages"]) == 3  # task, the ls call, its result: what to debug from
    assert no_containers_left()


# --- run by hand -------------------------------------------------------------

if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["--list"]:
        sys.exit(pytest.main([__file__, "--collect-only", "-q"]))
    selection = ["-k", " or ".join(args)] if args else []
    quiet_warning = ["-W", "ignore::pytest.PytestAssertRewriteWarning"]  # see test_agent.py
    sys.exit(pytest.main([__file__, "-v", *quiet_warning, *selection]))
