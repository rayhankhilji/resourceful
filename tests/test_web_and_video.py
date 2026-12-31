"""The browser, page reading, and watching video, against local pages and files."""

import json
import subprocess
from pathlib import Path

import httpx
import imageio_ffmpeg
import pytest
from conftest import picture
from PIL import Image

from resourceful.lib import browser, speech
from resourceful.registry import Blocked, ResourceError, find, use
from resourceful.resources import app_store, icons, read_web, watch

LONG = "The keeper climbed the stairs every night to light the lamp. " * 12


def html(site, path, body, title="Page"):
    page = f"<html><head><title>{title}</title></head><body>{body}</body></html>"
    site.pages[path] = ("text/html", page.encode())


@pytest.fixture
def no_browser(monkeypatch):
    def refuse(*args, **kwargs):
        raise browser.NoBrowser("none here")

    monkeypatch.setattr(browser, "_launch", refuse)


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("what is said in this youtube video", "video_transcript"),
        ("watch a video and tell me what happens", "watch_video"),
        ("read a javascript page", "read_page"),
        ("crawl the docs site", "read_site"),
        ("see what a website looks like on mobile", "screenshot_page"),
        ("deleted web page from 2015", "old_page"),
        ("svg icons for my app", "find_icons"),
        ("app store reviews of a competitor", "app_store"),
        ("search youtube for tutorials", "youtube_search"),
    ],
)
def test_new_resources_are_easy_to_find(query, expected):
    assert expected in [r.name for r in find(query)[:3]]


def test_static_pages_never_start_a_browser(site, no_browser):
    html(site, "/", f"<h1>Keeper</h1><article><p>{LONG}</p></article>")
    result = use("read_page", {"url": site.url})
    assert "climbed the stairs" in result["text"]
    assert result["text"].count("Keeper") == 1
    assert "warning" not in result


def test_javascript_pages_are_rendered(site):
    html(site, "/", f"<div id=a></div><script>a.innerHTML='<p>{LONG}</p>'</script>")
    assert "climbed the stairs" in use("read_page", {"url": site.url})["text"]


def test_without_a_browser_you_are_told_what_is_missing(site, no_browser):
    html(site, "/", "<p>Loading</p><script>1</script>")
    assert "need JavaScript" in use("read_page", {"url": site.url})["warning"]


def test_long_pages_are_cut_but_saved_whole(site):
    html(site, "/", f"<article><p>{LONG * 80}</p></article>")
    result = use("read_page", {"url": site.url})
    assert len(result["text"]) == 40_000
    assert len(Path(result["file"]).read_text()) == result["characters"] > 40_000


def test_read_site_follows_links_and_obeys_robots(site):
    site.pages["/robots.txt"] = ("text/plain", b"User-agent: *\nDisallow: /docs/private")
    links = "".join(f'<a href="{u}">x</a>' for u in
                    ("/docs/a", "/docs/a#part", "/docs/private", "/blog", "/docs/x.pdf"))  # fmt: skip
    html(site, "/docs/", f"<article><p>{LONG}</p>{links}</article>", "Start")
    for path in ("/docs/a", "/docs/private", "/blog"):
        html(site, path, f"<article><p>{LONG}</p></article>", path)
    result = use("read_site", {"url": f"{site.url}/docs/"})
    assert [p["url"].removeprefix(site.url) for p in result["pages"]] == ["/docs/", "/docs/a"]
    assert result["skipped"]["disallowed_by_robots"] == 1


def test_read_site_refuses_when_robots_say_no(site):
    site.pages["/robots.txt"] = ("text/plain", b"User-agent: *\nDisallow: /")
    html(site, "/", f"<p>{LONG}</p>")
    with pytest.raises(Blocked, match=r"robots\.txt"):
        use("read_site", {"url": site.url})


def test_screenshot_of_a_tall_page(site):
    html(site, "/", "<div style='height:5000px;background:linear-gradient(red,blue)'></div>")
    result = use("screenshot_page", {"url": site.url})
    assert result["height"] >= 5000
    with Image.open(result["preview"]) as preview:
        assert max(preview.size) <= 1900


def test_browser_errors_are_reported(site):
    with pytest.raises(ResourceError, match="answered with an error"):
        use("screenshot_page", {"url": f"{site.url}/missing"})
    html(site, "/", "hello", "Just a moment...")
    with pytest.raises(Blocked):
        use("screenshot_page", {"url": site.url})


def test_page_images_sees_images_added_by_javascript(site):
    site.pages["/late.jpg"] = ("image/jpeg", picture(1))
    html(site, "/", "<script>document.body.innerHTML='<img src=/late.jpg>'</script>")
    images = use("page_images", {"url": site.url})["images"]
    assert [(i["image"], i["width"]) for i in images] == [(f"{site.url}/late.jpg", 800)]


def _fake(monkeypatch, module, answers):
    """Answer requests by the first key found in their URL."""

    def handler(request):
        for key, answer in answers.items():
            if key in str(request.url):
                if isinstance(answer, Exception):
                    raise answer
                return answer
        return httpx.Response(404)

    monkeypatch.setattr("time.sleep", lambda s: None)
    monkeypatch.setattr(
        module, "client", lambda **kw: httpx.Client(transport=httpx.MockTransport(handler), **kw)
    )


