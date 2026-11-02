import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG = sys.argv[1]
TOOL_CALL = {"command": sys.argv[2], "description": "Run the check's command"}


def has_tool_result(body):
    for message in body.get("messages", []):
        content = message.get("content")
        if isinstance(content, list) and any(block.get("type") == "tool_result" for block in content):
            return True
    return False


def offers_bash(body):
    return any(tool.get("name") == "Bash" for tool in body.get("tools", []))


def reply_blocks(body):
    if offers_bash(body) and not has_tool_result(body):
        return [{"type": "tool_use", "id": "toolu_stub_1", "name": "Bash", "input": TOOL_CALL}], "tool_use"
    return [{"type": "text", "text": "Stub reply: done."}], "end_turn"


def sse_events(body, blocks, stop_reason):
    message = {"id": "msg_stub", "type": "message", "role": "assistant", "model": body.get("model", "stub"),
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
        if not body.get("stream"):
            self.send_json(200, {"id": "msg_stub", "type": "message", "role": "assistant", "model": body.get("model"),
                                 "content": blocks, "stop_reason": stop_reason, "stop_sequence": None,
                                 "usage": {"input_tokens": 10, "output_tokens": 5}})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for event, data in sse_events(body, blocks, stop_reason):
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
