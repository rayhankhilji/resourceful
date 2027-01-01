"""Runs learned tools, and keeps them true: each is tested on answers it once got right, and mended.

What a tool needs to read pages is in its recipe, which may be shared. What only this machine has
seen, such as how a healthy page is built and when a test failed, is in a note of its own.
"""

import json
import re
import zlib
from collections import Counter
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from ..lib.net import web_url
from ..registry import Blocked, ResourceError
from .load import Loader, secret_in, site
from .mend import (
    GONE,
    GUESS,
    Mark,
    Verdict,
    marks_of,
    mend,
    mend_list,
    pick,
    read_list,
    steady,
    turned_former,
)
from .page import Page, clean
from .program import SURE, classes, titled, use, valid, valid_rows
from .recipe import Recipe, days_since, folder, now, save
from .rows import on_page
from .teach import generated

STALE = 7  # Days before a tool is tested on old answers again, even if nothing looks wrong.
STALE_LIST = 1  # The same for a list, whose rows soon make way for others.
AGAIN = 1 / 24  # Days before a test that failed is tried again.
MOST_FACTS = 8
MOST_ROWS = 12
QUICK = 2  # Answers tested when nothing looks wrong.

NOTICE = "the site shows the same page at every address, so this is an error or a notice, not data"
STRANGE = "not built like the pages it was taught on, so what it read there may mean something else"
EMPTY = "no rows found. The page may be empty, or not a list of this kind"
UNTRIED = "it came without an answer for this to test it on"
NEVER = "it doesn't give the answers its maker says it should"
UNPROVEN = "it has never passed its own test on this machine, so don't rely on it"
PAGES_GONE = "the pages it was tested on are gone, so it can't be tested or mended"
TEACH = (
    "If this is no passing fault of the site, call learn_site again with a page that has the value."
)


# --- several designs of one site


def _ways(recipe: Recipe) -> dict[str, list[dict[str, Any]]]:
    """{field: [the way to read it, and the ways that other designs of the site need]}"""
    also = _also(recipe)
    return {
        name: [how, *(w for w in also.get(name, ()) if valid(w) is None)]
        for name, how in recipe.fields.items()
    }


def _list_ways(recipe: Recipe) -> list[dict[str, Any]]:
    others = [
        w for w in _also(recipe).get("rows", ())
        if isinstance(w, dict) and valid_rows(w.get("rows")) is None
        and isinstance(w.get("fields"), dict) and set(w["fields"]) == set(recipe.fields)
        and all(valid(f) is None for f in w["fields"].values())
    ]  # fmt: skip
    return [{"rows": recipe.rows, "fields": recipe.fields}, *others]


def _also(recipe: Recipe) -> dict[str, list[Any]]:
    """Kept in the newest entry of its history. May come from a stranger, like all of a recipe."""
    also = recipe.mended[-1].get("also") if recipe.mended else None
    known = also if isinstance(also, dict) else {}
    return {name: ways[:2] for name, ways in known.items() if isinstance(ways, list)}


def read_page(recipe: Recipe, page: Page) -> tuple[Any, list[str]]:
    """The values, and the names of those it isn't sure of."""
    if recipe.rows:
        values, sure = read_list(page, _list_ways(recipe))
    else:
        fitting = {name: pick(name, page, ways) for name, ways in _ways(recipe).items()}
        values, sure = use(page, {"fields": fitting})
        sure |= {k: 0 for k, way in fitting.items() if turned_former(k, page, way)}
    return values, [name for name in recipe.fields if sure.get(name, 0) < SURE]


# --- what this machine has seen of a site


def _look(page: Page) -> int:
    """The same for pages that say the same, apart from things like a time or an error number."""
    words = " ".join(page.chunks).split()
    return zlib.crc32(" ".join("0" if re.search(r"\d", w) else w for w in words).encode())


def _build(page: Page) -> set[str]:
    """The names its parts have, leaving out those that are made up afresh or belong to one page."""
    names = {c for i in range(len(page.els)) for c in classes(page, i)}
    names |= {f"#{name}" for name in page.by_id}
    return {n for n in names if not any(c.isdigit() for c in n) and not generated(n.strip("#"))}


