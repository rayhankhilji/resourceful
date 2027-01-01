"""What happens to a learned tool when its site changes, breaks, or isn't what the tool's maker says."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from resourceful.learning import load, recipe
from resourceful.learning.page import Page
from resourceful.learning.rows import find_rows_again
from resourceful.lib import net
from resourceful.lib.browser import NoBrowser
from resourceful.registry import use

GOODS = {  # {path: (title, price, brand, stock)}
    "desk": ("Oak Desk", "£249.00", "Hartley", "12"),
    "lamp": ("Linen Lamp", "£38.50", "Lumen", "85"),
    "kettle": ("Steel Kettle", "£64.99", "Brewster", "7"),
    "rug": ("Wool Rug", "£412.00", "Norfold", "3"),
    "vase": ("Glass Vase", "£27.25", "Clearwell", "156"),
    "hook": ("Brass Hook", "£9.80", "Ironby", "310"),
    "tray": ("Marble Tray", "£72.00", "Carrara", "18"),
    "pan": ("Copper Pan", "£118.60", "Softly", "29"),
}
LINKED = list(GOODS)[:5]  # The site only links to these, so they are what it is tested on.
FIRST = dict(zip(("title", "price", "brand", "stock"), GOODS["desk"]))
NAV = "".join(f'<a href="/p/{k}">{GOODS[k][0]}</a> ' for k in LINKED)


def page(body, title="Shop"):
    """A page in the shop's frame."""
    text = (
        f'<html><head><title>{title}</title></head><body><header class="top"><a class="logo" '
        f'href="/">Shop</a></header><nav class="menu">{NAV}</nav>{body}'
        '<footer class="foot"><p class="phone">Call 0800 555 010</p></footer></body></html>'
    )
    return "text/html; charset=utf-8", text.encode()


def plain(title, price, brand, stock, extra=""):
    return page(
        f'<div class="product"><h1 class="name">{title}</h1><div class="buy"><span class="price">'
        f'{price}</span></div><table class="spec"><tr><th>Brand</th><td class="brand">{brand}</td>'
        f'</tr><tr><th>Stock</th><td class="stock">{stock}</td></tr></table>{extra}'
        '<p class="delivery">Free delivery</p></div>'
    )


def anew(title, price, brand, stock, extra=""):
    """The same facts in another design, without any of the old labels or classes."""
    return page(
        f'<main><h2 class="pdp-title">{title}</h2><p class="maker">by <em>{brand}</em></p>{extra}'
        f'<b class="amount">{price}</b><i class="left">{stock}</i> left</main>'
    )


def as_data(title, price, brand, stock):
    item = {"item": {"name": title, "cost": price, "maker": {"n": brand}, "qty": stock}}
    return page(
        f'<div id="root"></div><script type="application/json" id="state">{json.dumps(item)}'
        "</script>"
    )


def times(price, by):
    return f"£{float(price[1:]) * by:.2f}"


