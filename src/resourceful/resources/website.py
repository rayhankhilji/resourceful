"""Pull images and brand identity out of any website."""

import colorsys
import json
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from typing import Annotated, Any
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup
from pydantic import Field

from ..net import client, fetch, fetch_page, new_folder, web_url
from ..registry import Check, ResourceError, resource

SOCIALS = ("x.com", "twitter.com", "linkedin.com", "instagram.com", "facebook.com", "youtube.com",
           "tiktok.com", "github.com", "discord.gg", "discord.com", "threads.net")  # fmt: skip
GENERIC_FONTS = re.compile(
    r"^(inherit|initial|unset|revert|var\(|serif|sans-serif|monospace|cursive|system-ui|ui-|"
    r"-apple-system|blinkmacsystemfont|segoe ui|helvetica|arial|roboto$|emoji|apple color|"
    r"noto color|menlo|monaco|consolas|courier|sfmono|liberation|times)",
    re.IGNORECASE,
)
HEX = re.compile(r"#(?:[0-9a-f]{6}|[0-9a-f]{3})(?![0-9a-z_-])", re.IGNORECASE)


def _largest(srcset: str) -> str | None:
    """Biggest candidate in a srcset. URLs may contain commas, so split on ', ' only."""
    best, best_size = None, -1.0
    for part in re.split(r",\s+", srcset.strip()):
        url, _, size = part.strip().partition(" ")
        number = re.match(r"[\d.]+", size.strip())
        value = float(number[0]) if number else 1.0
        if url and value > best_size:
            best, best_size = url, value
    return best


def _meta(soup: BeautifulSoup, *names: str) -> str | None:
    for name in names:
        for attribute in ("property", "name"):
            tag = soup.find("meta", {attribute: name})
            if tag and tag.get("content"):
                return tag["content"].strip()
    return None


@resource("scrape", "picture", "photo", "extract", "url", "site", "gallery", checks=[
    Check("news site", {"url": "https://www.theverge.com"}, lambda r: r["count"] >= 20),
    Check("Wikipedia", {"url": "https://en.wikipedia.org/wiki/Lighthouse"},
          lambda r: any("ighthouse" in i["image"] for i in r["images"])),
])  # fmt: skip
def page_images(
    url: Annotated[str, Field(description="Any web page")],
) -> dict[str, Any]:
    """List every image on a web page at its largest size, including ones hidden in the markup.

    Covers responsive and lazy-loaded images, backgrounds, icons, video posters and social cards.
    Pass the ones you want to collect_images as `urls` to save them. Images added later by
    JavaScript are not seen.
    """
    with client() as http:
        page = fetch_page(http, web_url(url))
    soup = BeautifulSoup(page.content, "html.parser")
    base_tag = soup.find("base", href=True)
    base = urljoin(str(page.url), base_tag["href"]) if base_tag else str(page.url)
    found: dict[str, dict[str, Any]] = {}

    def add(src: str | None, kind: str, alt: str = ""):
        if src and not src.startswith(("data:", "blob:")):
            absolute = urljoin(base, src.strip())
            if absolute.startswith("http"):
                found.setdefault(absolute, {"image": absolute, "kind": kind, "alt": alt})

    add(_meta(soup, "og:image", "og:image:url", "twitter:image"), "social card")
    for tag in soup.find_all(["img", "source"]):
        if tag.name == "source" and (tag.parent is None or tag.parent.name != "picture"):
            continue
        srcset = tag.get("srcset") or tag.get("data-srcset")
        src = (_largest(srcset) if srcset else None) or tag.get("data-src") or tag.get("src")
        add(src, "image", tag.get("alt", ""))
    for tag in soup.find_all("video", poster=True):
        add(tag["poster"], "video poster")
    for tag in soup.find_all(style=re.compile(r"url\(")):
        for src in re.findall(r"url\(\s*['\"]?([^'\")]+)", tag["style"]):
            add(src, "background")
    for tag in soup.find_all("link", rel=re.compile("icon"), href=True):
        add(tag["href"], "icon")
    return {"page": str(page.url), "count": len(found), "images": list(found.values())}


