"""
test_tracing.py - what --trace sends to Phoenix (docs/decisions/0009-observability.md).
The real SDK and Model talk to a fake API on this machine, and the spans are caught in
memory: no Docker, no Phoenix, no cost. Skipped without the `trace` extra.

Run them like any test:
  uv run pytest tests/test_tracing.py -v

Or by hand:
  uv run python tests/test_tracing.py             # every test, verbose
  uv run python tests/test_tracing.py key         # only tests whose name matches
  uv run python tests/test_tracing.py --list      # list the test names
"""

import json
import sys

import anthropic
import pytest
from anthropic.resources.beta.messages import Messages

pytest.importorskip("phoenix.otel", reason="needs: uv sync --extra trace")

from openinference.instrumentation import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from coding_agent.agent import Run, run_task
from coding_agent.model import Model
from coding_agent.sandbox import CommandResult
from coding_agent.tracing import Tracing

from fake_api import FakeAnthropic
from fakes import FakeSandbox, reply

KEY = "sk-ant-test-not-a-real-key"


def quiet(*_):
    """Swallow the loop's printing."""


@pytest.fixture
def traced():
    """Run the loop on scripted replies with tracing on; returns the finished spans."""

    def run(*replies, sandbox=None):
        caught = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(caught))
        tracing = Tracing(provider)
        try:
            with FakeAnthropic() as api:
                api.script(*replies)
                model = Model(client=anthropic.Anthropic(api_key=KEY, base_url=api.url))
                sandbox = sandbox or FakeSandbox(CommandResult(0, "ok\n"))
                with tracing.span("agent", "run", "fix the bug") as finish:
                    done = run_task(Run.for_task("fix the bug"), model, sandbox, quiet, tracing)
                    finish(done.stop_reason)
        finally:
            tracing.close()
        return caught.get_finished_spans()

    return run


def kind(span):
    return span.attributes["openinference.span.kind"]


def named(spans, name):
    [span] = [s for s in spans if s.name == name]
    return span


def test_a_run_is_a_tree_of_claude_and_tool_calls_in_order(traced):
    sandbox = FakeSandbox(CommandResult(0, "ok\n"), files={"a.py": b"x = 1\n"})
    spans = traced(
        reply("ls"), reply(("read_file", {"path": "a.py"})), reply(text="Done."), sandbox=sandbox
    )
    root = named(spans, "run")
    assert root.parent is None
    children = sorted((s for s in spans if s is not root), key=lambda s: s.start_time)
    assert all(s.parent.span_id == root.context.span_id for s in children)
    assert [kind(s) for s in children] == ["LLM", "TOOL", "LLM", "TOOL", "LLM"]
    assert [s.name for s in children if kind(s) == "TOOL"] == ["run_command", "read_file"]


def test_the_run_and_tool_spans_show_what_went_in_and_came_out(traced):
    spans = traced(reply("ls"), reply(text="Done."))
    run, tool = named(spans, "run"), named(spans, "run_command")
    assert run.attributes["input.value"] == "fix the bug"
    assert run.attributes["output.value"] == "done"
    assert json.loads(tool.attributes["input.value"]) == {"command": "ls"}
    assert tool.attributes["output.value"] == "exit_code: 0\nok\n"
    assert tool.status.is_ok


def test_a_claude_span_has_its_tokens(traced):
    spans = traced(reply(text="Done.", input_tokens=120, output_tokens=7))
    [llm] = [s for s in spans if kind(s) == "LLM"]
    assert llm.attributes["llm.token_count.prompt"] == 120
    assert llm.attributes["llm.token_count.completion"] == 7


def test_failed_tool_calls_are_marked_as_errors(traced):
    timed_out = FakeSandbox(CommandResult(124, "stopped", timed_out=True))
    spans = traced(reply("sleep 99"), reply(text="Done."), sandbox=timed_out)
    assert not named(spans, "run_command").status.is_ok
    # L7: a failing test run is a normal result, here too
    failed_tests = FakeSandbox(CommandResult(1, "1 failed"))
    spans = traced(reply("pytest"), reply(text="Done."), sandbox=failed_tests)
    assert named(spans, "run_command").status.is_ok


def test_an_interrupted_tool_call_is_marked_as_an_error(traced):
    spans = traced(reply("sleep 99"), sandbox=FakeSandbox(error=KeyboardInterrupt()))
    assert not named(spans, "run_command").status.is_ok
    assert named(spans, "run").attributes["output.value"] == "interrupted"


def test_the_api_key_is_in_no_span(traced):
    spans = traced(reply("ls"), reply(text="Done."))
    text = "".join(span.to_json() for span in spans)
    assert "fix the bug" in text  # the check can see what the spans hold
    assert KEY not in text


def test_claude_calls_are_not_recorded_after_tracing_is_closed(traced):
    traced(reply(text="Done."))
    assert not hasattr(Messages.stream, "__wrapped__")


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["--list"]:
        sys.exit(pytest.main([__file__, "--collect-only", "-q"]))
    selection = ["-k", " or ".join(args)] if args else []
    quiet_warning = ["-W", "ignore::pytest.PytestAssertRewriteWarning"]  # see test_agent.py
    sys.exit(pytest.main([__file__, "-v", *quiet_warning, *selection]))
