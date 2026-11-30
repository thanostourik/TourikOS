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
NESTED_TOOL = re.compile(r"^### `(\w+)`$", re.M)
FREEFORM_TOOL = re.compile(r"(\w+)\(input: string\)")
CALLED_FROM_CODE = re.compile(r"tools\.(\w+)\(")
RUNNING = re.compile(r'Process running with session ID (\d+)|"session_id":\s*(\d+)')


def offered_tools(body):
    tools = list(body.get("tools") or [])
    for item in body.get("input", []):
        if item.get("type") == "additional_tools":
            tools += item.get("tools", [])
    for tool in tools:
        if tool.get("type") == "namespace":
            for inner in tool.get("tools", []):
                yield f"{tool['name']}__{inner['name']}", dict(inner, namespace=tool["name"])
        elif tool.get("name"):
            yield tool["name"], tool


def code_mode_tools(tools):
    code = next((tool for tool in tools.values() if tool["name"] == "exec" and tool.get("type") == "custom"), None)
    if not code:
        return None
    freeform = set(FREEFORM_TOOL.findall(code["description"]))
    return {name: {"name": name, "type": "custom" if name in freeform else "function", "code": code}
            for name in NESTED_TOOL.findall(code["description"])}


def called(item):
    if item.get("type") == "function_call":
        return item.get("name")
    if item.get("type") == "custom_tool_call":
        found = CALLED_FROM_CODE.search(item.get("input", "")) if item.get("name") == "exec" else None
        return found.group(1) if found else item.get("name")
    return None


def output_text(item):
    output = item.get("output", "")
    if isinstance(output, list):
        return "".join(part.get("text", "") for part in output if isinstance(part, dict))
    return output if isinstance(output, str) else json.dumps(output)


def call(tool, ids, arguments):
    where = {"name": tool["name"], **({"namespace": tool["namespace"]} if "namespace" in tool else {})}
    if "code" in tool:
        code = tool["code"]
        argument = arguments["input"] if tool["type"] == "custom" else arguments
        script = (f"// @exec: {json.dumps({'yield_time_ms': 2 * YIELD_MS})}\n"
                  f"text(await tools.{tool['name']}({json.dumps(argument)}));\n")
        return {"type": "custom_tool_call", "id": f"ctc_{ids}", "call_id": f"call_{ids}", "name": code["name"],
                **({"namespace": code["namespace"]} if "namespace" in code else {}), "input": script}
    if tool.get("type") == "custom":
        return {"type": "custom_tool_call", "id": f"ctc_{ids}", "call_id": f"call_{ids}", **where,
                "input": arguments["input"]}
    return {"type": "function_call", "id": f"fc_{ids}", "call_id": f"call_{ids}", **where,
            "arguments": json.dumps(arguments)}


def next_call(body):
    items = body.get("input", [])
    turn, calls, polls = 0, 0, 0
    for item in items:
        name = called(item)
        if name == "write_stdin":
            polls += 1
        elif name:
            calls, polls = calls + 1, 0
        elif item.get("type") == "message" and item.get("role") == "assistant":
            turn, calls, polls = turn + 1, 0, 0
    tools = dict(offered_tools(body))
    tools = code_mode_tools(tools) or tools
    last = items[-1] if items else {}
    running = RUNNING.search(output_text(last))
    if last.get("type", "").endswith("call_output") and running and polls < MAX_POLLS and "write_stdin" in tools:
        arguments = {"session_id": int(running.group(1) or running.group(2)), "chars": "", "yield_time_ms": YIELD_MS}
        return call(tools["write_stdin"], f"{turn + 1}_{calls}_{polls + 1}", arguments)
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
    return call(tools[name], f"{turn + 1}_{calls + 1}", arguments)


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
