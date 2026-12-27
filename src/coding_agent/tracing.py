"""
tracing.py - send a run to Phoenix, a viewer on this computer (--trace;
docs/decisions/0009-observability.md).

A run is a tree of spans: one for the run, and in it one per Claude call and one per
tool call. Claude's come from openinference-instrumentation-anthropic, which wraps the
SDK; the others are made here with span(). Without --trace, OFF takes Tracing's place
and does nothing, so the packages (the `trace` extra) are only imported when needed.
"""

from contextlib import contextmanager

from coding_agent.config import PHOENIX_URL


class _Off:
    @contextmanager
    def span(self, kind, name, given):
        yield lambda output, error=None: None

    def close(self):
        pass


OFF = _Off()


class Tracing:
    """Records spans with `provider`, an OpenInference TracerProvider."""

    def __init__(self, provider):
        from openinference.instrumentation.anthropic import AnthropicInstrumentor

        self.provider = provider
        self.tracer = provider.get_tracer("coding_agent")
        self.claude_calls = AnthropicInstrumentor()
        self.claude_calls.instrument(tracer_provider=provider)

    @contextmanager
    def span(self, kind, name, given):
        """A span around a run ("agent") or a tool call ("tool"). Yields a function to call
        with the output, and with `error` if it failed. Spans opened inside become children."""
        from opentelemetry.trace import Status, StatusCode

        with self.tracer.start_as_current_span(name, openinference_span_kind=kind) as span:
            span.set_input(given)

            def finish(output, error=None):
                span.set_output(output)
                span.set_status(Status(StatusCode.ERROR, error) if error else StatusCode.OK)

            try:
                yield finish
            except KeyboardInterrupt:  # OpenTelemetry marks other exceptions itself
                span.set_status(Status(StatusCode.ERROR, "interrupted"))
                raise

    def close(self):
        """Send what is left, and stop recording Claude calls."""
        self.claude_calls.uninstrument()
        self.provider.shutdown()


def start():
    """Tracing that sends to Phoenix."""
    from phoenix.otel import register

    provider = register(
        endpoint=f"{PHOENIX_URL}/v1/traces",
        project_name="coding-agent",
        protocol="http/protobuf",
        batch=True,  # sent in the background, so a step doesn't wait for it
        set_global_tracer_provider=False,
        verbose=False,
    )
    return Tracing(provider)