def _organisation(soup: BeautifulSoup) -> dict[str, Any]:
    """The schema.org Organization block, if the site publishes one."""
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            queue = [json.loads(tag.string or "")]
        except ValueError:
            continue
        while queue:
            node = queue.pop(0)
            if isinstance(node, list):
                queue += node
            elif isinstance(node, dict):
                types = node.get("@type")
                types = types if isinstance(types, list) else [types]
                if any(str(t).endswith(("Organization", "Corporation")) for t in types):
                    return node
                queue += node.get("@graph") or []
    return {}


def _colors(css: str, theme: str | None) -> list[dict[str, Any]]:
    """Rank colours by use, favouring vivid ones and those the site itself names as brand."""

    def full(value: str) -> str:
        value = value.lower()
        return value if len(value) == 7 else "#" + "".join(c * 2 for c in value[1:])

    uses = Counter(full(c) for c in HEX.findall(css))
    named = {
        full(value)
        for value in re.findall(
            r"--[\w-]*(?:brand|primary|accent)[\w-]*\s*:\s*(#[0-9a-f]{3,6})\s*[;}]",
            css,
            re.IGNORECASE,
        )
        if HEX.fullmatch(value)
    }
    if theme and HEX.fullmatch(theme):
        named.add(full(theme))
        uses[full(theme)] += 1

    def weight(color: str) -> float:
        r, g, b = (int(color[i : i + 2], 16) / 255 for i in (1, 3, 5))
        _, saturation, value = colorsys.rgb_to_hsv(r, g, b)
        return uses[color] * (0.2 + saturation * value) * (3 if color in named else 1)

    ranked = sorted(uses, key=weight, reverse=True)[:10]
    return [{"hex": c, "uses": uses[c], "named_as_brand": c in named} for c in ranked]


def _fonts(css: str) -> list[str]:
    counts: Counter[str] = Counter()
    variables = dict(re.findall(r"(--[\w-]+)\s*:\s*([^;}]+)", css))
    for stack in re.findall(r"font-family\s*:\s*([^;}]+)", css, re.IGNORECASE):
        for _ in range(4):  # variables can point at other variables
            if not (name := re.match(r"\s*var\(\s*(--[\w-]+)", stack)):
                break
            stack = variables.get(name[1], "")
        first = stack.replace("!important", "").split(",")[0].strip().strip("'\"")
        if first and not GENERIC_FONTS.match(first) and "fallback" not in first.lower():
            counts[first] += 1
    return [name for name, _ in counts.most_common(6)]


def _logos(soup: BeautifulSoup, organisation: dict[str, Any], base: str):
    """Yield (kind, url or inline svg), best guess first."""
    logo = organisation.get("logo")
    logo = logo[0] if isinstance(logo, list) and logo else logo
    logo = (logo.get("url") or logo.get("contentUrl")) if isinstance(logo, dict) else logo
    if isinstance(logo, str):
        yield "logo", urljoin(base, logo)
    header = soup.find("header") or soup.find("nav") or soup
    home = [a for a in header.find_all("a", href=True)
            if urljoin(base, a["href"]).split("#")[0].rstrip("/") == base.rstrip("/")]  # fmt: skip
    for link in home[:2]:
        svg, img = link.find("svg"), link.find("img", src=True)
        if svg and not svg.find("use"):
            svg["xmlns"] = "http://www.w3.org/2000/svg"
            yield "header logo", str(svg).replace("viewbox=", "viewBox=")
        elif img and not img["src"].startswith("data:"):
            yield "header logo", urljoin(base, img["src"])
    for rel in ("apple-touch-icon", "icon"):
        for tag in soup.find_all("link", rel=rel, href=True)[:2]:
            if not tag["href"].startswith("data:"):
                yield rel, urljoin(base, tag["href"])
    yield "icon", urljoin(base, "/favicon.ico")


