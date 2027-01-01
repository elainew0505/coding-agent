"""
test_agent.py - the agent loop and the model wrapper (SPEC.md L1-L9).
Unit tests only: a scripted fake model, a fake sandbox, no Docker, no API.

Run them like any test:
  uv run pytest tests/test_agent.py -v

Or by hand:
  uv run python tests/test_agent.py             # every test, verbose
  uv run python tests/test_agent.py ctrl cap    # only tests whose name matches
  uv run python tests/test_agent.py --list      # list the test names
"""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import anthropic
import httpx2
import pytest
from anthropic.types.beta import BetaMessage

from coding_agent.agent import Run, run_task, write_trajectory
from coding_agent.config import CONTEXT_THRESHOLD, MAX_CALLS, Settings
from coding_agent.model import FALLBACK_BETA, FALLBACK_MODELS, Model
from coding_agent.prompts import SYSTEM_PROMPTS
from coding_agent.sandbox import CommandResult
from coding_agent.tools import TOOL_BASH_ONLY, definitions

from fakes import FakeClient, FakeModel, FakeSandbox, reply

FIXTURE = Path(__file__).parent / "fixtures" / "reply.json"  # recorded by e2e/test_live.py


def quiet(*_):
    """Swallow the loop's printing."""


def go(*replies, sandbox=None, tool_set="bash"):
    model = FakeModel(*replies, tool_set=tool_set)
    sandbox = sandbox or FakeSandbox(CommandResult(0, "ok\n"))
    return run_task(Run.for_task("fix the bug"), model, sandbox, out=quiet), model, sandbox


# --- the loop ----------------------------------------------------------------


def test_runs_tools_then_finishes():
    run, _, sandbox = go(reply("ls", "pytest"), reply(text="Fixed it."))
    assert run.stop_reason == "done"
    assert [c for c, _ in sandbox.commands] == ["ls", "pytest"]
    assert run.calls == 2
    # L2: the tool results for one reply come back together, in order, in one user message
    results = run.messages[2]["content"]
    assert run.messages[2]["role"] == "user"
    assert [r["tool_use_id"] for r in results] == [b.id for b in run.messages[1]["content"]]
    assert all(r["content"] == "exit_code: 0\nok\n" and not r["is_error"] for r in results)


def test_the_first_message_holds_the_facts_of_this_mode_then_the_task():
    [message] = Run.for_task("fix the bug").messages
    assert message["role"] == "user"
    assert "/workspace" in message["content"]
    assert "git init" in message["content"]
    assert message["content"].endswith("\n\nfix the bug")  # the task, exactly as typed


def test_history_is_append_only():
    _, model, _ = go(reply("ls"), reply("pytest"), reply(text="Done."))
    first, second, third = model.seen
    assert second[: len(first)] == first
    assert third[: len(second)] == second


def test_full_reply_content_is_appended():
    first = reply("ls", text="Let me look.")
    run, _, _ = go(first, reply(text="Done."))
    assert run.messages[1] == {"role": "assistant", "content": first.content}


def test_nonzero_exit_goes_back_as_a_normal_result():
    sandbox = FakeSandbox(CommandResult(1, "1 failed\n"))
    run, _, _ = go(reply("pytest"), reply(text="Done."), sandbox=sandbox)
    assert run.messages[2]["content"][0]["is_error"] is False


@pytest.mark.parametrize("reason", ["max_tokens", "refusal"])
def test_other_stop_reasons_stop_without_running_tools(reason):
    run, _, sandbox = go(reply("rm -rf half_written", stop_reason=reason))
    assert run.stop_reason == reason
    assert reason in run.detail
    assert sandbox.commands == []  # L3: a cut-off tool call is never run


def test_call_cap():
    run, _, _ = go(*[reply("ls") for _ in range(MAX_CALLS + 5)])
    assert run.stop_reason == "call_cap"
    assert run.calls == MAX_CALLS


def test_context_backstop_stops_after_running_that_replys_tools():
    run, _, sandbox = go(reply("ls", input_tokens=CONTEXT_THRESHOLD + 1), reply(text="never"))
    assert run.stop_reason == "context_full"
    assert sandbox.commands == [("ls", 60)]  # L5: that reply's tool calls still ran
    assert run.messages[-1]["role"] == "user"


def test_the_settings_give_the_loop_its_limits():
    model = FakeModel(reply("ls", input_tokens=901), reply(text="never"))
    sandbox = FakeSandbox()
    settings = Settings(timeout=120, context_limit=900)
    run = run_task(Run.for_task("t"), model, sandbox, out=quiet, settings=settings)
    assert run.stop_reason == "context_full"
    assert sandbox.commands == [("ls", 120)]


