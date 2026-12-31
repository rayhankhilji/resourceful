"""Full-size originals, sorting into folders, and downloading from pages and sites."""

import json
from pathlib import Path

import httpx
import pytest
from conftest import picture
from PIL import Image

from resourceful.images import main_color
from resourceful.originals import originals
from resourceful.registry import ResourceError, use
from resourceful.resources import image_search


@pytest.mark.parametrize(
    ("small", "full"),
    [
        ("https://a.com/x-300x200.jpg", "https://a.com/x.jpg"),
        ("https://a.com/x.jpg?w=300&q=75&v=2", "https://a.com/x.jpg?v=2"),
        ("https://a.com/_next/image?url=%2Fx.png&w=640&q=75", "https://a.com/x.png"),
        ("https://i.pinimg.com/236x/ab/c.jpg", "https://i.pinimg.com/originals/ab/c.jpg"),
        ("https://pbs.twimg.com/media/A?format=jpg&name=small",
         "https://pbs.twimg.com/media/A?format=jpg&name=orig"),
        ("https://lh3.googleusercontent.com/abc=w400-h300-no", "https://lh3.googleusercontent.com/abc=s0"),
        ("https://upload.wikimedia.org/wikipedia/commons/thumb/a/ab/X.jpg/250px-X.jpg",
         "https://upload.wikimedia.org/wikipedia/commons/a/ab/X.jpg"),
        ("https://thumb.wikimedia.org/wikipedia/commons/thumb/a/ab/X.jpg/500px-X.jpg?utm_source=x",
         "https://upload.wikimedia.org/wikipedia/commons/a/ab/X.jpg"),
        ("https://m.media-amazon.com/images/I/71x._AC_SX300_.jpg", "https://m.media-amazon.com/images/I/71x.jpg"),
        ("https://cdn.shopify.com/s/files/x_300x300.jpg?v=1", "https://cdn.shopify.com/s/files/x.jpg?v=1"),
        ("https://res.cloudinary.com/d/image/upload/w_300,c_fill/v1/x.jpg",
         "https://res.cloudinary.com/d/image/upload/v1/x.jpg"),
        ("https://miro.medium.com/v2/resize:fit:640/x.png", "https://miro.medium.com/x.png"),
    ],
)  # fmt: skip
def test_originals(small, full):
    assert originals(small)[0] == full
    assert originals(small)[-1] == small


@pytest.mark.parametrize(
    "url", ["https://a.com/x.jpg", "https://a.com/x.jpg?w=300&sig=abc", "https://a.com/p?id=4"]
)
def test_links_that_must_not_change(url):
    assert originals(url) == [url]


def test_the_larger_version_wins_and_dead_guesses_fall_back(site):
    site.pages = {
        "/a-300x200.jpg": ("image/jpeg", picture(1, (300, 200))),
        "/a.jpg": ("image/jpeg", picture(1, (1800, 1200))),
        "/b-300x200.jpg": ("image/jpeg", picture(2, (300, 200))),
    }
    urls = [f"{site.url}/{n}-300x200.jpg" for n in "ab"]
    images = use("collect_images", {"urls": urls})["images"]
    assert [i["width"] for i in images] == [1800, 300]


def test_a_refused_original_is_admitted(site):
    site.pages["/a-300x200.jpg"] = ("image/jpeg", picture(1, (300, 200)))
    site.refused.add("/a.jpg")
    result = use("collect_images", {"urls": [f"{site.url}/a-300x200.jpg"]})
    assert "smaller copies" in result["note"]
    assert result["images"][0]["original_refused"]


def test_collections_take_turns_and_match_whole_words(monkeypatch):
    monkeypatch.setattr(image_search, "_nasa", lambda q, n: [{"title": "n1"}, {"title": "n2"}])
    monkeypatch.setattr(image_search, "_art_institute", lambda q, n: [{"title": "a1"}])
    assert [r["title"] for r in image_search._collections("x", 9)] == ["a1", "n1", "n2"]
    rows = [{"title": "Two Birds"}, {"title": "Birdseye"}]
    assert image_search._titled("bird", rows) == rows[:1]