@dataclass
class Notes:
    """Kept beside the recipes, never in them, so nobody else's word is taken for any of it."""

    recipe: str  # Which one this is about, as a name can be used again.
    tried: str = ""  # When it was last tested, whatever came of it.
    notices: list[int] = field(default_factory=list)  # Looks of pages that were only a notice.
    doubts: dict[str, str] = field(default_factory=dict)  # {field: why not to rely on it}
    broken: dict[str, str] = field(default_factory=dict)  # {field: why it couldn't be mended}
    shaky: dict[str, str] = field(default_factory=dict)  # {field: why it's unsure on some pages}
    gone: bool = False  # No remembered page is left to test it on.
    builds: list[dict[str, Any]] = field(default_factory=list)  # [{"names", "pages"}]

    LEAST = 8  # names a page needs before its build says anything
    ENOUGH = 3  # pages after which what they share is what every page has
    SHARED, AT_FIRST = 0.8, 0.55  # share of those names a page like them has

    @classmethod
    def of(cls, recipe: Recipe) -> "Notes":
        about = f"{recipe.made} {recipe.like}"
        with suppress(OSError, ValueError, RecursionError, TypeError, AttributeError):
            notes = cls(**json.loads(_notes_file(recipe.name).read_text("utf-8")))
            if notes.recipe == about:
                return notes
        return cls(about)

    def save(self, name: str) -> None:
        file = _notes_file(name)
        file.parent.mkdir(parents=True, exist_ok=True)
        new = file.with_suffix(".new")
        new.write_text(json.dumps(self.__dict__, ensure_ascii=False, indent=1), "utf-8")
        new.replace(file)

    def _closest(self, names: set[str]) -> tuple[float, dict[str, Any] | None]:
        """How much of the closest known build is there, next to how much should be (1 or more)."""
        best: tuple[float, dict[str, Any] | None] = (0.0, None)
        for build in self.builds:
            known = set(build["names"].split())
            need = self.SHARED if len(build["pages"]) >= self.ENOUGH else self.AT_FIRST
            if (near := len(known & names) / max(1, len(known)) / need) > best[0]:
                best = (near, build)
        return best

    def knows(self, page: Page) -> bool | None:
        """Is it built like the healthy pages seen before? None if there is no telling."""
        usable = [b for b in self.builds if len(b["names"].split()) >= self.LEAST]
        return self._closest(_build(page))[0] >= 1 if usable else None

    def see(self, page: Page) -> None:
        """Remember how a healthy page is built: what all pages of its kind have in common."""
        names, address = _build(page), zlib.crc32(page.url.encode())
        near, build = self._closest(names)
        if near < 1 or build is None:
            new = {"names": " ".join(sorted(names)), "pages": [address]}
            self.builds = [*self.builds, new][-3:]
        elif address not in build["pages"] and len(build["pages"]) < 2 * self.ENOUGH:
            build["names"] = " ".join(sorted(set(build["names"].split()) & names))
            build["pages"].append(address)


def _notes_file(name: str) -> Path:
    return folder() / ".notes" / f"{name}.json"


# --- testing and mending


@dataclass
class Fact:
    """A remembered page as it is now."""

    about: dict[str, Any]
    page: Page

    @property
    def values(self) -> Any:
        return self.about["values"]


def _facts(load: Loader, recipe: Recipe, most: int) -> Iterator[Fact]:
    for about in recipe.facts[:most]:
        try:
            page = load.page(about["url"], recipe.way, recipe.data, recipe.like)
        except Blocked:
            raise
        except ResourceError:
            continue  # That page is gone. Others may not be.
        yield Fact(about, page)


def _usual(recipe: Recipe) -> list[str]:
    """The fields that nearly every page has."""
    facts = [f["values"] for f in recipe.facts if isinstance(f["values"], dict)]
    count = Counter(k for values in facts for k, v in values.items() if v not in (None, ""))
    return [k for k in recipe.fields if len(facts) < 3 or 4 * count[k] >= 3 * len(facts)]