@resource("logo", "color", "colour", "palette", "font", "typography", "company", "identity",
          "style", "design", "domain", "social", checks=[
    Check("Stripe", {"site": "stripe.com"}, lambda r: r["name"] == "Stripe" and len(r["logos"]) > 1
          and "#533afd" in [c["hex"] for c in r["colors"]] and r["fonts"]),
    Check("Linear", {"site": "linear.app"}, lambda r: r["name"] == "Linear" and r["logos"]
          and any("Inter" in f for f in r["fonts"])),
])  # fmt: skip
def brand_kit(
    site: Annotated[str, Field(description="Domain or URL, e.g. stripe.com")],
    folder: Annotated[str | None, Field(description="Where to save; a new folder if empty")] = None,
) -> dict[str, Any]:
    """Get a company's brand identity from its website: logos, colours, fonts and social links.

    Logo files are saved to disk. Colours are ranked by how much the site's own styles use them,
    so treat the order as a strong hint, not an official palette.
    """
    parts = urlsplit(web_url(site))
    with client() as http:
        page = fetch_page(http, f"{parts.scheme}://{parts.netloc}/")
        base = str(page.url)
        soup = BeautifulSoup(page.content, "html.parser")
        css = [tag.get_text() for tag in soup.find_all("style")]
        css += [f"x{{{tag['style']}}}" for tag in soup.find_all(style=True)]
        sheets = [urljoin(base, tag["href"]) for tag in soup.find_all("link", href=True)
                  if "stylesheet" in (tag.get("rel") or []) or tag.get("as") == "style"]  # fmt: skip

        def sheet(url: str) -> str:
            try:
                return fetch(http, url, 5_000_000, attempts=2).text
            except (httpx.HTTPError, httpx.InvalidURL, ResourceError):
                return ""

        with ThreadPoolExecutor(8) as pool:
            css += pool.map(sheet, list(dict.fromkeys(sheets))[:80])
        css = "\n".join(css)

        organisation = _organisation(soup)
        title = soup.title.get_text(strip=True) if soup.title else ""
        name = _meta(soup, "og:site_name") or organisation.get("name")
        name = name or re.split(r"\s+[|–—·-]\s+", title)[0] or parts.hostname
        target = new_folder(folder, f"{parts.hostname.removeprefix('www.')} brand")

        logos, seen = [], set()
        for kind, source in _logos(soup, organisation, base):
            if source in seen:
                continue
            seen.add(source)
            path = target / f"{len(logos) + 1}-{kind.replace(' ', '-')}"
            if source.startswith("<svg"):
                path = path.with_suffix(".svg")
                path.write_text(source)
                logos.append({"kind": kind, "file": str(path), "url": None})
                continue
            try:
                response = fetch(http, source, 10_000_000)
            except (httpx.HTTPError, httpx.InvalidURL, ResourceError):
                continue
            mime = response.headers.get("content-type", "").split(";")[0]
            if not mime.startswith("image/") or not response.content:
                continue
            extension = {"svg+xml": "svg", "jpeg": "jpg", "x-icon": "ico",
                         "vnd.microsoft.icon": "ico"}.get(mime[6:], mime[6:])  # fmt: skip
            path = path.with_suffix("." + re.sub(r"\W", "", extension))
            path.write_bytes(response.content)
            logos.append({"kind": kind, "file": str(path), "url": source})

    socials = {}
    for tag in soup.find_all("a", href=True):
        link = urlsplit(urljoin(base, tag["href"]))
        host = (link.hostname or "").removeprefix("www.")
        if host in SOCIALS and host != parts.hostname and link.path.strip("/") not in ("", "watch"):
            socials.setdefault(host, link.geturl())
    return {
        "name": name,
        "description": _meta(soup, "og:description", "description"),
        "site": base,
        "folder": str(target),
        "logos": logos,
        "colors": _colors(css, _meta(soup, "theme-color")),
        "fonts": _fonts(css),
        "socials": socials,
        "social_card": _meta(soup, "og:image"),
    }