def test_old_page(monkeypatch):
    closest = {"closest": {"timestamp": "20070630200514", "available": True}}
    found = httpx.Response(200, json={"archived_snapshots": closest})
    page = httpx.Response(200, html=f"<h1>iPhone</h1><p>{LONG}</p>")
    _fake(monkeypatch, read_web, {"available": found, "20070630200514id_": page})
    result = use("old_page", {"url": "apple.com", "when": "2007"})
    assert result["captured"] == "2007-06-30"
    assert "iPhone" in result["text"]

    _fake(monkeypatch, read_web, {"available": found, "id_": httpx.ConnectError("reset")})
    with pytest.raises(Blocked, match=r"has a copy at https://web\.archive\.org"):
        use("old_page", {"url": "apple.com", "when": "2007"})

    line = {"timestamp": "20080215030228", "url": "http://apple.com/", "mime": "text/html",
            "status": "200"}  # fmt: skip
    _fake(monkeypatch, read_web, {
        "available": found, "web.archive.org": httpx.ConnectError("reset"),
        "arquivo.pt/wayback/cdx": httpx.Response(200, text=json.dumps(line)),
        "20080215030228id_": page,
    })  # fmt: skip
    result = use("old_page", {"url": "apple.com", "when": "2007"})
    assert result["captured"] == "2008-02-15"
    assert result["archive_url"].startswith("https://arquivo.pt/")

    _fake(monkeypatch, read_web, {"available": httpx.Response(200, json={})})
    with pytest.raises(ResourceError, match="No web archive"):
        use("old_page", {"url": "apple.com", "when": "2007"})


def test_app_store_survives_missing_reviews(monkeypatch, site):
    site.pages["/i/512x512bb.jpg"] = ("image/jpeg", picture(1))
    listing = {"kind": "software", "trackId": 1, "trackName": "App", "trackViewUrl": "https://a/x?y",
               "artworkUrl512": f"{site.url}/i/512x512bb.jpg"}  # fmt: skip
    _fake(monkeypatch, app_store, {
        "customerreviews": httpx.Response(403),
        "search": httpx.Response(200, json={"results": [listing]}),
    })  # fmt: skip
    result = use("app_store", {"app": "App"})
    assert (result["name"], result["saved"], result["reviews"]) == ("App", 1, [])
    assert "Reviews are missing" in result["warning"]


def test_icons_without_a_browser_still_arrive(monkeypatch, no_browser):
    answer = {"icons": ["tabler:rocket"], "collections": {
        "tabler": {"name": "Tabler Icons", "license": {"title": "MIT"}}}}  # fmt: skip
    _fake(monkeypatch, icons, {
        "/search": httpx.Response(200, json=answer), ".svg": httpx.Response(200, text="<svg/>"),
    })  # fmt: skip
    result = use("find_icons", {"query": "rocket"})
    assert result["icons"][0]["license"] == "MIT"
    assert "No preview" in result["warning"]


def test_caption_formats_agree():
    vtt = "WEBVTT\n\n1\n00:01.500 --> 00:03.000 align:start\n<c>Hello</c>\nthere\n\nNOTE x\n"
    srt = "1\r\n00:00:01,500 --> 00:00:03,000\r\nHello\r\nthere\r\n"
    event = {"tStartMs": 1500, "segs": [{"utf8": "Hello\n"}, {"utf8": "there"}]}
    json3 = json.dumps({"events": [event, {"tStartMs": 9}]})
    expected = [(1.5, "Hello there")]
    assert watch.parse_captions(vtt, "vtt") == expected
    assert watch.parse_captions(srt, "srt") == expected
    assert watch.parse_captions(json3, "json3") == expected


def test_paragraphs_have_timestamps():
    text = watch.paragraphs([(0, "a"), (10, "b"), (40, "c"), (3700, "d")])
    assert text == "[0:00] a b\n[0:40] c\n[1:01:40] d"


@pytest.fixture(scope="module")
def recording(tmp_path_factory):
    path = tmp_path_factory.mktemp("rec") / "screen recording.mp4"
    source = "testsrc=duration=12:size=320x240:rate=10"
    command = [imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", source]
    subprocess.run([*command, str(path)], check=True)
    return path


def test_watch_a_local_recording(recording):
    result = use("watch_video", {"video": str(recording), "frames": 4, "start": 4, "end": 8})
    assert [f["second"] for f in result["frames"]] == [4.5, 5.5, 6.5, 7.5]
    assert result["file"] == str(recording)
    assert "no sound" in result["transcript_source"]


def test_watch_explains_bad_input(recording, tmp_path):
    with pytest.raises(ResourceError, match="12 seconds long"):
        use("watch_video", {"video": str(recording), "start": 99})
    with pytest.raises(ResourceError, match="no file at"):
        use("watch_video", {"video": str(tmp_path / "gone.mp4")})
    (tmp_path / "notes.txt").write_text("hi")
    with pytest.raises(ResourceError, match="not a video"):
        use("watch_video", {"video": str(tmp_path / "notes.txt")})


def test_silence_is_not_a_transcript(recording, monkeypatch):
    monkeypatch.setattr(speech, "transcribe", lambda path, quality: ("en", []))
    with pytest.raises(ResourceError, match="No speech"):
        use("video_transcript", {"video": str(recording)})