def _strange(recipe: Recipe, notes: Notes, page: Page, values: Any) -> bool:
    """Is this page of another kind, such as "no longer sold" or "sign in"?"""
    known = notes.knows(page)
    if recipe.rows:  # Lists differ more from each other, but a notice has few rows or none.
        return known is False and 2 * len(values) < len(
            recipe.facts[0]["values"] if recipe.facts else ()
        )
    usual = [k for k in _usual(recipe) if k not in notes.broken]
    missing = [k for k in usual if values[k] is None]
    if len(usual) >= 3 and not missing:
        return False  # Whatever it looks like, it has everything.
    return known is False or known is None and len(usual) >= 3 and 2 * len(missing) >= len(usual)


def _looks_broken(recipe: Recipe, notes: Notes, pages: dict[str, Page], read: dict) -> bool:
    """Is it worth a test? One odd page among many proves nothing, but several do."""
    if recipe.rows:
        every = [set(unsure) for _, unsure in read.values()]
        return not any(rows for rows, _ in read.values()) or bool(set.intersection(*every))
    looks = Counter(map(_look, pages.values()))
    if max(looks.values()) > 1 or any(_strange(recipe, notes, pages[u], read[u][0]) for u in pages):
        return True
    for name, how in recipe.fields.items():
        asked = how.get("most", 1) < SURE  # An open question, and no sign of a change.
        said = [clean(v[name]) for v, _ in read.values() if v[name] is not None]
        fails = sum(v[name] is None or name in u and not asked for v, u in read.values())
        before = {clean(f["values"][name]) for f in recipe.facts if f["values"].get(name)}
        if 3 * fails >= len(read) or len(said) >= 3 and len(set(said)) == 1 and len(before) >= 3:
            return True
    return False


def check(
    load: Loader, recipe: Recipe, notes: Notes, asked: dict[str, Page], broken: bool
) -> Recipe:
    """Test it on what it remembers, and mend what the pages no longer answer.

    `asked` are the pages somebody wants read now. What came of it is in `notes`.
    """
    notes.tried, notes.gone, notes.notices = now(), False, []
    notes.broken = {}
    return (_check_list if recipe.rows else _check_record)(load, recipe, notes, asked, broken)


def _check_record(
    load: Loader, recipe: Recipe, notes: Notes, asked: dict[str, Page], broken: bool
) -> Recipe:
    ways, stranger = _ways(recipe), not recipe.proven
    facts = list(_facts(load, recipe, QUICK))
    marks = _all_marks(ways, facts)
    if (
        broken
        or stranger
        or len(facts) < QUICK
        or any(not m.right or m.weak for ms in marks.values() for m in ms)
    ):
        facts = list(_facts(load, recipe, MOST_FACTS))
    notes.notices = _notices(facts, asked)
    facts = [f for f in facts if _look(f.page) not in notes.notices]
    if not facts:
        return _without_facts(recipe, notes, asked)
    marks = _all_marks(ways, facts)
    verdicts = {name: mend(name, ways[name], ms) for name, ms in marks.items()}
    if not _still_the_same(marks, verdicts):
        verdicts = {
            name: Verdict("broken", ways[name], GONE) if v.state == "mended" else v
            for name, v in verdicts.items()
        }
    _take_down(recipe, notes, verdicts, marks, stranger)
    recipe = _with_ways(recipe, {name: v.ways for name, v in verdicts.items()}, verdicts)
    passed = not stranger or any(
        name not in notes.doubts and name not in notes.broken and marks[name] for name in marks
    )
    if len(notes.broken) == len(marks) or not passed:
        return recipe
    for fact in facts:
        if sum(m.right for ms in marks.values() for m in ms if m.page is fact.page):
            notes.see(fact.page)
    return replace(recipe, facts=_refreshed(recipe, notes, facts, marks, asked), proven=now())


