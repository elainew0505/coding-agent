"""
rehearsal.py - run the whole eval with a fake model, for free (docs/decisions/0008-eval.md,
Task 11). It checks the eval, not the agent: everything else is real, the grader included.

  uv run python -m coding_agent.eval.rehearsal known-fixes [--dev] [--limit N] ...
  uv run python -m coding_agent.eval.rehearsal nothing     [--dev] [--limit N] ...

known-fixes writes each task's own fix, so every task should be resolved. nothing changes
nothing, so every task should be an empty patch. The other options are `coding-agent eval`'s.
"""

import json
import sys
from datetime import datetime
from unittest.mock import patch

from anthropic.types.beta import BetaMessage

from coding_agent.config import PRICES, TOOL_SET
from coding_agent.eval import runner
from coding_agent.eval.mode import ImageSetup

EXPECTED = {"known-fixes": "resolved", "nothing": "empty patch"}

USAGE = """Usage: python -m coding_agent.eval.rehearsal known-fixes|nothing [--bash-only] [--dev]
         [--limit N | --instances ID,...] [--run-id ID]"""


class FakeModel:
    """Used in place of model.Model. Its name has no price, so a normal run refuses it."""

    def __init__(self, kind, tasks, tool_set):
        self.name = f"fake-{kind}"
        self.tool_set = tool_set
        self.fixes = {}  # the first message of a task -> its fix
        if kind == "known-fixes":
            for task in tasks:
                message = ImageSetup(task["image"]).first_message(task["problem_statement"])
                self.fixes[message] = task["patch"]

    def query(self, messages):
        content, stop_reason = {"type": "text", "text": "Done."}, "end_turn"
        if self.fixes and len(messages) == 1:
            fix = self.fixes[messages[0]["content"]]
            command = f"git apply <<'END_OF_FIX'\n{fix}\nEND_OF_FIX"
            content = {
                "type": "tool_use",
                "id": "toolu_1",
                "name": "run_command",
                "input": {"command": command},
            }
            stop_reason = "tool_use"
        return BetaMessage.model_validate(
            {
                "id": "msg_fake",
                "type": "message",
                "role": "assistant",
                "model": self.name,
                "content": [content],
                "stop_reason": stop_reason,
                "stop_sequence": None,
                "usage": {"input_tokens": 0, "output_tokens": 0},
            }
        )


def main(args):
    """Returns the exit code: 0 if every task ended as expected."""
    options = runner.parse_args(args[1:])
    if not args or args[0] not in EXPECTED or options is None or "model" in options:
        print(USAGE, file=sys.stderr)
        return 2
    kind, args = args[0], args[1:]
    if "run_id" not in options:
        args += ["--run-id", f"fake-{kind}-{datetime.now():%Y%m%d-%H%M%S}"]
        options = runner.parse_args(args) or {}
    try:
        tasks = runner.load_tasks(runner.chosen_ids(options))
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    model = FakeModel(kind, tasks, options.get("tool_set", TOOL_SET))
    with patch.dict(PRICES, {model.name: (0, 0, 0, 0)}):  # only while this runs
        code = runner.main([*args, "--model", model.name], model)
    if code:
        return code
    results = json.loads((runner.RUNS / options["run_id"] / "results.json").read_text("utf-8"))
    wrong = [row for row in results["tasks"] if row["status"] != EXPECTED[kind]]
    for row in wrong:
        print(f"NOT AS EXPECTED: {row['instance_id']}: {row['status']} {row['reason']}".rstrip())
    print(f"{len(results['tasks']) - len(wrong)} of {len(results['tasks'])} {EXPECTED[kind]}")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
