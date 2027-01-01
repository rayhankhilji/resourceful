"""The engine behind learn_site, on small pages made up here: what it reads, and when it is unsure."""

import csv
import json

import pytest

from resourceful.learning.page import Page, number, numbers
from resourceful.learning.program import SURE, read, use, use_rows, valid, valid_rows
from resourceful.learning.rows import find_rows_again, learn_rows
from resourceful.learning.siblings import find_siblings
from resourceful.learning.teach import learn
from resourceful.registry import ResourceError
from resourceful.registry import use as call
from resourceful.resources.learn_site import _learn, save_rows


def page(body, url="https://shop.test/item/1"):
    return Page(f"<html><body>{body}</body></html>", url)


def facts(*pairs):
    """A list of facts, as <dt> and <dd>."""
    return "<dl>" + "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in pairs) + "</dl>"


def taught(body, want, *others):
    made, report = learn([(page(body), want)], [page(b) for b in others])
    assert all(valid(f) is None for f in made["fields"].values())
    return made, report


def unsure(made, body):
    values, sure = use(page(body), made)
    return values, {k for k in values if sure[k] < SURE}


# --- a label is a witness

CARS = [
    facts(("Maker", "Volvo"), ("Colour", "Red"), ("Seats", "5"), ("Year", "1998")),
    facts(("Maker", "Saab"), ("Colour", "Blue"), ("Seats", "4"), ("Year", "2003")),
    facts(("Maker", "Fiat"), ("Seats", "2"), ("Year", "1971")),
    facts(("Maker", "Skoda"), ("Colour", "Green"), ("Seats", "7"), ("Year", "2011")),
]


def test_a_row_is_known_by_its_label_and_not_by_its_place():
    made, _ = taught(CARS[0], {"seats": "5", "year": "1998"}, *CARS[1:])
    values, doubtful = unsure(made, facts(("Owner", "Ann"), ("Year", "1984"), ("Seats", "3")))
    assert values == {"seats": "3", "year": "1984"}
    assert not doubtful


def test_a_value_whose_label_is_not_printed_is_empty():
    made, _ = taught(CARS[0], {"colour": "Red"}, *CARS[1:])
    values, _ = unsure(made, facts(("Maker", "Lada"), ("Seats", "4"), ("Year", "1980")))
    assert values == {"colour": None}


def test_the_name_of_a_field_picks_between_two_labels():
    def match(home, away, score):
        return facts(("Home goals", home), ("Away goals", away)) + f"<p>{score}</p>"

    others = [match(1, 3, "x"), match(0, 2, "y"), match(4, 1, "z")]
    made, _ = taught(match(2, 2, "w"), {"away": "2"}, *others)
    assert unsure(made, match(5, 6, "v")) == ({"away": "6"}, set())


def test_a_second_figure_after_the_label_is_doubtful():
    """Where it once said War 57.8, it now says War 1.9 57.8: this year's and the total."""

    def player(*war):
        return (
            facts(("Games", "99"))
            + f"<div><b>War</b>{''.join(f'<p>{w}</p>' for w in war)}<i>Hits</i></div>"
        )

    made, _ = taught(player("57.8"), {"war": "57.8"}, *map(player, ("4.1", "12.0", "33.3")))
    assert unsure(made, player("8.5")) == ({"war": "8.5"}, set())
    assert unsure(made, player("1.9", "64.2"))[1] == {"war"}


# --- values as the page shows them


@pytest.mark.parametrize(
    ("text", "value"),
    [("24 301 stars", 24301), ("1 546", 1546), ("12 100 5", 12), ("2020 100", 2020), ("7", 7)],
)
def test_spaces_join_hundreds_only_in_one_well_formed_number(text, value):
    assert number(text) == value


def test_two_numbers_stay_two():
    assert [n for n, _, _ in numbers("3 of 120")] == [3, 120]


def prices(*texts):
    return [f'<h1>Thing {k}</h1><p class="price">{t}</p>' for k, t in enumerate(texts)]


def test_currency_and_unit_are_kept():
    first, *rest = prices("£9.50", "£12.00", "£7.25", "£1,300.00")
    made, _ = taught(first, {"price": "£9.50"}, *rest)
    assert unsure(made, prices("£2.00")[0]) == ({"price": "£2.00"}, set())


