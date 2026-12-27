"""
test_program_e2e.py - the real program, run as its own process in a real
container, talking to a fake Anthropic API (fake_api.py). Each test scripts the
model's replies, then checks what the program printed, what it sent to the
model, and what changed in the repo. No network and no cost.

test_cli_e2e.py hands main() a fake model instead, which skips the code that reads
the options and builds the real Model.

Run them like any test:
  uv run pytest tests/e2e/test_program_e2e.py -v

Or by hand:
  uv run python tests/e2e/test_program_e2e.py             # every test, verbose
  uv run python tests/e2e/test_program_e2e.py bash_only   # only tests whose name matches
  uv run python tests/e2e/test_program_e2e.py --list      # list the test names
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from fake_api import FakeAnthropic  # tests/e2e/fake_api.py

sys.path.insert(0, str(Path(__file__).parents[1]))  # tests/, so this also runs by hand
from fakes import BROKEN, FIXED, reply


@pytest.fixture
def api():
    with FakeAnthropic() as fake:
        yield fake


@pytest.fixture
def run_program(api, image, repo):
    """Run `coding-agent <args>` in `repo` against the fake API, answering the review."""

    def run(*args, answer="d"):
        env = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_")}
        env |= {
            "ANTHROPIC_API_KEY": "fake-key",
            "ANTHROPIC_BASE_URL": api.url,
            "NO_PROXY": "127.0.0.1",
        }
        return subprocess.run(
            [sys.executable, "-m", "coding_agent", *args],
            cwd=repo,
            env=env,
            input=f"{answer}\n",
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )

    return run


def tool_names(request):
    return [tool["name"] for tool in request["tools"]]


def result_of_first_call(api):
    """The tool result the model got back in its second request."""
    [result] = api.requests[1]["messages"][-1]["content"]
    return result


# --- the options --------------------------------------------------------------


def test_by_default_haiku_gets_all_four_tools_and_the_task(api, run_program):
    api.script(reply(text="Nothing to do."))
    done = run_program("look around")
    assert done.returncode == 0, done.stderr
    [request] = api.requests
    assert request["model"] == "claude-haiku-5-5"
    assert tool_names(request) == ["run_command", "read_file", "write_file", "edit_file"]
    assert request["messages"][0]["content"].endswith("\n\nlook around")
    assert "Nothing to do." in done.stdout
    assert "No file changes." in done.stdout


def test_the_saved_run_has_its_time_cost_and_the_agents_own_version(api, run_program, repo):
    api.script(reply("ls"), reply(text="Nothing to do."))
    done = run_program("look around")
    assert done.returncode == 0, done.stderr
    assert "2 model calls" in done.stdout
    assert "about $0.00" in done.stdout
    [path] = (repo / ".agent" / "trajectories").glob("*.json")
    data = json.loads(path.read_text())
    [tool] = data["steps"][0]["tools"]
    assert 0 < tool["seconds"] < data["seconds"]
    assert data["cost_usd"] > 0
    here = Path(__file__).parent
    command = ["git", "-C", str(here), "rev-parse", "HEAD"]
    head = subprocess.run(command, capture_output=True, check=True, text=True).stdout
    assert data["version"]["commit"] == head.strip()  # not the commit of `repo`


def test_bash_only_sends_run_command_alone(api, run_program):
    api.script(reply(text="Nothing to do."))
    done = run_program("--bash-only", "look around")
    assert done.returncode == 0, done.stderr
    [request] = api.requests
    assert tool_names(request) == ["run_command"]
    assert "read_file" not in request["system"]


def test_model_sends_the_chosen_model(api, run_program):
    api.script(reply(text="Nothing to do."))
    done = run_program("--model", "claude-opus-5-5", "look around")
    assert done.returncode == 0, done.stderr
    [request] = api.requests
    assert request["model"] == "claude-opus-5-5"
    assert "Model: claude-opus-5-5" in done.stdout


# --- one loop per file tool ---------------------------------------------------


def test_read_file_loop(api, run_program):
    api.script(reply(("read_file", {"path": "app.py"})), reply(text="It adds two numbers."))
    done = run_program("what does app.py do?")
    assert done.returncode == 0, done.stderr
    assert "read_file app.py\n" in done.stdout
    result = result_of_first_call(api)
    assert result["content"] == (
        "     1\tdef add(a, b):\n     2\t    return a - b\n[lines 1-2 of 2]"
    )
    assert result["is_error"] is False
    # The second request repeats the first conversation, then adds the call and its result.
    first, second = (request["messages"] for request in api.requests)
    assert second[: len(first)] == first
    assert [block["id"] for block in second[1]["content"]] == [result["tool_use_id"]]


def test_write_file_loop(api, run_program, repo):
    call = ("write_file", {"path": "docs/new.txt", "content": "hello\n"})
    api.script(reply(call), reply(text="Added it."))
    done = run_program("add docs/new.txt", answer="a")
    assert done.returncode == 0, done.stderr
    assert "write_file docs/new.txt\n" in done.stdout
    assert result_of_first_call(api)["content"] == "Wrote 1 line to docs/new.txt"
    assert (repo / "docs" / "new.txt").read_text() == "hello\n"


def test_edit_file_loop(api, run_program, repo):
    edit = {"path": "app.py", "old_string": "a - b", "new_string": "a + b"}
    api.script(reply(("edit_file", edit)), reply(text="Fixed add()."))
    done = run_program("fix add", answer="a")
    assert done.returncode == 0, done.stderr
    assert "edit_file app.py\n" in done.stdout
    assert result_of_first_call(api)["content"] == (
        "Edited app.py (line 2).\n"
        "     1\tdef add(a, b):\n     2\t    return a + b\n[lines 1-2 of 2]"
    )
    assert (repo / "app.py").read_text() == FIXED


# --- stopping early -----------------------------------------------------------


def test_a_run_that_stops_early_says_why_and_still_reviews(api, run_program, repo):
    edit = {"path": "app.py", "old_string": "a - b", "new_string": "a + b"}
    api.script(reply(("edit_file", edit)), reply(text="Now I", stop_reason="max_tokens"))
    done = run_program("fix add", answer="d")
    assert done.returncode == 0, done.stderr
    assert "Claude stopped early: max_tokens." in done.stdout
    assert "+    return a + b" in done.stdout  # the partial work is still shown
    assert "Discarded." in done.stdout
    assert (repo / "app.py").read_text() == BROKEN


# --- run by hand --------------------------------------------------------------

if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["--list"]:
        sys.exit(pytest.main([__file__, "--collect-only", "-q"]))
    selection = ["-k", " or ".join(args)] if args else []
    quiet_warning = ["-W", "ignore::pytest.PytestAssertRewriteWarning"]  # see test_agent.py
    sys.exit(pytest.main([__file__, "-v", *quiet_warning, *selection]))
