"""Build the tool catalogue from what npm and PyPI publish. Downloads and runs no package.

python scripts/catalogue/choose.py npm.json reg.json [--review]

picks.json       what we chose: category, then where it is published, then names
descriptions.json  what each does, in our words
details.json     what reading the published page can't tell us reliably: how to start a server, and for
                 a command-line program its command, example, needs, settings and extras
"""

import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

# Two weeks for a hijacked release to be noticed before we would pin it.
BEFORE = (datetime.now(UTC) - timedelta(days=14)).date().isoformat()
# Not in an all-purpose toolbox: moving money, attacking things, dodging bot checks, bulk posting.
UNWANTED = re.compile(
    r"wallet|crypto|blockchain|solana|ethereum|bitcoin|web3|defi\b|\bnft|on-?chain|trading|trader|"
    r"polymarket|betting|gambl|casino|private.?key|"
    r"pentest|exploit|metasploit|red.?team|offensive|malware|payload|osint|\bdox|"
    r"captcha|stealth|undetect|anti.?bot|bypass|proxy rotat|residential prox|"
    r"auto.?post|mass.?(mail|dm|messag)|growth hack|lead gen|cold (email|outreach)|"
    r"\bporn|nsfw|\bsex",
    re.IGNORECASE,
)
# Building blocks for making servers, and wrappers around other servers, rather than tools.
NOT_TOOLS = re.compile(
    r"\bsdk\b|boilerplate|template|starter|scaffold|framework for|create-mcp|inspector|mcp client|"
    r"gateway|proxy|aggregator|middleware|types for|eslint|test(ing)? (utilit|framework)|"
    r"registry client|example server|hello.?world|plugin for (vite|webpack)|deprecated",
    re.IGNORECASE,
)
# Published for one operating system, for a client, or for people building servers.
NOT_SERVERS = re.compile(
    r"-(linux|win32|darwin)-(x64|arm64)|\bclient\b|\badapter\b|\blogger\b|\bevals?\b|orchestrat|"
    r"author mcp|build(ing)? mcp|mcp servers\b|runtime and cli|linter for|swarm|reverse engineer|"
    r"paid human|go-to-market|work email|verify emails|sidebar agent",
    re.IGNORECASE,
)
SERVER = re.compile(r"\bmcp\b|model context protocol", re.IGNORECASE)
PLACEHOLDER = re.compile(
    r"your|<|>|\$|\{|xxx|path/|\.\.\.|example|C:|^/|key|token|secret|@latest$", re.IGNORECASE
)
ENV_NAME = re.compile(r'"([A-Z][A-Z0-9_]{2,60})"\s*:\s*"')
# Files that fit the Python we install, on the computers people have.
WHEEL = re.compile(
    r"-(py2\.py3|py3|cp312|cp3\d+-abi3)-.*(none-any|manylinux\S*_(x86_64|aarch64)|macosx_\S+|win_(amd64|arm64))"
    r"\.whl$"
)
TOOL_NAME = re.compile(r"`([a-z][a-z0-9]*(?:[_-][a-z0-9]+){1,5})(?:\([^`]*\))?`")
# Open source that anyone may use for anything. Copyleft is fine too, but is left for later.
FREE = re.compile(
    r"MIT|MIT-0|Apache-2\.0|BSD-[23]-Clause|ISC|0BSD|Unlicense|BlueOak-1\.0\.0|CC0-1\.0|Zlib|PSF-2\.0"
)
SPELLINGS = {
    "mit license": "MIT", "the mit license": "MIT", "apache 2.0": "Apache-2.0", "apache 2": "Apache-2.0",
    "apache-2": "Apache-2.0", "apache2": "Apache-2.0", "apache license 2.0": "Apache-2.0",
    "apache license, version 2.0": "Apache-2.0", "apache license version 2.0": "Apache-2.0",
    "apache software license": "Apache-2.0", "bsd": "BSD-3-Clause", "bsd license": "BSD-3-Clause",
    "bsd 3-clause": "BSD-3-Clause", "3-clause bsd": "BSD-3-Clause", "bsd 3-clause license": "BSD-3-Clause",
    "isc license": "ISC", "isc license (iscl)": "ISC", "the unlicense (unlicense)": "Unlicense",
}  # fmt: skip
INSTALL_SCRIPTS = {"preinstall", "install", "postinstall"}


