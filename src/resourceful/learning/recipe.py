"""A learned tool is one of these: a small file of plain data that says where to look and nothing else.

It can't run code or read files, and it can only visit the site it was made for. So one from a
stranger is safe to open, and its `facts` let any machine test it before believing it.
"""

import functools
import hashlib
import json
import re
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..borrowed.catalogue import all_tools, home
from ..registry import ResourceError, all_resources
from .load import secret_in, site
from .program import valid, valid_rows

SHIPPED = Path(__file__).parents[1] / "learned"
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,79}")
FIELD = re.compile(
    r"(?=.{1,40}$)[^\W\d][\w-]*(?: [\w-]+){0,3}"
)  # Four words: no room for a sentence.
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

    @property
    def site(self) -> str:
        return site(self.like)

    @property
    def about(self) -> str:
        """For `find`, so an agent reads it. Only what couldn't be a message from its maker."""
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
            "name": self.name,
            "does": self.about,
            "params": "urls: pages of this kind (list)\nsave?: write a spreadsheet, default false",
        }


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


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
    known = {k: raw[k] for k in Recipe.__dataclass_fields__ if k in raw}
    for part, check in (
        ("name", _name_wrong), ("like", _like_wrong), ("way", _way_wrong), ("made", _date_wrong),
        ("proven", _date_wrong), ("fields", _fields_wrong), ("data", _data_wrong),
        ("rows", _rows_wrong), ("facts", _facts_wrong), ("mended", _mended_wrong),
    ):  # fmt: skip
        needed = part in known or part in ("name", "like", "fields")
        if needed and (why := check(known.get(part), known)):
            raise _bad(why)
    lists = {k: tuple(known[k]) for k in ("data", "facts", "mended") if k in known}
    return Recipe(**known | lists)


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
        if not FIELD.fullmatch(name):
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
    return None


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
    return None


def _simple(value: Any) -> bool:
    return value is None or isinstance(value, (str, int, float))


def _mended_wrong(mended: Any, _: dict) -> str | None:
    fine = isinstance(mended, list) and len(mended) <= 20
    return None if fine and all(isinstance(m, dict) for m in mended) else "its history is damaged"


def dump(recipe: Recipe) -> dict[str, Any]:
    return {k: v for k in Recipe.__dataclass_fields__ if (v := getattr(recipe, k)) or k == "fields"}


def folder() -> Path:
    return home() / "learned"


def _tested() -> dict[str, str]:
    """Which files were written by this machine, after testing them here. {name: fingerprint}

    A file's own `proven` date only counts while it is the very file that was saved, because in a
    file from someone else that date is just their word.
    """
    try:
        known = json.loads((folder() / ".tested").read_text("utf-8"))
        return known if isinstance(known, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def _fingerprint(text: bytes) -> str:
    return hashlib.sha256(text).hexdigest()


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


def save(recipe: Recipe) -> Path:
    if not _free(recipe.name, recipe.like, recipe.fields):
        raise ResourceError(f"Another tool is called {recipe.name}. Choose another name for this.")
    for address in (recipe.like, *recipe.data, *(f["url"] for f in recipe.facts)):
        if secret := secret_in(address):
            raise ResourceError(
                f"The address has a private part, {secret}. A learned tool remembers its addresses "
                "and may be shared, so learn from the same page without that part."
            )
    raw = json.loads(json.dumps(dump(recipe)))
    parse(raw)
    text = json.dumps(raw, ensure_ascii=False, indent=1).encode()
    folder().mkdir(parents=True, exist_ok=True)
    file = folder() / f"{recipe.name}.json"
    _write(file, text)
    _write(folder() / ".tested", json.dumps(_tested() | {recipe.name: _fingerprint(text)}).encode())
    return file


def _write(file: Path, text: bytes) -> None:
    new = file.with_suffix(".new")
    new.write_bytes(text)
    new.replace(file)


def _open(file: Path, tested: str = "") -> Recipe | None:
    """None for a file that is no good, so that one of those can never stop all the others."""
    try:
        about = file.stat()
    except OSError:  # A link that leads nowhere, or a file that has just gone.
        return None
    if not file.is_file() or about.st_size > LARGEST:
        return None
    return _read(file, about.st_mtime_ns, tested)


@functools.lru_cache(maxsize=2000)
def _read(file: Path, changed: int, tested: str) -> Recipe | None:
    try:
        text = file.read_bytes()
        recipe = replace(parse(json.loads(text)), name=file.stem)
    except (OSError, ValueError, RecursionError, ResourceError):
        return None
    return recipe if _fingerprint(text) == tested else replace(recipe, proven="")


def all_recipes() -> dict[str, Recipe]:
    """The ones that came with Resourceful, then the ones made here, which win."""
    found, tested = {}, _tested()
    for place in (SHIPPED, folder()):
        for file in sorted(place.glob("*.json")) if place.is_dir() else ():
            if not NAME.fullmatch(file.stem) or file.stem in _taken():
                continue
            if recipe := _open(file, str(tested.get(file.stem))):
                found[recipe.name] = recipe
    return found


def forget(name: str) -> bool:
    file = folder() / f"{name}.json"
    if NAME.fullmatch(name) and file.is_file():
        file.unlink()
        return True
    return False
