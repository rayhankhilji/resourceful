"""Runs learned tools, and keeps them true: each is tested on facts it once got right, and mended."""

from collections import Counter
from collections.abc import Iterable
from dataclasses import replace
from typing import Any

from ..registry import Blocked, ResourceError
from .load import Loader, site
from .mend import mend
from .page import Page, clean
from .program import read, same, use, use_rows
from .recipe import Recipe, days_since, now, save
from .rows import find_rows_again

SURE = 0.75  # Below this an answer is marked as unsure.
STALE = 7  # Days before a tool is tested on an old fact again, even if nothing looks wrong.
MOST_FACTS = 8


def read_page(recipe: Recipe, page: Page) -> tuple[Any, list[str]]:
    """The values, and the names of those it isn't sure of."""
    plain = {"fields": recipe.fields, "rows": recipe.rows}
    if recipe.rows:
        rows, sure = use_rows(page, plain)
        return rows, [name for name in recipe.fields if sure.get(name, 0) < SURE]
    values, sure = use(page, plain)
    return values, [name for name in recipe.fields if sure[name] < SURE]


def _fact_pages(load: Loader, recipe: Recipe, most: int) -> list[tuple[Page, dict[str, Any]]]:
    found = []
    for fact in recipe.facts[:most]:
        try:
            found.append((load.page(fact["url"], recipe.way, recipe.data), fact["values"]))
        except Blocked:
            raise
        except ResourceError:
            continue  # That page is gone. Others may not be.
    return found


def _score(field: dict[str, Any], name: str, facts: Iterable[tuple[Page, dict]]) -> Counter:
    count: Counter = Counter()
    for page, values in facts:
        if values.get(name) in (None, ""):
            continue
        said, sure = read(page, field)
        count["asked"] += 1
        count["right"] += same(said, clean(values[name]))
        count["silent"] += said is None or sure < SURE
    return count


def check(load: Loader, recipe: Recipe) -> tuple[Recipe, dict[str, str]]:
    """Test on remembered facts and mend what fails. Returns what happened to each broken field."""
    if recipe.rows:
        return _check_rows(load, recipe)
    facts = _fact_pages(load, recipe, 2)
    first = {name: _score(f, name, facts) for name, f in recipe.fields.items()}
    if any(s["asked"] and s["right"] < s["asked"] for s in first.values()):
        facts = _fact_pages(load, recipe, MOST_FACTS)
    fields, notes = dict(recipe.fields), {}
    for name, field in recipe.fields.items():
        score = _score(field, name, facts)
        if score["right"] * 2 > score["asked"] or not score["asked"]:
            continue
        new = mend(field, [(p, v[name]) for p, v in facts if v.get(name) not in (None, "")])
        better = "field" in new and _score(new["field"], name, facts)["right"] > score["right"]
        # A number that moved can't match the old one, so that it reads at all has to do.
        moved = "field" in new and "moved" in new["how"] and score["silent"]
        if better or moved:
            fields[name], notes[name] = new["field"], f"mended: {new['how']}"
        elif score["silent"]:
            notes[name] = f"broken: {new.get('failed', 'the repair was no better')}"
    return _finish(recipe, fields, recipe.rows, notes), notes


def _check_rows(load: Loader, recipe: Recipe) -> tuple[Recipe, dict[str, str]]:
    if not recipe.facts:
        return recipe, {}
    fact = recipe.facts[0]
    page = load.page(fact["url"], recipe.way, recipe.data)
    if use_rows(page, {"fields": recipe.fields, "rows": recipe.rows})[0]:
        return replace(recipe, proven=now()), {}
    again = find_rows_again(page, fact["values"])
    if not again:
        return recipe, {"rows": "broken: none of the old rows are on the page any more"}
    notes = {"rows": "mended: old rows found again"}
    return _finish(recipe, again["fields"], again["rows"], notes), notes


def _finish(recipe: Recipe, fields: dict, rows: dict | None, notes: dict[str, str]) -> Recipe:
    fixed = sorted(name for name, note in notes.items() if note.startswith("mended"))
    history = (*recipe.mended, {"when": now(), "fields": fixed})[-10:] if fixed else recipe.mended
    return replace(recipe, fields=fields, rows=rows, mended=history, proven=now())


def _looks_broken(recipe: Recipe, results: list[tuple[Any, list[str]]]) -> bool:
    """One odd page proves nothing. A field that works on no page at all does."""
    if recipe.rows:
        return not any(rows for rows, _ in results)
    return any(all(name in unsure for _, unsure in results) for name in recipe.fields)


def run(recipe: Recipe, urls: list[str]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Read every page. If the site seems to have changed, mend the tool and read them again."""
    for url in urls:
        if site(url) != recipe.site:
            raise ResourceError(
                f"{recipe.name} only reads {recipe.site}. Use learn_site for {site(url) or url}."
            )
        if recipe.way == "data" and url != recipe.like and not any("{" in d for d in recipe.data):
            raise ResourceError(f"{recipe.name} only reads {recipe.like}.")
    with Loader() as load:
        pages, problems = {}, {}
        for url in urls:
            try:
                pages[url] = load.page(url, recipe.way, recipe.data)
            except ResourceError as e:
                if len(urls) == 1:
                    raise
                problems[url] = str(e)
        read_all = {url: read_page(recipe, page) for url, page in pages.items()}
        notes: dict[str, str] = {}
        broken = bool(pages) and _looks_broken(recipe, list(read_all.values()))
        # Testing costs a few page loads, so a tool that stays broken is retried only once an hour.
        if recipe.facts and days_since(recipe.proven) > (1 / 24 if broken else STALE):
            try:
                recipe, notes = check(load, recipe)
                save(recipe)
                read_all = {url: read_page(recipe, page) for url, page in pages.items()}
            except ResourceError as e:
                notes = {"test": f"couldn't test it on old facts: {e}"}
    results = []
    for url in urls:
        if url in problems:
            results.append({"url": url, "error": problems[url]})
            continue
        values, unsure = read_all[url]
        result = {"url": url, "rows": values} if recipe.rows else {"url": url, **values}
        results.append(result | ({"unsure": unsure} if unsure and values else {}))
    return results, notes
