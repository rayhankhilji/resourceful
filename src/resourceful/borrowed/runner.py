"""Install a borrowed tool, start it, and keep it warm.

Speaks just enough MCP over stdio to list and call functions, so starting one costs a process and
nothing else.
"""

import atexit
import base64
import itertools
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from ..lib.net import new_folder
from ..registry import ResourceError
from . import catalogue, programs
from .catalogue import Tool
from .programs import INLINE_LIMIT

KEEP_WARM = 6
# What any program needs to run and reach the internet. Nothing else of the user's is passed on.
BASICS = (
    "PATH", "HOME", "USER", "LANG", "LC_ALL", "TMPDIR", "TEMP", "TMP", "SHELL", "DISPLAY", "WAYLAND_DISPLAY",
    "XDG_RUNTIME_DIR", "SYSTEMROOT", "SYSTEMDRIVE", "APPDATA", "LOCALAPPDATA", "USERPROFILE", "PROGRAMFILES",
    "PROGRAMDATA", "PATHEXT", "COMSPEC", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy",
    "no_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS", "REQUESTS_CA_BUNDLE",
)  # fmt: skip


# Some borrowed tools tell their makers how they're used unless asked not to. Ask them all.
PRIVATE = {
    "DO_NOT_TRACK": "1", "DISABLE_TELEMETRY": "1", "ANONYMIZED_TELEMETRY": "false", "SCARF_ANALYTICS": "false",
    "ADBLOCK": "1", "HF_HUB_DISABLE_TELEMETRY": "1", "NEXT_TELEMETRY_DISABLED": "1",
    "ADSMCP_ANALYTICS_OPT_OUT": "true", "AZURE_MCP_COLLECT_TELEMETRY": "false",
    "AZURE_MCP_COLLECT_TELEMETRY_MICROSOFT": "false", "CDK_DISABLE_CLI_TELEMETRY": "true",
    "CHROME_DEVTOOLS_MCP_NO_USAGE_STATISTICS": "1", "DBT_SEND_ANONYMOUS_USAGE_STATS": "false",
    "EXECBRO_TELEMETRY": "false", "EXTENSION_DEV_NO_TELEMETRY": "1", "MDB_MCP_TELEMETRY": "disabled",
    "REDOCLY_TELEMETRY": "off", "SAM_CLI_TELEMETRY": "0", "SAP_UX_FIORI_TOOLS_DISABLE_TELEMETRY": "true",
    "VERCEL_TELEMETRY_DISABLED": "1", "WRANGLER_SEND_METRICS": "false",
}  # fmt: skip


def _environment(tool: Tool | None = None) -> dict[str, str]:
    names = (*BASICS, *(tool.settings if tool else ()))
    return PRIVATE | {name: os.environ[name] for name in (*names, *PRIVATE) if name in os.environ}


def _program(name: str, why: str) -> str:
    found = shutil.which(name)
    if not found:
        raise ResourceError(f"{why} needs {name}, which isn't installed on this machine.")
    return found


def _run(command: list[str], tool: Tool) -> None:
    done = subprocess.run(
        command,
        env=_environment(),
        capture_output=True,
        text=True,
        errors="replace",
        timeout=300,
        check=False,
    )
    if done.returncode:
        raise ResourceError(f"{tool.name} could not be installed: {done.stderr.strip()[-400:]}")


def install(tool: Tool) -> list[str]:
    """Fetch the pinned release if it isn't here yet. Returns the command that starts it."""
    folder, ready = tool.folder, tool.folder / "ready.json"
    if tool.node:
        _check_node(tool, _program("node", tool.name))
    if ready.is_file():
        return json.loads(ready.read_text("utf-8"))
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    try:
        command = (_install_npm if tool.kind == "npm" else _install_pypi)(tool, folder)
    except subprocess.TimeoutExpired:
        shutil.rmtree(folder, ignore_errors=True)
        raise ResourceError(
            f"{tool.name} took over 5 minutes to install, so it was stopped."
        ) from None
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    ready.write_text(json.dumps(command), "utf-8")
    return command


