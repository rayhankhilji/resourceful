"""Show it one page and what you want from it, and get a fast tool for every page like it."""

import re
from collections.abc import Iterator
from itertools import islice
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

from ..lib.browser import NoBrowser
from ..lib.net import slug, web_url
from ..registry import Blocked, Check, ResourceError, resource

Want = dict[str, str | int | float]
FORMULA = ("=", "+", "-", "@", "\t", "\r")
NUMERIC = re.compile(r"[-+][\d\s.,]+%?")


class Example(BaseModel):
    url: str
    want: Want


@resource("teach", "scrape", "scraper", "extract", "every", "each", "table", "rows", "prices", "products",
          "listings", "repeat", "automate", "tool", "make", "own", "example", "spreadsheet", "csv", checks=[
    Check("one record", {"url": "https://books.toscrape.com/catalogue/a-light-in-the-attic_1000/index.html",
                         "want": {"title": "A Light in the Attic", "price": "£51.77"}},
          lambda r: len(r["proof"]) >= 2 and all(p["price"].startswith("£") for p in r["proof"])),
    Check("a list", {"url": "https://quotes.toscrape.com/",
                     "want": [{"quote": "“It is our choices, Harry, that show what we truly are, far more than our abilities.”",
                               "author": "J.K. Rowling"},
                              {"quote": "“A day without sunshine is like, you know, night.”", "author": "Steve Martin"}]},
          lambda r: r["proof"][0]["found"] == 10),
    Check(
            "data behind a page",
            {
                "url": "https://www.scrapethissite.com/pages/ajax-javascript/#2015",
                "want": [
                    {"title": "Spotlight", "nominations": 6, "awards": 2},
                    {"title": "Mad Max: Fury Road", "nominations": 10, "awards": 6},
                ],
            },
            lambda r: r["reads"] == "data" and r["proof"][0]["found"] > 10,
        ),
    ])  # fmt: skip
def learn_site(
    url: Annotated[str, Field(description="A typical page")],
    want: Annotated[
        Want | list[Want],
        Field(
            description='What you want from it, copied from that page: {"price": "£9.50", ...}. '
            "For a page listing many things, two of them: [{...}, {...}]"
        ),
    ],
    more: Annotated[
        list[Example], Field(description="Other pages with the right answers, if it was unsure")
    ] = [],  # noqa: B006 - never changed
    name: Annotated[str, Field(description="What to call the tool")] = "",
    browser: Annotated[
        Literal["auto", "always"], Field(description="Draw the page in a browser")
    ] = "auto",
) -> dict[str, Any]:
    """Make a reusable tool for a website from one example, to read many pages like it in moments.

    It works out how to find each value, tests itself on other pages of the site, and returns a new
    tool for `use`. The tool mends itself when the site is redesigned. Check the proof it returns.
    """
    from ..learning.load import Loader
    from ..learning.recipe import Recipe, free_name, now, save

    url = web_url(url)
    _check_wanted(want, more)
    with Loader() as load:
        learned = _learn(load, url, want, more, browser)
    made, proof, unsure, missing = learned.values()
    wanted = slug(name or f"{made['site']}-{'-'.join(made['fields'])}", 60)
    recipe = Recipe(
        name=wanted if name else free_name(wanted, url, made["fields"]),
        like=url,
        fields=made["fields"],
        rows=made.get("rows"),
        way=made["way"],
        data=made["data"],
        facts=made["facts"],
        made=now(),
        proven=now(),
    )
    save(recipe)
    result = {
        "tool": recipe.name,
        "next": f'Call use with name {recipe.name} and params {{"urls": [...]}}.',
        "reads": recipe.way,
        "proof": proof,
    }
    if unsure:
        result["ask"] = unsure
    if missing:
        result["not_learned"] = missing
    return result


TAKEN = {"unsure", "error"}  # What a result says about itself, next to the values.


def _check_wanted(want: Want | list[Want], more: list[Example]) -> None:
    """Say what is wrong with the question before visiting any page."""
    from ..learning.recipe import FIELD

    first = want
    if isinstance(want, list):
        if len(want) < 2:
            raise ResourceError(
                "For a list, give two of its rows. For a single thing, give one {}."
            )
        if set(want[0]) != set(want[1]):
            raise ResourceError("Both rows need the same field names.")
        first = want[0]
    if not first or not any(str(v).strip() for v in first.values()):
        raise ResourceError(
            'Say what you want from the page, such as {"title": "...", "price": "..."}.'
        )
    for name in first:
        if name in TAKEN or not FIELD.fullmatch(name):
            raise ResourceError(
                f"{name[:40]!r} can't be a field name. Use one to four plain words, such as "
                "release_date."
            )
    for example in more:
        if unknown := set(example.want) - set(first):
            raise ResourceError(f"`more` has {min(unknown)!r}, which isn't in `want`.")


