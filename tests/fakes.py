"""Stand-ins for the real boundaries, so unit tests need no Docker and no API, and
other helpers that tests in several files share."""

import itertools

from anthropic.types.beta import BetaMessage

from coding_agent.sandbox import CommandResult, Diff, SandboxError

_ids = itertools.count(1)


def reply(*commands, text="", stop_reason=None, input_tokens=100, output_tokens=10):
    """A real BetaMessage, as Model.query would return it.

    reply("ls", "pytest")                -> two run_command calls (stop_reason tool_use)
    reply(text="Done.")                  -> a final answer (end_turn)
    reply("ls", stop_reason="max_tokens") -> a cut-off reply holding a tool call
    reply(("read_file", {"path": "a"}))  -> a call to another tool, as (name, input)
    Built with model_validate, so pydantic rejects shapes the SDK wouldn't produce.
    """
    content = [{"type": "text", "text": text}] if text else []
    content += [
        {
            "type": "tool_use",
            "id": f"toolu_{next(_ids)}",
            "name": command[0] if isinstance(command, tuple) else "run_command",
            "input": command[1] if isinstance(command, tuple) else {"command": command},
        }
        for command in commands
    ]
    return BetaMessage.model_validate(
        {
            "id": f"msg_{next(_ids)}",
            "type": "message",
            "role": "assistant",
            "model": "claude-opus-5-5",
            "content": content,
            "stop_reason": stop_reason or ("tool_use" if commands else "end_turn"),
            "stop_sequence": None,
            "usage": {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0,
            },
        }
    )


class FakeModel:
    """Returns scripted replies in order (or raises one, if it's an exception).
    Records the history it was given on each call."""

    name = "fake"

    def __init__(self, *replies, tool_set="bash"):
        self.replies = list(replies)
        self.tool_set = tool_set  # the loop builds its registry from this, as with Model
        self.seen = []

    def query(self, messages):
        self.seen.append(list(messages))
        next_reply = self.replies.pop(0)
        if isinstance(next_reply, BaseException):
            raise next_reply
        return next_reply


class FakeClient:
    """Mimics client.beta.messages.stream(...) for testing Model itself.
    Records the keyword arguments of every request."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []
        self.beta = self
        self.messages = self

    def stream(self, **kwargs):
        self.requests.append(kwargs)
        return _FakeStream(self.replies.pop(0))


class _FakeStream:
    def __init__(self, message):
        self.message = message

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_final_message(self):
        return self.message


class FakeSandbox:
    """Records each command and returns a preset result (or raises).

    `files` maps path -> bytes for the file tools; `read_bytes` follows the real
    Sandbox's contract: (data cut to `limit`, whether the file was longer), and
    `write_bytes` stores what it is given.
    """

    def __init__(self, result=None, error=None, files=None, write_error=None):
        self.result = result or CommandResult(0, "")
        self.error = error
        self.write_error = write_error  # fails writes only, so a read-then-write tool can be tested
        self.files = files or {}
        self.commands = []
        self.reads = []
        self.writes = []

    def run(self, command, timeout):
        self.commands.append((command, timeout))
        if self.error:
            raise self.error
        return self.result

    def write_bytes(self, path, data):
        self.writes.append((path, data))
        failure = self.error or self.write_error
        if failure:
            raise failure
        self.files[path] = data

    def read_bytes(self, path, limit):
        self.reads.append((path, limit))
        if self.error:
            raise self.error
        if path not in self.files:
            raise SandboxError(f"head: cannot open '{path}' for reading: No such file or directory")
        data = self.files[path]
        return data[:limit], len(data) > limit


class EvalSandbox(FakeSandbox):
    """Enough of a sandbox for a whole run: the agent's only change is one line."""

    def __init__(self, image, settings):
        super().__init__()
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True

    def exec(self, *argv):
        pass

    def baseline(self, tracked_only):
        pass

    def diff(self):
        return Diff(b"+fixed\n", "")


# The one source file of the `repo` fixture (conftest.py), with its bug and without.
FIXED = "def add(a, b):\n    return a + b\n"
BROKEN = "def add(a, b):\n    return a - b\n"


def answering(*answers):
    """An `ask` that gives `answers` in order, raising any that are exceptions."""
    remaining = list(answers)

    def ask(_prompt):
        answer = remaining.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    return ask
