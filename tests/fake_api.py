"""Plays a script of turns as the Messages API: a request that carries N assistant messages gets turn N.
A script by phrase gives a conversation the turns of the first phrase its opening message holds.
Run it as `python fake_api.py HOST PORT SCRIPT.json` to replay without a real key."""

import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

USAGE = {
    "input_tokens": 10, "output_tokens": 1, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 300,
    "cache_creation": {"ephemeral_5m_input_tokens": 100, "ephemeral_1h_input_tokens": 200},
}
OUTPUT_TOKENS = 50


class FakeApi(ThreadingHTTPServer):
    def __init__(self, address, turns):
        super().__init__(address, Handler)
        self.turns, self.seen = turns, []


def encode_stream(model, number, turn):
    block, delta = {"type": "text", "text": ""}, {"type": "text_delta", "text": turn.get("text", "")}
    if "tool" in turn:
        block = {"type": "tool_use", "id": f"toolu_{number}", "name": turn["tool"], "input": {}}
        delta = {"type": "input_json_delta", "partial_json": json.dumps(turn["input"])}
    message = {"id": f"msg_{number}", "type": "message", "role": "assistant", "model": model, "content": [],
               "stop_reason": None, "stop_sequence": None, "usage": USAGE}
    stop = {"stop_reason": "tool_use" if "tool" in turn else "end_turn", "stop_sequence": None}
    events = [
        {"type": "message_start", "message": message},
        {"type": "content_block_start", "index": 0, "content_block": block},
        {"type": "content_block_delta", "index": 0, "delta": delta},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": stop, "usage": {"output_tokens": OUTPUT_TOKENS}},
        {"type": "message_stop"},
    ]
    return [f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode() for event in events]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["content-length"])))
        self.server.seen.append({"path": self.path, "headers": dict(self.headers), "body": request})
        number = sum(message.get("role") == "assistant" for message in request["messages"])
        turns = self.server.turns
        if isinstance(turns, dict):
            opening = json.dumps(request["messages"][0])
            turns = next(turns for phrase, turns in turns.items() if phrase in opening)
        turn = turns[min(number, len(turns) - 1)]
        time.sleep(turn.get("delay", 0))
        self.send_response(turn.get("status", 200))
        self.send_header("content-type", "text/event-stream; charset=utf-8")
        self.end_headers()
        if "status" in turn:
            self.wfile.write(turn.get("body", "").encode())
        else:
            for event in encode_stream(request["model"], number, turn)[:turn.get("events")]:
                self.wfile.write(event)


if __name__ == "__main__":
    FakeApi((sys.argv[1], int(sys.argv[2])), json.loads(Path(sys.argv[3]).read_text())).serve_forever()
