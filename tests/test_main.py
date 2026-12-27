"""
test_main.py - review, apply, trajectory and the command line
(SPEC.md § How a run works, D1-D6, § Trajectory). The review and trajectory
tests use a real git repo in a temp folder, but no Docker and no API.

Run them like any test:
  uv run pytest tests/test_main.py -v

Or by hand:
  uv run python tests/test_main.py             # every test, verbose
  uv run python tests/test_main.py review      # only tests whose name matches
  uv run python tests/test_main.py --list      # list the test names
"""

import json
import subprocess
import sys

import pytest

from coding_agent.__main__ import USAGE, main, parse_args
from coding_agent.agent import Run, review, write_trajectory
from coding_agent.config import MODEL, TOOL_SET
from coding_agent.prompts import SYSTEM_PROMPTS
from coding_agent.sandbox import Diff

from fakes import BROKEN, FIXED, answering, reply


def fix_patch(repo):
    """The patch that fixes app.py, made with git on the host; app.py is left as it was."""
    (repo / "app.py").write_text(FIXED)
    patch = subprocess.run(
        ["git", "-C", str(repo), "diff", "--binary"], capture_output=True, check=True
    ).stdout
    (repo / "app.py").write_text(BROKEN)
    return Diff(patch=patch, stat=" app.py | 2 +-\n")


def quiet(*_):
    """Swallow printing."""


# --- review (D2-D5) ----------------------------------------------------------


def test_review_empty_diff_says_so_and_does_not_ask(repo):
    def never(_prompt):
        raise AssertionError("asked")

    assert review(Diff(b"", ""), repo, ask=never, out=quiet) == "no changes"


def test_review_apply_writes_the_change(repo):
    assert review(fix_patch(repo), repo, ask=answering("a"), out=quiet) == "applied"
    assert (repo / "app.py").read_text() == FIXED


@pytest.mark.parametrize("answer", ["d", "discard", " D ", EOFError(), KeyboardInterrupt()])
def test_review_discards_on_d_ctrl_c_or_ctrl_d(repo, answer):
    assert review(fix_patch(repo), repo, ask=answering(answer), out=quiet) == "discarded"
    assert (repo / "app.py").read_text() == BROKEN


def test_review_asks_again_on_anything_else(repo):
    # A typo or a natural "y" must not throw away the whole run's work.
    printed = []
    ask = answering("y", "", "yes", "a")
    assert review(fix_patch(repo), repo, ask=ask, out=printed.append) == "applied"
    assert printed.count("Type a to apply or d to discard.") == 3


def test_review_shows_the_stat_then_the_diff(repo):
    printed = []
    review(fix_patch(repo), repo, ask=answering("d"), out=printed.append)
    assert printed[0] == " app.py | 2 +-\n"
    assert "+    return a + b" in printed[1]


def test_review_shows_terminal_escapes_in_the_diff_visibly(repo):
    # An escape sequence in a changed file could erase lines of the diff on screen.
    printed = []
    patch = b"+evil()\x1b[1A\x1b[2K\n"
    review(Diff(patch, " x | 1 +\n"), repo, ask=answering("d"), out=printed.append)
    assert "\x1b" not in printed[1]
    assert "evil()\\x1b[1A\\x1b[2K" in printed[1]


def test_failed_apply_saves_the_patch(repo):
    diff = fix_patch(repo)
    (repo / "app.py").write_text("changed on the host meanwhile\n")
    assert review(diff, repo, ask=answering("a"), out=quiet) == "saved"
    assert (repo / "app.py").read_text() == "changed on the host meanwhile\n"
    [saved] = (repo / ".agent" / "patches").iterdir()
    assert saved.read_bytes() == diff.patch


# --- trajectory --------------------------------------------------------------