def _still_the_same(marks: dict[str, list[Mark]], verdicts: dict[str, Verdict]) -> bool:
    """Do these pages answer enough to learn from? One that asks for a login may name the product,
    and nothing else about it. A guess proves nothing."""
    tried = [name for name, ms in marks.items() if ms]
    known = [
        name for name in tried
        if any(m.right for m in marks[name])
        or verdicts[name].state == "mended" and verdicts[name].why != GUESS
    ]  # fmt: skip
    return 2 * len(known) >= len(tried)


def _all_marks(ways: dict[str, list[dict]], facts: list[Fact]) -> dict[str, list[Mark]]:
    pairs = [(f.page, f.values) for f in facts]
    return {name: marks_of(name, how, pairs) for name, how in ways.items()}


def _notices(facts: list[Fact], asked: dict[str, Page]) -> list[int]:
    """Looks that remembered pages share with each other, or with other pages. They had different
    answers, so what they all say now isn't about any of them, unless most still hold their own and not
    each other's, as pages whose text is only in their data do."""
    pages = {f.page.url: f.page for f in facts} | {p.url: p for p in asked.values()}
    looks = Counter(map(_look, pages.values()))
    alike: dict[int, list[bool]] = {}
    for fact in facts:
        if looks[look := _look(fact.page)] > 1:
            alike.setdefault(look, []).append(_about_itself(fact, facts))
    return sorted(look for look, held in alike.items() if 2 * sum(held) <= len(held))


def _about_itself(fact: Fact, facts: list[Fact]) -> bool:
    """A home page or a list of everything holds its own answers, but also those of others."""
    own = set(fact.values.values())
    others = [{k: v for k, v in f.values.items() if v not in own} for f in facts if f is not fact]
    return _holds(fact.page, fact.values) and not any(_holds(fact.page, o) for o in others)


def _holds(page: Page, values: dict[str, Any]) -> bool:
    """Are most of these answers somewhere on the page, if only in its data?"""
    wanted = [clean(v) for v in values.values() if v not in (None, "")]
    return bool(wanted) and 2 * sum(on_page(page, v) for v in wanted) >= len(wanted)


def _without_facts(recipe: Recipe, notes: Notes, asked: dict[str, Page]) -> Recipe:
    """Nothing to test it on. If it still reads other pages well, those can take over."""
    if asked and all(_look(p) in notes.notices for p in asked.values()):
        return recipe
    fresh = _fresh(recipe, notes, asked)
    notes.gone = len(fresh) < 2 or not recipe.proven
    return recipe if notes.gone else replace(recipe, facts=tuple(fresh[:MOST_FACTS]), proven=now())


def _fresh(recipe: Recipe, notes: Notes, asked: dict[str, Page]) -> list[dict[str, Any]]:
    """Facts from pages it reads without any doubt."""
    out, usual = [], _usual(recipe)
    for url, page in asked.items():
        values, unsure = read_page(recipe, page)
        sound = not unsure and all(values[k] is not None for k in usual)
        if sound and notes.knows(page) is not False and not secret_in(url):
            good = {k: v for k, v in values.items() if v is not None and k not in notes.doubts}
            out.append({"url": url, "values": good})
    different = {json.dumps(f["values"], sort_keys=True) for f in out}
    return out if len(different) == len(out) else []


def _take_down(
    recipe: Recipe, notes: Notes, verdicts: dict[str, Verdict], marks: dict[str, list[Mark]],
    stranger: bool,
) -> None:  # fmt: skip
    """Note what can't be relied on, until a later test says otherwise."""
    before, notes.doubts, notes.shaky = notes.shaky, {}, {}
    for name, v in verdicts.items():
        if v.state == "broken":
            notes.broken[name] = v.why
        elif v.state == "unsure":
            notes.doubts[name] = v.why
        elif v.why:  # the way it was found is marked as unsure, and the other ways are not
            notes.shaky[name] = v.why
        elif name in before and recipe.fields[name].get("most", 1) < SURE:
            notes.shaky[name] = before[name]  # a guess stays one, however often it's repeated
        elif stranger and not marks[name]:
            notes.doubts[name] = UNTRIED
        elif stranger and v.state == "fine" and not _keeps_its_word(marks[name]):
            notes.doubts[name] = NEVER


