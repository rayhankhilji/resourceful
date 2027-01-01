"""Gets pages for a recipe: as sent, drawn in a browser, or straight from the data behind them."""

import json
import re
import time
from contextlib import suppress
from types import TracebackType
from typing import Any
from urllib.parse import parse_qsl, quote, unquote, urldefrag, urlsplit

import httpx

from ..lib.browser import new_page, visit
from ..lib.net import client, fetch, fetch_page
from ..lib.robots import CRAWLER, robots
from ..registry import Blocked, ResourceError
from .page import Page

PAUSE = 0.4  # seconds between requests to one site
MOST_JSON = 3_000_000
EMPTY = "<html><body></body></html>"


def site(url: str) -> str:
    """shop.example.co.uk -> example.co.uk. Close enough to tell a site's own servers from others."""
    host = (urlsplit(url).hostname or "").lower()
    parts = host.split(".")
    if len(parts) < 3 or parts[-1].isdigit():
        return host
    keep = 3 if len(parts[-1]) == 2 and len(parts[-2]) <= 3 else 2
    return ".".join(parts[-keep:])


def _pieces(url: str) -> dict[str, str]:
    """The parts of an address that change from page to page, by a name that doesn't."""
    parts = urlsplit(url)
    path = [unquote(x) for x in parts.path.split("/") if x]
    return (
        {f"{k - len(path)}": x for k, x in enumerate(path)}
        | dict(parse_qsl(parts.query))
        | ({"#": parts.fragment} if parts.fragment else {})
    )


def template(data_url: str, page_url: str) -> str:
    """/api/gems/rails.json behind /gems/rails -> /api/gems/{-1}.json"""
    data_url = data_url.replace("{", "%7B").replace("}", "%7D")
    for name, value in sorted(_pieces(page_url).items(), key=lambda x: -len(x[1])):
        # Short words such as "en" turn up by chance, so only fill in what identifies a page.
        if len(value) > 2 or value.isdigit():
            pattern = rf"(?<=[/=]){re.escape(quote(value))}(?=[/.&?]|$)"
            data_url = re.sub(pattern, "{" + name.replace("\\", "") + "}", data_url)
    return data_url


def fill(pattern: str, page_url: str) -> str:
    pieces = _pieces(page_url)
    try:
        return re.sub(r"\{([^{}]+)\}", lambda m: quote(pieces[m[1]], safe=""), pattern)
    except KeyError:
        raise ResourceError(f"{page_url} isn't the kind of page this tool reads.") from None


class Loader:
    """One visit to one or more sites: polite, and with a browser only if something needs it."""

    def __init__(self) -> None:
        self.http = client(headers={"User-Agent": CRAWLER})
        self._rules: dict[str, Any] = {}
        self._last: dict[str, float] = {}
        self._pages: dict[tuple[str, str], Page] = {}
        self._browser: Any = None
        self._tab: Any = None

    def __enter__(self) -> "Loader":
        return self

    def __exit__(
        self, kind: type | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        self.http.close()
        if self._browser:
            self._browser.__exit__(kind, error, trace)

    def _polite(self, url: str) -> None:
        host = urlsplit(url).netloc
        if host not in self._rules:
            self._rules[host] = robots(self.http, url)[0]
        rules = self._rules[host]
        if not rules.can_fetch(CRAWLER, url):
            raise Blocked(f"{host} asks programs not to read {url} (robots.txt).")
        pause = max(PAUSE, min(float(rules.crawl_delay(CRAWLER) or 0), 10))
        time.sleep(max(0, self._last.get(host, 0) + pause - time.monotonic()))
        self._last[host] = time.monotonic()

    def page(self, url: str, way: str = "page", data: tuple[str, ...] = ()) -> Page:
        """`way` is how to get it: "page", "browser" or "data" (only the addresses in `data`)."""
        url = urldefrag(url)[0] if way == "page" else url
        if (url, way) not in self._pages:
            self._polite(url)
            self._pages[url, way] = (
                self._from_data(url, data) if way == "data"
                else self._drawn(url) if way == "browser"
                else self._sent(url)
            )  # fmt: skip
        return self._pages[url, way]

    def _sent(self, url: str) -> Page:
        response = fetch_page(self.http, url)
        kind = response.headers.get("content-type", "text/html").split(";")[0].strip()
        if kind.endswith("json"):
            with suppress(ValueError):
                return Page(EMPTY, str(response.url), {"itself": response.json()})
        if "html" not in kind and not kind.startswith("text/"):
            raise ResourceError(f"{url} is a {kind} file, not a page.")
        if site(str(response.url)) != site(url):
            raise ResourceError(f"{url} sends visitors to another site, {response.url.host}.")
        declared = "charset" in response.headers.get("content-type", "")
        return Page(response.text if declared else response.content, str(response.url))

    def _drawn(self, url: str) -> Page:
        if not self._browser:
            self._browser = new_page()
            self._tab = self._browser.__enter__()
        arrived: dict[str, Any] = {}

        def keep(response: Any) -> None:
            ours = site(response.url) == site(url)
            if ours and "json" in response.headers.get("content-type", "") and len(arrived) < 40:
                with suppress(Exception):  # A response the page has already thrown away.
                    body = response.body()
                    if response.request.method == "GET" and len(body) <= MOST_JSON:
                        arrived[template(response.url, url)] = json.loads(body)

        self._tab.on("response", keep)
        try:
            visit(self._tab, url, scroll=True)
            return Page(self._tab.content(), self._tab.url, arrived)
        finally:
            self._tab.remove_listener("response", keep)

    def _from_data(self, url: str, patterns: tuple[str, ...]) -> Page:
        found = {}
        for pattern in patterns:
            address = fill(pattern, url)
            if site(address) != site(url):
                raise ResourceError(f"This tool may only read {site(url)}, not {site(address)}.")
            self._polite(address)
            try:
                found[pattern] = fetch(self.http, address, MOST_JSON).json()
            except httpx.HTTPStatusError as e:
                raise ResourceError(f"{address} answered HTTP {e.response.status_code}") from None
            except (httpx.HTTPError, ValueError) as e:
                raise ResourceError(f"Could not read {address}: {type(e).__name__}") from None
        return Page(EMPTY, url, found)
