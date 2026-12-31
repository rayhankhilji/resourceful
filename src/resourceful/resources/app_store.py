"""App Store listings, screenshots and reviews."""

import re
from typing import Annotated, Any

import httpx
from pydantic import Field

from ..lib.images import save_images
from ..lib.lazy import Lazy
from ..lib.net import REFUSALS, client, fetch, new_folder
from ..registry import Blocked, Check, ResourceError, resource

ddgs = Lazy("ddgs")
ddgs_errors = Lazy("ddgs.exceptions")


def _apple(http: httpx.Client, url: str, **params) -> dict[str, Any]:
    try:
        return fetch(http, url, 20_000_000, params=params).json()
    except httpx.HTTPStatusError as e:
        kind = Blocked if e.response.status_code in REFUSALS else ResourceError
        raise kind(f"The App Store answered with HTTP {e.response.status_code}.") from None
    except (httpx.HTTPError, ValueError) as e:
        raise ResourceError(f"The App Store isn't answering: {e}") from None


def _search(http: httpx.Client, app: str, country: str) -> dict[str, Any]:
    """Search by name, through the web if Apple has had enough of this network."""
    try:
        return _apple(http, "https://itunes.apple.com/search", term=app, entity="software",
                      limit=5, country=country)  # fmt: skip
    except Blocked:
        try:
            pages = ddgs.DDGS().text(f"{app} app site:apps.apple.com", max_results=10)
        except ddgs_errors.DDGSException:
            pages = []
        ids = [m[1] for p in pages if app.lower() in p["title"].lower()
               and (m := re.search(r"apps\.apple\.com/.*/id(\d+)", p["href"]))]  # fmt: skip
        if not ids:
            raise
        return _apple(http, "https://itunes.apple.com/lookup", id=ids[0], country=country)


def _reviews(http: httpx.Client, app_id: int, country: str) -> list[dict[str, Any]]:
    feed = _apple(
        http, f"https://itunes.apple.com/{country}/rss/customerreviews/id={app_id}/sortby=mostrecent/json"
    ).get("feed", {}).get("entry", [])  # fmt: skip
    feed = feed if isinstance(feed, list) else [feed]
    return [
        {"stars": int(e["im:rating"]["label"]), "title": e["title"]["label"],
         "text": e["content"]["label"], "date": e["updated"]["label"][:10],
         "version": e["im:version"]["label"]}
        for e in feed if "im:rating" in e
    ]  # fmt: skip


@resource("ios", "iphone", "ipad", "mobile", "apple", "review", "rating", "screenshots",
          "competitor", "feedback", "design", "ui", checks=[
    Check("by name", {"app": "Duolingo"}, lambda r: "Duolingo" in r["name"]
          and r["saved"] >= 3 and len(r["reviews"]) >= 10),
    Check("by link", {"app": "https://apps.apple.com/us/app/whatsapp-messenger/id310633997"},
          lambda r: "WhatsApp" in r["name"]),
])  # fmt: skip
def app_store(
    app: Annotated[str, Field(description="App name or App Store link", min_length=1)],
    country: Annotated[
        str, Field(description="Two-letter store code", pattern="^[A-Za-z]{2}$")
    ] = "us",
    folder: Annotated[str | None, Field(description="Where to save; a new folder if empty")] = None,
) -> dict[str, Any]:
    """Look up an iPhone app: its screenshots, rating, price, description and latest reviews.

    Saves the icon and screenshots at full size with a contact sheet. Good for design references,
    competitor research, and finding what users complain about.
    """
    country = country.lower()
    with client() as http:
        if match := re.search(r"\bid(\d{6,})", app) or re.fullmatch(r"(\d{6,})", app.strip()):
            answer = _apple(http, "https://itunes.apple.com/lookup", id=match[1], country=country)
        else:
            answer = _search(http, app, country)
        found = [r for r in answer.get("results", []) if r.get("kind") == "software"]
        if not found:
            raise ResourceError(f"No app called {app!r} in the {country.upper()} App Store.")
        listing = found[0]
        try:
            reviews, warning = _reviews(http, listing["trackId"], country), None
        except ResourceError as e:
            reviews, warning = [], f"Reviews are missing: {e}"

    def largest(url: str, size: str) -> list[str]:
        return [re.sub(r"/\d+x\d+bb\.\w+$", f"/{size}bb.png", url), url]

    shots = listing.get("screenshotUrls") or listing.get("ipadScreenshotUrls") or []
    items = [{"urls": largest(listing["artworkUrl512"], "1024x1024"), "title": "icon"}]
    items += [{"urls": largest(url, "1290x2796"), "title": "screenshot"} for url in shots]
    images = save_images(items, new_folder(folder, f"{listing['trackName']} app"), len(items),
                         dedupe=False)  # fmt: skip
    return {
        "name": listing["trackName"],
        "by": listing.get("sellerName"),
        "url": listing["trackViewUrl"].split("?")[0],
        "rating": round(listing.get("averageUserRating") or 0, 2),
        "ratings": listing.get("userRatingCount"),
        "price": listing.get("formattedPrice"),
        "category": listing.get("primaryGenreName"),
        "version": listing.get("version"),
        "updated": (listing.get("currentVersionReleaseDate") or "")[:10],
        "description": listing.get("description"),
        "other_matches": [r["trackName"] for r in found[1:]],
        "reviews": reviews,
        **({"warning": warning} if warning else {}),
        **images,
    }