def _keeps_its_word(marks: list[Mark]) -> bool:
    right = sum(m.right for m in marks)
    return 2 * right >= len(marks) or steady([(m.old, m.now.value) for m in marks])


def _with_ways(recipe: Recipe, ways: dict[str, list[dict]], verdicts: dict[str, Verdict]) -> Recipe:
    """The recipe with its repairs, and the other designs it can still read."""
    fixed = sorted(name for name, v in verdicts.items() if v.state == "mended")
    if not fixed:
        return recipe
    if recipe.rows:
        first = ways["rows"][0]
        recipe = replace(recipe, rows=first["rows"], fields=first["fields"])
    else:
        recipe = replace(recipe, fields={name: how[0] for name, how in ways.items()})
    past = [{k: v for k, v in entry.items() if k != "also"} for entry in recipe.mended[-9:]]
    entry: dict[str, Any] = {"when": now(), "fields": fixed}
    if also := {name: how[1:] for name, how in ways.items() if how[1:]}:
        entry["also"] = also
    return replace(recipe, mended=(*past, entry))


def _refreshed(
    recipe: Recipe, notes: Notes, facts: list[Fact], marks: dict[str, list[Mark]],
    asked: dict[str, Page],
) -> tuple[dict[str, Any], ...]:  # fmt: skip
    """Today's answers in place of old ones, so that the next test isn't about last year's prices.

    Only from a page where something else is still what it was. An old answer stays until there is
    a sure new one, and the page just tested goes to the back of the queue.
    """
    tested, kept = [], []
    for about in recipe.facts:
        fact = next((f for f in facts if f.about is about), None)
        if not fact:
            kept.append(about)
            continue
        right = {n for n, ms in marks.items() for m in ms if m.page is fact.page and m.right}
        values, unsure = read_page(recipe, fact.page)
        new = {k: v for k, v in values.items() if v is not None and k not in unsure
               and k not in notes.doubts and (right - {k} or notes.knows(fact.page))}  # fmt: skip
        tested.append(about | {"values": fact.values | new})
    if len(facts) == QUICK and len(recipe.facts) > QUICK:
        return (*kept, *tested)
    # Everything was loaded, so what is missing is gone for good. Pages read just now can replace it.
    known = {f["url"] for f in recipe.facts}
    fresh = [f for f in _fresh(recipe, notes, asked) if f["url"] not in known]
    return (*tested, *fresh[: len(kept)], *kept[len(fresh) :])


def _check_list(
    load: Loader, recipe: Recipe, notes: Notes, asked: dict[str, Page], broken: bool
) -> Recipe:
    fact = next(_facts(load, recipe, 1), None)
    if not fact:
        notes.gone = True
        return recipe
    verdict = mend_list(fact.page, _list_ways(recipe), fact.values)
    mended = verdict.state == "mended"  # then only the new design is in doubt, not the old ones
    notes.doubts = {} if mended else dict(verdict.doubts)
    notes.shaky = dict(verdict.doubts) if mended else {}
    if verdict.state == "broken":
        notes.broken = {"rows": verdict.why}
        return recipe
    stranger = not recipe.proven
    recipe = _with_ways(recipe, {"rows": verdict.ways}, {"rows": verdict})
    if not recipe.proven and len(verdict.doubts) == len(recipe.fields):
        return recipe
    if stranger and verdict.state == "fine" and not _any_known(recipe, fact):
        notes.doubts = dict.fromkeys(recipe.fields, NEVER)
        return recipe
    rows, unsure = read_page(recipe, fact.page)
    sure = [k for k in recipe.fields if k not in unsure and k not in notes.doubts]
    new = [{k: r[k] for k in sure if r[k] is not None and k not in r.get("unsure", ())}
           for r in rows[:MOST_ROWS]]  # fmt: skip
    values = (
        [r for r in new if r] if len(sure) == len(recipe.fields) and len(new) > 1 else fact.values
    )
    notes.see(fact.page)
    return replace(recipe, facts=({**fact.about, "values": values},), proven=now())


