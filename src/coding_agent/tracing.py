"""
tracing.py - send a run to Phoenix, a viewer on this computer (--trace;
docs/decisions/0009-observability.md).

A run is a tree of spans: one for the run, and in it one per Claude call and one per
tool call. Claude's come from openinference-instrumentation-anthropic, which wraps the
SDK; the others are made here with span(). Without --trace, OFF takes Tracing's place
and does nothing, so the packages (the `trace` extra) are only imported when needed.
"""

import logging
import socket
import threading
from contextlib import contextmanager
from urllib.parse import urlsplit

from coding_agent.config import PHOENIX_URL

CLOSE_SECONDS = 5  # the most a run waits at its end for Phoenix


class _Off:
    @contextmanager
    def span(self, kind, name, given):
        yield lambda output, error=None: None

    def close(self):
        pass


OFF = _Off()


class Tracing:
    """Records spans with `provider`, an OpenInference TracerProvider. `all_sent` says
    whether every span so far reached the viewer."""

    def __init__(self, provider, all_sent=lambda: True):
        from openinference.instrumentation.anthropic import AnthropicInstrumentor

        self.provider = provider
        self.all_sent = all_sent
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
        """Send what is left, for at most CLOSE_SECONDS, and stop recording Claude calls."""
        self.claude_calls.uninstrument()
        # In a thread, because a Phoenix that doesn't answer would hold up the end of the run.
        sending = threading.Thread(target=self.provider.shutdown, daemon=True)
        sending.start()
        sending.join(CLOSE_SECONDS)
        if sending.is_alive() or not self.all_sent():
            print("Phoenix didn't take all of this run, so what it shows may be incomplete.")


def start():
    """Tracing that sends to Phoenix, or OFF, with a message, if it isn't running.
    Raises ImportError without the `trace` extra."""
    import requests
    from openinference.instrumentation import TracerProvider
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExportResult

    address = urlsplit(PHOENIX_URL)
    try:
        socket.create_connection((address.hostname, address.port), timeout=1).close()
    except OSError:
        print(f"Phoenix isn't running at {PHOENIX_URL}, so this run won't be shown there.")
        return OFF

    class Exporter(OTLPSpanExporter):
        all_sent = True

        def export(self, spans):
            result = super().export(spans)
            self.all_sent = self.all_sent and result is SpanExportResult.SUCCESS
            return result

    # Spans hold your code, so nothing outside this file may redirect them. The endpoint is
    # given, which beats OTEL_* variables; trust_env=False ignores HTTP_PROXY and the like.
    direct = requests.Session()
    direct.trust_env = False
    exporter = Exporter(endpoint=f"{PHOENIX_URL}/v1/traces", session=direct, timeout=CLOSE_SECONDS)
    logging.getLogger("opentelemetry").setLevel(logging.CRITICAL)  # close() reports failures

    provider = TracerProvider(
        resource=Resource.create({"openinference.project.name": "coding-agent"}),
        shutdown_on_exit=False,  # close() does it, with a time limit
    )
    # Sent in the background, so a step doesn't wait. Small batches: each Claude span holds
    # the whole conversation so far, and a request over 64 MB is dropped.
    provider.add_span_processor(
        BatchSpanProcessor(exporter, schedule_delay_millis=1000, max_export_batch_size=10)
    )
    return Tracing(provider, all_sent=lambda: exporter.all_sent)