def test_api_error_ends_the_task():
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    error = anthropic.APIConnectionError(request=request)
    run, _, _ = go(reply("ls"), error)
    assert run.stop_reason == "api_error"
    assert run.calls == 1


def test_a_bug_in_the_harness_is_not_swallowed():
    # Only expected failures end the task quietly; anything else is a crash
    # (main still writes the trajectory and removes the container).
    with pytest.raises(TypeError):
        go(TypeError("unexpected keyword argument"))


def test_terminal_escapes_are_printed_visibly():
    # Model text and command output are untrusted: an escape sequence could
    # move the cursor and rewrite what the user sees.
    printed = []
    sandbox = FakeSandbox(CommandResult(0, "ok\x1b[2K\n"))
    run_task(
        Run.for_task("t"),
        FakeModel(reply("ls", text="hi\x1b[1A"), reply(text="done")),
        sandbox,
        printed.append,
    )
    text = "\n".join(printed)
    assert "\x1b" not in text
    assert "hi\\x1b[1A" in text
    assert "ok\\x1b[2K" in text


def test_ctrl_c_while_a_reply_streams_drops_it():
    run, _, _ = go(reply("ls"), KeyboardInterrupt())
    assert run.stop_reason == "interrupted"
    assert run.messages[-1]["role"] == "user"  # nothing partial was appended


def test_ctrl_c_while_a_command_runs_ends_the_task():
    run, _, _ = go(reply("sleep 99"), sandbox=FakeSandbox(error=KeyboardInterrupt()))
    assert run.stop_reason == "interrupted"


def test_usage_counts_cached_input():
    run, _, _ = go(reply("ls", input_tokens=100, output_tokens=7), reply(text="Done."))
    assert run.usage == {"input_tokens": 200, "output_tokens": 17}


def test_each_claude_call_is_recorded_as_a_step(monkeypatch):
    first = reply("ls", input_tokens=20, output_tokens=7)
    first.usage.cache_read_input_tokens = 300
    first.usage.cache_creation_input_tokens = 4000
    # Around: the whole run, and in it a call, its command, and a second call.
    ticks = iter([0.0, 10.0, 12.5, 20.0, 20.25, 100.0, 101.0, 110.0])
    monkeypatch.setattr(
        "coding_agent.agent.time", SimpleNamespace(monotonic=lambda: next(ticks)), raising=False
    )
    run, _, _ = go(first, reply(text="Done."))
    assert run.steps[0] == {
        "model": "claude-opus-5-5",  # the one that answered, which a fallback can change
        "seconds": 2.5,
        "tokens": {"fresh": 20, "cache_read": 300, "cache_write": 4000, "output": 7},
        "context_tokens": 4320,  # all the input, cached or not
        "cost_usd": 0.02028,
        "stop_reason": "tool_use",
        "tools": [
            {
                "id": run.messages[2]["content"][0]["tool_use_id"],  # links it to `messages`
                "name": "run_command",
                "seconds": 0.25,
                "status": "ok",
                "exit_code": 0,
                "result_chars": len("exit_code: 0\nok\n"),
                "cut": False,
            }
        ],
    }
    assert run.steps[1]["tools"] == []
    assert [s["stop_reason"] for s in run.steps] == ["tool_use", "end_turn"]
    assert run.steps[1]["seconds"] == 1.0
    assert run.seconds == 110.0


def test_a_step_counts_missing_cache_figures_as_zero():
    only = reply(text="Done.")
    only.usage.cache_read_input_tokens = None
    only.usage.cache_creation_input_tokens = None
    run, _, _ = go(only)
    assert run.steps[0]["tokens"] == {"fresh": 100, "cache_read": 0, "cache_write": 0, "output": 10}


@pytest.mark.parametrize(
    "failure",
    [
        KeyboardInterrupt(),
        anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com")),
    ],
)
def test_steps_before_a_failed_call_are_kept(failure):
    run, _, _ = go(reply("ls"), failure)
    assert len(run.steps) == 1  # the call that got no reply has nothing to record


def test_a_step_is_kept_when_its_command_is_interrupted():
    run, _, _ = go(reply("sleep 99"), sandbox=FakeSandbox(error=KeyboardInterrupt()))
    assert run.stop_reason == "interrupted"
    [tool] = run.steps[0]["tools"]
    assert (tool["status"], tool["exit_code"]) == ("interrupted", None)


