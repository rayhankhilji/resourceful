"""Read pages, whole sites, and pages that no longer exist."""

import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urldefrag, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup
from PIL import Image
from playwright.sync_api import Error as BrowserError
from pydantic import Field

from ..browser import NoBrowser, new_page, visit
from ..net import client, fetch, new_folder, slug, web_url
from ..pages import INLINE_LIMIT, THIN, Text, read, read_rendered, read_static
from ..registry import Blocked, Check, ResourceError, resource

# Sites deserve to know when a program is walking through them.
CRAWLER = "Mozilla/5.0 (compatible; site-reader/0.2)"
NOT_PAGES = re.compile(
    r"\.(jpe?g|png|gif|webp|avif|svg|ico|css|js|json|xml|pdf|zip|gz|mp[34]|webm|woff2?|dmg|exe)$",
    re.IGNORECASE,
)


def _deliver(text: Text, folder: str | None) -> dict[str, Any]:
    """Short pages come back whole. Long ones are cut, with the full text on disk."""
    result = {"url": text.url, "title": text.title, "characters": len(text.markdown)}
    if len(text.markdown) > INLINE_LIMIT or folder:
        path = new_folder(folder, text.title or text.url) / f"{slug(text.title or 'page')}.md"
        path.write_text(text.markdown, encoding="utf-8")
        result["file"] = str(path)
    if len(text.markdown) > INLINE_LIMIT:
        result["note"] = f"Cut to {INLINE_LIMIT} characters here. The file has everything."
    return result | {"text": text.markdown[:INLINE_LIMIT]}


@resource("article", "markdown", "text", "scrape", "javascript", "content", "url", "website",
          "webpage", checks=[
    Check("article", {"url": "https://en.wikipedia.org/wiki/Lighthouse"},
          lambda r: "Fresnel" in r["text"] and r["characters"] > 10_000),
    Check("JavaScript-only page", {"url": "https://quotes.toscrape.com/js/"},
          lambda r: "Einstein" in r["text"]),
    Check("landing page", {"url": "https://linear.app"}, lambda r: "build, and review software" in r["text"]),
])  # fmt: skip
def read_page(
    url: Annotated[str, Field(description="Any web page")],
    folder: Annotated[str | None, Field(description="Also save the text here")] = None,
) -> dict[str, Any]:
    """Read any web page as clean Markdown, including pages that need JavaScript to show anything.

    Menus, ads and footers are left out. Uses a real browser only when the page needs one.
    """
    with client() as http:
        text, warning = read(http, web_url(url))
    if not text.markdown.strip():
        raise ResourceError(f"{url} has no readable text. Try screenshot_page to look at it.")
    return _deliver(text, folder) | ({"warning": warning} if warning else {})


def _robots(http: httpx.Client, root: str) -> tuple[RobotFileParser, list[str]]:
    robots = RobotFileParser()
    try:
        robots.parse(fetch(http, urljoin(root, "/robots.txt"), 1_000_000).text.splitlines())
    except (httpx.HTTPError, ResourceError):
        robots.parse([])
    return robots, robots.site_maps() or [urljoin(root, "/sitemap.xml")]


def _sitemap(http: httpx.Client, sitemaps: list[str], limit: int) -> list[str]:
    found, queue = [], sitemaps[:5]
    for _ in range(8):
        if not queue or len(found) >= limit:
            break
        try:
            xml = fetch(http, queue.pop(0), 20_000_000).text
        except (httpx.HTTPError, httpx.InvalidURL, ResourceError):
            continue
        locations = [u.strip() for u in re.findall(r"<loc>\s*([^<]+?)\s*</loc>", xml)]
        if "<sitemapindex" in xml:
            queue += locations[:5]
        else:
            found += locations
    return found