def fetch(url: str) -> dict | None:
    for attempt in range(4):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "resourceful-catalog"})
            return json.load(urllib.request.urlopen(request, timeout=30))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
        except (OSError, ValueError):
            pass
        time.sleep(2 * (attempt + 1))
    return None


def licence(text: str | None) -> str | None:
    """Its short name if it is one we borrow under."""
    text = (text or "").strip()
    text = SPELLINGS.get(text.lower(), text).strip("()")
    parts = re.split(r" (?:OR|AND) ", text)
    enough = any if " OR " in text else all
    return text if enough(FREE.fullmatch(p) for p in parts) else None


def command_name(package: str, names: list[str]) -> str:
    short = package.split("/")[-1].lower().replace("_", "-")
    same = [n for n in names if n.lower().replace("_", "-") == short]
    return (same or [n for n in names if "mcp" in n.lower()] or names)[0]


def documented(readme: str, package: str, command: str) -> dict | None:
    """How the author says to start it: arguments, settings, and the tools they advertise."""
    ours = re.compile(rf"{re.escape(package)}(@[\w.^~-]+|==[\w.]+)?")
    ways, settings = [], []
    for block in re.finditer(r'"command"\s*:\s*"([^"]+)"', readme):
        nearby = readme[block.start() : block.start() + 900].split('"command"')[1]
        listed = re.search(r'"args"\s*:\s*\[(.*?)\]', nearby, re.DOTALL)
        args = re.findall(r'"((?:[^"\\]|\\.)*)"', listed[1]) if listed else []
        at = next((i for i, a in enumerate(args) if ours.fullmatch(a) or a == command), None)
        if at is None and block[1] != command:
            continue
        ways.append(args if at is None else args[at + 1 :])
        settings += ENV_NAME.findall(nearby)
    for line in re.finditer(
        rf"(?:npx(?: -y| --yes)?|uvx) {re.escape(package)}(?:@[\w.]+)?([^\n`\"']*)", readme
    ):
        ways.append(line[1].split("#")[0].split())
    clean = [w for w in ways if not any(PLACEHOLDER.search(a) for a in w) and len(w) < 5]
    if not clean:
        return None
    usual = max(clean, key=lambda w: (clean.count(w), -len(w)))
    tools = list(dict.fromkeys(TOOL_NAME.findall(readme)))
    return {"args": usual, "settings": list(dict.fromkeys(settings)), "tools": tools[:60]}


def with_start(item: dict, readme: str) -> dict | str:
    ours = item["details"]
    start = None if "example" in ours else documented(readme, item["name"], item["command"])
    # The registry entry is the author's own too, when it needs no arguments.
    if not start and not ours and (not item["listed"] or item["has_args"]):
        return "start not documented"
    start = start or {"args": [], "settings": [], "tools": []}
    declared = {v["name"]: bool(v.get("isRequired")) for v in item.pop("env") if v.get("name")}
    item.pop("has_args")
    return item | start | {"settings": {n: False for n in start["settings"]} | declared} | ours


def node_for(range_: str | None) -> int:
    """The oldest Node.js it says it works with, if that isn't an old one everybody has."""
    lowest = []
    for way in (range_ or "").split("||"):
        found = re.search(r"(?:>=?|\^|~|=|^)\s*v?(\d+)", way.strip())
        lowest.append(int(found[1]) if found else 0)
    return min(lowest) if min(lowest) > 20 else 0


def python_for(range_: str | None) -> str | None:
    """The Python to give it: the usual one, or a newer one if it insists."""
    for minor in (12, 13, 14):
        rules = re.findall(r"(>=|<=|<|>|~=)\s*3\.(\d+)(\.\d+)?", range_ or "")
        fits = {
            ">=": int.__ge__,
            "~=": int.__ge__,
            ">": int.__ge__,
            "<": int.__lt__,
            "<=": int.__le__,
        }
        if all(
            fits[sign](minor, int(n) + (sign == "<" and bool(patch))) for sign, n, patch in rules
        ):
            return f"3.{minor}"
    return None


