"""
test_eval_mode.py - the eval's own start of a run (docs/decisions/0008-eval.md, M1-M5, A4).
Unit tests only. What it does in a real container is in e2e/test_eval_e2e.py.

Run them like any test:
  uv run pytest tests/test_eval_mode.py -v

Or by hand:
  uv run python tests/test_eval_mode.py             # every test, verbose
  uv run python tests/test_eval_mode.py settings    # only tests whose name matches
  uv run python tests/test_eval_mode.py --list      # list the test names
"""

import json
import sys

import pytest

from coding_agent.agent import Run
from coding_agent.eval.mode import ImageSetup
from coding_agent.model import Model
from coding_agent.tools import definitions

from fakes import FakeClient, reply


def test_the_image_and_settings_are_the_tasks_own():
    setup = ImageSetup("img/a")
    assert setup.image == "img/a"
    assert setup.settings.workdir == "/testbed"
    assert (setup.settings.memory, setup.settings.timeout) == ("4g", 120)
    assert "conda activate testbed" in setup.settings.setup


ISSUE = "The widget ignores maxlength.\n\nIt worked in 2.1."


def test_the_first_message_holds_the_evals_facts_then_the_issue():
    text = ImageSetup("img/a").first_message(ISSUE)
    assert text.endswith(ISSUE)
    facts = text.removesuffix(ISSUE)
    assert "/testbed" in facts and "/workspace" not in facts
    assert "don't commit, stash or check out" in facts
    assert "not its tests" in facts
    assert "user reviews" not in text  # nobody does, in the eval


@pytest.mark.parametrize("tool_set", ["bash", "all"])
def test_the_system_prompt_is_a_normal_runs_and_names_nothing_of_the_eval(tool_set):
    """Only the first message and the default timeout differ from a normal run."""
    setup = ImageSetup("img/a")
    client = FakeClient(reply(text="a"), reply(text="b"))
    Model(client=client, tool_set=tool_set).query([])
    run = Run.for_task(ISSUE, setup.first_message)
    Model(client=client, tool_set=tool_set, settings=setup.settings).query(run.messages)
    normal, evaluated = client.requests
    assert evaluated["system"] == normal["system"]
    assert evaluated["tools"] == definitions(tool_set, timeout=120)
    assert [t["description"] for t in evaluated["tools"]] == [
        t["description"] for t in normal["tools"]
    ]
    told = json.dumps([evaluated["system"], evaluated["tools"]])
    assert "/testbed" not in told and "/workspace" not in told and "maxlength" not in told
    assert evaluated["messages"][0]["content"] == setup.first_message(ISSUE)


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["--list"]:
        sys.exit(pytest.main([__file__, "--collect-only", "-q"]))
    selection = ["-k", " or ".join(args)] if args else []
    sys.exit(pytest.main([__file__, "-v", *selection]))