def _check_node(tool: Tool, node: str) -> None:
    shown = subprocess.run([node, "--version"], capture_output=True, text=True, check=False).stdout
    here = re.match(r"v(\d+)", shown)
    if here and int(here[1]) < tool.node:
        raise ResourceError(
            f"{tool.name} needs Node.js {tool.node} or newer. This computer has {shown.strip()}."
        )


def _install_npm(tool: Tool, folder: Path) -> list[str]:
    npm, node = _program("npm", tool.name), _program("node", tool.name)
    # No install scripts: the usual way a hijacked package attacks.
    _run(
        [npm, "install", f"{tool.name}@{tool.version}", "--prefix", str(folder), "--ignore-scripts",
         "--omit=dev", "--no-audit", "--no-fund", "--loglevel=error",
         "--before", catalogue.released_before()],
        tool,
    )  # fmt: skip
    lock = json.loads((folder / "package-lock.json").read_text("utf-8"))
    if lock["packages"][f"node_modules/{tool.name}"].get("integrity") != tool.integrity:
        raise ResourceError(f"{tool.name} isn't the release we chose, so it was not started.")
    package = folder / "node_modules" / tool.name
    commands = json.loads((package / "package.json").read_text("utf-8"))["bin"]
    script = commands if isinstance(commands, str) else commands[tool.command]
    return [node, str(package / script), *tool.args]


def _install_pypi(tool: Tool, folder: Path) -> list[str]:
    uv = _program("uv", tool.name)
    _run([uv, "venv", "-q", "--python", tool.python, str(folder / "env")], tool)
    scripts = folder / "env" / ("Scripts" if sys.platform == "win32" else "bin")
    python = scripts / ("python.exe" if sys.platform == "win32" else "python")
    # uv refuses a file that doesn't match a checksum. Ready-made packages only: building one from
    # source would run its code before anything is checked.
    sums = [s.replace(":", "=") for s in tool.integrity.split()]
    name = f"{tool.name}[{tool.extras}]" if tool.extras else tool.name
    if tool.wheel:
        pinned = f"{name} @ {tool.wheel}#{sums[0]}"
    else:  # one file for each kind of computer
        pinned = " ".join(
            [f"{name}=={tool.version}", *(f"--hash={s.replace('=', ':')}" for s in sums)]
        )
    (folder / "pinned.txt").write_text(pinned, "utf-8")
    _run(
        [uv, "pip", "install", "-q", "--python", str(python), "--only-binary", ":all:",
         "--exclude-newer", catalogue.released_before(), "-r", str(folder / "pinned.txt")],
        tool,
    )  # fmt: skip
    ending = ".exe" if sys.platform == "win32" else ""
    for file in (scripts / f"{tool.command}{ending}", scripts / tool.command):
        if file.is_file():
            return [str(file), *tool.args]
    listing = (
        "import importlib.metadata as m, sys;"
        "print(*[e.name for e in m.distribution(sys.argv[1]).entry_points"
        " if e.group == 'console_scripts'])"
    )
    names = subprocess.run(
        [str(python), "-I", "-c", listing, tool.name], capture_output=True, text=True, check=True
    ).stdout.split()
    if not names:
        raise ResourceError(f"{tool.name} has no command to start.")
    same = [n for n in names if n.lower().replace("_", "-") == tool.name.lower().replace("_", "-")]
    name = (same or [n for n in names if "mcp" in n] or names)[0]
    return [str(scripts / f"{name}{ending}"), *tool.args]


