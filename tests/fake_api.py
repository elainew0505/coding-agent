"""A fake Anthropic API on this machine: scripted replies, and a record of every request.

The real program talks to it through ANTHROPIC_BASE_URL, so the real SDK, the real
Model and the command-line options are all exercised, with no network and no cost.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def events(message):
    """The streaming events the API would send for one whole reply (a BetaMessage)."""
    data = message.model_dump(mode="json", exclude_none=True)
    start = {**data, "content": [], "stop_reason": None, "stop_sequence": None}
    yield {"type": "message_start", "message": start}
    for index, block in enumerate(data["content"]):
        if block["type"] == "text":
            empty, delta = {**block, "text": ""}, {"type": "text_delta", "text": block["text"]}
        else:
            text = json.dumps(block["input"])
            empty = {**block, "input": {}}
            delta = {"type": "input_json_delta", "partial_json": text}
        yield {"type": "content_block_start", "index": index, "content_block": empty}
        yield {"type": "content_block_delta", "index": index, "delta": delta}
        yield {"type": "content_block_stop", "index": index}
    yield {
        "type": "message_delta",
        "delta": {"stop_reason": data["stop_reason"], "stop_sequence": None},
        "usage": data["usage"],
    }
    yield {"type": "message_stop"}


class FakeAnthropic:
    """Answers POST /v1/messages with the replies queued by script(...), in order.

    `requests` holds the JSON body of every request, so a test can check exactly what
    the model was sent. A request with no reply left gets a 400, which the SDK doesn't retry.
    """

    def __init__(self):
        self.replies = []
        self.requests = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)

    def script(self, *replies):
        self.replies.extend(replies)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()

    def _handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                if self.path.split("?")[0] != "/v1/messages" or not fake.replies:
                    self.send_error(400, "nothing scripted for this request")
                    return
                fake.requests.append(json.loads(body))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for event in events(fake.replies.pop(0)):
                    chunk = f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"
                    self.wfile.write(chunk.encode())

            def log_message(self, format, *args):
                """Keep the test output quiet."""

        return Handler