def _any_known(recipe: Recipe, fact: Fact) -> bool:
    """Does it read any row its maker says is there?"""
    rows = [set(map(clean, r.values())) for r in read_page(recipe, fact.page)[0]]
    wanted = [set(map(clean, r.values())) for r in fact.values]
    return any(2 * len(w & r) >= len(w) for w in wanted for r in rows if w)


def _another_way(load: Loader, recipe: Recipe) -> Recipe | None:
    """If a site now draws its pages with a script, or its data has moved, the page in a browser
    may still have the answers."""
    for way in {"page": ("browser",), "data": ("page", "browser")}.get(recipe.way, ()):
        for about in recipe.facts[:2]:
            try:
                page = load.page(about["url"], way)
            except ResourceError:
                continue
            values = about["values"][0] if recipe.rows else about["values"]
            if _holds(page, values):
                return replace(recipe, way=way, data=())
    return None


# --- using a tool


def _check_address(recipe: Recipe, url: str) -> None:
    if site(url) != recipe.site:
        raise ResourceError(
            f"{recipe.name} only reads {recipe.site}. Use learn_site for {site(url) or url}."
        )
    if recipe.way == "data" and url != recipe.like and not any("{" in d for d in recipe.data):
        raise ResourceError(f"{recipe.name} only reads {recipe.like}.")


def _load_all(
    load: Loader, recipe: Recipe, urls: list[str]
) -> tuple[dict[str, Page], dict[str, ResourceError]]:
    pages, problems = {}, {}
    for url in urls:
        try:
            pages[url] = load.page(url, recipe.way, recipe.data, recipe.like)
        except ResourceError as e:
            problems[url] = e
    return pages, problems