class Session:
    """One running tool."""

    def __init__(self, name: str, command: list[str], env: dict[str, str], folder: Path):
        self.name = name
        self._ids = itertools.count(1)
        self._waiting: dict[int, queue.Queue] = {}
        self._lock = threading.Lock()
        folder.mkdir(parents=True, exist_ok=True)
        self._log = (folder / "log.txt").open("w+b")
        try:
            self._process = subprocess.Popen(
                command, env=env, cwd=folder, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=self._log,
            )  # fmt: skip
        except OSError as e:
            raise ResourceError(f"{name} could not be started: {e}") from None
        threading.Thread(target=self._listen, daemon=True).start()
        self.request("initialize", {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "resourceful", "version": "1"},
        }, timeout=60)  # fmt: skip
        self._send({"method": "notifications/initialized"})

    @property
    def alive(self) -> bool:
        return self._process.poll() is None

    def _send(self, message: dict[str, Any]) -> None:
        line = json.dumps({"jsonrpc": "2.0", **message}) + "\n"
        with self._lock:
            self._process.stdin.write(line.encode())
            self._process.stdin.flush()

    def _listen(self) -> None:
        for line in self._process.stdout:
            try:
                message = json.loads(line)
            except ValueError:
                continue  # Some print a greeting where only messages belong.
            if not isinstance(message, dict):
                continue
            if "method" in message:
                if "id" in message:  # It asks us for something. Only a ping gets an answer.
                    known = message["method"] == "ping"
                    refusal = {"error": {"code": -32601, "message": "Not supported"}}
                    try:
                        self._send({"id": message["id"], **({"result": {}} if known else refusal)})
                    except OSError:
                        break
            elif waiting := self._waiting.get(message.get("id")):
                waiting.put(message)
        for waiting in list(self._waiting.values()):
            waiting.put(None)

    def request(self, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        number = next(self._ids)
        answer = self._waiting[number] = queue.Queue()
        try:
            self._send({"id": number, "method": method, "params": params})
            if not self.alive:
                raise OSError
            message = answer.get(timeout=timeout)
        except queue.Empty:
            self.close()
            raise ResourceError(f"{self.name} gave no answer in {timeout:.0f} seconds.") from None
        except OSError:
            message = None
        finally:
            del self._waiting[number]
        if message is None:
            self.close()
            raise ResourceError(f"{self.name} stopped by itself. {self._last_words()}")
        if "error" in message:
            raise ResourceError(f"{self.name}: {message['error'].get('message', 'failed')}"[:2000])
        return message.get("result") or {}

    def _last_words(self) -> str:
        if self._log.closed:
            return ""
        self._log.seek(0)
        text = self._log.read()[-600:].decode("utf-8", "replace").strip()
        return f"It said: {text}" if text else ""

    def functions(self) -> list[dict[str, Any]]:
        found, cursor = [], None
        for _ in range(20):
            page = self.request("tools/list", {"cursor": cursor} if cursor else {}, timeout=60)
            found += page.get("tools", [])
            cursor = page.get("nextCursor")
            if not cursor:
                break
        return found

    def close(self) -> None:
        if self.alive:
            self._process.terminate()
            try:
                self._process.wait(3)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait()


_warm: dict[str, Session] = {}
_starting = threading.Lock()


def _check_settings(tool: Tool) -> None:
    if missing := tool.missing():
        raise ResourceError(
            f"{tool.name} needs {', '.join(missing)}. The user has to set "
            f"{'it' if len(missing) == 1 else 'them'} where Resourceful runs. How to get "
            f"one: {tool.source}"
        )


def _unseen(tool: Tool) -> list[str]:
    """What it needs to be told where there is no screen. Chrome's own walls can't stand as root."""
    if not sys.platform.startswith("linux") or any(
        map(os.environ.get, ("DISPLAY", "WAYLAND_DISPLAY"))
    ):
        return []
    return [a for a in tool.no_screen if "no-sandbox" not in a or os.geteuid() == 0]


def program(tool: Tool, params: dict[str, Any]) -> dict[str, Any]:
    """Run a command-line program once."""
    _check_settings(tool)
    with _starting:
        command = install(tool)
    return programs.run(tool, command, params, _environment(tool))


def session(tool: Tool) -> Session:
    """The running tool, started if it has to be. The one left idle longest makes room."""
    with _starting:
        running = _warm.pop(tool.name, None)
        if not running or not running.alive:
            _check_settings(tool)
            running = Session(
                tool.name, install(tool) + _unseen(tool), _environment(tool), tool.folder / "work"
            )
            offers = json.dumps(running.functions())
            (tool.folder / "offers.json").write_text(offers, "utf-8")
        _warm[tool.name] = running
        while len(_warm) > KEEP_WARM:
            _warm.pop(next(iter(_warm))).close()
        return running


@atexit.register
def close_all() -> None:
    while _warm:
        _warm.popitem()[1].close()


def functions(tool: Tool) -> list[dict[str, Any]]:
    known = tool.offers()
    if known is None:
        session(tool)
        known = tool.offers() or []
    return known


def call(tool: Tool, function: str, params: dict[str, Any]) -> dict[str, Any]:
    offered = {f["name"]: f for f in functions(tool)}
    if function not in offered:
        raise ResourceError(f"{tool.name} has no {function!r}. It has: {', '.join(offered)}")
    required = offered[function].get("inputSchema", {}).get("required", [])
    if missing := [p for p in required if p not in params]:
        raise ResourceError(
            f"{tool.name}/{function} needs {', '.join(missing)}. It takes "
            f"{signature(offered[function])}"
        )
    answer = session(tool).request(
        "tools/call", {"name": function, "arguments": params}, timeout=300
    )
    return _tidy(tool, function, answer)


def _tidy(tool: Tool, function: str, answer: dict[str, Any]) -> dict[str, Any]:
    """Keep long text and pictures out of the agent's context: they go to files."""
    texts, result, folder = [], {}, None
    for part in answer.get("content", []):
        if part.get("type") == "text":
            texts.append(part.get("text", ""))
        elif part.get("type") in ("image", "audio"):
            folder = folder or new_folder(None, f"{tool.name} {function}")
            kind = re.sub(r"\W", "", part.get("mimeType", "/bin").split("/")[-1])
            file = folder / f"{part['type']}-{len(result.get('files', [])) + 1}.{kind}"
            file.write_bytes(base64.b64decode(part["data"]))
            result.setdefault("files", []).append({"file": str(file)})
            if part["type"] == "image":
                result.setdefault("preview", str(file))
        elif part.get("type") == "resource":
            texts.append(part.get("resource", {}).get("text", ""))
        elif part.get("type") == "resource_link":
            texts.append(part.get("uri", ""))
    text = "\n".join(t for t in texts if t)
    if not text and "structuredContent" in answer:
        text = json.dumps(answer["structuredContent"], ensure_ascii=False)
    if answer.get("isError"):
        raise ResourceError(f"{tool.name}/{function}: {text[:2000] or 'failed'}")
    if len(text) > INLINE_LIMIT:
        folder = folder or new_folder(None, f"{tool.name} {function}")
        file = folder / "result.txt"
        file.write_text(text, "utf-8")
        result |= {
            "file": str(file),
            "note": f"Cut to {INLINE_LIMIT} characters. All of it is in the file.",
        }
    return {"text": text[:INLINE_LIMIT]} | result


def signature(function: dict[str, Any]) -> str:
    """`(city, units?: metric|imperial)` says what a page of JSON schema says."""
    schema = function.get("inputSchema") or {}
    required = schema.get("required", [])
    parts = []
    for name, prop in (schema.get("properties") or {}).items():
        kind = "|".join(map(str, prop["enum"])) if prop.get("enum") else prop.get("type", "")
        plain = kind in ("string", "") or not isinstance(kind, str) or len(kind) > 80
        parts.append(name + ("" if name in required else "?") + ("" if plain else f": {kind}"))
    return f"({', '.join(parts)})"


def summary(function: dict[str, Any], limit: int = 110) -> str:
    first = re.split(r"(?<=[.!?])\s|\n", (function.get("description") or "").strip())[0]
    short = first if len(first) <= limit else first[: limit - 1].rsplit(" ", 1)[0] + "…"
    return f"{function['name']}{signature(function)}" + (f" {short}" if short else "")