def address(repository: dict | str | None) -> str:
    found = repository.get("url", "") if isinstance(repository, dict) else repository or ""
    return re.sub(r"^(github:)?(?=[\w-]+/[\w.-]+$)", "github.com/", found)


def code_home(info: dict) -> str:
    """Where its code lives, or else its website."""
    links = [*(info.get("project_urls") or {}).values(), info.get("home_page") or ""]
    code = [
        u for u in links if re.match(r"https?://(www\.)?(github|gitlab|codeberg)\.\w+/[^/]+/.", u)
    ]
    found = (code or [u for u in links if u] or [f"https://pypi.org/project/{info['name']}/"])[0]
    return re.sub(r"(github\.com/[^/]+/[^/#?]+).*", r"\1", found)


def newest(times: dict[str, str], latest: str = "") -> str | None:
    """The highest finished version that is old enough. Not the last one by date: that may be a
    repair to an old version. And nothing above what its makers call the latest."""

    def order(version: str) -> tuple[int, ...]:
        return tuple(int(n) for n in version.split("."))

    plain = re.compile(r"\d+(\.\d+)*")
    fine = [v for v, t in times.items() if t < BEFORE and plain.fullmatch(v)]
    if plain.fullmatch(latest):
        fine = [v for v in fine if order(v) <= order(latest)]
    return max(fine, key=order, default=None)


def pin_npm(item: dict) -> dict | str:
    about = fetch("https://registry.npmjs.org/" + urllib.parse.quote(item["name"], safe="@"))
    if not about:
        return "not found"
    versions = about.get("versions", {})
    times = {v: t for v, t in about.get("time", {}).items() if v in versions}
    version = newest(times, about.get("dist-tags", {}).get("latest", ""))
    if not version:
        return "too new"
    release = versions[version]
    free = licence(release["license"] if isinstance(release.get("license"), str) else "")
    if not free:
        return f"licence {release.get('license')}"
    if INSTALL_SCRIPTS & set(release.get("scripts") or {}) or release.get("hasInstallScript"):
        return "runs scripts on install"
    if release.get("deprecated"):
        return "deprecated"
    commands = release.get("bin") or {}
    if isinstance(commands, str):
        commands = {item["name"].split("/")[-1]: commands}
    if not commands or not release["dist"].get("integrity"):
        return "no command"
    author = release.get("author") or {}
    pinned = item | {
        "version": version,
        "license": free,
        "command": command_name(item["name"], list(commands)),
        "integrity": release["dist"]["integrity"],
        "author": author.get("name", "") if isinstance(author, dict) else str(author),
        "node": node_for((release.get("engines") or {}).get("node"))
        if isinstance(release.get("engines"), dict)
        else 0,
        "repo": item["repo"]
        or address(release.get("repository"))
        or release.get("homepage")
        or f"npmjs.com/package/{item['name']}",
        "desc": about.get("description") or "",
    }
    if item["details"].get("command", pinned["command"]) not in commands:
        return "has no such command"
    return with_start(pinned, about.get("readme") or "")


