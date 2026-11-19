# The box's OpenAI stub answers with function calls only, and Codex offers apply_patch as a custom
# tool. This runs that stub, and turns its call of a custom tool into a custom tool call.
import json
import sys

path = sys.argv.pop(1)
with open(path, encoding="utf-8") as file:
    setup, serve = file.read().rsplit("\nserver = ", 1)
stub = {"__name__": "stub"}
exec(compile(setup, path, "exec"), stub)
function_reply = stub["reply_item"]


def reply_item(body):
    custom = {tool["name"] for tool in body.get("tools", []) if tool.get("type") == "custom"}
    for item in body.get("input", []):
        if item.get("type", "").startswith("custom_tool_call"):
            item["type"] = item["type"].replace("custom_tool", "function")
    item = function_reply(body)
    if item["type"] == "function_call" and item["name"] in custom:
        return {"type": "custom_tool_call", "id": item["id"], "call_id": item["call_id"], "name": item["name"],
                "input": json.loads(item["arguments"])["input"]}
    return item


stub["reply_item"] = reply_item
exec(compile("server = " + serve, path, "exec"), stub)
