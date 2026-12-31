"""List every MCP server on npm and in the official MCP registry. See choose.py."""

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SEARCHES = ["keywords:mcp-server", "keywords:mcp", "keywords:modelcontextprotocol",
            "keywords:model-context-protocol", "mcp server", "model context protocol server"] + [
    f"mcp {topic}" for topic in ["tool", "browser", "database", "files", "pdf", "search", "docs", "image", "chart", "diagram", "git", "design", "video", "audio", "weather", "finance", "maps", "science", "calculator", "office", "excel"]]  # fmt: skip


def fetch(url: str) -> dict:
    for attempt in range(4):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "resourceful-catalog"})
            return json.load(urllib.request.urlopen(request, timeout=30))
        except (OSError, ValueError):
            time.sleep(2 * (attempt + 1))
    raise SystemExit(f"No answer from {url}")


def npm_page(job: tuple[str, int]) -> list[dict]:
    text, start = job
    found = fetch(
        f"https://registry.npmjs.org/-/v1/search?text={urllib.parse.quote(text)}&size=250&from={start}"
    )
    return [
        {
            "kind": "npm",
            "name": o["package"]["name"],
            "license": o["package"].get("license"),
            "desc": o["package"].get("description", ""),
            "repo": o["package"].get("links", {}).get("repository", ""),
            "downloads": o.get("downloads", {}).get("monthly", 0),
            "kw": o["package"].get("keywords", []),
        }
        for o in found["objects"]
    ]


def registry() -> list[dict]:
    found, cursor = [], ""
    while True:
        page = fetch(
            "https://registry.modelcontextprotocol.io/v0/servers?limit=100&version=latest"
            + (f"&cursor={urllib.parse.quote(cursor)}" if cursor else "")
        )
        for server in (s["server"] for s in page["servers"]):
            for package in server.get("packages") or []:
                kind, how = (
                    package.get("registryType"),
                    (package.get("transport") or {}).get("type"),
                )
                if kind in ("npm", "pypi") and how == "stdio":
                    found.append({
                        "kind": kind,
                        "name": package["identifier"],
                        "desc": server.get("description", ""),
                        "repo": (server.get("repository") or {}).get("url", ""),
                        "env": package.get("environmentVariables") or [],
                        "args": package.get("packageArguments") or [],
                        "id": server["name"],
                    })  # fmt: skip
        cursor = page.get("metadata", {}).get("nextCursor")
        if not cursor:
            return found


def main() -> None:
    jobs = [(text, start) for text in SEARCHES for start in (0, 250, 500, 750)]
    with ThreadPoolExecutor(4) as pool:
        packages = {p["name"]: p for page in pool.map(npm_page, jobs) for p in page}
    Path("npm.json").write_text(json.dumps(packages))
    print(
        len(packages), "npm packages,", sum(p["license"] == "MIT" for p in packages.values()), "MIT"
    )
    listed = registry()
    Path("reg.json").write_text(json.dumps(listed))
    print(len(listed), "in the MCP registry")


if __name__ == "__main__":
    main()
