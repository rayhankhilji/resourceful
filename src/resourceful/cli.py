"""The command line, for people and for agents that have a shell."""

import argparse
import json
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="resourceful", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("mcp", help="run the MCP server over stdio")
    find = commands.add_parser("find", help="search resources, or list them all")
    find.add_argument("query", nargs="*")
    use = commands.add_parser("use", help="run a resource and print JSON")
    use.add_argument("name")
    use.add_argument("params", nargs="*", metavar="key=value")
    args = parser.parse_args(argv)

    if args.command == "mcp":
        from .server import server

        server.run()
    elif args.command == "find":
        for r in registry.find(" ".join(args.query)):
            print(f"{r.name}\n  {r.summary}")
            for name, prop in r.describe()["params"].items():
                default = "required" if prop["required"] else f"default {prop.get('default')}"
                print(f"    {name} ({default}): {prop.get('description', '')}")
    else:
        try:
            result = registry.use(args.name, _parse_params(args.params))
        except (registry.ResourceError, json.JSONDecodeError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
