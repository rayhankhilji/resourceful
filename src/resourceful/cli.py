"""The command line, for people and for agents that have a shell."""

import argparse
import json
import os
import sys

from . import registry


def _parse_params(pairs: list[str]) -> dict:
    params = {}
    for pair in pairs:
        key, eq, value = pair.partition("=")
        if not eq:
            raise registry.ResourceError(f"Expected key=value, got {pair!r}")
        params[key] = json.loads(value) if value.startswith("[") else value
    return params


def _find(args) -> int:
    for r in registry.find(" ".join(args.query)):
        print(f"{r.name}\n  {r.summary}")
        for name, prop in r.describe()["params"].items():
            default = "required" if prop["required"] else f"default {prop.get('default')}"
            print(f"    {name} ({default}): {prop.get('description', '')}")
    return 0


def _use(args) -> int:
    if args.dir:
        os.environ["RESOURCEFUL_DIR"] = args.dir
    try:
        params = json.loads(args.json) if args.json else {}
        result = registry.use(args.name, params | _parse_params(args.params))
    except (registry.ResourceError, json.JSONDecodeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return registry.BLOCKED_EXIT if isinstance(e, registry.Blocked) else 1
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def _check(args) -> int:
    from . import health

    unknown = set(args.names) - set(registry.all_resources())
    if unknown:
        print(f"error: no resource called {', '.join(sorted(unknown))}", file=sys.stderr)
        return 1
    outcomes = health.run_checks(args.names)
    print(health.as_markdown(outcomes) if args.markdown else health.as_text(outcomes))
    statuses = {o.status for o in outcomes}
    if "broken" in statuses:
        return 1
    return registry.BLOCKED_EXIT if "blocked" in statuses else 0


def _setup(args) -> int:
    from . import browser, speech

    print("Browser...", flush=True)
    with browser.new_page() as page:
        page.set_content("<p>ok")
    print("Speech recognition...", flush=True)
    speech.load()
    print("Ready.")
    return 0


def _mcp(args) -> int:
    from .server import server

    server.run()
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        # Windows consoles default to an encoding that can't print most titles.
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(prog="resourceful", description=__doc__)
    commands = parser.add_subparsers(required=True, metavar="command")

    mcp = commands.add_parser("mcp", help="run the MCP server over stdio")
    mcp.set_defaults(run=_mcp)

    setup = commands.add_parser("setup", help="download the browser and speech model up front")
    setup.set_defaults(run=_setup)

    find = commands.add_parser("find", help="search resources, or list them all")
    find.add_argument("query", nargs="*")
    find.set_defaults(run=_find)

    use = commands.add_parser("use", help="run a resource and print JSON")
    use.add_argument("name")
    use.add_argument("params", nargs="*", metavar="key=value")
    use.add_argument("--json", help="params as one JSON object")
    use.add_argument("--dir", help="where files go, instead of RESOURCEFUL_DIR")
    use.set_defaults(run=_use)

    check = commands.add_parser("check", help="test resources against the real websites")
    check.add_argument("names", nargs="*", help="only these resources")
    check.add_argument("--markdown", action="store_true", help="print a report table")
    check.set_defaults(run=_check)

    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
