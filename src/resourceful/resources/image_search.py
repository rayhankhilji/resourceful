"""Find images across the whole web, and save the good ones."""

import os
import re
from typing import Annotated, Any, Literal
from urllib.parse import unquote

import httpx
from ddgs import DDGS
from ddgs.exceptions import DDGSException
from pydantic import Field

from ..images import save_images
from ..net import REFUSALS, client, fetch, new_folder, web_url
from ..registry import Blocked, Check, ResourceError, resource

API_BYTES = 20_000_000
Source = Literal["web", "open_license"]
SOURCE_HELP = (
    "'web' searches everything but licences are unknown; "
    "'open_license' only returns Creative Commons and public domain images"
)


def _web(query: str, count: int) -> list[dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for page in range(1, 8):
        try:
            results = DDGS().images(query, page=page, max_results=100)
        except DDGSException as e:
            if not found and "No results" not in str(e):
                raise
            break
        before = len(found)
        for r in results:
            found.setdefault(r["image"], {
                "image": r["image"],
                "title": r["title"],
                "page": r["url"],
                "width": int(r["width"] or 0),
                "height": int(r["height"] or 0),
                "license": "unknown",
            })  # fmt: skip
        if len(found) >= count or len(found) == before:
            break
    return list(found.values())


def _brave(query: str, count: int) -> list[dict[str, Any]]:
    """The official Brave Search API. Used for web search whenever BRAVE_API_KEY is set."""
    with client(headers={"X-Subscription-Token": os.environ["BRAVE_API_KEY"]}) as http:
        response = fetch(
            http,
            "https://api.search.brave.com/res/v1/images/search",
            API_BYTES,
            params={"q": query, "count": min(count, 200)},
        )
    found = []
    for r in response.json()["results"]:
        image = r.get("properties") or {}
        if image.get("url"):
            found.append(
                {
                    "image": image["url"],
                    "title": r.get("title", ""),
                    "page": r["url"],
                    "width": image.get("width") or 0,
                    "height": image.get("height") or 0,
                    "license": "unknown",
                }
            )
    return found


def _on_topic(query: str, results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop results that share no word with the query, and put the closest matches first.

    The free search engines sometimes answer busy networks with unrelated pictures instead of an
    error. Passing those on would be worse than failing, so if most are unrelated, fail.
    """
    words = {w.removesuffix("s") for w in re.findall(r"\w{3,}", query.lower())}
    if not words or not results:
        return results
    scored = []
    for r in results:
        text = unquote(f"{r['title']} {r['page']} {r['image']}").lower()
        scored.append((sum(w in text for w in words), r))
    related = [(score, r) for score, r in scored if score]
    if len(related) < 0.3 * len(results):
        raise Blocked("it is returning unrelated pictures to this network")
    return [r for _, r in sorted(related, key=lambda pair: -pair[0])]


def _openverse(query: str, count: int) -> list[dict[str, Any]]:
    found = []
    with client() as http:
        # Without an account Openverse allows 20 results a page.
        for page in range(1, min(-(-count // 20), 12) + 1):
            try:
                response = fetch(
                    http,
                    "https://api.openverse.org/v1/images/",
                    API_BYTES,
                    params={"q": query, "page": page, "page_size": 20},
                )
            except httpx.HTTPError:
                if found:
                    break
                raise
            results = response.json()["results"]
            found += [
                {
                    "image": r["url"],
                    "title": r["title"],
                    "page": r["foreign_landing_url"],
                    "width": r["width"] or 0,
                    "height": r["height"] or 0,
                    "license": f"{r['license']} {r['license_version'] or ''}".strip(),
                    "credit": r["attribution"],
                }
                for r in results
            ]
            if len(results) < 20:
                break
    return found


def _commons(query: str, count: int) -> list[dict[str, Any]]:
    params = {
        "action": "query", "format": "json", "generator": "search", "gsrnamespace": 6,
        "gsrlimit": min(count, 50), "gsrsearch": f"filetype:bitmap {query}",
        "prop": "imageinfo", "iiprop": "url|size|extmetadata", "iiurlwidth": 1920,
    }  # fmt: skip
    # Wikimedia asks automated clients to say so.
    with client(headers={"User-Agent": "image-search-client/0.1"}) as http:
        response = fetch(http, "https://commons.wikimedia.org/w/api.php", API_BYTES, params=params)
    pages = response.json().get("query", {}).get("pages", {}).values()
    found = []
    for page in sorted(pages, key=lambda p: p["index"]):
        info = page["imageinfo"][0]
        meta = {k: re.sub(r"<[^>]+>", "", str(v["value"])).strip()
                for k, v in info["extmetadata"].items()}  # fmt: skip
        found.append({
            "image": info.get("thumburl") or info["url"],
            "title": page["title"].removeprefix("File:").rsplit(".", 1)[0],
            "page": info["descriptionurl"],
            "width": info.get("thumbwidth") or info["width"],
            "height": info.get("thumbheight") or info["height"],
            "license": meta.get("LicenseShortName", "see page"),
            "credit": meta.get("Artist", ""),
        })  # fmt: skip
    return found


def search(
    query: str, count: int, source: Source, min_width: int = 0
) -> tuple[list[dict[str, Any]], str | None]:
    """Ask each provider in turn until there are enough. Returns results and any warning."""
    main = [_brave if os.environ.get("BRAVE_API_KEY") else _web] if source == "web" else []
    found, problems, blocked = [], [], False
    for provider in [*main, _openverse, _commons]:
        if len(found) >= count or (found and provider not in main and source == "web"):
            break
        name = provider.__name__.strip("_")
        try:
            results = provider(query, count - len(found))
            found += _on_topic(query, results) if provider is _web else results
        except Blocked as e:
            blocked = True
            problems.append(f"{name}: {e}")
        except httpx.HTTPStatusError as e:
            blocked = blocked or e.response.status_code in REFUSALS
            problems.append(f"{name}: HTTP {e.response.status_code}")
        except (httpx.HTTPError, DDGSException, KeyError, ValueError) as e:
            problems.append(f"{name}: {type(e).__name__} {e}")
    if not found and problems:
        message = f"Image search isn't working from this network right now ({'; '.join(problems)})."
        if source == "web" and not os.environ.get("BRAVE_API_KEY"):
            message += " Setting BRAVE_API_KEY makes it dependable on cloud machines."
        raise (Blocked if blocked else ResourceError)(message)
    if not found:
        raise ResourceError(f"No images found for {query!r}. Try fewer or broader words.")
    warning = None
    if problems and source == "web":
        warning = "Whole-web search is unavailable, so these come from open-licence libraries only."
    return [r for r in found if not r["width"] or r["width"] >= min_width], warning


def _warnings(query: str, results: list[dict[str, Any]], warning: str | None) -> dict[str, str]:
    """Titles can't tell a stormy lighthouse from a sunny one, so ask the agent to look."""
    words = {w.removesuffix("s") for w in re.findall(r"\w{3,}", query.lower())}
    full = sum(all(w in f"{r['title']} {r['page']}".lower() for w in words) for r in results)
    partial = "Most results mention only part of the query. Look before using them."
    found = [w for w in (warning, partial if full < len(results) / 2 else None) if w]
    return {"warning": " ".join(found)} if found else {}


def _matches(key: str, count: int):
    return lambda r: (
        r[key] >= count and sum("lighthouse" in str(i).lower() for i in r["images"]) >= count * 0.6
    )


@resource("picture", "photo", "illustration", "google", "stock", "reference", "find", "url",
          checks=[Check("whole web", {"query": "lighthouse", "count": 30}, _matches("count", 30))])  # fmt: skip
def image_search(
    query: Annotated[str, Field(description="What to look for", min_length=1)],
    count: Annotated[int, Field(description="How many results", ge=1, le=200)] = 30,
    min_width: Annotated[int, Field(description="Skip images narrower than this", ge=0)] = 0,
    source: Annotated[Source, Field(description=SOURCE_HELP)] = "web",
) -> dict[str, Any]:
    """Search the entire web for images and get direct links, without downloading anything.

    Each result has the image URL, size, title and the page it came from. To see or keep them,
    use collect_images instead.
    """
    results, warning = search(query, count, source, min_width)
    results = results[:count]
    return {"count": len(results), **_warnings(query, results, warning), "images": results}


@resource("picture", "photo", "download", "dataset", "moodboard", "stock", "reference", "search",
          "save", "bulk", checks=[
    Check("whole web", {"query": "lighthouse in a storm", "count": 12}, _matches("saved", 12)),
    Check("open licence", {"query": "lighthouse", "count": 6, "source": "open_license"},
          lambda r: r["saved"] == 6 and all(i["license"] != "unknown" for i in r["images"])),
])  # fmt: skip
def collect_images(
    query: Annotated[str | None, Field(description="What to look for")] = None,
    urls: Annotated[
        list[str] | None, Field(description="Or: exact image URLs to save, instead of a query")
    ] = None,
    count: Annotated[int, Field(description="How many to save", ge=1, le=200)] = 24,
    min_width: Annotated[int, Field(description="Skip images narrower than this", ge=0)] = 600,
    source: Annotated[Source, Field(description=SOURCE_HELP)] = "web",
    folder: Annotated[str | None, Field(description="Where to save; a new folder if empty")] = None,
) -> dict[str, Any]:
    """Build a folder of images on any subject from the entire web, ready to use.

    Searches, downloads, drops broken files, small files and near-duplicates, then writes a
    manifest (source page and licence for each image) and a numbered contact sheet, so you can
    look once and pick by number.
    """
    if bool(query) == bool(urls):
        raise ResourceError("Pass either query or urls, not both.")
    if urls:
        items = [{"urls": [web_url(u)], "title": u.split("?")[0].rsplit("/", 1)[-1]} for u in urls]
        return save_images(items, new_folder(folder, "images"), count)
    # Some links are always dead, so look at more candidates than needed.
    results, warning = search(query, count * 2 + 10, source, min_width)
    items = [{**r, "urls": [r["image"]]} for r in results]
    result = save_images(items, new_folder(folder, query), count, min_width)
    return {"query": query, **_warnings(query, result["images"], warning), **result}