@pytest.fixture(autouse=True)
def quick_and_offline(tmp_path, monkeypatch):
    def no_browser():
        raise NoBrowser("There is no browser in these tests.")

    monkeypatch.setenv("RESOURCEFUL_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(net, "LOCAL_TOO", True)
    monkeypatch.setattr(load, "PAUSE", 0)
    monkeypatch.setattr(load, "new_page", no_browser)


class Shop:
    """A website with one tool for it, taught on the plain design."""

    def __init__(self, site):
        self.site = site
        self.show(plain)
        self.tool = self.teach(f"{site.url}/p/desk", FIRST)

    def teach(self, url, want):
        return use("learn_site", {"url": url, "want": want, "name": "shop"})["tool"]

    def show(self, *designs):
        """Every product in this design, or in each of several designs by turns."""
        for k, (path, facts) in enumerate(GOODS.items()):
            self.site.pages[f"/p/{path}"] = designs[k % len(designs)](*facts)

    def everywhere(self, answer):
        self.site.pages.update(dict.fromkeys(list(self.site.pages), answer))

    def read(self, *paths):
        """({path: result}, notes)"""
        paths = paths or ("hook", "tray", "pan")
        got = use(self.tool, {"urls": [f"{self.site.url}/p/{p}" for p in paths]})
        return dict(zip(paths, got["results"])), got.get("repairs", {})

    def later(self, days=8):
        """As if this many days passed since the last test."""
        then = (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="seconds")
        recipe.save(replace(self.recipe, proven=then))

    @property
    def recipe(self):
        return recipe.all_recipes()[self.tool]


@pytest.fixture
def shop(site):
    return Shop(site)


def sure(result):
    """What it says without a doubt."""
    return {
        k: v for k, v in result.items() if k not in ("url", "unsure") and k not in result.get("unsure", ())
    }  # fmt: skip


def facts(path, **changes):
    return dict(zip(FIRST, GOODS[path])) | changes


# --- a value that changes is no fault


@pytest.mark.parametrize("extra", [
    '<h3>Price history</h3><p class="then">January: {price}</p>',
    '<p class="old">Was <s>{price}</s></p>',
], ids=["a price history", "a struck out price"])  # fmt: skip
def test_the_old_price_elsewhere_on_the_page_never_replaces_the_new_one(shop, extra):
    def dearer(title, price, brand, stock):
        return plain(title, times(price, 1.13), brand, stock, extra.format(price=price))

    before = shop.recipe.fields
    shop.show(dearer)
    shop.later()
    for _ in range(2):  # and not the next time either
        got, _ = shop.read()
        assert [r["price"] for r in got.values()] == ["£11.07", "£81.36", "£134.02"]
    assert shop.recipe.fields == before


def test_changed_values_become_the_new_facts(shop):
    shop.show(lambda t, p, b, s: plain(t, times(p, 2), b, s))
    for _ in range(4):  # a quick test takes two pages at a time
        shop.later()
        assert "price" not in shop.read()[1]
    remembered = {f["values"]["title"]: f["values"].get("price") for f in shop.recipe.facts}
    assert remembered["Oak Desk"] == "£498.00"
    assert remembered["Wool Rug"] == "£824.00"


def test_a_sale_price_that_takes_the_old_place_is_a_guess_until_the_sale_ends(shop):
    def sale(title, price, brand, stock):
        both = f'<s>{price}</s></span> <span class="price">{times(price, 0.8)}'
        return plain(title, both, brand, stock)

    shop.show(sale)
    shop.later()
    got, notes = shop.read()
    assert got["tray"]["price"] == "£57.60"
    assert got["tray"]["unsure"] == ["price"]
    assert "guess" in notes["price"]
    shop.show(plain)
    assert sure(shop.read()[0]["tray"]) == facts("tray")


# --- redesigns


def test_after_a_redesign_it_reads_the_new_pages_and_still_the_old_ones(shop):
    shop.show(anew)
    shop.later()
    got, notes = shop.read()
    assert {k: sure(r) for k, r in got.items()} == {k: facts(k) for k in got}
    assert all(note.startswith("mended") for note in notes.values())
    shop.show(plain)
    got, notes = shop.read()
    assert {k: sure(r) for k, r in got.items()} == {k: facts(k) for k in got}
    assert not notes


@pytest.mark.parametrize("designs", [(plain, as_data), (as_data, plain)], ids=["odd", "even"])
def test_half_a_site_may_keep_its_old_design(shop, designs):
    shop.show(*designs)
    shop.later()
    got, _ = shop.read(*GOODS)
    assert {k: sure(r) for k, r in got.items()} == {k: facts(k) for k in got}


def test_designs_are_remembered_only_up_to_a_limit(shop):
    for k in range(4):

        def other(title, price, brand, stock, k=k):
            return page(f'<main class="v{"abcd"[k]}">{"<hr>" * k}<h{k + 2}>{title}</h{k + 2}>'
                        f"<p>{brand}</p><b>{price}</b><i>{stock}</i></main>")  # fmt: skip

        shop.show(other)
        shop.later()
        assert sure(shop.read()[0]["tray"]) == facts("tray")
    newest = shop.recipe.mended[-1]
    assert all(len(ways) <= 2 for ways in newest["also"].values())
    assert not any("also" in entry for entry in shop.recipe.mended[:-1])


def test_a_number_that_only_moves_like_the_old_one_is_marked(shop):
    """The real price now needs an account. What is left is the list price."""
    shop.show(lambda t, p, b, s: anew(t, times(p, 1.25), b, s))
    shop.later()
    got, notes = shop.read()
    assert all("price" in r["unsure"] for r in got.values())
    assert "guess" in notes["price"]
    assert sure(got["tray"])["brand"] == "Carrara"
    assert "price" in shop.read()[0]["tray"]["unsure"]  # and it stays marked


def test_one_word_that_could_be_anywhere_is_no_proof(site):
    for k in GOODS:
        site.pages[f"/p/{k}"] = page(
            f'<h1 class="name">{GOODS[k][0]}</h1><p class="av">In stock</p>'
        )
    shop = object.__new__(Shop)
    shop.site = site
    shop.tool = shop.teach(f"{site.url}/p/desk", {"title": "Oak Desk", "state": "In stock"})
    for k in GOODS:
        site.pages[f"/p/{k}"] = page(f"<h2>{GOODS[k][0]}</h2><i>Gone</i><b>In stock in Leeds</b>")
    shop.later()
    got, notes = shop.read()
    assert all("state" in r["unsure"] for r in got.values())
    assert notes["state"].startswith("broken")
    assert "learn_site" in notes["state"]


def test_a_redesign_that_gives_another_thing_the_old_name_is_noticed(shop):
    """The old answers are all there, in another place, while the old place says something new."""

    def muddled(title, price, brand, stock):
        kind, body = plain(title, price, brand, stock)
        new = f'<h1 class="name">Range {stock}</h1><h2>{title}</h2>'
        return kind, body.replace(f'<h1 class="name">{title}</h1>'.encode(), new.encode())

    shop.show(muddled)
    shop.later()
    got, notes = shop.read()
    assert all(
        r["title"].startswith("Range") is ("title" in r.get("unsure", ())) for r in got.values()
    )
    assert "title" in notes


# --- pages that aren't what they say


NOTICES = {
    "an error": page('<h1 class="name">Something went wrong</h1><p>Reference a81-22</p>'),
    "consent": page(
        '<h1>We value your privacy</h1><table class="spec"><tr><th>Brand</th><td class="brand">Shop'
        ' Ltd</td></tr><tr><th>Stock</th><td class="stock">30</td></tr></table>'
    ),
    "maintenance": page('<h1 class="name">Back soon</h1><span class="price">£0.00</span>'),
    "one product for every address": plain(*GOODS["hook"]),
    "the home page": page("".join(f"<p>{' '.join(facts)}</p>" for facts in GOODS.values())),
}


@pytest.mark.parametrize("notice", NOTICES)
def test_a_notice_at_every_address_is_never_read_or_learned_from(shop, notice):
    shop.read()
    before, working = shop.recipe, dict(shop.site.pages)
    shop.everywhere(NOTICES[notice])
    shop.later()
    for _ in range(2):  # the second call knows it without another test
        got, notes = shop.read("lamp", "tray", "pan")
        assert all(r[k] is None and k in r["unsure"] for r in got.values() for k in FIRST)
        assert "broken" in notes["site"]
    after = shop.recipe
    assert (after.fields, after.facts, after.mended) == (before.fields, before.facts, before.mended)
    shop.site.pages.update(working)
    got, notes = shop.read()
    assert {k: sure(r) for k, r in got.items()} == {k: facts(k) for k in got}
    assert not notes


def test_a_sign_in_page_that_differs_a_little_each_time_is_not_learned_from(shop):
    before = shop.recipe
    for k, (title, *_) in GOODS.items():
        shop.site.pages[f"/p/{k}"] = page(
            f'<h1 class="name">Members only</h1><p>Go back to {title}</p><p>Spend over £10</p>')  # fmt: skip
    shop.later()
    got, _ = shop.read()
    assert all(not sure(r) for r in got.values())
    assert shop.recipe.fields == before.fields


def test_one_page_of_another_kind_is_marked_among_good_ones(shop):
    shop.site.pages["/p/pan"] = page('<h1 class="name">No longer sold</h1>')
    got, notes = shop.read("hook", "tray", "pan")
    assert sure(got["pan"]) == {}
    assert sure(got["tray"]) == facts("tray")
    assert "/p/pan" in notes["pages"]


def test_the_build_of_healthy_pages_tells_when_a_lone_value_is_off(site):
    """With only a title to go by, nothing but the rest of the page can tell."""
    shop = Shop(site)
    shop.tool = use("learn_site", {"url": f"{site.url}/p/desk", "want": {"title": "Oak Desk"}})[
        "tool"
    ]
    shop.read()
    shop.site.pages["/p/pan"] = page('<h1 class="name">No longer sold</h1>')
    got, _ = shop.read("pan")
    assert got["pan"]["unsure"] == ["title"]


def test_it_says_when_the_pages_it_remembers_are_gone(shop):
    shop.show(as_data)
    for k in LINKED:
        del shop.site.pages[f"/p/{k}"]
    shop.later()
    got, notes = shop.read()
    assert not any(map(sure, got.values()))
    assert "gone" in notes["test"]
    assert "learn_site" in notes["test"]


def test_pages_that_are_gone_make_way_for_others_while_all_is_well(shop):
    for k in LINKED:
        del shop.site.pages[f"/p/{k}"]
    shop.later()
    assert not shop.read()[1]
    assert {f["values"]["title"] for f in shop.recipe.facts} == {
        "Brass Hook",
        "Marble Tray",
        "Copper Pan",
    }
    shop.show(anew)
    shop.later()
    assert sure(shop.read()[0]["tray"]) == facts("tray")


# --- lists


ROWS = [{"title": t, "price": p, "brand": b} for t, p, b, _ in GOODS.values()]
OTHERS = [
    {"title": f"{w} Bench", "price": f"£{13 + 17 * k}.50", "brand": f"{w}ford"}
    for k, w in enumerate(["Teak", "Slate", "Felt", "Iron", "Clay", "Silk", "Zinc", "Hemp", "Tin", "Jute"])
]  # fmt: skip


def table(rows, extra=""):
    cells = "".join(
        f'<tr class="g"><td class="n">{r["title"]}</td><td class="p">{r["price"]}</td>'
        f'<td class="b">{r["brand"]}</td></tr>' for r in rows
    )  # fmt: skip
    return page(f'<h1>Goods</h1>{extra}<table class="goods">{cells}</table>')


def cards(rows, price="<b>{price}</b>", extra=""):
    made = "".join(
        f'<article class="card"><h3>{r["title"]}</h3><p class="mk">{r["brand"]}</p>'
        f"<div>{price.format(**r)}</div></article>" for r in rows
    )  # fmt: skip
    return page(f'<h1>Goods</h1>{extra}<div class="grid">{made}</div>')


@pytest.fixture
def goods(site):
    shop = Shop(site)
    site.pages["/goods"] = table(ROWS)
    recipe.forget("shop")
    shop.tool = shop.teach(f"{site.url}/goods", ROWS[:2])
    return shop


def rows_after(goods, new):
    goods.site.pages["/goods"] = new
    goods.later()
    got = use(goods.tool, {"urls": [f"{goods.site.url}/goods"]})
    return got["results"][0], got.get("repairs", {})


def test_a_list_that_moved_into_data_is_found_again(goods):
    items = {"p": [{"name": r["title"], "cost": r["price"], "by": {"n": r["brand"]}} for r in ROWS]}
    got, notes = rows_after(
        goods, page(f'<script type="application/json" id="s">{json.dumps(items)}</script>')
    )
    assert got["rows"] == ROWS
    assert "unsure" not in got
    assert notes == {"rows": "mended: old rows found again"}


def test_a_column_that_is_gone_does_not_lose_the_others(goods):
    got, notes = rows_after(goods, cards([r | {"brand": ""} for r in ROWS]))
    assert [(r["title"], r["price"]) for r in got["rows"]] == [
        (r["title"], r["price"]) for r in ROWS
    ]
    assert got["unsure"] == ["brand"]
    assert "brand" in notes


def test_new_prices_in_a_new_design_are_marked_as_a_guess(goods):
    dearer = [r | {"price": times(r["price"], 1.1)} for r in ROWS]
    got, _ = rows_after(goods, cards(dearer))
    assert got["rows"] == dearer
    assert got["unsure"] == ["price"]


def test_a_struck_out_price_in_a_list_is_not_taken_for_the_price(goods):
    sale = [r | {"now": times(r["price"], 0.8)} for r in ROWS]
    got, _ = rows_after(goods, cards(sale, "<s>{price}</s> <b>{now}</b>"))
    assert [r["price"] for r in got["rows"]] == [r["now"] for r in sale]
    assert got["unsure"] == ["price"]


def test_the_list_of_things_sold_out_is_not_passed_off_as_the_main_list(goods):
    gone = "".join(
        f"<li><i>{r['title']}</i> <u>{r['brand']}</u> <em>{r['price']}</em></li>" for r in ROWS[:6]
    )
    got, _ = rows_after(goods, cards(OTHERS, extra=f'<ul class="soldout">{gone}</ul>'))
    assert set(got["unsure"]) == {"title", "price", "brand"}


def test_a_short_list_of_other_things_in_the_old_place_is_not_enough(goods):
    got, _ = rows_after(goods, table(OTHERS[:2]))
    assert set(got["unsure"]) == {"title", "price", "brand"}


def test_a_list_with_only_new_rows_is_fine_and_remembers_them(goods):
    got, notes = rows_after(goods, table(OTHERS))
    assert (got["rows"], notes) == (OTHERS, {})
    assert goods.recipe.facts[0]["values"] == OTHERS
    got, _ = rows_after(goods, cards(OTHERS))  # so that it can be mended a year later
    assert got["rows"] == OTHERS


def test_an_empty_list_is_said_to_be_empty(goods):
    got, notes = rows_after(goods, table([]))
    assert got["rows"] == []
    assert got["unsure"]
    assert "rows" in notes


def test_rows_are_found_again_without_the_values_that_changed():
    new = Page(cards([r | {"price": "£1.00"} for r in ROWS])[1], "https://example.com/")
    assert set(find_rows_again(new, ROWS)["fields"]) == {"title", "brand"}


# --- a tool from somebody else


def handed_over(shop, **changes):
    """The tool's file as it would come from another machine, which says it was just tested."""
    file = recipe.folder() / f"{shop.tool}.json"
    raw = json.loads(file.read_text("utf-8")) | {"proven": recipe.now()} | changes
    file.write_text(json.dumps(raw), "utf-8")


def test_a_strangers_tool_proves_itself_the_first_time_and_not_again(shop):
    handed_over(shop)
    asked = []
    pages = shop.site.pages
    shop.site.pages = type(
        "Seen", (dict,), {"get": lambda s, k, d=None: asked.append(k) or dict.get(s, k, d)}
    )(pages)
    got, notes = shop.read("tray")
    assert sure(got["tray"]) == facts("tray")
    assert not notes
    assert "/p/lamp" in asked
    asked.clear()
    shop.read("tray")
    assert asked == ["/robots.txt", "/p/tray"]


def test_a_strangers_tool_that_does_not_keep_its_word_is_marked(shop):
    """It reads the stock, and calls it the price."""
    fields = dict(shop.recipe.fields)
    handed_over(shop, fields=fields | {"price": fields["stock"]})
    for _ in range(2):
        got, notes = shop.read("tray")
        assert "price" in got["tray"]["unsure"] or got["tray"]["price"] == "£72.00"
        assert got["tray"].get("unsure") is None or "price" in notes


@pytest.mark.parametrize("remembered", [[], None], ids=["no answers", "pages that are gone"])
def test_a_strangers_tool_that_cannot_be_tested_is_never_sure(shop, remembered):
    if remembered is None:
        remembered = [{"url": f"{shop.site.url}/p/nothing", "values": FIRST}]
    handed_over(shop, facts=remembered)
    got, notes = shop.read("tray")
    assert got["tray"]["unsure"] == list(FIRST)
    assert notes


def test_designs_in_a_strangers_file_are_checked_before_use(shop):
    bad = [{"programs": [{"do": {"at": "x"}, "kind": "class"}]}, 5, {"programs": "x"}]
    handed_over(shop, mended=[{"when": "", "fields": [], "also": {"price": bad, "title": 7}}])
    assert sure(shop.read("tray")[0]["tray"]) == facts("tray")


def test_notes_about_an_earlier_tool_of_the_same_name_are_not_used(shop):
    shop.everywhere(NOTICES["an error"])
    shop.later()
    shop.read()
    notes = recipe.folder() / ".notes" / f"{shop.tool}.json"
    assert json.loads(notes.read_text("utf-8"))["notices"]
    shop.show(plain)
    recipe.forget(shop.tool)
    notes.write_text(
        notes.read_text("utf-8").replace(shop.site.url, "https://example.com"), "utf-8"
    )
    shop.teach(f"{shop.site.url}/p/desk", FIRST)
    assert sure(shop.read("tray")[0]["tray"]) == facts("tray")


@pytest.mark.parametrize("text", ["", "[]", '{"recipe": 5}', '{"what": 1}'])
def test_damaged_notes_are_ignored(shop, text):
    notes = recipe.folder() / ".notes" / f"{shop.tool}.json"
    notes.parent.mkdir(exist_ok=True)
    notes.write_text(text, "utf-8")
    assert sure(shop.read("tray")[0]["tray"]) == facts("tray")
