"""A learned tool is one of these: a small file of plain data that says where to look and nothing else.

It can't run code or read files, and it can only visit the site it was made for. So one from a
stranger is safe to open, and its `facts` let any machine test it before believing it.
"""

import functools
import hashlib
import hmac
import json
import re
import secrets
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..borrowed.catalogue import all_tools, home
from ..lib.net import patiently, slug, write
from ..registry import ResourceError, all_resources
from .load import refuse_secrets, site
from .program import valid, valid_rows

SHIPPED = Path(__file__).parents[1] / "learned"
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,79}")
FIELD = re.compile(
    r"(?=.{1,40}$)[^\W\d][\w-]*(?: [\w-]+){0,3}"
)  # Four words: no room for a sentence.
TAKEN = {"unsure", "error", "came_from"}  # What a result says about itself, next to the values.
PLAIN = re.compile(r"[a-z]{2,20}")
LARGEST = 1_000_000  # bytes in one file
SHOWN = 8  # fields named in a description
SPOKEN = 30  # characters of a field's name shown there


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
    ours: bool = False  # Taught on this machine. Never in the file: its stamp tells.

    @property
    def site(self) -> str:
        return site(self.like)

    @property
    def called(self) -> str:
        """Its name for an agent, who shouldn't be told anything in a stranger's own words."""
        if self.ours:
            return self.name
        return f"{slug(self.site, 60)}-{hashlib.sha256(self.name.encode()).hexdigest()[:4]}"

    @property
    def about(self) -> str:
        """For `find`, so an agent reads it. Only what couldn't be a message from its maker."""
        if not self.ours:
            many = f"{len(self.fields)} field{'s' if len(self.fields) > 1 else ''}"
            return (
                f"{'Lists' if self.rows else 'Reads'} {many} from {self.site}. Made by someone else"
            )
        names = [name for name in self.fields if len(name) <= SPOKEN][:SHOWN]
        more = len(self.fields) - len(names)
        said = ", ".join(names) + (f" and {more} more" if more else "")
        return f"{'Lists' if self.rows else 'Reads'} {said} from pages like {self._kind}"

    @property
    def _kind(self) -> str:
        """https://shop.example.com/item/teapot?id=4 -> https://example.com/item/..."""
        parts = urlsplit(self.like)
        first = parts.path.strip("/").partition("/")[0]
        return f"{parts.scheme}://{self.site}/" + (
            f"{first}/..." if PLAIN.fullmatch(first) else "..."
        )

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.called,
            "does": self.about,
            "params": "urls: pages of this kind (list)\nsave?: write a spreadsheet, default false",
        }


PARTS = [name for name in Recipe.__dataclass_fields__ if name != "ours"]


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def days_since(when: str) -> float:
    """Very long ago, if the date is missing, makes no sense or hasn't come yet."""
    try:
        then = datetime.fromisoformat(when)
    except ValueError:
        return 1e9
    past = datetime.now(UTC) - (then if then.tzinfo else then.replace(tzinfo=UTC))
    return past.total_seconds() / 86400 if past.total_seconds() > -60 else 1e9


def _bad(why: str) -> ResourceError:
    return ResourceError(f"This isn't a learned tool Resourceful can trust: {why}.")


def parse(raw: Any) -> Recipe:
    """Check every part, because the file may come from anyone."""
    try:
        size = len(json.dumps(raw, ensure_ascii=False).encode())
    except (TypeError, ValueError, RecursionError):
        raise _bad("it isn't plain data") from None
    if size > LARGEST:
        raise _bad("it is too big")
    if not isinstance(raw, dict):
        raise _bad("it has no fields")
    known = {k: raw[k] for k in PARTS if k in raw}
    for part, check in (
        ("name", _name_wrong), ("like", _like_wrong), ("way", _way_wrong), ("made", _date_wrong),
        ("proven", _date_wrong), ("fields", _fields_wrong), ("data", _data_wrong),
        ("rows", _rows_wrong), ("facts", _facts_wrong), ("mended", _mended_wrong),
    ):  # fmt: skip
        needed = part in known or part in ("name", "like", "fields")
        if needed and (why := check(known.get(part), known)):
            raise _bad(why)
    lists = {k: tuple(known[k]) for k in ("data", "facts", "mended") if k in known}
    recipe = Recipe(**known | lists)
    return replace(recipe, facts=tuple(f for f in recipe.facts if _same_kind(recipe, f)))


