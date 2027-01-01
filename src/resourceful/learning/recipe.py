"""A learned tool is one of these: a small file of plain data that says where to look and nothing else.

It can't run code or read files, and it can only visit the site it was made for. So one from a
stranger is safe to open, and its `facts` let any machine test it before believing it.
"""

import functools
import json
import re
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..borrowed.catalogue import home
from ..registry import ResourceError
from .load import site

SHIPPED = Path(__file__).parents[1] / "learned"
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,79}")
FIELD = re.compile(r"[A-Za-z_][\w -]{0,39}")
STEPS = ("id", "label", "opens", "child", "up", "sib", "follow", "class", "attr", "tag")


@dataclass(frozen=True, eq=False)
class Recipe:
    name: str
    like: str  # The page it was taught on.
    fields: dict[str, dict[str, Any]]
    rows: dict[str, Any] | None = None  # Set when a page holds many records.
    way: str = "page"  # Or "browser", or "data" for the addresses below.
    data: tuple[str, ...] = ()
    facts: tuple[dict[str, Any], ...] = ()  # {"url", "values"}: public answers it got right.
    made: str = ""
    proven: str = ""  # When its facts were last checked.
    mended: tuple[dict[str, Any], ...] = field(default=())

    @property
    def site(self) -> str:
        return site(self.like)

    @property
    def about(self) -> str:
        names = ", ".join(self.fields)
        if self.rows:
            return f"Lists {names} from pages like {self.like}"
        return f"Reads {names} from pages like {self.like}"

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "does": self.about,
            "params": "urls: pages of this kind (list)\nsave?: write a spreadsheet, default false",
        }


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def days_since(when: str) -> float:
    try:
        return (datetime.now(UTC) - datetime.fromisoformat(when)).total_seconds() / 86400
    except ValueError:
        return 1e9


def _bad(why: str) -> ResourceError:
    return ResourceError(f"This isn't a learned tool Resourceful can trust: {why}.")


def parse(raw: Any) -> Recipe:
    """Check every part, because the file may come from anyone."""
    if not isinstance(raw, dict) or not isinstance(raw.get("fields"), dict):
        raise _bad("it has no fields")
    known = {k: raw[k] for k in Recipe.__dataclass_fields__ if k in raw}
    try:
        made = Recipe(**{k: tuple(v) if isinstance(v, list) else v for k, v in known.items()})
        texts = (made.name, made.like, made.way, made.made, made.proven, *made.data)
        if not all(isinstance(t, str) and len(t) < 2000 for t in texts):
            raise _bad("a text is missing or too long")
        if not NAME.fullmatch(made.name):
            raise _bad("its name may only have small letters, numbers and dashes")
        if not re.match(r"https?://[\w.-]+", made.like) or not made.site:
            raise _bad("it doesn't say which page it was made for")
        if re.search(r"[\s<>\"]", made.like) or made.way not in ("page", "browser", "data"):
            raise _bad("its address is odd")
        if len(made.data) > 5 or any(site(d) != made.site for d in made.data):
            raise _bad("it wants to visit another site")
        if any(site(f["url"]) != made.site or not isinstance(f["values"], (dict, list))
               for f in made.facts):  # fmt: skip
            raise _bad("its facts are from another site")
        if not 0 < len(made.fields) <= 40 or len(made.facts) > 20:
            raise _bad("it is too big")
        for name, value in made.fields.items():
            if not FIELD.fullmatch(name):
                raise _bad(f"{name[:40]!r} can't be a field name")
            if len(value["programs"]) > 8:
                raise _bad("it is too big")
            for program in value["programs"]:
                _check_program(program["do"])
        if made.rows:
            _check_program({"at": made.rows.get("in", []), **made.rows})
    except (TypeError, KeyError, AttributeError, ValueError) as e:
        raise _bad(f"it is damaged ({type(e).__name__})") from None
    return made


def _check_program(program: dict[str, Any]) -> None:
    steps = program.get("at", [])
    if len(steps) > 25 or sum(s == "*" for s in steps) > 2 or len(json.dumps(program)) > 4000:
        raise _bad("it asks for too much work")
    if "json" not in program:
        for step in steps:
            if not isinstance(step, dict) or not set(step) & set(STEPS):
                raise _bad("it has a step that doesn't exist")
            if not all(isinstance(step.get(k, 0), int) for k in ("n", "up", "sib")):
                raise _bad("it has a step that makes no sense")


def dump(recipe: Recipe) -> dict[str, Any]:
    return {k: v for k in Recipe.__dataclass_fields__ if (v := getattr(recipe, k)) or k == "fields"}


def folder() -> Path:
    return home() / "learned"


def save(recipe: Recipe) -> Path:
    parse(json.loads(json.dumps(dump(recipe))))
    file = folder() / f"{recipe.name}.json"
    file.parent.mkdir(parents=True, exist_ok=True)
    new = file.with_suffix(".new")
    new.write_text(json.dumps(dump(recipe), ensure_ascii=False, indent=1), "utf-8")
    new.replace(file)
    return file


@functools.cache
def _read(file: Path, changed: int) -> Recipe | None:
    try:
        return replace(parse(json.loads(file.read_text("utf-8"))), name=file.stem)
    except (OSError, ValueError, ResourceError):
        return None


def all_recipes() -> dict[str, Recipe]:
    """The ones that came with Resourceful, then the ones made here, which win."""
    found = {}
    for place in (SHIPPED, folder()):
        for file in sorted(place.glob("*.json")) if place.is_dir() else ():
            if recipe := _read(file, file.stat().st_mtime_ns):
                found[recipe.name] = recipe
    return found


def forget(name: str) -> bool:
    file = folder() / f"{name}.json"
    if NAME.fullmatch(name) and file.is_file():
        file.unlink()
        return True
    return False