def test_steps_are_kept_when_the_harness_crashes():
    run = Run.for_task("fix the bug")
    with pytest.raises(ZeroDivisionError):
        run_task(run, FakeModel(reply("ls"), ZeroDivisionError()), FakeSandbox(), out=quiet)
    assert len(run.steps) == 1
    assert run.seconds is not None


def test_a_failing_command_is_ok_but_a_timeout_and_a_bad_call_are_errors():
    def tools_of(call, result=None):
        run, _, _ = go(reply(call), reply(text="Done."), sandbox=FakeSandbox(result))
        return [(t["name"], t["status"], t["exit_code"]) for t in run.steps[0]["tools"]]

    # L7: a failing test run is information, not a tool failure; the exit code shows it.
    assert tools_of("pytest", CommandResult(1, "1 failed")) == [("run_command", "ok", 1)]
    assert tools_of("sleep 9", CommandResult(124, "", True)) == [("run_command", "error", 124)]
    assert tools_of(("made_up", {})) == [("made_up", "error", None)]


def test_a_step_says_which_of_its_tool_results_were_cut():
    run, _, _ = go(
        reply("yes"), reply(text="Done."), sandbox=FakeSandbox(CommandResult(0, "y", cut=True))
    )
    assert run.steps[0]["tools"][0]["cut"] is True


def test_tool_calls_that_never_ran_are_not_recorded():
    run, _, _ = go(reply("rm -rf half_written", stop_reason="max_tokens"))
    assert run.steps[0]["tools"] == []


def test_steps_are_never_sent_to_claude():
    _, model, _ = go(reply("ls"), reply(text="Done."))
    for messages in model.seen:
        assert all(set(message) == {"role", "content"} for message in messages)
    [result] = model.seen[1][2]["content"]
    assert set(result) == {"type", "tool_use_id", "content", "is_error"}


def test_prints_commands_and_text():
    printed = []
    run_task(
        Run.for_task("t"),
        FakeModel(reply("ls", text="Looking."), reply(text="Done.")),
        FakeSandbox(CommandResult(0, "a\nb\n")),
        out=printed.append,
    )
    assert printed == ["Looking.", "$ ls", "a\nb", "Done."]


@pytest.mark.parametrize(
    "name, tool_input, line",
    [
        ("read_file", {"path": "a.py"}, "read_file a.py"),
        ("read_file", {"path": "a.py", "start_line": 10, "end_line": 40}, "read_file a.py:10-40"),
        ("read_file", {"path": "a.py", "start_line": 10}, "read_file a.py:10-"),
        ("read_file", {"path": "a.py", "end_line": 40}, "read_file a.py:1-40"),
        ("write_file", {"path": "a.py", "content": "secret\n"}, "write_file a.py"),
        ("edit_file", {"path": "a.py", "old_string": "x", "new_string": "y"}, "edit_file a.py"),
        # Untrusted and not validated yet: still one visible line, never a crash.
        ("edit_file", {"path": "a\n$ ls\x1b[2K"}, "edit_file a\\n$ ls\\x1b[2K"),
        ("read_file", {}, "read_file"),
        ("read_file", {"path": 5, "start_line": "x"}, "read_file 5:x-"),
        ("read_file", ["a.py"], "read_file"),
        ("made_up", {"path": "a.py"}, "made_up a.py"),
    ],
)
def test_each_file_tool_call_prints_one_line(name, tool_input, line):
    printed = []
    call = reply((name, {}))
    [block] = call.content
    assert block.type == "tool_use"
    block.input = tool_input  # set after, so shapes the SDK wouldn't build get through
    sandbox = FakeSandbox(files={"a.py": b"x = 1\n"})
    run = run_task(
        Run.for_task("t"),
        FakeModel(call, reply(text="Done."), tool_set="all"),
        sandbox,
        out=printed.append,
    )
    assert printed[0] == line
    assert run.stop_reason == "done"


# --- the model wrapper -------------------------------------------------------


def test_a_file_tool_call_runs_when_the_set_has_it():
    sb = FakeSandbox(files={"a.py": b"x = 1\n"})
    run, _, _ = go(
        reply(("read_file", {"path": "a.py"})), reply(text="ok"), sandbox=sb, tool_set="all"
    )
    [result] = run.messages[2]["content"]
    assert not result["is_error"] and "x = 1" in result["content"]