def _same_kind(recipe: Recipe, fact: dict[str, Any]) -> bool:
    """A list of rows can't test a tool that reads one record, nor the other way round."""
    return isinstance(fact["values"], list) == bool(recipe.rows)


def _name_wrong(name: Any, _: dict) -> str | None:
    fine = isinstance(name, str) and NAME.fullmatch(name)
    return None if fine else "its name may only have small letters, numbers and dashes"


def _address_wrong(url: Any) -> bool:
    return not isinstance(url, str) or len(url) > 2000 or bool(re.search(r"[\s<>\"]", url))


def _like_wrong(like: Any, _: dict) -> str | None:
    return "its address is odd" if _address_wrong(like) or not site(like) else None


def _way_wrong(way: Any, _: dict) -> str | None:
    return None if way in ("page", "browser", "data") else "it loads pages in an unknown way"


def _date_wrong(when: Any, _: dict) -> str | None:
    return None if isinstance(when, str) and len(when) < 100 else "a date makes no sense"


def _fields_wrong(fields: Any, _: dict) -> str | None:
    if not isinstance(fields, dict) or not fields:
        return "it has no fields"
    if len(fields) > 40:
        return "it is too big"
    for name, how in fields.items():
        if not FIELD.fullmatch(name) or name in TAKEN:
            return f"{name[:40]!r} can't be a field name"
        if why := valid(how):
            return why
    return None


def _rows_wrong(rows: Any, raw: dict) -> str | None:
    if rows is None:
        return None
    if why := valid_rows(rows):
        return why
    return (
        None if rows.get("need", "") in ("", *raw["fields"]) else "its rows need an unknown field"
    )


def _data_wrong(data: Any, raw: dict) -> str | None:
    if not isinstance(data, list) or len(data) > 5 or any(map(_address_wrong, data)):
        return "the addresses of its data are odd"
    home = site(raw["like"])
    # The host is never filled in, so what the address leads to can't depend on the page.
    if any("{" in "/".join(d.split("/")[:3]) or site(_filled(d)) != home for d in data):
        return "it wants to visit another site"
    return _unsafe(data, raw)


def _unsafe(addresses: list[str], raw: dict) -> str | None:
    """What is asked from an https site must not travel in the open."""
    open_ones = any(a.lower().startswith("http:") for a in addresses)
    return "it has an http address for an https site" if open_ones and _https(raw["like"]) else None


def _https(url: str) -> bool:
    return url.lower().startswith("https:")


def _filled(pattern: str) -> str:
    return re.sub(r"\{[^{}]*\}", "x", pattern)


def _facts_wrong(facts: Any, raw: dict) -> str | None:
    if not isinstance(facts, list) or len(facts) > 20:
        return "its facts aren't a short list"
    home = site(raw["like"])
    for fact in facts:
        if not isinstance(fact, dict) or not {"url", "values"} <= set(fact):
            return "a fact is damaged"
        if _address_wrong(fact["url"]) or site(fact["url"]) != home:
            return "its facts are from another site"
        values = fact["values"]
        records = values if raw.get("rows") and isinstance(values, list) else [values]
        if not all(isinstance(r, dict) and all(map(_simple, r.values())) for r in records):
            return "a fact says something that isn't a value"
    return _unsafe([fact["url"] for fact in facts], raw)


def _simple(value: Any) -> bool:
    return value is None or isinstance(value, (str, int, float))


def _mended_wrong(mended: Any, _: dict) -> str | None:
    fine = isinstance(mended, list) and len(mended) <= 20
    return None if fine and all(isinstance(m, dict) for m in mended) else "its history is damaged"


def dump(recipe: Recipe) -> dict[str, Any]:
    return {k: v for k in PARTS if (v := getattr(recipe, k)) or k == "fields"}


def folder() -> Path:
    return home() / "learned"


def private(name: str) -> Path:
    """A file that is about this machine and its user, and is never shared with a tool."""
    return home() / "private" / name


def _key(make: bool = False) -> bytes:
    """A secret of this machine, so that nobody else can make its stamps."""
    file = private("key")
    if make and not file.exists():
        write(file, secrets.token_bytes(32), over=False)
    try:
        return patiently(file.read_bytes)
    except OSError:
        return b""


