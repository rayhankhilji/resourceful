"""What can be borrowed, and what the user has agreed to."""

import functools
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

CATALOGUE = Path(__file__).with_name("catalogue.json")


def home() -> Path:
    """Where borrowed tools and the user's choices are kept."""
    return Path(os.environ.get("RESOURCEFUL_HOME") or Path.home() / ".resourceful").expanduser()


@dataclass(frozen=True)
class Tool:
    name: str
    kind: str  # npm or pypi
    category: str
    about: str
    author: str
    source: str
    version: str
    integrity: str
    command: str
    args: tuple[str, ...] = ()
    settings: dict[str, bool] = field(default_factory=dict)  # name -> required
    advertises: tuple[str, ...] = ()
    wheel: str = ""

    @property
    def folder(self) -> Path:
        safe = self.name.replace("@", "").replace("/", "--")
        return home() / "borrowed" / f"{self.kind}-{safe}-{self.version}"

    def offers(self) -> list[dict[str, Any]] | None:
        """The functions it listed the last time it ran, if it ever has."""
        try:
            return json.loads((self.folder / "offers.json").read_text("utf-8"))
        except (OSError, ValueError):
            return None

    def keys(self) -> list[str]:
        """Settings that look like an account is involved, and aren't set."""
        secret = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|CLIENT_ID")
        return [n for n in self.settings if secret.search(n) and n not in os.environ][:3]

    def missing(self) -> list[str]:
        return [name for name, needed in self.settings.items() if needed and name not in os.environ]


@functools.cache
def _file() -> dict[str, Any]:
    return json.loads(CATALOGUE.read_text("utf-8"))


def released_before() -> str:
    """Nothing newer than this is installed, so a hijacked release can't slip in."""
    return _file()["released_before"]


@functools.cache
def all_tools() -> dict[str, Tool]:
    tools = {}
    for row in _file()["tools"]:
        row = row | {k: tuple(row.get(k, ())) for k in ("args", "advertises")}
        tools[row["name"]] = Tool(**row)
    return tools


def _choices() -> Path:
    return home() / "allowed.json"


def _allowed() -> dict[str, str]:
    try:
        return json.loads(_choices().read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def is_allowed(tool: Tool) -> bool:
    """Agreement covers one release. A new version asks again."""
    return _allowed().get(tool.name) == tool.integrity


def allow(tool: Tool) -> None:
    _save(_allowed() | {tool.name: tool.integrity})


def forget(tool: Tool) -> None:
    _save({name: pin for name, pin in _allowed().items() if name != tool.name})


def _save(allowed: dict[str, str]) -> None:
    file = _choices()
    file.parent.mkdir(parents=True, exist_ok=True)
    new = file.with_suffix(".new")
    new.write_text(json.dumps(allowed, indent=2), "utf-8")
    new.replace(file)


def question(tool: Tool) -> str:
    """What the user is agreeing to, in full."""
    by = f" by {tool.author}" if tool.author else ""
    return (
        f"Let your agent use {tool.name}{by}? {tool.about} "
        f"It's other people's open source code ({tool.source}), which Resourceful has not tested. "
        f"It will run on this computer with the same access to your files and the internet that "
        f"you have. Version {tool.version}, MIT licensed."
    )