@pytest.mark.parametrize("odd", ["Free", "$9.50"])
def test_a_value_unlike_the_examples_is_shown_but_marked(odd):
    first, *rest = prices("£9.50", "£12.00", "£7.25")
    made, _ = taught(first, {"price": "£9.50"}, *rest)
    assert unsure(made, prices(odd)[0]) == ({"price": odd}, {"price"})


def test_a_version_is_not_cut_short():
    first, *rest = (f"<h1>Tool</h1><p>Version {v} out now</p>" for v in ("2.1.0", "1.0.4", "3.2.2"))
    made, _ = taught(first, {"version": "2.1.0"}, *rest)
    values, _ = unsure(made, "<h1>Tool</h1><p>Version 4.0.0-beta1 out now</p>")
    assert values["version"] != "4.0.0"


# --- tables


def table(*rows):
    return "<table>" + "".join(f"<tr>{r}</tr>" for r in rows) + "</table>"


def cells(*texts, tag="td"):
    return "".join(f"<{tag}>{t}</{tag}>" for t in texts)


AWARDS = table(
    cells("Prize", "Year", "Who", "Result", tag="th"),
    '<td rowspan="2">Palme</td>' + cells("1994", "Ann", "Won"),
    cells("1995", "Bo", "Lost"),
    '<td rowspan="3">Bear</td>' + cells("1996", "Cy", "Won"),
    cells("1997", "Di", "Won"),
    cells("1998", "Ed", "Lost"),
)


def test_a_cell_that_spans_rows_belongs_to_each_of_them():
    rows = [
        {"prize": "Palme", "who": "Ann", "result": "Won"},
        {"prize": "Bear", "who": "Di", "result": "Won"},
    ]
    made, _ = learn_rows(page(AWARDS), rows)
    assert valid_rows(made["rows"]) is None
    got, _ = use_rows(page(AWARDS), made)
    assert [(r["prize"], r["who"], r["result"]) for r in got] == [
        ("Palme", "Ann", "Won"), ("Palme", "Bo", "Lost"), ("Bear", "Cy", "Won"),
        ("Bear", "Di", "Won"), ("Bear", "Ed", "Lost"),
    ]  # fmt: skip


def medals(order, rows, css="medals"):
    head = cells(*order, tag="th")
    body = (cells(*(row[k] for k in order)) for row in rows)
    return f'<div class="{css}">{table(head, *body)}</div>'


GAMES = [
    {"Country": c, "Gold": g, "Silver": s}
    for c, g, s in (("Peru", "3", "5"), ("Chad", "1", "0"), ("Laos", "0", "4"), ("Fiji", "2", "2"))
]
TWO = [
    {"country": "Peru", "gold": "3", "silver": "5"},
    {"country": "Laos", "gold": "0", "silver": "4"},
]


def test_columns_are_read_by_heading_wherever_they_moved():
    made, _ = learn_rows(page(medals(["Country", "Gold", "Silver"], GAMES)), TWO)
    moved = page(medals(["Silver", "Country", "Gold"], GAMES, css="renamed"))
    got, sure = use_rows(moved, made)
    assert got[0] == {"country": "Peru", "gold": "3", "silver": "5"}
    assert len(got) == 4
    assert all(s >= SURE for s in sure.values())


def test_a_column_that_is_gone_is_empty():
    made, _ = learn_rows(page(medals(["Country", "Gold", "Silver"], GAMES)), TWO)
    got, _ = use_rows(page(medals(["Country", "Silver"], GAMES)), made)
    assert [r["gold"] for r in got] == [None] * 4


# --- lists


def story(title, topic, note=""):
    extra = f'<div class="note">{note}</div>' if note else ""
    return (
        f'<li class="story"><div class="title">{title}</div>{extra}'
        f'<div class="topic">{topic}</div></li>'
    )


STORIES = [
    ("Bridge opens", "Roads", "12 pages"), ("Rain all week", "Weather", "3 pages"),
    ("Mill saved", "History", ""), ("Bakery wins", "Food", "9 pages"), ("Library moves", "Books", ""),
]  # fmt: skip


def test_a_missing_part_of_a_record_is_not_filled_from_its_neighbour():
    news = page(f"<ul>{''.join(story(*s) for s in STORIES)}</ul>")
    rows = [dict(zip(("title", "topic", "note"), s)) for s in STORIES[:2]]
    made, _ = learn_rows(news, rows)
    got, _ = use_rows(news, made)
    assert [r["note"] for r in got] == [note or None for *_, note in STORIES]


