"""
tools.py - the tools the model can call: run_command (SPEC.md § The run_command
tool) and the file tools read_file, write_file and edit_file (§ File tools).

The model sends JSON; we validate it, act in the sandbox, and hand back text for
the tool_result block.

Try the tools by hand, with no model and a real container (needs Docker):
  uv run python -m coding_agent.tools [image]
(the image defaults to config.IMAGE, coding-agent:toy)
"""

import json
import shlex
import sys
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
    EDIT_CONTEXT_LINES,
    EDIT_MATCHES_LISTED,
    FILE_BINARY_SNIFF,
    FILE_LINE_CHARS,
    FILE_MAX_BYTES,
    FILE_MAX_WRITE_BYTES,
    FILE_OUTPUT_CHARS,
    IMAGE,
    MAX_TIMEOUT,
)
from coding_agent.prompts import (
    EDIT_FILE_DESCRIPTION,
    READ_FILE_DESCRIPTION,
    RUN_COMMAND_DESCRIPTIONS,
    WRITE_FILE_DESCRIPTION,
)
from coding_agent.sandbox import Sandbox, SandboxError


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


class _PathInput(BaseModel):
    """What every file tool takes: a path (a NUL byte can never be part of one)."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1)

    @field_validator("path")
    @classmethod
    def no_nul(cls, value):
        if "\x00" in value:
            raise ValueError("path must not contain a NUL byte")
        return value


class ReadFileInput(_PathInput):
    """What the model may send to read_file. Checked before anything is read."""

    start_line: int | None = Field(default=None, ge=1)
    end_line: int | None = Field(default=None, ge=1)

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


def _numbered_rows(lines, first, last, budget=FILE_OUTPUT_CHARS):
    """Lines `first`..`last` (1-based) numbered like `cat -n`, stopping at `budget` characters.

    Returns (rows, last_shown). At least one row is shown, so a caller that
    continues from last_shown + 1 always moves on.
    """
    rows, size, n = [], 0, first
    while n <= last:
        line = lines[n - 1]
        if len(line) > FILE_LINE_CHARS:
            line = line[:FILE_LINE_CHARS] + f" [line cut: {len(line)} chars]"
        row = f"{n:>6}\t{line}"
        if rows and size + len(row) + 1 > budget:
            break
        rows.append(row)
        size += len(row) + 1
        n += 1
    return rows, n - 1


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

    rows, last = _numbered_rows(lines, start, end)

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


# --- write_file (SPEC.md T4) ----------------------------------------------------


class WriteFileInput(_PathInput):
    """What the model may send to write_file. Checked before anything is written."""

    content: str


WRITE_FILE_SCHEMA = {
    "type": "object",
    "properties": {
        "path": {
            "type": "string",
            "minLength": 1,
            "description": "The file to write: relative to the working folder, or absolute.",
        },
        "content": {
            "type": "string",
            "description": "The complete new content of the file.",
        },
    },
    "required": ["path", "content"],
    "additionalProperties": False,
}

WRITE_FILE_TOOL: BetaToolParam = {
    "name": "write_file",
    "description": WRITE_FILE_DESCRIPTION,
    "input_schema": WRITE_FILE_SCHEMA,
}


def write_file(tool_input, sandbox):
    """Write a whole file and say how many lines went in; failures are is_error results."""
    try:
        args = WriteFileInput.model_validate(tool_input)
    except ValidationError as e:
        return _invalid_input(e)

    try:
        data = args.content.encode("utf-8")
    except UnicodeEncodeError:  # e.g. half of a surrogate pair, which JSON allows
        return ToolResult(
            "content can't be encoded as UTF-8, so it was not written.", is_error=True
        )
    if len(data) > FILE_MAX_WRITE_BYTES:
        return ToolResult(
            f"content is {len(data):,} bytes, and write_file takes at most "
            f"{FILE_MAX_WRITE_BYTES:,} bytes. Nothing was written. Split the content across "
            "several files, or build the file up with run_command.",
            is_error=True,
        )

    try:
        sandbox.write_bytes(args.path, data)
    except SandboxError as e:
        return ToolResult(f"Cannot write {args.path}: {e}", is_error=True)

    text = args.content
    count = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
    return ToolResult(f"Wrote {count} line{'' if count == 1 else 's'} to {args.path}")


# --- edit_file (SPEC.md T5) ----------------------------------------------------


class EditFileInput(_PathInput):
    """What the model may send to edit_file. Checked before anything is read."""

    old_string: str = Field(min_length=1)  # an empty one would match everywhere
    new_string: str
    replace_all: bool = False


EDIT_FILE_SCHEMA = {
    "type": "object",
    "properties": {
        "path": {
            "type": "string",
            "minLength": 1,
            "description": "The file to edit: relative to the working folder, or absolute.",
        },
        "old_string": {
            "type": "string",
            "minLength": 1,
            "description": "The exact text to replace, including whitespace. It must appear once, unless replace_all is true.",
        },
        "new_string": {
            "type": "string",
            "description": "The text to put in its place.",
        },
        "replace_all": {
            "type": "boolean",
            "description": "Replace every match instead of requiring exactly one. Default: false.",
        },
    },
    "required": ["path", "old_string", "new_string"],
    "additionalProperties": False,
}

EDIT_FILE_TOOL: BetaToolParam = {
    "name": "edit_file",
    "description": EDIT_FILE_DESCRIPTION,
    "input_schema": EDIT_FILE_SCHEMA,
}

_USE_RUN_COMMAND = "Use run_command instead (`sed -i`, or a short Python script)."


def _first_match_lines(text, old, limit):
    """The line number where each of the first `limit` matches of `old` starts."""
    found, i = [], text.find(old)
    while i != -1 and len(found) < limit:  # not all of them: a huge file could have millions
        found.append(text.count("\n", 0, i) + 1)
        i = text.find(old, i + len(old))
    return found


def _edit_spans(text, old, new):
    """For each match of `old`, the lines (start, end) its replacement fills in the new file."""
    shift = new.count("\n") - old.count("\n")  # lines every earlier replacement added
    extra = new.count("\n") - (1 if new.endswith("\n") else 0)
    line, pos, k = 1, 0, 0
    i = text.find(old)
    while i != -1:
        line += text.count("\n", pos, i)
        pos = i
        start = line + k * shift
        yield start, start + extra
        k += 1
        i = text.find(old, i + len(old))


def _show_edits(lines, spans, count):
    """The replace_all result: windows around the edits, until the output cap.

    Returns the text after the header: the windows, then a footer that lists the
    lines of any edits not shown.
    """
    windows, starts, total = [], [], 0  # windows are [first, last], merged when they touch
    for start, end in spans:
        starts.append(start)
        first = max(1, start - EDIT_CONTEXT_LINES)
        last = min(len(lines), max(start, end) + EDIT_CONTEXT_LINES)
        if windows and first <= windows[-1][1] + 1:
            total += max(0, last - windows[-1][1])
            windows[-1][1] = max(windows[-1][1], last)
        else:
            windows.append([first, last])
            total += last - first + 1
        if total >= FILE_OUTPUT_CHARS:  # more rows than the cap holds: enough collected
            break

    out, budget, shown_to = [], FILE_OUTPUT_CHARS, 0
    for first, last in windows:
        if budget <= 0:
            break
        gap = ["       ..."] if out else []  # marks the lines left out between two windows
        rows, shown_to = _numbered_rows(lines, first, last, budget - sum(map(len, gap)) - len(gap))
        out += gap + rows
        budget -= sum(len(row) + 1 for row in gap + rows)
        if shown_to < last:
            break
    if shown_to >= windows[-1][1] and len(starts) == count:
        return "\n".join(out) + f"\n[the file now has {len(lines)} lines]"

    rest = [n for n in starts if n > shown_to]
    not_shown = len(rest) + (count - len(starts))
    for start, _ in spans:  # the generator carries on from where the loop above stopped
        if len(rest) >= EDIT_MATCHES_LISTED:
            break
        rest.append(start)
    rest = rest[:EDIT_MATCHES_LISTED]
    more = f" and {not_shown - len(rest)} more" if not_shown > len(rest) else ""
    return "\n".join(out) + (
        f"\n[stopped at the output cap after line {shown_to}; more edits at lines "
        f"{', '.join(map(str, rest))}{more}; read_file with start_line={shown_to + 1} for the rest]"
    )


def edit_file(tool_input, sandbox):
    """Replace one exact, unique piece of text and show where it landed (T5)."""
    try:
        args = EditFileInput.model_validate(tool_input)
    except ValidationError as e:
        return _invalid_input(e)
    old, new = args.old_string, args.new_string
    if old == new:
        return ToolResult(
            "old_string and new_string are the same, so the edit would change nothing.",
            is_error=True,
        )

    try:
        data, cut = sandbox.read_bytes(args.path, FILE_MAX_BYTES)
    except SandboxError as e:
        return ToolResult(f"Cannot edit {args.path}: {e}", is_error=True)
    if cut:
        return ToolResult(
            f"{args.path} is longer than {FILE_MAX_BYTES:,} bytes, so edit_file can't edit it "
            f"safely. {_USE_RUN_COMMAND}",
            is_error=True,
        )
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return ToolResult(
            f"{args.path} isn't valid UTF-8, so edit_file can't edit it safely. {_USE_RUN_COMMAND}",
            is_error=True,
        )

    count = text.count(old)
    if count == 0:
        crlf = (
            " The file uses CRLF line endings: put \\r\\n in old_string and new_string, "
            "or use write_file."
            if "\r\n" in text
            else ""
        )
        return ToolResult(
            f"old_string was not found in {args.path}.{crlf} Check its whitespace and "
            "indentation, or read_file the area again: the file may differ from what you expect.",
            is_error=True,
        )
    if count > 1 and not args.replace_all:
        lines = _first_match_lines(text, old, EDIT_MATCHES_LISTED)
        more = f" and {count - len(lines)} more" if count > len(lines) else ""
        return ToolResult(
            f"old_string appears {count} times in {args.path}, at lines "
            f"{', '.join(map(str, lines))}{more}. Add surrounding lines to old_string to "
            "make it unique, or set replace_all to change every one.",
            is_error=True,
        )

    try:
        new_size = len(data) + count * (len(new.encode("utf-8")) - len(old.encode("utf-8")))
    except UnicodeEncodeError:  # e.g. half of a surrogate pair, which JSON allows
        return ToolResult(
            "new_string can't be encoded as UTF-8, so nothing was changed.", is_error=True
        )
    if new_size > FILE_MAX_WRITE_BYTES:  # worked out first: building a huge result is the risk
        return ToolResult(
            f"The edited file would be {new_size:,} bytes, over the {FILE_MAX_WRITE_BYTES:,} "
            f"bytes edit_file can write. Nothing was changed. {_USE_RUN_COMMAND}",
            is_error=True,
        )
    new_text = text.replace(old, new)
    new_data = new_text.encode("utf-8")
    try:
        sandbox.write_bytes(args.path, new_data)
    except SandboxError as e:
        return ToolResult(f"Cannot write {args.path}: {e}", is_error=True)

    # Show the edit with its neighbours, numbered as in the file now (T5). The edited lines
    # run from where the match started to the line holding the last character of new_string.
    lines = new_text.split("\n")
    if lines[-1] == "":
        lines.pop()
    if not lines:
        return ToolResult(f"Edited {args.path}: the file is now empty.")
    if count > 1:
        spans = _edit_spans(text, old, new)
        return ToolResult(
            f"Edited {args.path}: {count} places replaced.\n" + _show_edits(lines, spans, count)
        )
    start = text.count("\n", 0, text.index(old)) + 1
    edited_to = start + new.count("\n") - (1 if new.endswith("\n") else 0)
    first = max(1, start - EDIT_CONTEXT_LINES)
    last = min(len(lines), max(start, edited_to) + EDIT_CONTEXT_LINES)
    rows, shown = _numbered_rows(lines, first, last)
    footer = f"[lines {first}-{shown} of {len(lines)}]"
    if shown < last:
        footer = (
            f"[lines {first}-{shown} of {len(lines)}; the edit goes on: read_file with "
            f"start_line={shown + 1} for the rest]"
        )
    return ToolResult(f"Edited {args.path} (line {start}).\n" + "\n".join(rows) + "\n" + footer)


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


def definitions(tool_set):
    """What the API is told about a set's tools."""
    return [definition for definition, _ in TOOL_SETS[tool_set].values()]


class Tools:
    """The tools of one set, bound to a run's sandbox: the loop calls `call(name, input)`
    and needs to know neither the handlers nor the sandbox."""

    def __init__(self, sandbox, tool_set):
        self.sandbox = sandbox
        self.handlers = {name: handler for name, (_, handler) in TOOL_SETS[tool_set].items()}

    def call(self, name, tool_input):
        handler = self.handlers.get(name)
        if handler is None:  # a name the model made up, or a tool outside this run's set
            return ToolResult(f"Unknown tool: {name}", is_error=True)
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
