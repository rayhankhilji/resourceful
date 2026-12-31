import asyncio
import json
from pathlib import Path

import httpx
import pytest
from conftest import picture
from mcp import Client

from resourceful import registry
from resourceful.cli import main
from resourceful.registry import ResourceError, find, use
from resourceful.resources import image_search, video, website, youtube_thumbnails
from resourceful.server import server


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("download a video from x", "download_video"),
        ("save this youtube video as mp3", "download_video"),
        ("thumbnails from a youtube channel", "youtube_thumbnails"),
        ("find photos of lighthouses", "collect_images"),
        ("company logo and colors", "brand_kit"),
        ("all images on a web page", "page_images"),
    ],
)
def test_find_puts_the_right_resource_near_the_top(query, expected):
    assert expected in [r.name for r in find(query)[:2]]


def test_every_resource_is_documented():
    for r in registry.all_resources().values():
        assert r.summary
        for name, prop in r.describe()["params"].items():
            assert prop.get("description"), f"{r.name}.{name} has no description"


def test_bad_params_say_what_is_accepted():
    with pytest.raises(ResourceError, match="Accepted params: url, max_height"):
        use("download_video", {"link": "https://x.com"})
    with pytest.raises(ResourceError, match="Available: .*brand_kit"):
        use("nope")


def test_collect_drops_broken_small_and_duplicate_images(site):
    site.pages = {
        "/a.jpg": ("image/jpeg", picture(1)),
        "/a-again.png": ("image/png", picture(1, (1200, 900), "PNG")),
        "/b.jpg": ("image/jpeg", picture(2)),
        "/broken.jpg": ("image/jpeg", b"not an image"),
    }
    names = ("a.jpg", "a-again.png", "b.jpg", "broken.jpg", "missing.jpg")
    result = use("collect_images", {"urls": [f"{site.url}/{n}" for n in names]})
    assert result["saved"] == 2
    assert result["skipped"] == {"unavailable_or_too_small": 2, "duplicate": 1}
    folder = Path(result["folder"])
    manifest = json.loads((folder / "manifest.json").read_text())
    assert all((folder / image["file"]).stat().st_size for image in manifest)
    assert Path(result["preview"]).is_file()


def test_a_failed_run_leaves_no_empty_folder(site, tmp_path):
    with pytest.raises(ResourceError, match="could be saved"):
        use("collect_images", {"urls": [f"{site.url}/missing.jpg"]})
    assert list((tmp_path / "out").iterdir()) == []


def test_repeat_runs_never_overwrite(site):
    site.pages["/a.jpg"] = ("image/jpeg", picture(1))
    runs = [use("collect_images", {"urls": [f"{site.url}/a.jpg"]})["folder"] for _ in range(2)]
    assert runs[0] != runs[1]


def test_collect_needs_exactly_one_input():
    for params in ({}, {"query": "cat", "urls": ["https://a.com/b.jpg"]}):
        with pytest.raises(ResourceError, match="either query or urls"):
            use("collect_images", params)


def _hit(title):
    return {"title": title, "page": "https://a.com", "image": "https://a.com/1.jpg",
            "width": 900, "height": 600, "license": "unknown"}  # fmt: skip


def test_unrelated_search_results_are_an_error(monkeypatch):
    junk = ["Weather in Georgia", "Teams logo"] * 10
    monkeypatch.setattr(image_search, "_web", lambda q, n: [_hit(t) for t in junk])
    with pytest.raises(ResourceError, match="unrelated pictures"):
        use("image_search", {"query": "vintage synthesizer"})


def test_partly_related_results_carry_a_warning(monkeypatch):
    monkeypatch.setattr(image_search, "_web", lambda q, n: [_hit("Vintage dress")] * 10)
    assert "warning" in use("image_search", {"query": "vintage synthesizer"})
    assert "warning" not in use("image_search", {"query": "vintage dress"})


def test_closest_matches_come_first(monkeypatch):
    titles = ["A vintage map", "Cat", "Vintage synthesizers of the 70s"]
    monkeypatch.setattr(image_search, "_web", lambda q, n: [_hit(t) for t in titles])
    found = use("image_search", {"query": "vintage synthesizer"})["images"]
    assert [r["title"] for r in found] == [titles[2], titles[0]]


def _fake_api(monkeypatch, body, status=200):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(status, json=body)

    monkeypatch.setattr(
        image_search,
        "client",
        lambda **kw: httpx.Client(transport=httpx.MockTransport(handler), **kw),
    )
    return seen


def test_brave_is_used_when_a_key_is_set(monkeypatch):
    monkeypatch.setenv("BRAVE_API_KEY", "k")
    result = {"title": "T", "url": "https://p.com", "properties": {"url": "https://p.com/i.jpg"}}
    seen = _fake_api(monkeypatch, {"results": [result, {"title": "none", "url": "x"}]})
    found = use("image_search", {"query": "anything"})
    assert [r["image"] for r in found["images"]] == ["https://p.com/i.jpg"]
    assert seen[0].headers["x-subscription-token"] == "k"


def test_openverse_keeps_licence_and_credit(monkeypatch):
    row = {"url": "https://o.org/i.jpg", "title": "T", "foreign_landing_url": "https://o.org/p",
           "width": 900, "height": 600, "license": "by", "license_version": "4.0",
           "attribution": "T by A"}  # fmt: skip
    _fake_api(monkeypatch, {"results": [row]})
    found = use("image_search", {"query": "t", "source": "open_license", "count": 1})["images"]
    assert (found[0]["license"], found[0]["credit"]) == ("by 4.0", "T by A")