@pytest.mark.parametrize(
    ("rgb", "name"),
    [((200, 30, 30), "red"), ((40, 90, 200), "blue"), ((250, 250, 250), "white"),
     ((10, 10, 10), "black"), ((120, 70, 30), "brown"), ((60, 150, 70), "green")],
)  # fmt: skip
def test_main_color(rgb, name):
    assert main_color(Image.new("RGB", (50, 50), rgb)) == name


def test_a_colour_beats_its_white_background():
    image = Image.new("RGB", (100, 100), "white")
    image.paste((200, 30, 30), (30, 30, 80, 80))
    assert main_color(image) == "red"


def test_sorting_into_folders(site):
    shapes = {"wide": (900, 600), "tall": (600, 900), "even": (700, 700)}
    for i, (name, size) in enumerate(shapes.items()):
        site.pages[f"/{name}.jpg"] = ("image/jpeg", picture(i, size))
    urls = [f"{site.url}/{name}.jpg" for name in shapes]
    result = use("collect_images", {"urls": urls, "sort_by": "shape"})
    assert result["folders"] == {"landscape": 1, "portrait": 1, "square": 1}
    folder = Path(result["folder"])
    assert all(
        (folder / i["file"]).is_file() for i in json.loads(Path(result["manifest"]).read_text())
    )


def test_each_subject_gets_its_own_folder_and_one_failure_is_not_fatal(site, monkeypatch):
    for i in range(6):
        site.pages[f"/{i}.jpg"] = ("image/jpeg", picture(i))

    def search(subject, *args):
        if subject == "ghosts":
            raise ResourceError("none")
        first = 0 if subject == "cats" else 3
        links = [f"{site.url}/{i}.jpg" for i in range(first, first + 3)]
        return [{"image": u, "title": subject, "page": "", "width": 0} for u in links], None

    monkeypatch.setattr(image_search, "search", search)
    result = use("collect_images", {"queries": ["cats", "dogs", "ghosts"], "count": 2})
    assert result["folders"] == {"cats": 2, "dogs": 2}
    assert "ghosts" in result["warning"]


def test_download_every_image_from_a_site(site):
    for i in range(3):
        site.pages[f"/{i}.jpg"] = ("image/jpeg", picture(i))
        links = "<a href='/p1'>1</a><a href='/p2'>2</a>" + "words " * 100
        page = f"<title>Page {i}</title>{links}<img src='/{i}.jpg'>"
        site.pages["/" if i == 0 else f"/p{i}"] = ("text/html", page.encode())
    result = use("download_images", {"url": site.url, "pages": 3, "sort_by": "page"})
    assert result["folders"] == {"page-0": 1, "page-1": 1, "page-2": 1}
    assert use("download_images", {"url": site.url})["saved"] == 1


def test_vectors_are_kept_when_small_images_are_allowed(site):
    site.pages["/l.svg"] = ("image/svg+xml", b"<svg xmlns='http://www.w3.org/2000/svg'/>")
    site.pages["/"] = ("text/html", b"<img src=/l.svg>")
    result = use("download_images", {"url": site.url, "min_width": 0})
    assert result["images"][0]["file"].endswith(".svg")
    assert "preview" not in result


def test_google_images_needs_a_key_then_uses_it(monkeypatch):
    with pytest.raises(ResourceError, match="SERPAPI_KEY"):
        use("image_search", {"query": "cat", "source": "google"})
    asked = []

    def answer(request):
        asked.append(request.url.params)
        row = {"original": "https://a/1.jpg", "original_width": 4000, "original_height": 3000,
               "title": "Cat", "link": "https://a"}  # fmt: skip
        return httpx.Response(200, json={"images_results": [row] if len(asked) == 1 else []})

    monkeypatch.setenv("SERPAPI_KEY", "k")
    monkeypatch.setattr(
        image_search, "client", lambda **kw: httpx.Client(transport=httpx.MockTransport(answer))
    )
    images = use("image_search", {"query": "cat", "source": "google"})["images"]
    assert images[0]["width"] == 4000
    assert (asked[0]["engine"], asked[0]["api_key"]) == ("google_images", "k")