def pin_pypi(item: dict) -> dict | str:
    about = fetch(f"https://pypi.org/pypi/{urllib.parse.quote(item['name'])}/json")
    if not about:
        return "not found"
    uploaded = {
        v: files[0]["upload_time_iso_8601"]
        for v, files in about["releases"].items()
        if files and not any(f["yanked"] for f in files)
    }
    version = newest(uploaded)
    if not version:
        return "too new"
    release = fetch(f"https://pypi.org/pypi/{urllib.parse.quote(item['name'])}/{version}/json")
    if not release:
        return "not found"
    info = release["info"]
    named = [c.split(" :: ")[-1] for c in info.get("classifiers") or [] if c.startswith("License")]
    named = [licence(c) for c in named if c != "OSI Approved"]
    first = (info.get("license") or "").strip().split("\n")[0]
    free = licence(info.get("license_expression")) or licence(first)
    if not free and not info.get("license_expression") and named and all(named):
        free = named[0]
    if not free:
        return f"licence {info.get('license_expression') or first[:40] or named}"
    wheels = [f for f in release["urls"] if WHEEL.search(f["filename"])]
    if not wheels:
        return "nothing ready-made"
    plain = [f for f in wheels if f["filename"].endswith("-none-any.whl")][:1]
    pinned = item | {
        "version": version,
        "license": free,
        "command": item["name"],
        # One file for every computer, or one for each kind.
        "wheel": plain[0]["url"] if plain else "",
        "integrity": " ".join("sha256:" + f["digests"]["sha256"] for f in plain or wheels),
        "author": info.get("author") or (info.get("author_email") or "").split("<")[0].strip(' "'),
        "repo": item["repo"] or code_home(info),
        "desc": info.get("summary") or "",
    }
    python = python_for(info.get("requires_python"))
    if not python:
        return f"needs Python {info['requires_python']}"
    return with_start(pinned, info.get("description") or "") | {"python": python}


def candidates(npm: dict, listed: list[dict]) -> tuple[list[dict], list[dict]]:
    entries = {(r["kind"], r["name"]): r for r in listed}
    chosen = []
    for p in npm.values():
        about = f"{p['name']} {p['desc']} {' '.join(p['kw'] or [])}"
        if (
            not licence(p["license"])
            or not p["repo"]
            or not SERVER.search(f"{p['name']} {p['desc']}")
        ):
            continue
        if UNWANTED.search(about) or NOT_TOOLS.search(f"{p['name']} {p['desc']}"):
            continue
        if NOT_SERVERS.search(f"{p['name']} {p['desc']}"):
            continue
        entry = entries.get(("npm", p["name"]))
        item = {k: p[k] for k in ("kind", "name", "desc", "repo", "downloads")}
        env, args = (entry["env"], entry["args"]) if entry else ([], [])
        chosen.append(item | {"env": env, "has_args": bool(args), "listed": bool(entry)})
    # Being in the official registry counts for something, being used counts for more.
    chosen.sort(key=lambda c: -c["downloads"] * (3 if c["listed"] else 1))
    python = {}
    for r in listed:
        about = f"{r['name']} {r['desc']}"
        if r["kind"] != "pypi" or not r["repo"]:
            continue
        if any(rule.search(about) for rule in (UNWANTED, NOT_TOOLS, NOT_SERVERS)):
            continue
        item = {k: r[k] for k in ("kind", "name", "desc", "repo", "env")}
        python[r["name"]] = item | {"has_args": bool(r["args"]), "downloads": 0, "listed": True}
    return chosen, list(python.values())


# Everything here is an MCP server. What matters is what comes after "A powerful MCP server for".
BOILERPLATE = re.compile(
    r"^(\W*(an?|the|official|comprehensive|powerful|enhanced|local|simple|typescript|npm|stdio|community-built|"
    r"open-source|production-ready|headless|clean|local-only|unofficial|ai-friendly|python|node\.js)\b)*[^.:]{0,14}?"
    r"\s*(model context protocol|mcp)( \(mcp\))?( stdio)?( server)?( implementation)?"
    r"(\s*(for|that|to|which|providing|exposing|gives|enabling|:|-|–|—))+\s*(interact(ing)? with )?(the )?",
    re.IGNORECASE,
)


def cleaned(text: str) -> str:
    text = re.sub(r"\[?!?\[[^\]]*\]\([^)]*\)\]?(\([^)]*\))?|<[^>]+>|https?://\S+", " ", text)
    text = " ".join(text.split()).strip(" -|:")
    text = BOILERPLATE.sub("", text, count=1)
    text = text[:1].upper() + text[1:]
    first = re.split(r"(?<=[.!?])\s", text)[0]
    text = first if len(first) > 40 else text
    text = text if len(text) <= 180 else text[:179].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return text if text.endswith((".", "…", "!", "?")) or not text else text + "."


def credit(author: str, source: str) -> str:
    """Who made it: the name they published, or the owner of the repository if they left a blank."""
    name = " ".join(re.sub(r"[<(].*", "", author).split())[:60]
    if name.lower() not in ("", "your name", "author", "claude code"):
        return name
    owner = re.match(r"https://(?:github|gitlab)\.com/([^/]+)", source)
    return owner[1] if owner else ""


