"""The real Anthropic library against a small stand-in server: steps arrive while the answer is being written."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from opendive.brains.base import UiHooks
from opendive.brains.claude_brain import ClaudeBrain
from opendive.config import Settings
from test_anticipate import until
from test_core import make_exec
from test_speed import in_thread


def events(blocks, stop):
    yield "message_start", {"message": {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
                                        "content": [], "stop_reason": None, "stop_sequence": None,
                                        "usage": {"input_tokens": 5, "output_tokens": 1}}}
    for i, b in enumerate(blocks):
        if b["type"] == "text":
            yield "content_block_start", {"index": i, "content_block": {"type": "text", "text": ""}}
            yield "content_block_delta", {"index": i, "delta": {"type": "text_delta", "text": b["text"]}}
        else:
            yield "content_block_start", {"index": i, "content_block": {**b, "input": {}}}
            yield "content_block_delta", {"index": i, "delta": {"type": "input_json_delta",
                                                                "partial_json": json.dumps(b["input"])}}
        yield "content_block_stop", {"index": i}
    yield "message_delta", {"delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 9}}
    yield "message_stop", {}


@pytest.fixture
def api(monkeypatch):
    class State:
        gate, requests, connections = threading.Event(), [], set()
    answers = [([{"type": "tool_use", "id": f"t{i}", "name": "type", "toolset_name": "computer", "input": {"text": t}}
                 for i, t in enumerate(("one", "two"))], "tool_use"), ([{"type": "text", "text": "Done."}], "end_turn")]

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            State.connections.add(self.client_address)
            body = b'{"id":"claude-opus-5-5","type":"model","display_name":"x","created_at":"2026-01-01T00:00:00Z"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            State.connections.add(self.client_address)
            State.requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            blocks, stop = answers.pop(0)
            for name, data in events(blocks, stop):
                if data.get("index") == 1:
                    State.gate.wait(5)
                chunk = f"event: {name}\ndata: {json.dumps({'type': name, **data})}\n\n".encode()
                self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")

        def log_message(self, *a):
            pass
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{srv.server_port}")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    yield State
    srv.shutdown()


def test_real_library_streams_steps_and_reuses_the_connection(api):
    ex, be = make_exec()
    replies = []
    brain = ClaudeBrain(ex, UiHooks(reply=replies.append), Settings(anthropic_api_key="x"))
    brain.warm()
    t = in_thread(lambda: brain.run("go"))
    assert until(lambda: ("write", "one") in be.calls, 5)
    time.sleep(0.05)
    assert ("write", "two") not in be.calls
    api.gate.set()
    t.join(5)
    assert t.error == [] and replies == ["Done."] and ("write", "two") in be.calls
    assert api.requests[0]["stream"] is True and len(api.connections) == 1
    sent = api.requests[1]["messages"]
    assert [b["toolset_name"] for b in sent[1]["content"]] == ["computer", "computer"]
    assert [b["type"] for b in sent[2]["content"]] == ["tool_result", "tool_result", "image", "text"]
    assert brain.spent > 0
