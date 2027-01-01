"""
test_modes.py - how a normal run starts and ends (docs/decisions/0003-setup-and-finish-modes.md).
Unit tests only: the sandbox is a stand-in. Whole runs are in e2e/test_cli_e2e.py.

Run them like any test:
  uv run pytest tests/test_modes.py -v

Or by hand:
  uv run python tests/test_modes.py             # every test, verbose
  uv run python tests/test_modes.py copy        # only tests whose name matches
  uv run python tests/test_modes.py --list      # list the test names
"""

import sys

import pytest

from coding_agent.config import IMAGE, NORMAL
from coding_agent.modes import CopyInSetup, ReviewAndApply
from coding_agent.prompts import first_message
from coding_agent.sandbox import CopyReport, Diff

from fakes import answering


class RecordingSandbox:
    """Records the steps of a setup, in order."""

    name = "agent-1"

    def __init__(self, skipped=()):
        self.report = CopyReport(copied=["a.py", "b.py"], skipped_secret=list(skipped))
        self.steps = []

    def copy_in(self, root):
        self.steps.append(("copy_in", root))
        return self.report

    def baseline(self):
        self.steps.append("baseline")


def test_a_normal_run_uses_the_agents_image_and_the_normal_settings(tmp_path):
    setup = CopyInSetup(tmp_path)
    assert (setup.image, setup.settings) == (IMAGE, NORMAL)


def test_setup_copies_the_repo_in_then_takes_the_baseline(tmp_path):
    sandbox, printed = RecordingSandbox(), []
    CopyInSetup(tmp_path).prepare(sandbox, out=printed.append)
    assert sandbox.steps == [("copy_in", tmp_path), "baseline"]
    assert printed == ["Copied 2 files into agent-1."]


def test_setup_says_which_secrets_were_not_copied(tmp_path):
    printed = []
    CopyInSetup(tmp_path).prepare(RecordingSandbox([".env", "a.pem"]), out=printed.append)
    assert printed[1] == "Not copied (secrets or .agent/): .env, a.pem"


def test_setup_gives_a_normal_runs_first_message(tmp_path):
    assert CopyInSetup(tmp_path).first_message("fix it") == first_message("fix it")


def test_finish_asks_before_changing_the_repo(tmp_path, monkeypatch):
    diff = Diff(b"+new\n", " a.py | 1 +\n")
    monkeypatch.setattr("builtins.input", answering("d"))
    assert ReviewAndApply(tmp_path).finish(diff) == "discarded"
    assert list(tmp_path.iterdir()) == []


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["--list"]:
        sys.exit(pytest.main([__file__, "--collect-only", "-q"]))
    selection = ["-k", " or ".join(args)] if args else []
    sys.exit(pytest.main([__file__, "-v", *selection]))