def credits(rows: list[dict]) -> str:
    lines = [
        "# Borrowed tools",
        "",
        (
            f"{len(rows)} open source tools by other people, each under a licence that lets "
            "anyone use it for anything. Resourceful doesn't contain their code: each is downloaded from npm or PyPI, at the exact "
            "release listed here, the first time you agree to use it. We chose them by reading what "
            "their authors publish. We have not tested them all or reviewed their code."
        ),
        "",
        "Made one of these and want it changed or taken out? Open an issue.",
    ]
    for group in dict.fromkeys(r["category"] for r in rows):
        lines += [
            "",
            f"## {group}",
            "",
            "| Tool | What it does | By | Licence | Release |",
            "|---|---|---|---|---|",
        ]
        for r in (r for r in rows if r["category"] == group):
            about = r["about"].replace("|", "\\|")
            lines.append(
                f"| [{r['name']}]({r['source']}) | {about} | {r['author'] or '-'} | "
                f"{r.get('license', 'MIT')} | {r['version']} |"
            )
    return "\n".join(lines) + "\n"


def main() -> None:
    folder = Path(__file__).parent
    npm, listed = (json.loads(Path(p).read_text("utf-8")) for p in sys.argv[1:3])
    node, python = candidates(npm, listed)
    everything = {c["name"]: c for c in node + python}
    if sys.argv[3:] == ["--review"]:
        for c in everything.values():
            print(c["downloads"], c["name"], "|", c["desc"][:120])
        return
    picks, words, details = (
        json.loads((folder / f"{n}.json").read_text("utf-8"))
        for n in ("picks", "descriptions", "details")
    )
    category, wanted = {}, []
    for group, places in picks.items():
        for kind, names in places.items():
            for name in names:
                blank = {"kind": kind, "name": name, "repo": "", "env": [], "has_args": False}
                blank |= {"listed": False} | everything.get(name, {})
                wanted.append(blank | {"details": details.get(name, {})})
                category[name] = group
    with ThreadPoolExecutor(12) as pool:
        results = list(pool.map(lambda c: (pin_npm if c["kind"] == "npm" else pin_pypi)(c), wanted))
    rows = []
    for c, r in zip(wanted, results, strict=True):
        if isinstance(r, str):
            print("left out:", c["name"], "-", r)
            continue
        source = re.sub(r"^(git\+)?(git|ssh|http|https)://(git@)?|\.git$", "", r["repo"])
        source = "https://" + source.replace("github.com:", "github.com/")
        row = {
            "name": r["name"],
            "kind": r["kind"],
            "category": category[r["name"]],
            "about": words.get(r["name"]) or cleaned(r["desc"]),
            "author": credit(r["author"], source),
            "source": source,
            "version": r["version"],
            "integrity": r["integrity"],
            "command": r["command"],
            "args": r["args"],
            "settings": r["settings"],
            "advertises": r["tools"],
            "wheel": r.get("wheel", ""),
            "license": "" if r["license"] == "MIT" else r["license"],
            "example": r.get("example"),
            "needs": r.get("needs"),
            "extras": r.get("extras"),
            "no_screen": r.get("no_screen"),
            "node": r.get("node"),
            "python": "" if r.get("python", "3.12") == "3.12" else r["python"],
        }
        rows.append({k: v for k, v in row.items() if v or k in ("about", "author")})
    rows.sort(key=lambda r: (r["category"], r["name"].lower()))
    target = folder.parents[1] / "src/resourceful/borrowed/catalogue.json"
    lines = ",\n".join(json.dumps(r, ensure_ascii=False) for r in rows)
    target.write_text(f'{{"released_before": "{BEFORE}", "tools": [\n{lines}\n]}}\n', "utf-8")
    (folder.parents[1] / "BORROWED.md").write_text(credits(rows), "utf-8")
    print(len(rows), "tools,", target.stat().st_size // 1000, "KB")


if __name__ == "__main__":
    main()