def _learn(load: Any, url: str, want: Any, more: list[Example], browser: str) -> dict[str, Any]:
    from ..learning.load import site
    from ..learning.page import clean
    from ..learning.rows import on_page

    wanted = want if isinstance(want, list) else [want]

    def absent(page: Any) -> list[str]:
        """Names of the wanted values that are nowhere on the page."""
        return [k for k in wanted[0] if not all(on_page(page, clean(w[k])) for w in wanted)]

    way, page, gone, failed = "page", None, list(wanted[0]), None
    if browser != "always":
        try:
            page = load.page(url)
            gone = absent(page)
        except Blocked:
            raise
        except ResourceError as e:  # Some sites only have pages for a browser.
            failed = e
    if gone:
        try:
            drawn = load.page(url, "browser")
        except NoBrowser:
            drawn = None
        if drawn and (page is None or len(absent(drawn)) < len(gone)):
            way, page, gone = "browser", drawn, absent(drawn)
    if failed and page is None:
        raise failed
    if page is None or len(gone) == len(wanted[0]):
        raise ResourceError(
            f"None of those values are on {url}. Copy them exactly as the page shows them, "
            "from read_page or screenshot_page. Pages behind a login can't be learned."
        )
    teach = _teach_list if len(wanted) > 1 else _teach_record
    made = teach(load, page, wanted, [(load.page(e.url, way), e.want) for e in more], way)
    made["made"]["site"] = site(url)
    for name in gone:
        made["missing"][name] = "This exact text isn't on the page."
    return made


def _from_data(load: Any, url: str, made: dict[str, Any], others: list[str]) -> tuple[str, ...]:
    """If every answer came from data the page fetched, later runs can skip the browser."""
    from ..learning.keep import read_page
    from ..learning.recipe import Recipe

    if made.get("rows"):
        names = {made["rows"].get("json", "")}
        fields = made["fields"]
    else:
        fields = {}
        for name, field in made["fields"].items():
            kept = [p for p in field["programs"] if p["do"].get("json", "").startswith("xhr ")]
            fields[name] = field | {"programs": kept}
        names = {p["do"]["json"] for f in fields.values() for p in f["programs"][:1]}
        fields = {n: f | {"programs": [p for p in f["programs"] if p["do"]["json"] in names]}
                  for n, f in fields.items()}  # fmt: skip
    if not names or not all(n.startswith("xhr ") for n in names) or len(names) > 3:
        return ()
    if not made.get("rows") and not all(f["programs"] for f in fields.values()):
        return ()
    data = tuple(sorted(n.removeprefix("xhr ") for n in names))
    drawn = Recipe("x", url, made["fields"], made.get("rows"), "browser")
    direct = Recipe("x", url, fields, made.get("rows"), "data", data)
    try:
        for address in [url, *others]:
            seen = read_page(drawn, load.page(address, "browser"))[0]
            if read_page(direct, load.page(address, "data", data, url))[0] != seen:
                return ()
    except ResourceError:
        return ()
    made["fields"] = fields
    return data


def _teach_record(
    load: Any, page: Any, wanted: list[Want], more: list[tuple[Any, Want]], way: str
) -> dict[str, Any]:
    from ..learning.program import SURE, titled, use
    from ..learning.siblings import find_siblings
    from ..learning.teach import learn

    examples = [(page, wanted[0]), *more]
    taught = {p.url for p, _ in examples}
    siblings = find_siblings(
        page, lambda u: load.page(u, way), want=4 if way == "page" else 2,
        budget=9 if way == "page" else 4, exclude=taught, values=wanted[0],
    )  # fmt: skip
    made, report = learn(examples, siblings)
    if not made["fields"]:
        raise ResourceError(
            "Those values are on the page, but not anywhere they could be found again."
        )
    proof, facts = [], [{"url": p.url, "values": w} for p, w in examples]
    for other in siblings:
        values, sure = use(other, made)
        unsure = [k for k in values if sure[k] < SURE]
        proof.append(titled(other.url, values) | ({"unsure": unsure} if unsure else {}))
        # A tool is tested on its facts for years, so nothing doubtful may become one.
        good = {k: v for k, v in values.items() if v is not None and k not in unsure}
        if good:
            facts.append({"url": other.url, "values": good})
    data = _from_data(load, page.url, made, [s.url for s in siblings]) if way == "browser" else ()
    made |= {"way": "data" if data else way, "data": data, "facts": tuple(facts[:8])}
    missing = {k: n["failed"] for k, n in report.items() if "failed" in n}
    return {
        "made": made,
        "proof": proof,
        "unsure": _questions(made["fields"], report, siblings),
        "missing": missing,
    }


