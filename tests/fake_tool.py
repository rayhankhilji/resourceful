"""A stand-in for a borrowed tool: a tiny MCP server with some bad habits."""

import json
import os
import sys

FUNCTIONS = [
    {"name": "add", "description": "Add two numbers. And a second sentence nobody needs.",
     "inputSchema": {"type": "object", "required": ["a", "b"], "properties": {
         "a": {"type": "number"}, "b": {"type": "number"},
         "style": {"enum": ["plain", "loud"]}}}},
    {"name": "environment", "description": "What it can see", "inputSchema": {"type": "object"}},
    {"name": "long", "description": "Says a lot", "inputSchema": {"type": "object"}},
    {"name": "picture", "description": "Draws", "inputSchema": {"type": "object"}},
    {"name": "crash", "description": "Stops", "inputSchema": {"type": "object"}},
    {"name": "fail", "description": "Says no", "inputSchema": {"type": "object"}},
]  # fmt: skip
PIXEL = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="


def answer(name, given):
    if name == "add":
        return {"content": [{"type": "text", "text": str(given["a"] + given["b"])}]}
    if name == "environment":
        return {"content": [{"type": "text", "text": json.dumps(dict(os.environ))}]}
    if name == "long":
        return {"content": [{"type": "text", "text": "word " * 20_000}]}
    if name == "picture":
        return {"content": [{"type": "image", "data": PIXEL, "mimeType": "image/png"}]}
    if name == "crash":
        print("out of cheese", file=sys.stderr, flush=True)
        sys.exit(1)
    return {"isError": True, "content": [{"type": "text", "text": "no such cheese"}]}


print("Welcome to my tool!", flush=True)  # not JSON, on the channel meant for JSON
for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message:
        continue
    if message["method"] == "initialize":
        result = {"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {}}
    elif message["method"] == "tools/list":
        result = {"tools": FUNCTIONS}
    else:
        result = answer(message["params"]["name"], message["params"]["arguments"])
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