@resource("crawl", "scrape", "docs", "documentation", "whole", "website", "all pages", "markdown",
          "knowledge", "text", checks=[
    Check("documentation", {"url": "https://docs.astral.sh/uv/", "pages": 8},
          lambda r: r["saved"] == 8 and all(p["characters"] > 200 for p in r["pages"])),
    Check("JavaScript-only site", {"url": "https://quotes.toscrape.com/js/", "pages": 3},
          lambda r: r["saved"] == 3),
])  # fmt: skip
def read_site(
    url: Annotated[str, Field(description="Where to start, e.g. the front page of some docs")],
    pages: Annotated[int, Field(description="How many pages at most", ge=1, le=300)] = 40,
    only: Annotated[
        str | None, Field(description="Only read pages whose URL contains this, e.g. /docs/")
    ] = None,
    folder: Annotated[str | None, Field(description="Where to save; a new folder if empty")] = None,
) -> dict[str, Any]:
    """Read a whole website into a folder of Markdown files, one per page, with an index.

    Follows links and the sitemap, stays on the same site and under the starting path, and
    respects robots.txt.
    """
    start = urldefrag(web_url(url))[0]
    saved: list[dict[str, Any]] = []
    skipped = {"unreadable": 0, "disallowed_by_robots": 0}
    with client(headers={"User-Agent": CRAWLER}) as http:
        first = read_static(http, start)
        start = urldefrag(first.url)[0]
        host, path = urlsplit(start).netloc, urlsplit(start).path.rsplit("/", 1)[0] + "/"
        robots, sitemaps = _robots(http, start)
        seen, queue = {start.rstrip("/")}, [start]

        def add(links: list[str]) -> None:
            for link in links:
                link = urldefrag(link)[0]
                parts = urlsplit(link)
                if (
                    parts.netloc == host
                    and parts.scheme in ("http", "https")
                    and parts.path.startswith(path)
                    and not NOT_PAGES.search(parts.path)
                    and (not only or only in link)
                    and link.rstrip("/") not in seen
                ):
                    seen.add(link.rstrip("/"))
                    if robots.can_fetch(CRAWLER, link):
                        queue.append(link)
                    else:
                        skipped["disallowed_by_robots"] += 1

        if not robots.can_fetch(CRAWLER, start):
            raise Blocked(f"{host} asks programs not to read this page (robots.txt).")
        target = new_folder(folder, f"{host} {path}")
        delay = min(float(robots.crawl_delay(CRAWLER) or 0), 10)

        def keep(text: Text | None) -> None:
            if text is None or not text.markdown.strip():
                skipped["unreadable"] += 1
                return
            soup = BeautifulSoup(text.html, "html.parser")
            add([urljoin(text.url, a["href"]) for a in soup.find_all("a", href=True)])
            name = target / f"{len(saved) + 1:03d}-{slug(text.title or text.url)}.md"
            name.write_text(f"<!-- {text.url} -->\n\n{text.markdown}", encoding="utf-8")
            saved.append({"url": text.url, "title": text.title, "file": str(name),
                          "characters": len(text.markdown)})  # fmt: skip

        def quick(link: str) -> Text | None:
            if delay:
                time.sleep(delay)
            try:
                return read_static(http, link)
            except ResourceError:
                return None

        def in_browser() -> None:
            with new_page(user_agent=CRAWLER) as page:
                while queue and len(saved) < pages:
                    if saved and delay:
                        time.sleep(delay)
                    try:
                        keep(read_rendered(page, queue.pop(0)))
                    except (ResourceError, BrowserError):
                        skipped["unreadable"] += 1
                    if not queue and len(saved) == 1:
                        add(_sitemap(http, sitemaps, pages * 3))

        warning = None
        if len(first.markdown) < THIN and first.html:
            try:
                in_browser()
            except NoBrowser:
                warning = "This site seems to need JavaScript, but no browser is available."
        if not saved:
            keep(first)
            queue[:] = [link for link in queue if link != start]
            add(_sitemap(http, sitemaps, pages * 3))
            with ThreadPoolExecutor(1 if delay else 5) as pool:
                while queue and len(saved) < pages:
                    size = min(10, pages - len(saved))
                    batch, queue[:size] = queue[:size], []
                    for text in pool.map(quick, batch):
                        keep(text)
    if not saved:
        raise ResourceError(f"Nothing readable was found at {start}.")
    index = target / "index.md"
    index.write_text(
        "\n".join(
            f"- [{p['title'] or p['url']}]({Path(p['file']).name}): {p['url']}" for p in saved
        ),
        encoding="utf-8",
    )
    return {
        "folder": str(target), "saved": len(saved), "skipped": skipped, "not_visited": len(queue),
        "index": str(index), "pages": saved, **({"warning": warning} if warning else {}),
    }  # fmt: skip


