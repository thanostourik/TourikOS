import itertools
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG = sys.argv[1]
SCRIPT = sys.argv[2]
if SCRIPT.endswith(".json") and os.path.isfile(SCRIPT):
    with open(SCRIPT, encoding="utf-8") as file:
        TURNS = json.load(file)
else:
    TURNS = [[SCRIPT]]
MESSAGE_IDS = (f"msg_stub_{number}" for number in itertools.count(1))


def calls_in(message):
    content = message.get("content")
    return [block for block in content if block.get("type") == "tool_use"] if isinstance(content, list) else []


def next_call(body):
    turn, calls = 0, 0
    for message in body.get("messages", []):
        if message.get("role") != "assistant":
            continue
        made = len(calls_in(message))
        if made:
            calls += made
        else:
            turn, calls = turn + 1, 0
    if turn >= len(TURNS) or calls >= len(TURNS[turn]):
        return None
    entry = TURNS[turn][calls]
    tools = [tool.get("name", "") for tool in body.get("tools", [])]
    if isinstance(entry, str):
        name, tool_input = "Bash", {"command": entry, "description": "Run the check's command"}
    else:
        name = next((tool for tool in tools if tool.endswith(entry["tool"])), None)
        tool_input = entry["input"]
    if name not in tools:
        return None
    return {"type": "tool_use", "id": f"toolu_stub_{turn + 1}_{calls + 1}", "name": name, "input": tool_input}


def reply_blocks(body):
    call = next_call(body)
    if call:
        return [call], "tool_use"
    return [{"type": "text", "text": "Stub reply: done."}], "end_turn"


def sse_events(body, message_id, blocks, stop_reason):
    message = {"id": message_id, "type": "message", "role": "assistant", "model": body.get("model", "stub"),
               "content": [], "stop_reason": None, "stop_sequence": None,
               "usage": {"input_tokens": 10, "output_tokens": 1}}
    yield "message_start", {"type": "message_start", "message": message}
    for index, block in enumerate(blocks):
        if block["type"] == "tool_use":
            start = dict(block, input={})
            delta = {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
        else:
            start = {"type": "text", "text": ""}
            delta = {"type": "text_delta", "text": block["text"]}
        yield "content_block_start", {"type": "content_block_start", "index": index, "content_block": start}
        yield "content_block_delta", {"type": "content_block_delta", "index": index, "delta": delta}
        yield "content_block_stop", {"type": "content_block_stop", "index": index}
    yield "message_delta", {"type": "message_delta", "delta": {"stop_reason": stop_reason, "stop_sequence": None},
                            "usage": {"output_tokens": 5}}
    yield "message_stop", {"type": "message_stop"}


class Handler(BaseHTTPRequestHandler):
    def log_request_body(self, body):
        with open(LOG, "a") as log:
            log.write(json.dumps({"method": self.command, "path": self.path, "body": body}) + "\n")

    def do_GET(self):
        self.log_request_body(None)
        self.send_json(404, {"type": "error", "error": {"type": "not_found_error", "message": "stub"}})

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        body = json.loads(raw or b"{}")
        self.log_request_body(body)
        if not self.path.startswith("/v1/messages") or "count_tokens" in self.path:
            self.send_json(404, {"type": "error", "error": {"type": "not_found_error", "message": "stub"}})
            return
        blocks, stop_reason = reply_blocks(body)
        message_id = next(MESSAGE_IDS)
        if not body.get("stream"):
            self.send_json(200, {"id": message_id, "type": "message", "role": "assistant", "model": body.get("model"),
                                 "content": blocks, "stop_reason": stop_reason, "stop_sequence": None,
                                 "usage": {"input_tokens": 10, "output_tokens": 5}})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for event, data in sse_events(body, message_id, blocks, stop_reason):
            self.wfile.write(f"event: {event}\ndata: {json.dumps(data)}\n\n".encode())
            self.wfile.flush()

    def send_json(self, status, payload):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
print(server.server_address[1], flush=True)
server.serve_forever()
