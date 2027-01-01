"""Show it one page and what you want from it, and get a fast tool for every page like it."""

import json
from itertools import islice
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

from ..lib.browser import NoBrowser
from ..lib.net import slug, web_url
from ..registry import Check, ResourceError, resource

Want = dict[str, str | int | float]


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
    from ..learning.recipe import Recipe, now, save

    url = web_url(url)
    if isinstance(want, list):
        if len(want) < 2:
            raise ResourceError(
                "For a list, give two of its rows. For a single thing, give one {}."
            )
        if set(want[0]) != set(want[1]):
            raise ResourceError("Both rows need the same field names.")
    first = want[0] if isinstance(want, list) else want
    if not first:
        raise ResourceError(
            'Say what you want from the page, such as {"title": "...", "price": "..."}.'
        )

    with Loader() as load:
        learned = _learn(load, url, want, more, browser)
    made, proof, unsure, missing = learned.values()
    recipe = Recipe(
        name=slug(name or f"{made['site']}-{'-'.join(made['fields'])}", 60),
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


def _learn(load: Any, url: str, want: Any, more: list[Example], browser: str) -> dict[str, Any]:
    from ..learning.load import site
    from ..learning.page import clean
    from ..learning.rows import on_page
    from ..learning.teach import programs

    wanted = want if isinstance(want, list) else [want]

    def absent(page: Any) -> list[str]:
        """Names of the wanted values that are nowhere on the page."""
        if len(wanted) > 1:
            return [k for k in wanted[0] if not all(on_page(page, clean(w[k])) for w in wanted)]
        return [k for k, v in wanted[0].items() if not programs(page, clean(v))]

    way, page, gone = "page", None, list(wanted[0])
    if browser != "always":
        page = load.page(url)
        gone = absent(page)
    if gone:
        try:
            drawn = load.page(url, "browser")
        except NoBrowser:
            drawn = None
        if drawn and (page is None or len(absent(drawn)) < len(gone)):
            way, page, gone = "browser", drawn, absent(drawn)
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
            if read_page(direct, load.page(address, "data", data))[0] != seen:
                return ()
    except ResourceError:
        return ()
    made["fields"] = fields
    return data


def _teach_record(
    load: Any, page: Any, wanted: list[Want], more: list[tuple[Any, Want]], way: str
) -> dict[str, Any]:
    from ..learning.keep import SURE
    from ..learning.program import use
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
    proof, facts, unsure = [], [{"url": p.url, "values": w} for p, w in examples], []
    for other in siblings:
        values, sure = use(other, made)
        proof.append({"url": other.url, **values})
        good = {k: v for k, v in values.items() if v is not None and sure[k] >= SURE}
        if good:
            facts.append({"url": other.url, "values": good})
    for name, notes in report.items():
        doubt = notes.get("doubt")
        if doubt:
            options = " or ".join(repr(o[:80]) for o in doubt["options"][:3])
            unsure.append(
                f"On {siblings[doubt['sibling']].url}, is {name} {options}? If the proof has it "
                "wrong, call learn_site again and put that page in `more` with the right answer."
            )
    if not siblings:
        unsure.append("No similar pages were found to test on. Try it on one you can check.")
    data = _from_data(load, page.url, made, [s.url for s in siblings]) if way == "browser" else ()
    made |= {"way": "data" if data else way, "data": data, "facts": tuple(facts[:8])}
    missing = {k: n["failed"] for k, n in report.items() if "failed" in n}
    return {"made": made, "proof": proof, "unsure": unsure[:3], "missing": missing}


def _teach_list(
    load: Any, page: Any, wanted: list[Want], more: list[tuple[Any, Want]], way: str
) -> dict[str, Any]:
    from ..learning.program import use_rows
    from ..learning.rows import learn_rows

    made, report = learn_rows(page, wanted)
    if not made or "failed" in report:
        raise ResourceError(
            "Both rows are on the page, but not in the same repeating list. Check they come from "
            "one list, and leave out anything that isn't inside its row."
        )
    rows = use_rows(page, made)[0]
    data = _from_data(load, page.url, made, []) if way == "browser" else ()
    made |= {"way": "data" if data else way, "data": data}
    made["facts"] = ({"url": page.url, "values": list(islice(rows, 12))},)
    sample = rows[:3] + rows[-2:] if len(rows) > 5 else rows
    missing = {
        k: "It isn't in the same place in each row." for k in wanted[0] if k not in made["fields"]
    }
    proof = [{"url": page.url, "found": len(rows), "sample": sample}]
    return {"made": made, "proof": proof, "unsure": [], "missing": missing}


def save_rows(name: str, results: list[dict[str, Any]]) -> dict[str, Any]:
    """One spreadsheet row per record, which an agent can open without reading it all."""
    import csv

    from ..lib.net import new_folder

    rows = [
        {"url": r["url"], **row}
        for r in results
        for row in r.get("rows", [{k: v for k, v in r.items() if k != "url"}])
    ]
    columns = list(dict.fromkeys(k for row in rows for k in row))
    file = new_folder(None, name) / f"{name}.csv"
    with file.open("w", newline="", encoding="utf-8-sig") as out:
        sheet = csv.DictWriter(out, columns)
        sheet.writeheader()
        sheet.writerows(
            {k: json.dumps(v) if isinstance(v, list) else v for k, v in row.items()} for row in rows
        )
    return {"saved": str(file), "rows": len(rows), "first": rows[:3]}
