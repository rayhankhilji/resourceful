"""Find images across the whole web, and save the good ones."""

import os
import re
from concurrent.futures import ThreadPoolExecutor
from itertools import zip_longest
from typing import Annotated, Any, Literal
from urllib.parse import unquote, urlsplit

import httpx
from ddgs import DDGS
from ddgs.exceptions import DDGSException
from pydantic import Field

from ..images import SORT_HELP, SortBy, save_images
from ..net import REFUSALS, client, fetch, new_folder, web_url
from ..pages import Text
from ..registry import Blocked, Check, ResourceError, resource
from .read_web import crawl
from .website import images_in, page_images

API_BYTES = 20_000_000
Source = Literal["web", "google", "open_license"]
SOURCE_HELP = (
    "'web' searches everything but licences are unknown; 'google' is Google Images and needs "
    "SERPAPI_KEY; "
    "'open_license' only returns Creative Commons and public domain images, from Openverse, Wikimedia, "
    "NASA and the Art Institute of Chicago"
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


def _google(query: str, count: int) -> list[dict[str, Any]]:
    """Google Images, through SerpApi. Google offers no API of its own for this."""
    found = []
    with client() as http:
        for page in range(5):
            params = {"engine": "google_images", "q": query, "ijn": page,
                      "api_key": os.environ["SERPAPI_KEY"]}  # fmt: skip
            answer = fetch(http, "https://serpapi.com/search", API_BYTES, params=params).json()
            results = answer.get("images_results", [])
            found += [
                {"image": r["original"], "title": r.get("title", ""), "page": r.get("link", ""),
                 "width": r.get("original_width") or 0, "height": r.get("original_height") or 0,
                 "license": "unknown"}
                for r in results if r.get("original")
            ]  # fmt: skip
            if not results or len(found) >= count:
                break
    return found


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


def _nasa(query: str, count: int) -> list[dict[str, Any]]:
    params = {"q": query, "media_type": "image", "page_size": min(count * 2, 100)}
    with client() as http:
        answer = fetch(http, "https://images-api.nasa.gov/search", API_BYTES, params=params).json()
    found = []
    for item in answer["collection"]["items"]:
        about = item["data"][0]
        sizes = [i for i in item.get("links", []) if i.get("render") == "image" and i.get("width")]
        # The biggest that is still sensible: originals can be hundreds of megabytes.
        sizes = [i for i in sizes if i["width"] <= 4000] or sizes
        if sizes:
            best = max(sizes, key=lambda i: i["width"])
            found.append({
                "image": best["href"].replace(" ", "%20"), "title": about["title"],
                "page": f"https://images.nasa.gov/details/{about['nasa_id']}",
                "width": best["width"], "height": best.get("height") or 0,
                "license": "NASA, generally public domain",
                "credit": about.get("secondary_creator") or f"NASA/{about.get('center', '')}",
            })  # fmt: skip
    return _titled(query, found)[:count]


def _art_institute(query: str, count: int) -> list[dict[str, Any]]:
    params = {"q": query, "query[term][is_public_domain]": "true", "limit": min(count * 2, 100),
              "fields": "id,title,image_id,artist_display,thumbnail"}  # fmt: skip
    with client() as http:
        answer = fetch(
            http, "https://api.artic.edu/api/v1/artworks/search", API_BYTES, params=params
        ).json()
    found = []
    for work in answer["data"]:
        size = work.get("thumbnail") or {}
        if work.get("image_id") and size.get("width"):
            width = min(1686, size["width"])  # the largest the museum serves
            found.append({
                "image": f"https://www.artic.edu/iiif/2/{work['image_id']}/full/{width},/0/default.jpg",
                "title": work["title"], "page": f"https://www.artic.edu/artworks/{work['id']}",
                "width": width, "height": round(size["height"] * width / size["width"]),
                "license": "CC0", "credit": (work.get("artist_display") or "").split("\n")[0],
            })  # fmt: skip
    return _titled(query, found)[:count]


def _collections(query: str, count: int) -> list[dict[str, Any]]:
    """Two very different collections, taken in turn, so neither drowns out the other."""
    with ThreadPoolExecutor(2) as pool:
        jobs = [pool.submit(source, query, count) for source in (_art_institute, _nasa)]
    answers, failure = [], None
    for job in jobs:
        try:
            answers.append(job.result())
        except (httpx.HTTPError, ResourceError, KeyError, ValueError) as e:
            failure = e
    if failure and not any(answers):
        raise failure
    return [r for pair in zip_longest(*answers) for r in pair if r][:count]


def _titled(query: str, results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Museum search is generous. Keep only what names the subject."""
    words = {w.removesuffix("s") for w in re.findall(r"\w{3,}", query.lower())}
    pattern = re.compile("|".join(rf"\b{re.escape(w)}(s|es)?\b" for w in words) or "")
    return [r for r in results if pattern.search(r["title"].lower())]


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
    keyed = [f for f, key in ((_google, "SERPAPI_KEY"), (_brave, "BRAVE_API_KEY"))
             if os.environ.get(key)]  # fmt: skip
    if source == "google" and not os.environ.get("SERPAPI_KEY"):
        raise ResourceError(
            "Google Images needs a SerpApi key, because Google blocks programs and has no API for "
            "it. The user can get one at serpapi.com and set SERPAPI_KEY. Without one, use "
            "source='web', which searches the whole web."
        )
    main = {"web": [*keyed, _web], "google": [_google], "open_license": []}[source]
    found, problems, blocked = [], [], False
    open_sources = [_openverse, _commons, _collections]
    for provider in main if source == "google" else [*main, *open_sources]:
        # One good whole-web answer is enough. The open libraries are pooled, or fill in.
        if len(found) >= count or (found and source == "web"):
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
        if source == "web" and not keyed:
            message += (
                " Setting SERPAPI_KEY or BRAVE_API_KEY makes it dependable on cloud machines."
            )
        raise (Blocked if blocked else ResourceError)(message)
    if not found:
        raise ResourceError(f"No images found for {query!r}. Try fewer or broader words.")
    warning = None
    if source == "web" and len(problems) >= len(main):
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
    Check("sorted, several subjects", {"queries": ["lighthouse", "sailboat"], "count": 6,
                                       "sort_by": "color"},
          lambda r: r["saved"] >= 10 and {f.split("/")[0] for f in r["folders"]}
          == {"lighthouse", "sailboat"}),
    Check("open licence", {"query": "lighthouse", "count": 6, "source": "open_license"},
          lambda r: r["saved"] == 6 and all(i["license"] != "unknown" for i in r["images"])),
])  # fmt: skip
def collect_images(
    query: Annotated[str | None, Field(description="What to look for")] = None,
    queries: Annotated[
        list[str] | None,
        Field(
            description="Or: up to 20 subjects at once, each saved in its own subfolder",
            max_length=20,
        ),
    ] = None,
    urls: Annotated[
        list[str] | None, Field(description="Or: exact image URLs to save", max_length=1000)
    ] = None,
    count: Annotated[int, Field(description="How many to save, per subject", ge=1, le=200)] = 24,
    min_width: Annotated[int, Field(description="Skip images narrower than this", ge=0)] = 600,
    source: Annotated[Source, Field(description=SOURCE_HELP)] = "web",
    sort_by: Annotated[SortBy, Field(description=SORT_HELP)] = "none",
    folder: Annotated[str | None, Field(description="Where to save; a new folder if empty")] = None,
) -> dict[str, Any]:
    """Build an organised folder of full-size images on any subject from the entire web.

    Searches, finds the largest version of each image, drops broken files, small files and
    near-duplicates, sorts them into subfolders if asked, then writes a manifest (source page and
    licence for each image) and a numbered contact sheet, so you can look once and pick by number.
    To get the images from a particular page or site, use download_images.
    """
    if sum(map(bool, (query, queries, urls))) != 1:
        raise ResourceError("Pass exactly one of: query, queries, or urls.")
    if urls:
        items = [{"urls": [web_url(u)], "title": u.split("?")[0].rsplit("/", 1)[-1]} for u in urls]
        return save_images(items, new_folder(folder, "images"), len(items), sort_by=sort_by)
    subjects = queries or [query]
    items, warnings, failures = [], [], []
    for subject in subjects:
        try:
            # Some links are always dead, so look at more candidates than needed.
            results, warning = search(subject, count * 2 + 10, source, min_width)
        except ResourceError as e:
            if not queries:
                raise
            failures.append(e)
            warnings.append(f"Nothing for {subject!r}: {e}")
            continue
        group = {"group": subject} if queries else {}
        items += [{**r, "urls": [r["image"]], **group} for r in results]
        warnings += _warnings(subject, results[:count], warning).values()
    if len(failures) == len(subjects):
        raise failures[0]
    result = save_images(items, new_folder(folder, query or " ".join(subjects)), count, min_width,
                         sort_by=sort_by)  # fmt: skip
    found = {"warning": " ".join(dict.fromkeys(warnings))} if warnings else {}
    return {"subjects": subjects, **found, **result}


@resource("picture", "photo", "scrape", "gallery", "website", "all", "bulk", "save", "original",
          "full size", "every", "site", checks=[
    Check("one page", {"url": "https://www.nasa.gov/", "count": 12,
                       "sort_by": "shape"},
          lambda r: r["saved"] == 12 and max(i["width"] for i in r["images"]) > 3000
          and "landscape" in r["folders"]),
    Check("whole site", {"url": "https://books.toscrape.com/", "pages": 3, "count": 25,
                         "min_width": 100}, lambda r: r["saved"] >= 15 and r["pages_read"] >= 2),
])  # fmt: skip
def download_images(
    url: Annotated[str, Field(description="Any web page, or the front page of a site")],
    pages: Annotated[
        int,
        Field(
            description="1 for just this page; more to follow links across the site", ge=1, le=100
        ),
    ] = 1,
    count: Annotated[int, Field(description="How many images at most", ge=1, le=1000)] = 200,
    min_width: Annotated[
        int, Field(description="Skip images narrower than this; 0 keeps icons and SVGs", ge=0)
    ] = 200,
    sort_by: Annotated[SortBy | Literal["page"], Field(description=f"{SORT_HELP}, or by page")] = (
        "none"
    ),
    folder: Annotated[str | None, Field(description="Where to save; a new folder if empty")] = None,
) -> dict[str, Any]:
    """Save every image from any web page or whole website, at the highest resolution there is.

    Sites usually show shrunken copies. This finds the original behind each one, removes
    duplicates, and can sort the results into subfolders.
    """
    found: dict[str, dict[str, Any]] = {}
    warning, pages_read = None, 1

    def add(images: list[dict[str, Any]], page: str, title: str) -> None:
        for image in images:
            name = image.get("alt") or unquote(image["image"].split("?")[0].rsplit("/", 1)[-1])
            found.setdefault(image["image"], {
                "urls": [image["image"]], "title": name.rsplit(".", 1)[0], "page": page,
                "width": image.get("width", 0), **({"group": title} if sort_by == "page" else {}),
            })  # fmt: skip

    if pages == 1:
        listing = page_images(url)
        warning = listing.get("warning")
        add(listing["images"], listing["page"], "this page")
    else:

        def keep(text: Text) -> bool:
            images = list(images_in(text.html, text.url).values()) if text.html else []
            add(images, text.url, text.title or text.url)
            return bool(images)

        counts, warning = crawl(url, pages, None, keep)
        pages_read = counts["kept"]
        if not found:
            raise ResourceError(f"No images were found on {url}.")
    result = save_images(
        found.values(), new_folder(folder, f"{urlsplit(web_url(url)).netloc} images"), count,
        min_width, sort_by="none" if sort_by == "page" else sort_by,
    )  # fmt: skip
    return {"pages_read": pages_read, **({"warning": warning} if warning else {}), **result}