def run(recipe: Recipe, urls: list[str]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Read every page. If the site seems to have changed, mend the tool and read them again."""
    urls = [url if "://" in url else web_url(url) for url in urls]
    for url in urls:
        _check_address(recipe, url)
    notes, told = Notes.of(recipe), {}
    with Loader() as load:
        pages, problems = _load_all(load, recipe, urls)
        lost = (
            recipe.way == "data"
            and not pages
            and not any(isinstance(e, Blocked) for e in problems.values())
        )
        if len(urls) == 1 and problems and not (lost and recipe.facts):
            raise problems[urls[0]]
        read = {url: read_page(recipe, page) for url, page in pages.items()}
        broken = lost or bool(pages) and _looks_broken(recipe, notes, pages, read)
        if (pages or lost) and _due(recipe, notes, pages, broken):
            before = recipe
            try:
                recipe, pages, problems = _tested(load, recipe, notes, pages, problems, broken)
            except ResourceError as e:
                told = {"test": f"couldn't test it on old answers: {e}"}
            told |= _repairs(before, recipe, notes)
            read = {url: read_page(recipe, page) for url, page in pages.items()}
        if len(urls) == 1 and problems:
            raise problems[urls[0]]
        results = [
            {"url": url, "error": str(problems[url])} if url in problems
            else _result(recipe, notes, url, pages[url], *read[url], told)
            for url in urls
        ]  # fmt: skip
    if pages:
        _learn_builds(recipe, notes, pages, dict(zip(urls, results)))
        notes.save(recipe.name)
    return results, told | _warnings(recipe, notes, results, told)


def _due(recipe: Recipe, notes: Notes, pages: dict[str, Page], broken: bool) -> bool:
    """Testing costs a few page loads, so one that failed is only tried again after an hour, or
    when what made it fail seems to be over."""
    still = all(_look(p) in notes.notices for p in pages.values())
    over = notes.notices and not still or notes.broken and not broken
    failed = notes.broken or notes.notices or notes.gone or not recipe.proven
    if not recipe.facts or failed and not over and days_since(notes.tried) < AGAIN:
        return False
    return days_since(recipe.proven) > (AGAIN if broken else STALE_LIST if recipe.rows else STALE)


def _tested(
    load: Loader, recipe: Recipe, notes: Notes, pages: dict[str, Page],
    problems: dict[str, ResourceError], broken: bool,
) -> tuple[Recipe, dict[str, Page], dict[str, ResourceError]]:  # fmt: skip
    """Test it, and if nothing at all is left of the old answers, look for them in a browser."""
    after = check(load, recipe, notes, pages, broken)
    nothing = notes.notices or len(notes.broken) == (1 if recipe.rows else len(recipe.fields))
    if broken and (nothing or not pages) and (other := _another_way(load, recipe)):
        urls = [*pages, *problems]
        seen, failed = _load_all(load, other, urls)
        drawn = check(load, other, notes, seen, broken)
        if drawn is not other and drawn.proven:
            after, pages, problems = drawn, seen, failed
    if after is not recipe:
        save(after)
    return after, pages, problems


def _repairs(before: Recipe, after: Recipe, notes: Notes) -> dict[str, str]:
    """What was mended just now."""
    if len(after.mended) and after.mended != before.mended:
        found = "old rows found again" if after.rows else "old answers found again"
        fixed = {
            name: f"mended, but unsure: {why}"
            if (why := notes.shaky.get(name))
            else f"mended: {found}"
            for name in after.mended[-1]["fields"]
        }
        drawn = ". The site's pages are now read in a browser" if after.way != before.way else ""
        return {name: note + drawn for name, note in fixed.items()}
    return {}


def _result(
    recipe: Recipe, notes: Notes, url: str, page: Page, values: Any, unsure: list[str],
    told: dict[str, str],
) -> dict[str, Any]:  # fmt: skip
    """One page's answer. What can't be relied on is marked, and a notice is never read as data."""
    everything, flagged = list(recipe.fields), {*unsure, *notes.doubts}
    if _look(page) in notes.notices:
        values, flagged = dict.fromkeys(everything), set(everything)
    elif not recipe.proven:
        flagged = set(everything)
    elif _strange(recipe, notes, page, values):
        flagged = set(everything)
        told.setdefault(
            "pages", f"unsure: {url} and any other page with everything unsure is {STRANGE}"
        )
    elif recipe.rows and not values:
        flagged = set(everything)
        told.setdefault("rows", f"unsure: {EMPTY}")
    result = {"url": url, "rows": values} if recipe.rows else titled(url, values)
    marked = [name for name in everything if name in flagged]
    return result | ({"unsure": marked} if marked else {})


def _learn_builds(
    recipe: Recipe, notes: Notes, pages: dict[str, Page], results: dict[str, dict[str, Any]]
) -> None:
    """Pages that were read without any doubt show what a healthy page looks like."""
    usual = _usual(recipe)
    for url, result in results.items():
        page = pages.get(url)
        full = result.get("rows") if recipe.rows else all(result.get(k) is not None for k in usual)
        if page and full and "unsure" not in result:
            notes.see(page)


def _warnings(
    recipe: Recipe, notes: Notes, results: list[dict[str, Any]], told: dict[str, str]
) -> dict[str, str]:
    """What is still wrong with the tool, said on every call until a test passes."""
    out: dict[str, str] = {}
    unsure = {name for r in results for name in r.get("unsure", ())}
    if notes.notices and any(r.get("unsure") == list(recipe.fields) for r in results):
        return {"site": f"broken: {NOTICE}. The tool is unchanged. Try again later."}
    for name, why in notes.broken.items():
        if name in unsure or name == "rows":
            out[name] = f"broken: {why}. {TEACH}"
    doubts = notes.doubts | {name: why for name, why in notes.shaky.items() if name in unsure}
    if recipe.rows and len(doubts) == len(recipe.fields) > 1 and len(set(doubts.values())) == 1:
        doubts = {"all fields": next(iter(doubts.values()))}
    for name, why in doubts.items():
        if name not in told and name not in out:
            out[name] = f"unsure: {why}."
    if notes.gone:
        out["test"] = f"broken: {PAGES_GONE}. {TEACH}"
    if not recipe.proven and not out:
        out["tool"] = f"unsure: {UNPROVEN}."
    return out