def columns(image: Image.Image, limit: int = 1900) -> Image.Image:
    """Fold a very tall screenshot into side-by-side columns, so it stays legible in one look."""
    count = min(6, max(1, round((image.height / image.width / 1.3) ** 0.5)))
    height = -(-image.height // count)
    sheet = Image.new("RGB", (count * image.width + (count - 1) * 24, height), "#808080")
    for i in range(count):
        part = image.crop((0, i * height, image.width, min((i + 1) * height, image.height)))
        sheet.paste(part, (i * (image.width + 24), 0))
    sheet.thumbnail((limit, limit))
    return sheet


@resource("capture", "see", "look", "visual", "design", "mobile", "website", "picture", "render",
          "webpage", checks=[
    Check("full page", {"url": "https://linear.app"}, lambda r: r["height"] > 2000),
    Check("phone", {"url": "https://stripe.com", "device": "phone", "full_page": False},
          lambda r: r["width"] == 780),
])  # fmt: skip
def screenshot_page(
    url: Annotated[str, Field(description="Any web page")],
    device: Annotated[Literal["desktop", "phone"], Field(description="Screen to imitate")] = (
        "desktop"
    ),
    full_page: Annotated[
        bool, Field(description="The whole page, or just the first screen")
    ] = True,
    dark: Annotated[bool, Field(description="Ask for the site's dark mode")] = False,
    folder: Annotated[str | None, Field(description="Where to save; a new folder if empty")] = None,
) -> dict[str, Any]:
    """Take a screenshot of any web page and look at it.

    The preview folds long pages into columns, read top to bottom, then left to right. The file
    on disk is the full-size original.
    """
    url = web_url(url)
    phone = {"width": 390, "height": 844, "is_mobile": True, "has_touch": True,
             "device_scale_factor": 2}  # fmt: skip
    size = phone if device == "phone" else {"width": 1440, "height": 900}
    with new_page(**size, color_scheme="dark" if dark else "light") as page:
        visit(page, url, scroll=full_page)
        title = page.title()
        target = new_folder(folder, f"{urlsplit(url).hostname} screenshot")
        path = target / f"{slug(title or 'page')}-{device}{'-dark' if dark else ''}.png"
        tall = page.evaluate("document.documentElement.scrollHeight")
        # Chromium cannot capture beyond 16384 pixels.
        cap = 16_000 // size.get("device_scale_factor", 1)
        clip = {"x": 0, "y": 0, "width": size["width"], "height": min(tall, cap)}
        page.screenshot(path=path, full_page=full_page, **({"clip": clip} if full_page else {}))
    with Image.open(path) as image:
        width, height = image.size
        preview = path.with_name(f"{path.stem}-preview.jpg")
        columns(image.convert("RGB")).save(preview, quality=85)
    return {"url": url, "title": title, "file": str(path), "width": width, "height": height,
            "preview": str(preview)}  # fmt: skip


@resource("wayback", "archive", "history", "deleted", "removed", "dead", "past", "version",
          "snapshot", "webpage", checks=[
    Check("Apple in 2007", {"url": "apple.com", "when": "2007-06"},
          lambda r: r["captured"].startswith("2007") and "iPhone" in r["text"]),
])  # fmt: skip
def old_page(
    url: Annotated[str, Field(description="The page, even if it no longer exists")],
    when: Annotated[
        str, Field(description="Year, or year-month, or full date", pattern=r"^\d{4}(-\d\d){0,2}$")
    ],
    folder: Annotated[str | None, Field(description="Also save the text here")] = None,
) -> dict[str, Any]:
    """Read a web page as it was in the past, or one that has been deleted, from the Wayback Machine.

    Returns the capture closest to the date. To see how it looked, pass `archive_url` to
    screenshot_page.
    """
    url = web_url(url)
    with client() as http:
        try:
            answer = fetch(http, "https://archive.org/wayback/available", 1_000_000,
                           params={"url": url, "timestamp": when.replace("-", "")}).json()  # fmt: skip
        except httpx.HTTPError as e:
            raise ResourceError(f"The Wayback Machine isn't answering: {e}") from None
        closest = answer.get("archived_snapshots", {}).get("closest")
        if not closest:
            raise ResourceError(f"The Wayback Machine has no copy of {url}.")
        stamp = closest["timestamp"]
        captured = f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}"
        archive_url = f"https://web.archive.org/web/{stamp}/{url}"
        try:
            text = read_static(http, f"https://web.archive.org/web/{stamp}id_/{url}")
        except ResourceError as e:
            # The archive cuts connections when it has had enough of a network.
            raise Blocked(
                f"There is a copy from {captured} at {archive_url}, but the Wayback Machine "
                f"wouldn't hand it over to this machine. Try again in a few minutes. ({e})"
            ) from None
    return {
        "captured": captured,
        "archive_url": archive_url,
        **_deliver(text, folder),
    }
