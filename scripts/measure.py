"""How much context and time the one layer costs an agent. Run: uv run python scripts/measure.py"""

import json
import statistics
import time

import anyio
from mcp import Client

from resourceful import registry
from resourceful.borrowed import catalogue
from resourceful.server import server

NEEDS = ["query my postgres database", "weather", "read a pdf", "edit figma", "download video",
         "kubernetes pods", "track flights", "gmail"]  # fmt: skip


def tokens(characters: float) -> int:
    return round(characters / 4)  # the usual rule of thumb


async def main() -> None:
    async with Client(server) as client:
        listed = (await client.list_tools()).tools
        upfront = "".join(t.model_dump_json(exclude_none=True) for t in listed)
        began = time.perf_counter()
        await client.call_tool("find", {"query": "warm up"})
        first = time.perf_counter() - began
        sizes, times = [], []
        for need in NEEDS:
            began = time.perf_counter()
            answer = await client.call_tool("find", {"query": need})
            times.append(time.perf_counter() - began)
            sizes.append(sum(len(part.text) for part in answer.content))
    ours, borrowed = registry.all_resources(), catalogue.all_tools()
    print(json.dumps({
        "built in": len(ours),
        "borrowed": len(borrowed),
        "tokens before any work": tokens(len(upfront) + len(server.instructions or "")),
        "tokens per find": tokens(statistics.median(sizes)),
        "first find, ms": round(first * 1000),
        "later finds, ms": round(statistics.median(times) * 1000, 1),
    }, indent=2))  # fmt: skip


if __name__ == "__main__":
    anyio.run(main)
