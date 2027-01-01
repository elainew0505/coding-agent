"""
agent.py - the agent loop, the review, and the trajectory.

  run_task          the loop (SPEC.md § Agent loop, L2-L9). One task per run: send
                    the history to the model, run the tool calls it asks for,
                    append the results, repeat until it's done or a limit is hit.
  review            show the diff and apply or discard it (D2-D5)
  write_trajectory  save the whole run as JSON (§ Trajectory)
"""

import json
import time
from dataclasses import dataclass, field
from datetime import datetime

import anthropic

from coding_agent.config import MAX_CALLS, MODEL, NORMAL, TOOL_SET
from coding_agent.cost import call_cost, total_cost
from coding_agent.prompts import SYSTEM_PROMPTS, first_message
from coding_agent.sandbox import apply_patch
from coding_agent.tools import Tools, definitions
from coding_agent.tracing import OFF

PREVIEW_LINES = 5  # lines of each command's output shown to the user (§ Output)

# Control characters (except newline and tab) and bidi overrides, shown as
# escapes. Printed raw, they can move the cursor, erase lines or reorder text,
# so a file the model wrote could hide part of the diff you're approving.
_C0_C1 = [*range(0x09), *range(0x0B, 0x20), *range(0x7F, 0xA0)]
_BIDI = [*range(0x202A, 0x202F), *range(0x2066, 0x206A)]
_HIDDEN = {c: f"\\x{c:02x}" for c in _C0_C1} | {c: f"\\u{c:04x}" for c in _BIDI}


def visible(text):
    """`text` safe to print to a terminal: control characters become escapes."""
    return text.translate(_HIDDEN)


@dataclass
class Run:
    messages: list
    stop_reason: str = ""  # "done", "max_tokens", "refusal", "call_cap", "context_full", ...
    detail: str = ""  # a human-readable line about why it stopped, if not "done"
    calls: int = 0
    usage: dict = field(default_factory=lambda: {"input_tokens": 0, "output_tokens": 0})
    steps: list = field(default_factory=list)  # one per reply, from _step; never sent to Claude
    seconds: float = 0.0  # the loop's whole time; your review isn't counted

    @classmethod
    def for_task(cls, task, first_message=first_message):
        """`first_message` turns the task into the mode's first message (modes.py)."""
        return cls(messages=[{"role": "user", "content": first_message(task)}])


def input_tokens(usage):
    """Everything the model read this call. With caching on, input_tokens
    alone leaves out the cached part (L5)."""
    return (
        usage.input_tokens
        + (usage.cache_read_input_tokens or 0)
        + (usage.cache_creation_input_tokens or 0)
    )


def _step(reply, seconds):
    """What one call to Claude took, for the trajectory (§ Trajectory)."""
    usage = reply.usage
    return {
        "model": reply.model,  # the one that answered: a fallback can differ from the one asked
        "seconds": round(seconds, 3),
        "tokens": {
            "fresh": usage.input_tokens,
            "cache_read": usage.cache_read_input_tokens or 0,
            "cache_write": usage.cache_creation_input_tokens or 0,
            "output": usage.output_tokens,
        },
        "context_tokens": input_tokens(usage),
        "cost_usd": call_cost(reply),
        "stop_reason": reply.stop_reason,
        "tools": [],  # filled in by _run_tool as each call runs
    }


def run_task(run, model, sandbox, out=print, tracing=OFF, settings=NORMAL):
    """Work on the task in `run` (from Run.for_task) until the model stops or
    a limit is hit. Returns the same Run, which is updated as it goes, so the
    caller still has the history if something unexpected crashes.

    Never raises for API errors or Ctrl+C: both end the task, and the caller
    goes to review either way (D6).
    """
    started = time.monotonic()
    try:
        return _loop(run, model, sandbox, out, tracing, settings)
    finally:
        run.seconds = round(time.monotonic() - started, 3)


def _loop(run, model, sandbox, out, tracing, settings):
    tools = Tools(sandbox, model.tool_set, settings.timeout)  # bound to the sandbox once
    while run.calls < MAX_CALLS:  # L4
        started = time.monotonic()
        try:
            reply = model.query(run.messages)
        except KeyboardInterrupt:  # L8: a reply still streaming is dropped
            return _stop(run, "interrupted", "Stopped by Ctrl+C.")
        except anthropic.APIError as e:  # L6: after the SDK's own retries
            return _stop(run, "api_error", f"API error: {e}")

        run.steps.append(_step(reply, time.monotonic() - started))
        run.calls += 1
        run.usage["input_tokens"] += input_tokens(reply.usage)
        run.usage["output_tokens"] += reply.usage.output_tokens
        run.messages.append({"role": "assistant", "content": reply.content})  # L2: all of it

        for block in reply.content:
            if block.type == "text" and block.text.strip():
                out(visible(block.text))

        if reply.stop_reason == "end_turn":  # L3
            return _stop(run, "done")
        if reply.stop_reason != "tool_use":  # L3: max_tokens, refusal, ...; may be cut off
            return _stop(run, reply.stop_reason, f"Claude stopped early: {reply.stop_reason}.")

        try:
            results = [
                _run_tool(block, tools, out, run.steps[-1]["tools"], tracing)
                for block in reply.content
                if block.type == "tool_use"
            ]
        except KeyboardInterrupt:  # L8: the sandbox already killed the command
            return _stop(run, "interrupted", "Stopped by Ctrl+C.")
        run.messages.append({"role": "user", "content": results})  # L2: one message

        if input_tokens(reply.usage) > settings.context_limit:  # L5
            return _stop(run, "context_full", "Context is full.")

    return _stop(run, "call_cap", f"Hit the cap of {MAX_CALLS} model calls.")