def test_commons_strips_html_from_credit(monkeypatch):
    info = {"url": "https://c.org/i.jpg", "descriptionurl": "https://c.org/p", "width": 900,
            "height": 600, "extmetadata": {"Artist": {"value": "<a href='#'>Ann</a>"},
                                           "LicenseShortName": {"value": "CC0"}}}  # fmt: skip
    page = {"index": 1, "title": "File:Sea.jpg", "imageinfo": [info]}
    _fake_api(monkeypatch, {"query": {"pages": {"1": page}}})
    found = image_search._commons("sea", 5)[0]
    assert (found["title"], found["credit"], found["license"]) == ("Sea", "Ann", "CC0")


def test_rate_limits_are_reported_not_hidden(monkeypatch):
    _fake_api(monkeypatch, {}, status=429)
    with pytest.raises(ResourceError, match="openverse: HTTP 429; commons: HTTP 429"):
        use("image_search", {"query": "t", "source": "open_license"})


def test_page_images_finds_the_largest_version_of_everything(site):
    site.pages["/"] = (
        "text/html",
        b"""<meta property="og:image" content="/card.png"><link rel="icon" href="/i.ico">
        <img src="/s.jpg" srcset="/s.jpg 300w, /l.jpg?c=1,2 1200w" alt="Boat">
        <img src="data:image/gif;base64,AA" data-src="/lazy.jpg">
        <div style="background: url('/bg.jpg')"></div><video poster="/v.jpg"></video>""",
    )
    images = use("page_images", {"url": site.url})["images"]
    paths = [i["image"].removeprefix(site.url) for i in images]
    assert paths == ["/card.png", "/l.jpg?c=1,2", "/lazy.jpg", "/v.jpg", "/bg.jpg", "/i.ico"]


def test_brand_kit(site):
    site.pages = {
        "/": (
            "text/html",
            b"""<title>Acme | Rockets</title><link rel="stylesheet" href="/a.css">
            <script type="application/ld+json">{"@graph":[{"@type":"Organization","name":"Acme",
            "logo":{"url":"/logo.png"}}]}</script>
            <header><a href="/"><svg viewBox="0 0 1 1"><path d="M0 0"/></svg></a></header>
            <a href="https://x.com/acme">X</a>""",
        ),
        "/a.css": (
            "text/css",
            b":root{--brand-primary:#f40} a,b{color:#222;font-family:'Acme Sans',sans-serif}",
        ),
        "/logo.png": ("image/png", picture(1, (64, 64), "PNG")),
    }
    kit = use("brand_kit", {"site": site.url})
    assert kit["name"] == "Acme"
    assert [logo["kind"] for logo in kit["logos"]] == ["logo", "header logo"]
    assert 'viewBox="0 0 1 1"' in Path(kit["logos"][1]["file"]).read_text()
    assert kit["colors"][0] == {"hex": "#ff4400", "uses": 1, "named_as_brand": True}
    assert kit["fonts"] == ["Acme Sans"]
    assert kit["socials"] == {"x.com": "https://x.com/acme"}


@pytest.mark.parametrize(
    "channel",
    ["@veritasium", "youtube.com/@veritasium", "https://www.youtube.com/@veritasium/shorts?x=1"],
)
def test_channel_links_are_normalised(channel):
    assert youtube_thumbnails.channel_url(channel) == "https://www.youtube.com/@veritasium"


def test_download_refuses_channels_and_non_web_links():
    with pytest.raises(ResourceError, match="channel or playlist"):
        use("download_video", {"url": "https://www.youtube.com/@veritasium"})
    with pytest.raises(ResourceError, match="Not a web address"):
        use("download_video", {"url": "file:///etc/passwd"})


def test_blocked_downloads_explain_what_to_do():
    for message in (
        "ERROR: [x] 1: Sign in to confirm you're not a bot",
        "ERROR: HTTP Error 403: F",
    ):
        assert "RESOURCEFUL_COOKIES" in str(video.explain(Exception(message)))


def test_srcset_picks_the_largest():
    assert website._largest("/a 1x, /b 2x") == "/b"
    assert website._largest("/only") == "/only"


def test_cli(capsys):
    assert main(["use", "collect_images"]) == 1
    assert "either query or urls" in capsys.readouterr().err
    assert main(["find", "logo"]) == 0
    assert "brand_kit" in capsys.readouterr().out


def test_mcp_round_trip(site):
    site.pages["/a.jpg"] = ("image/jpeg", picture(1))

    async def run():
        async with Client(server) as client:
            tools = [t.name for t in (await client.list_tools()).tools]
            found = await client.call_tool("find", {"query": "logo"})
            params = {"urls": [f"{site.url}/a.jpg"]}
            used = await client.call_tool("use", {"name": "collect_images", "params": params})
            failed = await client.call_tool("use", {"name": "nope"})
        return tools, found, used, failed

    tools, found, used, failed = asyncio.run(run())
    assert tools == ["find", "use"]
    assert "brand_kit" in found.content[0].text
    assert [c.type for c in used.content] == ["text", "image"]
    assert failed.is_error
    assert "Available:" in failed.content[0].text


# Real websites. Run with: uv run pytest -m live


@pytest.mark.live
@pytest.mark.parametrize(
    ("name", "params"),
    [
        ("download_video", {"url": "https://www.youtube.com/watch?v=jNQXAC9IVRw"}),
        ("download_video", {"url": "https://x.com/SpaceX/status/1845442658397049011"}),
        ("youtube_thumbnails", {"channel": "@veritasium", "count": 5}),
        ("collect_images", {"query": "lighthouse in a storm", "count": 5}),
        ("collect_images", {"query": "lighthouse", "count": 5, "source": "open_license"}),
        ("page_images", {"url": "https://www.theverge.com"}),
        ("brand_kit", {"site": "stripe.com"}),
    ],
)
def test_live(name, params):
    assert use(name, params)
