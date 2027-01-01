"""
test_tools.py - the run_command tool (SPEC.md § The run_command tool, L7).
Unit tests only: a fake sandbox, no Docker, no API.

Run them like any test:
  uv run pytest tests/test_tools.py -v

Or by hand:
  uv run python tests/test_tools.py             # every test, verbose
  uv run python tests/test_tools.py invalid     # only tests whose name matches
  uv run python tests/test_tools.py --list      # list the test names
"""

import sys
from typing import cast

import pytest

from coding_agent.config import DEFAULT_TIMEOUT, MAX_TIMEOUT
from coding_agent.prompts import SYSTEM_PROMPTS
from coding_agent.sandbox import CommandResult, SandboxError
from coding_agent.tools import (
    INPUT_SCHEMA,
    TOOL,
    TOOL_BASH_ONLY,
    RunCommandInput,
    Tools,
    definitions,
    run_command,
)

from fakes import FakeSandbox  # tests/fakes.py


def test_runs_the_command_with_the_default_timeout():
    sb = FakeSandbox(CommandResult(0, "hello\n"))
    out = run_command({"command": "echo hello"}, sb)
    assert sb.commands == [("echo hello", DEFAULT_TIMEOUT)]
    assert out.content == "exit_code: 0\nhello\n"
    assert not out.is_error


def test_nonzero_exit_is_a_normal_result():
    out = run_command({"command": "pytest"}, FakeSandbox(CommandResult(1, "1 failed")))
    assert out.content.startswith("exit_code: 1\n")
    assert not out.is_error


def test_timeout_is_an_error():
    timed_out = CommandResult(124, "\n[command timed out after 1s and was stopped]", True)
    out = run_command({"command": "sleep 99", "timeout": 1}, FakeSandbox(timed_out))
    assert out.is_error
    assert "timed out" in out.content


def test_sandbox_failure_is_an_error():
    out = run_command({"command": "ls"}, FakeSandbox(error=SandboxError("docker exec failed")))
    assert out.is_error
    assert "docker exec failed" in out.content


@pytest.mark.parametrize(
    "tool_input",
    [
        {},
        {"command": ""},
        {"command": "   "},
        {"command": "ls", "timeout": 0},
        {"command": "ls", "timeout": MAX_TIMEOUT + 1},
        {"command": "ls", "cwd": "/"},
    ],
)
def test_invalid_input_is_an_error_and_nothing_runs(tool_input):
    sb = FakeSandbox()
    out = run_command(tool_input, sb)
    assert out.is_error
    assert out.content.startswith("Invalid input: ")
    assert "errors.pydantic.dev" not in out.content  # short message, no docs links
    assert sb.commands == []


def test_ctrl_c_is_not_swallowed():
    with pytest.raises(KeyboardInterrupt):
        run_command({"command": "sleep 99"}, FakeSandbox(error=KeyboardInterrupt()))


def test_input_schema_agrees_with_the_model():
    generated = RunCommandInput.model_json_schema()
    assert INPUT_SCHEMA["required"] == generated["required"] == ["command"]
    assert INPUT_SCHEMA["properties"].keys() == generated["properties"].keys()
    timeout = generated["properties"]["timeout"]
    assert INPUT_SCHEMA["properties"]["timeout"]["minimum"] == timeout["minimum"]
    assert INPUT_SCHEMA["properties"]["timeout"]["maximum"] == timeout["maximum"]
    assert INPUT_SCHEMA["properties"]["timeout"]["default"] == timeout["default"]
    assert INPUT_SCHEMA["additionalProperties"] is generated["additionalProperties"] is False


@pytest.mark.parametrize("tool", [TOOL, TOOL_BASH_ONLY])
def test_tool_definition_shape(tool):
    assert tool["name"] == "run_command"
    assert tool["input_schema"] is INPUT_SCHEMA
    assert tool.get("description", "").strip()


# --- run by hand -------------------------------------------------------------


# --- the tool sets and the registry: tools.call(name, input), bound to the sandbox once ---


FILE_TOOLS = ("read_file", "write_file", "edit_file")


def texts(tool_set):
    """Everything the model is told about a set before the first message."""
    return [SYSTEM_PROMPTS[tool_set], *(d.get("description", "") for d in definitions(tool_set))]


def test_the_bash_set_is_run_command_alone():
    assert definitions("bash") == [TOOL_BASH_ONLY]


@pytest.mark.parametrize("tool_set", ["bash", "all"])
def test_no_prompt_or_description_names_a_folder_or_a_git_rule(tool_set):
    # Those facts differ by mode, so they are in the first message.
    for text in texts(tool_set):
        assert "/workspace" not in text and "/testbed" not in text
        assert "git init" not in text and "git repo" not in text


def test_the_bash_sets_texts_name_no_file_tools():
    for text in texts("bash"):
        assert not any(name in text for name in FILE_TOOLS)


def test_the_all_sets_prompt_and_run_command_point_to_the_file_tools():
    for text in (SYSTEM_PROMPTS["all"], TOOL.get("description", "")):
        assert all(name in text for name in FILE_TOOLS)


def test_the_all_set_adds_the_three_file_tools():
    assert [d["name"] for d in definitions("all")] == [
        "run_command",
        "read_file",
        "write_file",
        "edit_file",
    ]


def test_call_runs_the_named_tool_with_the_bound_sandbox():
    sb = FakeSandbox(CommandResult(0, "hi\n"))
    out = Tools(sb, "bash").call("run_command", {"command": "echo hi"})
    assert sb.commands == [("echo hi", DEFAULT_TIMEOUT)]
    assert out.content == "exit_code: 0\nhi\n"


def test_a_file_tool_runs_in_the_all_set():
    sb = FakeSandbox(files={"a": b"x\n"})
    out = Tools(sb, "all").call("read_file", {"path": "a"})
    assert not out.is_error and "x" in out.content


def test_another_default_timeout_is_used_and_is_what_the_model_is_told():
    sb = FakeSandbox()
    tools = Tools(sb, "all", timeout=120)
    tools.call("run_command", {"command": "ls"})
    tools.call("run_command", {"command": "ls", "timeout": 5})  # the model's own choice wins
    assert sb.commands == [("ls", 120), ("ls", 5)]
    assert tools.call("run_command", "not an object").is_error

    told, *others = definitions("all", timeout=120)
    schema = cast(dict, told["input_schema"])["properties"]["timeout"]
    assert schema["default"] == 120 and "default 120" in schema["description"]
    assert others == definitions("all")[1:]
    assert definitions("all")[0] is TOOL  # the normal definition is untouched


def test_an_unknown_tool_is_an_error_result_not_a_crash():
    out = Tools(FakeSandbox(), "all").call("nope", {})
    assert out.is_error
    assert out.content == "Unknown tool: nope"


def test_a_tool_outside_the_set_is_unknown_and_touches_nothing():
    sb = FakeSandbox(files={"a": b"x\n"})
    out = Tools(sb, "bash").call("read_file", {"path": "a"})
    assert out.is_error and out.content == "Unknown tool: read_file"
    assert sb.reads == []


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["--list"]:
        sys.exit(pytest.main([__file__, "--collect-only", "-q"]))
    selection = ["-k", " or ".join(args)] if args else []
    sys.exit(pytest.main([__file__, "-v", *selection]))