def test_only_the_odd_row_says_it_is_unsure():
    def shelf(*prices):
        return page("<ul>" + "".join(
            f'<li class="book"><b>Book {k}</b><i class="price">{p}</i></li>'
            for k, p in enumerate(prices)
        ) + "</ul>")  # fmt: skip

    books = shelf("£3.00", "£4.50", "£6.00", "£7.10", "Free", "£2.20")
    made, _ = learn_rows(
        books, [{"title": "Book 0", "price": "£3.00"}, {"title": "Book 1", "price": "£4.50"}]
    )
    got, sure = use_rows(books, made)
    assert sure["price"] >= SURE
    assert [r.get("unsure") for r in got] == [None, None, None, None, ["price"], None]
    assert got[4]["price"] == "Free"


def test_old_rows_lead_to_the_new_place_of_a_list():
    rows = [{"title": t, "topic": p} for t, p, _ in STORIES]
    new = page(
        "<main>" + "".join(f"<p><b>{t}</b> <i>{p}</i></p>" for t, p, _ in STORIES) + "</main>"
    )
    made = find_rows_again(new, rows)
    assert use_rows(new, made)[0] == rows


# --- doubt


def test_without_other_pages_everything_is_unsure():
    made, _ = taught(CARS[0], {"seats": "5"})
    assert unsure(made, CARS[1]) == ({"seats": "4"}, {"seats"})


def test_a_second_example_settles_it():
    made, _ = learn([(page(CARS[0]), {"seats": "5"}), (page(CARS[1]), {"seats": "4"})])
    assert unsure(made, CARS[3]) == ({"seats": "7"}, set())


def two_prices(now, before):
    return f'<h1>Thing</h1><p class="a">{now}</p><section><p class="b">{before}</p></section>'


def test_a_value_printed_in_two_places_is_asked_about_until_it_is_settled():
    first, second = two_prices("£5", "£5"), two_prices("£6", "£8")
    rest = [two_prices("£7", "£9"), two_prices("£2", "£3")]
    made, report = taught(first, {"price": "£5"}, second, *rest)
    assert report["price"]["doubt"]
    assert unsure(made, two_prices("£1", "£4"))[1] == {"price"}
    examples = [(page(first), {"price": "£5"}), (page(second), {"price": "£8"})]
    made, _ = learn(examples, [page(b) for b in rest])
    assert unsure(made, two_prices("£1", "£4")) == ({"price": "£4"}, set())


def test_two_fields_with_one_value_get_the_label_that_suits_each():
    def recipe(prep, cook):
        return facts(("Prep time", prep), ("Cook time", cook), ("Serves", "4"))

    others = [recipe("5 min", "20 min"), recipe("15 min", "40 min"), recipe("8 min", "9 min")]
    made, _ = taught(recipe("10 min", "10 min"), {"prep": "10 min", "cook": "10 min"}, *others)
    assert unsure(made, recipe("1 min", "2 min")) == ({"prep": "1 min", "cook": "2 min"}, set())


# --- other pages of the same kind


def test_pages_of_another_kind_are_no_siblings():
    def product(k):
        links = "".join(
            f'<a href="/x-a{n}">Item {n}</a><a href="/y-c{n}">Kind {n}</a>' for n in range(1, 6)
        )
        return page(
            f"<h1>Item {k}</h1>{facts(('Weight', k), ('Stock', k))}{links}",
            f"https://shop.test/x-a{k}",
        )

    def load(url):
        k = url[-1]
        return product(k) if "-a" in url else page("<h1>Kind</h1><ul><li>One</li></ul>", url)

    found = find_siblings(
        product("9"),
        load,
        want=4,
        budget=9,
        exclude={"https://shop.test/x-a9"},
        values={"weight": "9"},
    )
    assert found
    assert all("-a" in p.url for p in found)


# --- what the tool says


class Site:
    """Gives made-up pages where learn_site would load real ones."""

    def __init__(self, pages):
        self.pages = {f"https://shop.test/car/{k}": b for k, b in enumerate(pages)}

    def page(self, url, way="page", data=(), like=""):
        if way != "page" or url not in self.pages:
            raise ResourceError(f"{url} answered with HTTP 404")
        links = "".join(f'<a href="{u}">{u}</a>' for u in self.pages)
        return page(self.pages[url] + links, url)