def _stamp(raw: dict[str, Any], name: str, key: bytes, ours: bool) -> str:
    """Proof that this very file was written here, and whether the tool was also taught here.

    Without it a file is someone else's, and the date of its last test is just their word.
    """
    text = json.dumps([ours, name, raw], sort_keys=True).encode()
    return hmac.new(key, text, hashlib.sha256).hexdigest()


def _plain(name: str) -> str:
    return name.rpartition("/")[2].lower().replace("_", "-")


@functools.cache
def _taken() -> frozenset[str]:
    """Names of built-in and borrowed tools, which a learned one must never pass for."""
    return frozenset(map(_plain, (*all_resources(), *all_tools())))


def _free(name: str, like: str, fields: Any) -> bool:
    """Is the name unused, or used by an earlier version of the same tool?"""
    if name in _taken():
        return False
    for file in (SHIPPED / f"{name}.json", folder() / f"{name}.json"):
        if file.exists():
            old = _open(file)
            if not old or old.like != like or set(old.fields) != set(fields):
                return False
    return True


def free_name(wanted: str, like: str, fields: Any) -> str:
    """`wanted`, or with a number after it if that is the name of some other tool."""
    names = (wanted if n == 1 else f"{wanted[:70]}-{n}" for n in range(1, 1000))
    return next(name for name in names if _free(name, like, fields))


def refuse_taken(name: str, like: str) -> None:
    """Say so before anything is learned for a name that belongs to another tool."""
    old = _open(folder() / f"{name}.json")
    if name in _taken() or old and old.like != like:
        raise ResourceError(f"Another tool is called {name}. Choose another name for this.")


def save(recipe: Recipe) -> Path:
    if not _free(recipe.name, recipe.like, recipe.fields):
        raise ResourceError(f"Another tool is called {recipe.name}. Choose another name for this.")
    refuse_secrets(recipe.like, *recipe.data, *(f["url"] for f in recipe.facts))
    raw = json.loads(json.dumps(dump(recipe)))
    parse(raw)
    file = folder() / f"{recipe.name}.json"
    try:
        raw["stamp"] = _stamp(raw, recipe.name, _key(make=True), recipe.ours)
        text = json.dumps(raw, ensure_ascii=False, indent=1).encode()
        if len(text) > LARGEST:
            raise _bad("it is too big")
        write(file, text)
    except OSError as e:
        raise ResourceError(f"Could not save the tool in {folder()}: {e.strerror}") from None
    return file


def _open(file: Path) -> Recipe | None:
    """None for a file that is no good, so that one of those can never stop all the others."""
    try:
        about = patiently(file.stat)
    except OSError:  # A link that leads nowhere, or a file that has just gone.
        return None
    if not file.is_file() or about.st_size > LARGEST:
        return None
    return _read(file, (about.st_mtime_ns, about.st_size, about.st_ino), _key())


@functools.lru_cache(maxsize=2000)
def _read(file: Path, changed: tuple[int, ...], key: bytes) -> Recipe | None:
    try:
        raw = json.loads(patiently(file.read_bytes))
        recipe = replace(parse(raw), name=file.stem)
    except (OSError, ValueError, RecursionError, ResourceError):
        return None
    if file.parent == SHIPPED:
        return replace(recipe, ours=True)
    stamp = raw.pop("stamp", "")
    for ours in (True, False):
        if key and stamp == _stamp(raw, file.stem, key, ours):
            return replace(recipe, ours=ours)
    return replace(recipe, proven="")


def all_recipes() -> dict[str, Recipe]:
    """The ones that came with Resourceful, then the ones made here, which win."""
    found: dict[str, Recipe] = {}
    for place in (SHIPPED, folder()):
        for file in sorted(place.glob("*.json")) if place.is_dir() else ():
            if not NAME.fullmatch(file.stem) or file.stem in _taken():
                continue
            if (recipe := _open(file)) and (recipe.ours or recipe.name not in found):
                found[recipe.name] = recipe
    return found


def forget(name: str) -> bool:
    file = folder() / f"{name}.json"
    if NAME.fullmatch(name) and file.is_file():
        file.unlink()
        private(f"{name}.json").unlink(missing_ok=True)
        return True
    return False