AGAIN = "call learn_site again with that page in `more` and the right answer"


def _questions(fields: dict[str, Any], report: dict[str, Any], siblings: list[Any]) -> list[str]:
    """What one more example would settle, each page asked about once."""
    if not siblings:
        alone = "No similar pages were found to test on, so everything it reads is marked unsure. "
        return [
            alone + "Call learn_site again with another page like it in `more`, and its values."
        ]
    by_page: dict[str, list[str]] = {}
    for name, notes in report.items():
        if doubt := notes.get("doubt"):
            options = " or ".join(repr(o[:80]) for o in doubt["options"][:3])
            by_page.setdefault(siblings[doubt["sibling"]].url, []).append(f"is {name} {options}")
    out = [f"On {url}, {', and '.join(asked)}? If it got that wrong, {AGAIN}." for url, asked in by_page.items()]  # fmt: skip
    for name, notes in report.items():
        if same := notes.get("constant"):
            out.append(
                f"{name} is {same[:80]!r} on every other page it tried. If that isn't right for "
                f"one of them, {AGAIN}."
            )
    alike = {frozenset([k, *f["twins"]]) for k, f in fields.items() if "twins" in f}
    for names in sorted(map(sorted, alike)):
        out.append(
            f"{' and '.join(names)} had the same value, so they may be mixed up. To be safe, {AGAIN}, "
            "using a page where they differ."
        )
    return out


def _teach_list(
    load: Any, page: Any, wanted: list[Want], more: list[tuple[Any, Want]], way: str
) -> dict[str, Any]:
    from ..learning.program import SURE, use_rows
    from ..learning.rows import learn_rows

    made, report = learn_rows(page, wanted, more)
    if not made or "failed" in report:
        raise ResourceError(
            "Both rows are on the page, but not in the same repeating list. Check they come from "
            "one list, and leave out anything that isn't inside its row."
        )
    rows, sure = use_rows(page, made)
    unsure = [k for k in made["fields"] if sure.get(k, 0) < SURE]
    data = _from_data(load, page.url, made, []) if way == "browser" else ()
    made |= {"way": "data" if data else way, "data": data}
    made["facts"] = ({"url": page.url, "values": list(islice(_certain(rows, unsure), 12))},)
    sample = rows[:3] + rows[-2:] if len(rows) > 5 else rows
    missing = {
        k: "It isn't in the same place in each row." for k in wanted[0] if k not in made["fields"]
    }
    proof = [{"url": page.url, "found": len(rows), "sample": sample}]
    asks = []
    if unsure:
        proof[0]["unsure"] = unsure
        asks.append(
            f"It isn't sure of {', '.join(unsure)}. Check the sample. If it is wrong, call "
            "learn_site again with a row it got wrong as one of the two."
        )
    return {"made": made, "proof": proof, "unsure": asks, "missing": missing}


def _certain(rows: list[dict[str, Any]], unsure: list[str]) -> Iterator[dict[str, Any]]:
    """Each row with only the values that can be trusted later, as facts to test the tool on."""
    for row in rows:
        doubtful = {*unsure, *row.get("unsure", ()), "unsure"}
        if good := {k: v for k, v in row.items() if k not in doubtful and v is not None}:
            yield good


def save_rows(name: str, results: list[dict[str, Any]]) -> dict[str, Any]:
    """One spreadsheet row per record, which an agent can open without reading it all."""
    import csv

    from ..learning.program import titled
    from ..lib.net import new_folder

    rows = []
    for result in results:
        records = result.get("rows")
        if isinstance(records, list):
            rows += [titled(result["url"], record) for record in records]
        else:
            rows.append(result)
    columns = list(dict.fromkeys(k for row in rows for k in row))
    file = new_folder(None, name) / f"{name}.csv"
    with file.open("w", newline="", encoding="utf-8-sig") as out:
        sheet = csv.DictWriter(out, columns)
        sheet.writeheader()
        sheet.writerows({k: _cell(v) for k, v in row.items()} for row in rows)
    return {"saved": str(file), "rows": len(rows), "first": rows[:3]}


def _cell(value: Any) -> Any:
    """Lists in words. Text that a spreadsheet would run as a formula gets a quote in front of it."""
    if isinstance(value, list):
        return ", ".join(map(str, value))
    if isinstance(value, str) and value[:1] in FORMULA and not NUMERIC.fullmatch(value):
        return "'" + value
    return value