def test_the_proof_says_what_it_is_unsure_of_and_no_doubt_becomes_a_fact():
    cars = [f"{c}<h1>Car</h1>" for c in prices("£9.50", "£12.00", "£7.25", "£8.10", "Free")]
    got = _learn(Site(cars), "https://shop.test/car/0", {"price": "£9.50"}, [], "auto")
    free = next(p for p in got["proof"] if p["price"] == "Free")
    assert free["unsure"] == ["price"]
    assert "Free" not in [f["values"].get("price") for f in got["made"]["facts"]]


def test_it_says_so_when_it_found_nothing_to_test_on():
    got = _learn(Site(CARS[:1]), "https://shop.test/car/0", {"seats": "5"}, [], "auto")
    assert got["proof"] == []
    assert "marked unsure" in got["unsure"][0]


@pytest.mark.parametrize("name", ["unsure", "error", "", "a name of far too many words"])
def test_a_field_name_that_cannot_work_is_refused_before_any_visit(name):
    with pytest.raises(ResourceError, match="field name"):
        call("learn_site", {"url": "https://shop.test/1", "want": {name: "x"}})


def test_a_spreadsheet_keeps_every_field_and_runs_no_formula(tmp_path, monkeypatch):
    monkeypatch.setenv("RESOURCEFUL_DIR", str(tmp_path))
    results = [
        {
            "page": "https://shop.test/1",
            "url": "/photo.jpg",
            "rows": "12",
            "name": '=HYPERLINK("x")',
        },
        {"url": "https://shop.test/2", "name": "-5.20", "unsure": ["name", "rows"]},
    ]
    with open(save_rows("cars", results)["saved"], encoding="utf-8-sig", newline="") as file:
        first, second = csv.DictReader(file)
    assert (first["page"], first["url"], first["rows"]) == (
        "https://shop.test/1",
        "/photo.jpg",
        "12",
    )
    assert first["name"] == '\'=HYPERLINK("x")'
    assert (second["name"], second["unsure"]) == ("-5.20", "name, rows")


# --- a recipe from a stranger


def good():
    made, _ = taught(CARS[0], {"seats": "5"}, *CARS[1:])
    return json.loads(json.dumps(made["fields"]["seats"]))


def put(where, value):
    """Change one part of a good field."""

    def change(field):
        *path, last = where
        for step in path:
            field = field[step]
        field[last] = value

    return change


@pytest.mark.parametrize("change", [
    put(["programs"], []), put(["programs"], "x"), put(["programs", 0, "do"], {"at": "x"}),
    put(["programs", 0, "do"], {"at": [{"label": ["x"]}]}), put(["programs", 0, "do"], {"at": [{"run": "x"}]}),
    put(["programs", 0, "do"], {"at": [{"tag": "p", "n": 1.5}]}), put(["programs", 0, "do"], {"at": [], "take": 3}),
    put(["programs", 0, "do"], {"said": "x", "cut": {"number": "a"}}), put(["programs", 0, "w"], "lots"),
    put(["programs", 0, "w"], float("nan")), put(["programs", 0, "do"], {"json": "x", "at": ["*"] * 9}),
    put(["witness"], [{"at": 3}]), put(["within"], "x"), put(["then"], ["x"]), put(["most"], 7),
    put(["shape"], {"max": "long"}), put(["as"], "code"), put(["other"], 1),
])  # fmt: skip
def test_a_damaged_field_is_refused_with_a_reason(change):
    field = good()
    assert valid(field) is None
    change(field)
    assert isinstance(valid(field), str)


@pytest.mark.parametrize("rows", [
    [], {}, {"each": "tr"}, {"each": {"tag": 3}}, {"each": {"tag": "tr"}, "in": "x"}, {"json": "x", "at": 3},
    {"each": {"tag": "tr"}, "direct": "yes"}, {"each": {"tag": "tr"}, "heads": "x"}, {"each": {"tag": "tr"}, "do": 1},
])  # fmt: skip
def test_damaged_rows_are_refused_with_a_reason(rows):
    assert isinstance(valid_rows(rows), str)


def test_a_field_from_before_witnesses_still_reads():
    old = {"programs": [{"do": {"at": [{"tag": "h1"}]}, "kind": "tag", "w": 1.0, "miss": 0.5}]}
    assert valid(old) is None
    assert read(page("<h1>Hi</h1>"), old) == ("Hi", 1.0)
