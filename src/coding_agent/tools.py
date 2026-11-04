"""
tools.py - the tools the model can call: run_command (SPEC.md § The run_command
tool) and read_file (§ File tools).

The model sends JSON; we validate it, act in the sandbox, and hand back text for
the tool_result block.
"""

import shlex
from dataclasses import dataclass

from anthropic.types.beta import BetaToolParam
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from coding_agent.config import (
    DEFAULT_TIMEOUT,
    FILE_BINARY_SNIFF,
    FILE_LINE_CHARS,
    FILE_MAX_BYTES,
    FILE_OUTPUT_CHARS,
    MAX_TIMEOUT,
)
from coding_agent.prompts import READ_FILE_DESCRIPTION, TOOL_DESCRIPTION
from coding_agent.sandbox import SandboxError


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
    "description": TOOL_DESCRIPTION,
    "input_schema": INPUT_SCHEMA,
}


@dataclass
class ToolResult:
    content: str
    is_error: bool = False


def _invalid_input(error):
    """A short is_error result for input that failed validation (no docs links)."""
    problems = "; ".join(
        f"{'.'.join(str(part) for part in err['loc']) or 'input'}: {err['msg']}"
        for err in error.errors(include_url=False)
    )
    return ToolResult(f"Invalid input: {problems}", is_error=True)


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
        return _invalid_input(e)

    try:
        result = sandbox.run(args.command, args.timeout)
    except SandboxError as e:
        return ToolResult(f"Sandbox error: {e}", is_error=True)

    return ToolResult(str(result), is_error=result.timed_out)


# --- read_file (SPEC.md T3) -----------------------------------------------------


class ReadFileInput(BaseModel):
    """What the model may send to read_file. Checked before anything is read."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1)
    start_line: int | None = Field(default=None, ge=1)
    end_line: int | None = Field(default=None, ge=1)

    @field_validator("path")
    @classmethod
    def no_nul(cls, value):
        if "\x00" in value:
            raise ValueError("path must not contain a NUL byte")
        return value

    @model_validator(mode="after")
    def in_order(self):
        if self.start_line and self.end_line and self.start_line > self.end_line:
            raise ValueError("start_line must not be after end_line")
        return self


# Written out by hand, like INPUT_SCHEMA; test_file_tools.py checks it agrees with the model.
READ_FILE_SCHEMA = {
    "type": "object",
    "properties": {
        "path": {
            "type": "string",
            "minLength": 1,
            "description": "The file to read: relative to the working folder, or absolute.",
        },
        "start_line": {
            "type": "integer",
            "minimum": 1,
            "description": "First line to show (1-based). Default: the first line.",
        },
        "end_line": {
            "type": "integer",
            "minimum": 1,
            "description": "Last line to show (inclusive). Default: as many as fit.",
        },
    },
    "required": ["path"],
    "additionalProperties": False,
}

READ_FILE_TOOL: BetaToolParam = {
    "name": "read_file",
    "description": READ_FILE_DESCRIPTION,
    "input_schema": READ_FILE_SCHEMA,
}


def read_file(tool_input, sandbox):
    """Show a file's lines with their numbers; every failure is an is_error result (T6)."""
    try:
        args = ReadFileInput.model_validate(tool_input)
    except ValidationError as e:
        return _invalid_input(e)

    try:
        data, cut = sandbox.read_bytes(args.path, FILE_MAX_BYTES)
    except SandboxError as e:
        return ToolResult(f"Cannot read {args.path}: {e}", is_error=True)

    if b"\x00" in data[:FILE_BINARY_SNIFF]:
        return ToolResult(
            f"{args.path} looks like a binary file, and read_file only reads text. "
            "Use run_command to inspect it.",
            is_error=True,
        )

    lines = data.decode("utf-8", errors="replace").split("\n")
    if lines[-1] == "":
        lines.pop()  # the file ends with a newline, or is empty
    elif cut and len(lines) > 1:
        lines.pop()  # the cut fell in the middle of this line
    if not lines and not cut:
        return ToolResult("(empty file)")

    total = len(lines)
    start = args.start_line or 1
    quoted = shlex.quote(args.path)
    if start > total:
        if cut:
            return ToolResult(
                f"start_line {start} is past the {FILE_MAX_BYTES:,} bytes that can be read "
                f"(lines 1-{total}). For later lines use run_command, "
                f"e.g. sed -n '{start},{start + 99}p' {quoted}",
                is_error=True,
            )
        return ToolResult(
            f"start_line {start} is past the end: {args.path} has {total} lines.", is_error=True
        )
    end = min(args.end_line or total, total)

    rows, size, n = [], 0, start
    while n <= end:
        line = lines[n - 1]
        if len(line) > FILE_LINE_CHARS:
            line = line[:FILE_LINE_CHARS] + f" [line cut: {len(line)} chars]"
        row = f"{n:>6}\t{line}"
        if rows and size + len(row) + 1 > FILE_OUTPUT_CHARS:
            break  # always show at least one line, so the next start_line moves on
        rows.append(row)
        size += len(row) + 1
        n += 1
    last = n - 1

    if last < total:  # stopped by the range or the output cap
        of_total = "" if cut else f" of {total}"  # a cut file's real total is unknown
        footer = f"[lines {start}-{last}{of_total}; continue with start_line={last + 1}]"
    elif cut:
        footer = (
            f"[lines {start}-{last}; only the first {FILE_MAX_BYTES:,} bytes of this file can "
            f"be read. For later lines use run_command, e.g. sed -n '{last + 1},{last + 100}p' "
            f"{quoted}]"
        )
    else:
        footer = f"[lines {start}-{last} of {total}]"
    return ToolResult("\n".join(rows) + "\n" + footer)
