"""Following a value through old copies of a page, without touching a real archive."""

from types import SimpleNamespace

import httpx
import pytest

from resourceful.learning.follow import follow, form, one_of_many
from resourceful.learning.page import Page
from resourceful.lib import archive
from resourceful.registry import use

OLD = "<body><h1>Widget</h1><p>Our product</p><table><tr><th>Price</th><td>{}</td></tr></table></body>"
NEW = "<body><h1>Widget</h1><div class=buy><b>{}</b><small>per month</small></div><i>Free trial</i></body>"


def copy(when, html):
    return SimpleNamespace(when=when, page=lambda: Page(html, "https://shop.test/widget"))


def values(seen):
    return {s.when[:4]: s.value for s in seen}


def test_reads_every_old_copy():
    copies = [copy(f"{y}01", OLD.format(f"${y - 2000}.00")) for y in (2024, 2023, 2022, 2021)]
    seen, breaks = follow(None, "$24.00", copies, lambda a, b: [])
    assert values(seen) == {"2024": "$24.00", "2023": "$23.00", "2022": "$22.00", "2021": "$21.00"}
    assert not breaks


def test_follows_a_value_through_a_redesign():
    copies = [copy("202401", NEW.format("$24.00")), copy("202301", NEW.format("$23.00")),
              copy("202201", OLD.format("$23.00")), copy("202101", OLD.format("$21.00"))]  # fmt: skip
    seen, breaks = follow(None, "$24.00", copies, lambda a, b: [])
    assert values(seen) == {"2024": "$24.00", "2023": "$23.00", "2022": "$23.00", "2021": "$21.00"}
    assert breaks == ["202201"]
    assert not any(s.how for s in seen)


def test_looks_closer_when_the_value_changed_during_the_redesign():
    copies = [copy("202401", NEW.format("$24.00")), copy("202301", NEW.format("$23.00")),
              copy("202201", OLD.format("$19.00")), copy("202101", OLD.format("$18.00"))]  # fmt: skip
    asked = []

    def between(newer, older):
        asked.append((newer, older))
        return [copy("202206", OLD.format("$23.00"))]

    seen, _ = follow(None, "$24.00", copies, between)
    assert asked == [("202301", "202201")]
    assert values(seen)["2022"] == "$19.00"
    assert not any(s.how for s in seen)


def test_says_nothing_rather_than_guess():
    plain = "<body><h1>Widget</h1><p>Coming soon. Call 555 0100 or visit us at 12 High Street.</p></body>"
    copies = [copy("202401", NEW.format("$24.00")), copy("202301", NEW.format("$23.00")),
              copy("202201", plain), copy("202101", plain)]  # fmt: skip
    seen, _ = follow(None, "$24.00", copies, lambda a, b: [])
    assert values(seen)["2022"] is None and values(seen)["2021"] is None


@pytest.mark.parametrize(
    ("value", "same", "other"),
    [
        ("v26.14.0", ["v24.1.0", "20.11.1"], ["2024", "Trademark Policy"]),
        ("1.8.4", ["1.6.6.2", "1.8.0"], ["0", "2023"]),
        ("$1,299", ["$999", "$19.99"], ["from $999", "free"]),
        ("48 million", ["3 million"], ["48", "48 thousand people"]),
    ],
)
def test_knows_what_a_value_looks_like(value, same, other):
    assert all(form(value).fullmatch(s) for s in same)
    assert not any(form(value).fullmatch(o) for o in other)


def test_the_contents_of_every_crawl_are_in_order():
    for crawl in archive.contents():
        assert crawl["keys"] == sorted(crawl["keys"]), crawl["crawl"]
    assert archive.sort_key("https://www.Example.com/A/b/?y=2&x=1") == "com,example)/a/b?x=1&y=2"


def test_a_row_in_a_long_list_is_not_followed():
    rows = "".join(f"<li><a href=/{n}>Release 3.{n}.1</a></li>" for n in range(9))
    page = Page(f"<body><p>Download 3.8.1 now</p><ul>{rows}</ul></body>", "https://shop.test/")
    assert one_of_many(page, "3.4.1")
    assert not one_of_many(page, "3.8.1")


def test_a_long_number_that_barely_moved_is_proof():
    new = "<body><h1>Encyclopedia</h1><div class=n><b>{}</b> articles in English</div></body>"
    old = "<body><h1>Encyclopedia</h1><table><tr><td>English<td>{} articles<td>1,000,000 wanted</table></body>"
    copies = [copy("202401", new.format("7,197,164")), copy("202301", new.format("7,106,793")),
              copy("202201", old.format("6,924,137")), copy("202101", old.format("6,755,675"))]  # fmt: skip
    seen, _ = follow(None, "7,197,164", copies, lambda a, b: [])
    assert [(s.value, s.how) for s in seen[-2:]] == [("6,924,137", ""), ("6,755,675", "")]


def test_once_an_archive_refuses_it_is_left_alone_and_the_rest_is_kept(monkeypatch, tmp_path):
    monkeypatch.setenv("RESOURCEFUL_HOME", str(tmp_path))
    monkeypatch.setattr(archive, "PAUSE", 0)
    asked = []

    def fetch(http, url, *_, headers, **__):
        asked.append(url)
        if len(asked) > 1:
            request = httpx.Request("GET", url)
            raise httpx.HTTPStatusError("", request=request, response=httpx.Response(403))
        return SimpleNamespace(content=OLD.format("$9.00").encode())

    monkeypatch.setattr(archive, "fetch", fetch)
    monkeypatch.setattr(archive.Archives, "copies", lambda self, url, since, until, count: ([
        archive.Copy(f"{y}0101000000", "x", lambda y=y: self._part(f"{y}", 0, 9))
        for y in (2024, 2023, 2022)
    ], "Common Crawl"))  # fmt: skip
    result = use("value_history", {"url": "https://shop.test/widget", "value": "$9.00"})
    assert [h["date"] for h in result["history"]] == ["2024-01-01"]
    assert "Run the same call again" in result["incomplete"]
    assert len(asked) == 2
