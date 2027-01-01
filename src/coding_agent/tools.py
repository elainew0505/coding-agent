"""
tools.py - run_command (SPEC.md § The run_command tool), and the tool sets the
model can be given (T1). The file tools are in file_tools.py.

The model sends JSON; we validate it, act in the sandbox, and hand back text for
the tool_result block.

Try the tools by hand, with no model and a real container (needs Docker):
  uv run python -m coding_agent.tools [image]
(the image defaults to config.IMAGE, coding-agent:toy)
"""

import copy
import json
import sys

from anthropic.types.beta import BetaToolParam
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
)

from coding_agent.config import (
    DEFAULT_TIMEOUT,
    IMAGE,
    MAX_TIMEOUT,
)
from coding_agent.file_tools import (
    EDIT_FILE_TOOL,
    READ_FILE_TOOL,
    WRITE_FILE_TOOL,
    edit_file,
    read_file,
    write_file,
)
from coding_agent.prompts import (
    RUN_COMMAND_DESCRIPTIONS,
)
from coding_agent.sandbox import Sandbox, SandboxError
from coding_agent.tool_result import ToolResult, invalid_input


class RunCommandInput(BaseModel):
    """What the model may send. Checked before anything runs."""

    model_config = ConfigDict(extra="forbid")

    command: str
    timeout: int = Field(default=DEFAULT_TIMEOUT, ge=1, le=MAX_TIMEOUT)

    @field_validator("command")
    @classmethod
    def not_blank(cls, value):
        if not value.strip():
            raise ValueError("command must not be empty")
        return value


# Written out by hand (not generated) so it is byte-identical on every request,
# which prompt caching needs. test_tools.py checks it agrees with RunCommandInput.
INPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "command": {
            "type": "string",
            "description": "The bash command to run, e.g. `python -m pytest -q`.",
        },
        "timeout": {
            "type": "integer",
            "minimum": 1,
            "maximum": MAX_TIMEOUT,
            "default": DEFAULT_TIMEOUT,
            "description": f"Seconds before the command is stopped (default {DEFAULT_TIMEOUT}).",
        },
    },
    "required": ["command"],
    "additionalProperties": False,
}

TOOL: BetaToolParam = {
    "name": "run_command",
    "description": RUN_COMMAND_DESCRIPTIONS["all"],
    "input_schema": INPUT_SCHEMA,
}
# The same tool for --bash-only: its description names no file tools (T1).
TOOL_BASH_ONLY: BetaToolParam = {**TOOL, "description": RUN_COMMAND_DESCRIPTIONS["bash"]}


def run_command(tool_input, sandbox):
    """Validate, run, and describe the outcome as a ToolResult.

    is_error is only for things that went wrong around the command: bad input,
    a timeout, a sandbox failure. A non-zero exit code is a normal result (L7):
    a failing test run is information for the model.
    Ctrl+C (KeyboardInterrupt) is not caught; the loop handles it (L8).
    """
    try:
        args = RunCommandInput.model_validate(tool_input)
    except ValidationError as e:
        return invalid_input(e)

    try:
        result = sandbox.run(args.command, args.timeout)
    except SandboxError as e:
        return ToolResult(f"Sandbox error: {e}", is_error=True)

    return ToolResult(
        str(result), is_error=result.timed_out, exit_code=result.exit_code, cut=result.cut
    )


# --- the registry (SPEC.md T1) --------------------------------------------------


# Each set maps a tool's name to (its definition for the API, its handler).
TOOL_SETS = {
    "bash": {"run_command": (TOOL_BASH_ONLY, run_command)},
    "all": {
        "run_command": (TOOL, run_command),
        "read_file": (READ_FILE_TOOL, read_file),
        "write_file": (WRITE_FILE_TOOL, write_file),
        "edit_file": (EDIT_FILE_TOOL, edit_file),
    },
}


def definitions(tool_set, timeout=DEFAULT_TIMEOUT):
    """What the API is told about a set's tools, with the run's default timeout."""
    found = [definition for definition, _ in TOOL_SETS[tool_set].values()]
    if timeout == DEFAULT_TIMEOUT:
        return found
    return [_with_timeout(d, timeout) if d["name"] == "run_command" else d for d in found]


def _with_timeout(tool, timeout):
    """A copy of run_command's definition that gives another default timeout."""
    tool = copy.deepcopy(tool)
    field = tool["input_schema"]["properties"]["timeout"]
    field["default"] = timeout
    field["description"] = field["description"].replace(str(DEFAULT_TIMEOUT), str(timeout))
    return tool


class Tools:
    """The tools of one set, bound to a run's sandbox: the loop calls `call(name, input)`
    and needs to know neither the handlers nor the sandbox."""

    def __init__(self, sandbox, tool_set, timeout=DEFAULT_TIMEOUT):
        self.sandbox = sandbox
        self.timeout = timeout  # for a run_command call that gives none
        self.handlers = {name: handler for name, (_, handler) in TOOL_SETS[tool_set].items()}

    def call(self, name, tool_input):
        handler = self.handlers.get(name)
        if handler is None:  # a name the model made up, or a tool outside this run's set
            return ToolResult(f"Unknown tool: {name}", is_error=True)
        if name == "run_command" and isinstance(tool_input, dict):
            tool_input = {"timeout": self.timeout, **tool_input}
        return handler(tool_input, self.sandbox)


# --- demo: the tools by hand, with you playing the model -----------------------


def demo(image):
    from coding_agent.agent import visible  # here, not at the top: agent.py imports this module

    with Sandbox(image) as sb:
        tools = Tools(sb, "all")

        def call(name, tool_input):
            print(f"\n> {name} {visible(json.dumps(tool_input))}")
            out = tools.call(name, tool_input)
            print(visible(("ERROR: " if out.is_error else "") + out.content))

        print(f"Container {sb.name}; paths are relative to its working folder.")
        hello = "def hi():\n    return 'hi'\n\nprint(hi())\n"
        call("write_file", {"path": "demo/hello.py", "content": hello})
        call("read_file", {"path": "demo/hello.py"})
        call("read_file", {"path": "demo/hello.py", "start_line": 3, "end_line": 4})
        call("edit_file", {"path": "demo/hello.py", "old_string": "'hi'", "new_string": "'hello'"})
        call("run_command", {"command": "ls demo && python demo/hello.py"})
        print("\n--- things that go wrong are results, not crashes ---")
        call(
            "edit_file", {"path": "demo/hello.py", "old_string": "return 'bye'", "new_string": "x"}
        )
        call("edit_file", {"path": "demo/hello.py", "old_string": "hi", "new_string": "hey"})
        call(
            "edit_file",
            {"path": "demo/hello.py", "old_string": "hi", "new_string": "hey", "replace_all": True},
        )
        call("read_file", {"path": "demo/missing.py"})
        call("read_file", {"path": "demo/hello.py", "start_line": 99})
        call("write_file", {"path": "demo", "content": "x"})
        call("run_command", {"command": "printf 'a\\0b' > demo/blob"})
        call("read_file", {"path": "demo/blob"})
        print("\n--- shell text in a path or content is just text ---")
        call("write_file", {"path": 'x"; touch pwned; echo "y', "content": "$(touch pwned)\n"})
        call("run_command", {"command": "ls"})
    print(f"\nRemoved {sb.name}")


if __name__ == "__main__":
    try:
        demo(sys.argv[1] if len(sys.argv) > 1 else IMAGE)
    except SandboxError as e:
        sys.exit(f"Error: {e}")