def test_a_tool_outside_the_runs_set_is_an_error_result_and_the_run_goes_on():
    sb = FakeSandbox(files={"a.py": b"x = 1\n"})
    run, _, _ = go(reply(("read_file", {"path": "a.py"})), reply(text="ok"), sandbox=sb)
    [result] = run.messages[2]["content"]
    assert result["is_error"] and result["content"] == "Unknown tool: read_file"
    assert sb.reads == [] and run.stop_reason == "done"


def test_the_model_sends_the_tools_of_its_set():
    client = FakeClient(reply("ls"), reply("ls"))
    Model(tool_set="bash", client=client).query([{"role": "user", "content": "a"}])
    Model(client=client).query([{"role": "user", "content": "a"}])
    bash, everything = client.requests
    assert bash["tools"] == definitions("bash") == [TOOL_BASH_ONLY]
    assert everything["tools"] == definitions("all")  # the default


def test_the_model_and_the_trajectory_say_the_default_timeout_of_the_settings(tmp_path):
    settings = Settings(timeout=120)
    client = FakeClient(reply("ls"))
    Model(client=client, settings=settings).query([{"role": "user", "content": "a"}])
    path = write_trajectory(tmp_path, "t", None, "no changes", settings=settings)
    expected = definitions("all", timeout=120)
    assert client.requests[0]["tools"] == json.loads(path.read_text())["tools"] == expected


def test_the_model_sends_the_system_prompt_of_its_set():
    client = FakeClient(reply("ls"), reply("ls"))
    Model(tool_set="bash", client=client).query([{"role": "user", "content": "a"}])
    Model(tool_set="all", client=client).query([{"role": "user", "content": "a"}])
    bash, everything = client.requests
    assert bash["system"] == SYSTEM_PROMPTS["bash"]
    assert everything["system"] == SYSTEM_PROMPTS["all"]


def test_every_request_has_the_same_system_and_tools():
    client = FakeClient(reply("ls"), reply(text="Done."))
    model = Model(client=client)
    model.query([{"role": "user", "content": "a"}])
    model.query([{"role": "user", "content": "b"}])
    first, second = client.requests
    assert first["system"] == second["system"] == SYSTEM_PROMPTS["all"]
    assert first["tools"] == second["tools"] == definitions("all")


def test_default_model_is_haiku_without_a_fallback():
    client = FakeClient(reply(text="Done."))
    Model(client=client).query([{"role": "user", "content": "a"}])
    request = client.requests[0]
    assert request["model"] == "claude-haiku-5-5"
    assert request["output_config"] == {"effort": "medium"}
    assert request["cache_control"] == {"type": "ephemeral"}
    assert "fallbacks" not in request and "betas" not in request  # Haiku 5.5 has none
    assert "temperature" not in request and "tool_choice" not in request


def test_opus_can_be_passed_in_and_gets_the_fallback():
    client = FakeClient(reply(text="Done."))
    Model("claude-opus-5-5", client=client).query([{"role": "user", "content": "a"}])
    request = client.requests[0]
    assert request["model"] == "claude-opus-5-5"
    assert request["fallbacks"] == "default"
    assert request["betas"] == [FALLBACK_BETA]


def test_only_known_models_get_the_fallback():
    assert "claude-haiku-5-5" not in FALLBACK_MODELS
    assert "claude-opus-5-5" in FALLBACK_MODELS


def test_query_returns_the_final_message():
    message = reply(text="Done.")
    assert Model(client=FakeClient(message)).query([]) is message


# --- the recorded reply (not live: runs every time once recorded) ------------


def test_recorded_reply_still_loads():
    """Our fake replies are BetaMessages; this checks a real one still parses
    the same way with the installed SDK."""
    if not FIXTURE.exists():
        pytest.skip("no recorded reply yet: run `uv run pytest --live` once, then commit it")
    text = FIXTURE.read_text()
    assert "sk-ant-" not in text
    message = BetaMessage.model_validate_json(text)
    assert message.role == "assistant"
    assert message.content


# --- run by hand -------------------------------------------------------------

if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["--list"]:
        sys.exit(pytest.main([__file__, "--collect-only", "-q"]))
    selection = ["-k", " or ".join(args)] if args else []
    # Running as a script imports the SDK (and anyio) before pytest starts; that
    # only means pytest can't rewrite anyio's asserts, so hide the warning.
    quiet_warning = ["-W", "ignore::pytest.PytestAssertRewriteWarning"]
    sys.exit(pytest.main([__file__, "-v", *quiet_warning, *selection]))