def _call_line(name, tool_input):
    """What the user sees for one call: `$ <command>`, or for a file tool one line
    such as `read_file src/app.py:10-40` (T6). The input isn't validated yet."""
    given = tool_input if isinstance(tool_input, dict) else {}
    if name == "run_command":
        return f"$ {given.get('command', '')}"
    line = f"{name} {given.get('path', '')}".rstrip()
    start, end = given.get("start_line"), given.get("end_line")
    if start or end:
        line += f":{start or 1}-{end or ''}"
    return line.replace("\n", "\\n")  # a newline in a path must not fake a second line


def _run_tool(block, tools, out, record, tracing):
    """Run one tool_use block and turn the outcome into a tool_result block.
    Adds what it took to `record`, the step's list of tools."""
    out(visible(_call_line(block.name, block.input)))
    # Added before the call, so Ctrl+C or a crash leaves it here as "interrupted".
    entry = {
        "id": block.id,
        "name": block.name,
        "seconds": 0.0,
        "status": "interrupted",
        "exit_code": None,
        "result_chars": 0,
        "cut": False,
    }
    record.append(entry)
    started = time.monotonic()
    try:
        with tracing.span("tool", block.name, block.input) as finish:
            result = tools.call(block.name, block.input)
            finish(result.content, error="tool error" if result.is_error else None)
    finally:
        entry["seconds"] = round(time.monotonic() - started, 3)
    entry.update(
        status="error" if result.is_error else "ok",
        exit_code=result.exit_code,
        result_chars=len(result.content),
        cut=result.cut,
    )
    lines = result.content.splitlines()
    if lines and lines[0].startswith("exit_code:"):
        lines = lines[1:]
    if lines[:PREVIEW_LINES]:
        out(visible("\n".join(lines[:PREVIEW_LINES])))
    return {
        "type": "tool_result",
        "tool_use_id": block.id,
        "content": result.content,
        "is_error": result.is_error,
    }


def _stop(run, reason, detail=""):
    run.stop_reason = reason
    run.detail = detail
    return run


# --- review and apply (D2-D5) ------------------------------------------------


def review(diff, root, ask=None, out=print):
    """Show the changes and apply them only if the user says so.

    Returns "no changes", "applied", "discarded" or "saved" (apply failed).
    Nothing is written to the repo before the answer (D4).
    """
    ask = ask or input
    if diff.empty:  # D2
        out("No file changes.")
        return "no changes"
    out(visible(diff.stat))  # D3: summary first, then the full diff
    out(visible(diff.patch.decode(errors="replace")))
    while True:
        try:
            answer = ask("[a]pply / [d]iscard? ").strip().lower()
        except (KeyboardInterrupt, EOFError):  # D4: Ctrl+C or Ctrl+D means discard
            answer = "d"
        if answer in ("a", "apply", "d", "discard"):
            break
        out("Type a to apply or d to discard.")  # D4: a typo must not lose the work
    if answer in ("d", "discard"):
        out("Discarded. Your repo is unchanged.")
        return "discarded"
    ok, message = apply_patch(root, diff.patch)  # D5: checks first, then applies
    if ok:
        out("Applied to your repo.")
        return "applied"
    path = _agent_file(root, "patches", "patch")
    path.write_bytes(diff.patch)  # D5: keep the work when it doesn't apply
    out(f"Could not apply: {message}\nSaved the patch to {path}")
    return "saved"


# --- trajectory (§ Trajectory) -----------------------------------------------


def write_trajectory(
    root,
    task,
    run,
    outcome,
    model=MODEL,
    tool_set=TOOL_SET,
    version=None,
    settings=NORMAL,
    path=None,
):
    """Save the run and return the path: `path`, or a new .agent/trajectories/<timestamp>.json.

    Holds the request settings, every message and the result. Never the API
    key: it lives only inside the SDK client, which is not saved.
    """
    run = run or Run(messages=[], stop_reason="not started")
    path = path or _agent_file(root, "trajectories", "json")
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "task": task,
        "version": version,  # which coding-agent ran
        "model": model,
        "system": SYSTEM_PROMPTS[tool_set],
        "tool_set": tool_set,
        "tools": definitions(tool_set, settings.timeout),
        "messages": run.messages,
        "stop_reason": run.stop_reason or "crashed",  # run_task always sets one when it returns
        "detail": run.detail,
        "calls": run.calls,
        "usage": run.usage,
        "cost_usd": total_cost(run.steps),
        "seconds": run.seconds,
        "steps": run.steps,
        "outcome": outcome,
    }
    path.write_text(json.dumps(data, indent=2, default=_jsonable))
    return path


def _jsonable(value):
    """SDK reply blocks are pydantic models; store them as plain JSON."""
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json", exclude_none=True)
    raise TypeError(f"can't save {type(value).__name__} in a trajectory")


def _agent_file(root, folder, suffix):
    """A new timestamped file under <repo>/.agent/<folder>/."""
    folder_path = root / ".agent" / folder
    folder_path.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    return folder_path / f"{stamp}.{suffix}"
