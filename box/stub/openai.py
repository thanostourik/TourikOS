import json
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG = sys.argv[1]
SCRIPT = sys.argv[2]
if SCRIPT.endswith(".json") and os.path.isfile(SCRIPT):
    with open(SCRIPT, encoding="utf-8") as file:
        TURNS = json.load(file)
else:
    TURNS = [[SCRIPT]]
YIELD_MS = 30000
MAX_POLLS = 3
USAGE = {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}


def offered_tools(body):
    for tool in body.get("tools", []):
        if tool.get("type") == "namespace":
            for inner in tool.get("tools", []):
                yield f"{tool['name']}__{inner['name']}", {"name": inner["name"], "namespace": tool["name"]}
        elif tool.get("name"):
            yield tool["name"], {"name": tool["name"]}


def output_text(item):
    output = item.get("output", "")
    return output if isinstance(output, str) else json.dumps(output)


def next_call(body):
    items = body.get("input", [])
    turn, calls, polls = 0, 0, 0
    for item in items:
        if item.get("type") == "function_call":
            if item.get("name") == "write_stdin":
                polls += 1
            else:
                calls, polls = calls + 1, 0
        elif item.get("type") == "message" and item.get("role") == "assistant":
            turn, calls, polls = turn + 1, 0, 0
    tools = dict(offered_tools(body))
    last = items[-1] if items else {}
    running = re.search(r"Process running with session ID (\d+)", output_text(last))
    if last.get("type") == "function_call_output" and running and polls < MAX_POLLS and "write_stdin" in tools:
        ids = f"{turn + 1}_{calls}_{polls + 1}"
        arguments = {"session_id": int(running.group(1)), "chars": "", "yield_time_ms": YIELD_MS}
        return {"type": "function_call", "id": f"fc_{ids}", "call_id": f"call_{ids}", "name": "write_stdin",
                "arguments": json.dumps(arguments)}
    if turn >= len(TURNS) or calls >= len(TURNS[turn]):
        return None
    entry = TURNS[turn][calls]
    if isinstance(entry, str):
        name, arguments = "exec_command", {"cmd": entry, "yield_time_ms": YIELD_MS}
    else:
        name = next((full for full in tools if full.endswith(entry["tool"])), None)
        arguments = entry["input"]
    if name not in tools:
        return None
    ids = f"{turn + 1}_{calls + 1}"
    return dict(tools[name], type="function_call", id=f"fc_{ids}", call_id=f"call_{ids}",
                arguments=json.dumps(arguments))


def reply_item(body):
    call = next_call(body)
    if call:
        return call
    turn = sum(1 for item in body.get("input", []) if item.get("type") == "message" and item.get("role") == "assistant")
    return {"type": "message", "role": "assistant", "id": f"msg_{turn + 1}",
            "content": [{"type": "output_text", "text": "Stub reply: done."}]}


class Handler(BaseHTTPRequestHandler):
    def log_request_body(self, body):
        with open(LOG, "a") as log:
            log.write(json.dumps({"method": self.command, "path": self.path, "body": body}) + "\n")

    def do_GET(self):
        self.log_request_body(None)
        self.send_json(404, {"error": {"message": "stub"}})

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        body = json.loads(raw or b"{}")
        self.log_request_body(body)
        if not self.path.endswith("/responses"):
            self.send_json(404, {"error": {"message": "stub"}})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for event in ({"type": "response.created", "response": {"id": "resp_stub"}},
                      {"type": "response.output_item.done", "item": reply_item(body)},
                      {"type": "response.completed", "response": {"id": "resp_stub", "usage": USAGE}}):
            self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())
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