def test_trajectory_holds_the_whole_run_and_no_key(repo, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-not-a-real-key")
    first = reply("ls", text="Looking.")
    run = Run(
        messages=[
            {"role": "user", "content": "fix it"},
            {"role": "assistant", "content": first.content},
        ],
        stop_reason="done",
        calls=1,
    )
    path = write_trajectory(repo, "fix it", run, "applied")

    assert path.parent == repo / ".agent" / "trajectories"
    text = path.read_text()
    assert "sk-ant-" not in text
    data = json.loads(text)
    assert data["task"] == "fix it"
    assert data["outcome"] == "applied"
    assert data["messages"][1]["content"][1]["input"] == {"command": "ls"}


def test_trajectory_records_the_tool_set_and_its_tools(repo):
    run = Run(messages=[], stop_reason="done")
    data = json.loads(write_trajectory(repo, "t", run, "applied", tool_set="all").read_text())
    assert data["tool_set"] == "all"
    assert data["system"] == SYSTEM_PROMPTS["all"]
    assert [t["name"] for t in data["tools"]] == [
        "run_command",
        "read_file",
        "write_file",
        "edit_file",
    ]


def test_trajectory_records_the_bash_sets_own_system_prompt(repo):
    run = Run(messages=[], stop_reason="done")
    data = json.loads(write_trajectory(repo, "t", run, "applied", tool_set="bash").read_text())
    assert data["system"] == SYSTEM_PROMPTS["bash"]


def test_trajectory_holds_the_steps(repo):
    step = {"model": "claude-haiku-5-5", "cost_usd": 0.25}
    run = Run(messages=[], stop_reason="done", steps=[step, step])
    data = json.loads(write_trajectory(repo, "t", run, "applied").read_text())
    assert data["steps"] == [step, step]
    assert data["cost_usd"] == 0.5


def test_trajectory_is_written_even_if_the_run_never_started(repo):
    data = json.loads(write_trajectory(repo, "t", None, "not reviewed").read_text())
    assert data["stop_reason"] == "not started"
    assert data["messages"] == []
    assert data["steps"] == []
    assert data["cost_usd"] == 0


# --- the command -------------------------------------------------------------


def test_usage_error_without_a_task(capsys):
    assert main([]) == 2
    assert "usage" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [["--model"], ["--model", "claude-opus-5-5"], ["--verbose", "x"]])
def test_usage_error_for_a_bad_command_line(argv, capsys):
    assert main(argv) == 2
    assert "usage" in capsys.readouterr().err


def test_the_default_tool_set_is_all():
    assert parse_args(["fix it"]) == (MODEL, "all", "fix it")
    assert TOOL_SET == "all"


@pytest.mark.parametrize(
    "argv",
    [
        ["--bash-only", "fix it"],
        ["--model", "claude-opus-5-5", "--bash-only", "fix it"],
        ["--bash-only", "--model", "claude-opus-5-5", "fix it"],
    ],
)
def test_bash_only_picks_the_bash_set_in_any_order(argv):
    parsed = parse_args(argv)
    assert parsed is not None
    model_name, tool_set, task = parsed
    assert (tool_set, task) == ("bash", "fix it")
    assert model_name == ("claude-opus-5-5" if "--model" in argv else MODEL)


def test_the_usage_line_names_bash_only():
    assert "--bash-only" in USAGE


def test_outside_a_repo_is_an_error(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["fix it"]) == 1
    assert "not inside a git repo" in capsys.readouterr().err


def test_missing_api_key_fails_before_docker_starts(repo, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)

    def no_docker(*_args):
        raise AssertionError("started a container")

    monkeypatch.setattr("coding_agent.__main__.Sandbox", no_docker)
    assert main(["fix it"]) == 1
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err
    assert not (repo / ".agent" / "trajectories").exists()  # nothing ran, nothing to save


# --- run by hand -------------------------------------------------------------

if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["--list"]:
        sys.exit(pytest.main([__file__, "--collect-only", "-q"]))
    selection = ["-k", " or ".join(args)] if args else []
    quiet_warning = ["-W", "ignore::pytest.PytestAssertRewriteWarning"]  # see test_agent.py
    sys.exit(pytest.main([__file__, "-v", *quiet_warning, *selection]))
