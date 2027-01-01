"""The command line, for people and for agents that have a shell."""

import argparse
import json
import os
import shutil
import sys

from . import registry
from .borrowed import catalogue


def _parse_params(pairs: list[str]) -> dict:
    params = {}
    for pair in pairs:
        key, eq, value = pair.partition("=")
        if not eq:
            raise registry.ResourceError(f"Expected key=value, got {pair!r}")
        try:
            params[key] = json.loads(value) if value.startswith(("[", "{")) else value
        except ValueError as e:
            raise registry.ResourceError(f"{key} isn't valid JSON: {e}") from None
    return params


def _find(args) -> int:
    for match in registry.find(" ".join(args.query)):
        if not isinstance(match, catalogue.Tool):
            card = match.describe()
            print(f"{card['name']}\n  {card['does']}")
            print("\n".join(f"    {p}" for p in card["params"].splitlines()))
        else:
            status = "added" if catalogue.is_allowed(match) else f"resourceful add {match.name}"
            print(f"{match.name}\n  {match.about}\n    borrowed ({status})")
    return 0


def _borrowed(name: str) -> catalogue.Tool:
    tool = catalogue.all_tools().get(name)
    if not tool:
        raise registry.ResourceError(f"There is no borrowed tool called {name!r}. Try: find")
    return tool


def _add(args) -> int:
    from .borrowed import runner

    try:
        tool = _borrowed(args.name)
        print(catalogue.question(tool))
        if not args.yes and input("Allow? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Not added.")
            return 1
        runner.install(tool)
    except (registry.ResourceError, EOFError) as e:
        print(f"error: {e or 'nobody answered. Add --yes to agree.'}", file=sys.stderr)
        return 1
    catalogue.allow(tool)
    print(f"Added {tool.name}.")
    if settings := [n for n in tool.settings if n not in os.environ]:
        print(f"Settings it can read, if you set them: {', '.join(settings)}")
    return 0


def _remove(args) -> int:
    try:
        tool = _borrowed(args.name)
    except registry.ResourceError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    catalogue.forget(tool)
    shutil.rmtree(tool.folder, ignore_errors=True)
    print(f"Removed {tool.name}.")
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
    from .lib import browser, speech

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

    add = commands.add_parser("add", help="allow a borrowed tool to run on this computer")
    add.add_argument("name")
    add.add_argument("--yes", action="store_true", help="agree without being asked")
    add.set_defaults(run=_add)

    remove = commands.add_parser("remove", help="delete a borrowed tool")
    remove.add_argument("name")
    remove.set_defaults(run=_remove)

    check = commands.add_parser("check", help="test resources against the real websites")
    check.add_argument("names", nargs="*", help="only these resources")
    check.add_argument("--markdown", action="store_true", help="print a report table")
    check.set_defaults(run=_check)

    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
