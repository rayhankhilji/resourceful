"""Gets pages for a recipe: as sent, drawn in a browser, or straight from the data behind them.

A recipe may come from a stranger, and a site may send visitors anywhere. So every address is
checked before it is asked for, whoever chose it: it has to be public, on the site the recipe is
for, and allowed by robots.txt.
"""

import os
import re
import signal
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from types import TracebackType
from typing import Any, Self
from urllib.parse import parse_qsl, quote, quote_plus, unquote, urldefrag, urlsplit

import httpx

from ..lib.browser import new_page, playwright, visit
from ..lib.net import (
    MOST_PAGE,
    Door,
    PublicOnly,
    Reach,
    client,
    fetch,
    fetch_page,
    plain_address,
)
from ..lib.robots import CRAWLER, robots
from ..registry import Blocked, ResourceError
from .page import Page, read_json

PAUSE = 0.4  # seconds between requests to one site
SENDING = 60  # seconds a site may take to send one page
DRAWING = 45  # seconds a browser may spend on one page
RUN = 15 * 60  # seconds for everything one call does
MOST_JSON = 3_000_000  # bytes in one answer
MOST_ANSWERS = 40
MOST_KEPT = 1_000_000  # elements, over all the pages held at once
EMPTY = "<html><body></body></html>"

# Endings with two parts, in any country: example.co.uk, example.com.au, example.or.jp.
_SECOND = (
    "ac art blog co com ed edu firm gen go gob gouv gov gv id ind info ltd me mil net ngo nom "
    "or org plc police pro sch school web"
)
# Anyone can put a server or files of their own on these, so every name there is its own site.
_SHARED = (
    ".amazonaws.com .amplifyapp.com .appspot.com .awsapprunner.com .azurestaticapps.net "
    ".azurewebsites.net .backblazeb2.com .blogspot.com .bubbleapps.io .cloudapp.net "
    ".cloudfront.net .cloudfunctions.net .codesandbox.io .csb.app .ddns.net .deno.dev "
    ".digitaloceanspaces.com .duckdns.org .dyndns.org .elasticbeanstalk.com .firebaseapp.com "
    ".fly.dev .framer.app .framer.website .github.io .githubusercontent.com .gitbook.io "
    ".gitlab.io .glitch.me .googleusercontent.com .herokuapp.com .hf.space .hopto.org .loca.lt "
    ".lovable.app .myshopify.com .neocities.org .netlify.app .ngrok-free.app .ngrok.app "
    ".ngrok.io .notion.site .ondigitalocean.app .onrender.com .pages.dev .r2.dev .railway.app "
    ".readthedocs.io .repl.co .replit.app .run.app .sourceforge.io .streamlit.app .surge.sh "
    ".translate.goog .trycloudflare.com .up.railway.app .vercel.app .web.app .webflow.io "
    ".weebly.com .windows.net .wixsite.com .workers.dev .zapto.org"
)
SECOND, SHARED = set(_SECOND.split()), tuple(_SHARED.split())

NEVER = {"password", "passwd", "pwd", "pass", "passphrase", "secret", "token", "apikey", "jwt",
         "credential", "credentials", "otp", "signature", "hmac", "csrf", "xsrf"}  # fmt: skip
SESSION = {"session", "sess", "sid", "auth", "sig", "ticket"}  # Or the 118th session of a congress.
MAYBE = {"key", "code"}  # An API key, or the name of a book.
LONG = 12  # characters, before one of those is taken for a secret


def site(url: str) -> str:
    """Who an address belongs to: shop.example.co.uk -> example.co.uk. Empty if it isn't one."""
    try:
        parts = urlsplit(plain_address(url))
    except ResourceError:
        return ""
    host = parts.hostname or ""
    words = host.split(".")
    if len(words) > 2 and not words[-1].isdigit() and not host.endswith(SHARED):
        two = len(words[-1]) == 2 and words[-2] in SECOND or words[-2:] == ["uk", "com"]
        host = ".".join(words[-3:] if two else words[-2:])
    # Another port is another server, and may be someone else's.
    return f"{host}:{parts.port}" if parts.port else host


def secret_in(url: str) -> str | None:
    """The name of a part that looks like a password, a session or a key. Those aren't for files."""
    parts = urlsplit(url)
    if "@" in parts.netloc:
        return "password"
    named = parse_qsl(parts.query) + parse_qsl(parts.fragment)
    for name, value in named + re.findall(r";([\w.-]+)=([^;/]+)", parts.path):
        words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name).lower()
        words = set(re.split(r"[^a-z]+", words))
        whole = re.sub(r"[^a-z]", "", name.lower())
        random = len(value) >= LONG and re.search(r"\d", value) and re.search(r"[A-Za-z]", value)
        if value.startswith("{"):  # A place to fill in, not a value.
            continue
        if words & NEVER or whole.endswith(("token", "password", "secret", "apikey")):
            return name
        if (words & SESSION or "sess" in whole) and len(value) >= LONG:
            return name
        if words & MAYBE and random:
            return name
    return None


def _pieces(url: str) -> dict[str, str]:
    """The parts of an address that change from page to page, by a name that doesn't."""
    parts = urlsplit(url)
    path = [unquote(x) for x in parts.path.split("/") if x]
    pieces = {f"{k - len(path)}": x for k, x in enumerate(path)}
    for name, value in parse_qsl(parts.query, keep_blank_values=True):
        # The same name twice is two parts.
        pieces[name if name not in pieces else f"{name} {len(pieces)}"] = value
    return pieces | ({"#": parts.fragment} if parts.fragment else {})


def template(data_url: str, page_url: str) -> str:
    """/api/v1/rails.json behind /gems/rails -> /api/v1/{-1}.json"""
    start = re.match(r"https?://[^/?#]*", data_url)
    origin = start.group() if start else ""
    rest = data_url[len(origin) :].replace("{", "%7B").replace("}", "%7D")
    pieces = {k: v for k, v in _pieces(page_url).items() if not re.search(r"[{}\\]", k)}

    def put(name: str, before: str, most: int) -> int:
        nonlocal rest
        value = pieces[name]
        ways = "|".join(map(re.escape, {value, quote(value), quote_plus(value)}))
        found = list(re.finditer(rf"{before}(?:{ways})(?=[/.&?#]|$)", rest))
        if len(found) <= most:
            for m in reversed(found):
                rest = f"{rest[: m.start()]}{{{name}}}{rest[m.end() :]}"
        return len(found)

    for name in sorted(filter(pieces.get, pieces), key=lambda k: -len(pieces[k])):
        value = pieces[name]
        namesake = put(name, rf"(?<=[?&]{re.escape(quote(name))}=)", 9)
        # Short words such as "en" turn up by chance, and so does a 2. Only what identifies a page
        # is filled in elsewhere too, and only if it can't have come from another part.
        telling = len(value) > 2
        if list(pieces.values()).count(value) == 1 and (
            telling or value.isdigit() and not namesake
        ):
            put(name, r"(?<=[/=])", 9 if telling else 1)
    return origin + rest


def fill(pattern: str, page_url: str) -> str:
    pieces = _pieces(page_url)
    try:
        return re.sub(r"\{([^{}]+)\}", lambda m: quote(pieces[m[1]], safe=""), pattern)
    except KeyError:
        raise ResourceError(f"{page_url} isn't the kind of page this tool reads.") from None


def in_step(patterns: tuple[str, ...], page_url: str, taught: str) -> None:
    """Refuse a page that differs from the taught one in a part no data address makes use of.

    ?sort=new would otherwise get the list that ?sort=hot had, and nobody would notice.
    """
    now, then = _pieces(page_url), _pieces(taught)
    used = set(re.findall(r"\{([^{}]+)\}", " ".join(patterns)))
    differ = [k for k in now | then if now.get(k) != then.get(k) and k not in used]
    here, there = (urlsplit(u).netloc.lower().removeprefix("www.") for u in (page_url, taught))
    if differ or here != there:
        part = here if not differ else repr(now.get(differ[0]) or then.get(differ[0]) or differ[0])
        raise ResourceError(
            f"{page_url} differs from the page this tool was taught on ({taught}) in {part}, and "
            "the tool doesn't know what that changes. Use learn_site on that page."
        )


def _data(answer: httpx.Response) -> Any:
    data = read_json(answer.content)
    if data is None:
        raise ResourceError(f"{answer.request.url} didn't answer with data this can read.")
    return data


class Loader:
    """One visit to one or more sites: polite, and with a browser only if something needs it."""

    def __init__(self) -> None:
        self._reach = Reach()
        self.http = client(
            headers={"User-Agent": CRAWLER},
            transport=PublicOnly(self._reach),
            max_redirects=8,
            event_hooks={"request": [self._before_request]},
        )
        self._until = time.monotonic() + RUN
        self._rules: dict[str, Any] = {}
        self._last: dict[str, float] = {}
        self._pages: dict[tuple[str, str], Page] = {}
        self._browser: _Drawing | None = None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.http.close()
        if self._browser:
            self._browser.close()

    def _before_request(self, request: httpx.Request) -> None:
        """Called for every request, redirects included."""
        home = request.extensions["site"]
        address = self._on_site(str(request.url), home)
        if not request.extensions.get("rules"):
            self._obey(address)

    def _on_site(self, url: str, home: str) -> str:
        address = plain_address(url)
        if (where := site(address)) != home:
            raise ResourceError(f"{home} sends visitors to another site, {where}.")
        return address

    def _obey(self, url: str) -> None:
        host = urlsplit(url).netloc
        if host not in self._rules:
            about = {"site": site(url), "rules": True}
            self._rules[host] = robots(self.http, url, extensions=about)[0]
        if not self._rules[host].can_fetch(CRAWLER, url):
            raise Blocked(f"{host} asks programs not to read {url} (robots.txt).")

    def _polite(self, url: str) -> None:
        if time.monotonic() > self._until:
            raise ResourceError(
                f"This took more than {RUN // 60} minutes, so it stopped here. Ask for the rest "
                "of the pages separately."
            )
        self._obey(url)
        host = urlsplit(url).netloc
        pause = max(PAUSE, min(self._rules[host].crawl_delay(CRAWLER) or 0, 10))
        time.sleep(max(0, self._last.get(host, 0) + pause - time.monotonic()))
        self._last[host] = time.monotonic()

    def page(self, url: str, way: str = "page", data: tuple[str, ...] = (), like: str = "") -> Page:
        """`way` is how to get it: "page", "browser" or "data" (only the addresses in `data`).

        `like` is the page the tool was taught on, which `data` needs to tell a page of another kind.
        """
        url = urldefrag(url)[0] if way == "page" else url
        if (url, way) not in self._pages:
            address = plain_address(url)
            if way == "data":
                page = self._from_data(address, data, like)
            else:
                self._polite(address)
                page = self._drawn(address) if way == "browser" else self._sent(address)
            self._pages[url, way] = page
            self._let_go()
        return self._pages[url, way]

    def _let_go(self) -> None:
        """Forget the oldest pages once together they get too big to hold."""
        sizes = {key: len(page.els) for key, page in self._pages.items()}
        while sum(sizes.values()) > MOST_KEPT and len(sizes) > 1:
            oldest = next(iter(sizes))
            del sizes[oldest], self._pages[oldest]

    def _sent(self, url: str) -> Page:
        about = {"site": site(url)}
        response = fetch_page(self.http, url, seconds=SENDING, extensions=about)
        declared = response.headers.get("content-type", "text/html")
        kind = declared.split(";")[0].strip().lower()
        if kind.endswith("json"):
            return Page(EMPTY, str(response.url), {"itself": _data(response)})
        if "html" not in kind and not kind.startswith("text/"):
            raise ResourceError(f"{url} is a {kind} file, not a page.")
        text = response.text if "charset" in declared else response.content
        return Page(text, str(response.url))

    def _drawn(self, url: str) -> Page:
        home = site(url)

        def before(address: str) -> None:
            parts = urlsplit(self._on_site(address, home))
            self._obey(parts.geturl())
            try:
                self._reach.way(parts.scheme, parts.hostname or "")
            except httpx.ConnectError as e:
                raise ResourceError(f"Could not load {address}: {e}") from None

        if not self._browser:
            self._browser = _Drawing(self._reach)
        try:
            return self._browser.draw(url, before)
        except _Stuck:
            self._browser.close()
            self._browser = None
            raise ResourceError(f"{url} kept the browser busy for over {DRAWING} s.") from None

    def _from_data(self, url: str, patterns: tuple[str, ...], like: str) -> Page:
        found = {}
        if like:
            in_step(patterns, url, like)
        for pattern in patterns:
            address = self._on_site(fill(pattern, url), site(url))
            self._polite(address)
            about = {"site": site(url)}
            try:
                answer = fetch(self.http, address, MOST_JSON, seconds=SENDING, extensions=about)
            except httpx.HTTPStatusError as e:
                raise ResourceError(f"{address} answered HTTP {e.response.status_code}") from None
            except httpx.HTTPError as e:
                raise ResourceError(f"Could not read {address}: {type(e).__name__}") from None
            found[pattern] = _data(answer)
        return Page(EMPTY, url, found)


class _Stuck(Exception):
    """The browser had to be stopped from outside."""


class _Drawing:
    """A browser whose every connection goes through our own door."""

    def __init__(self, reach: Reach) -> None:
        self._opened = new_page()
        first = self._opened.__enter__()
        self._door = Door(reach)
        self._context = first.context.browser.new_context(
            proxy={"server": self._door.address, "bypass": "<-loopback>"},
            service_workers="block",
            viewport=first.viewport_size,
            locale="en-US",
        )
        # Video calls are the one thing a page can connect without asking a proxy.
        self._context.add_init_script(
            "delete window.RTCPeerConnection; delete window.webkitRTCPeerConnection;"
        )
        running = first.context.browser.new_browser_cdp_session().send("SystemInfo.getProcessInfo")
        self._pid = next(p["id"] for p in running["processInfo"] if p["type"] == "browser")

    def close(self) -> None:
        self._door.shut()
        with suppress(playwright.Error):  # It may have been stopped already.
            self._opened.__exit__(None, None, None)

    def _tab(self, before: Callable[[str], None], refused: list[ResourceError]) -> Any:
        """A new tab that shows `before` where it is about to go, and stays if that refuses.

        Playwright only tells of redirects once they have been followed, so this asks the browser.
        """
        tab = self._context.new_page()
        line = self._context.new_cdp_session(tab)
        main = line.send("Page.getFrameTree")["frameTree"]["frame"]["id"]

        def on_visit(asked: dict[str, Any]) -> None:
            order, about = "Fetch.continueRequest", {"requestId": asked["requestId"]}
            try:
                if asked["frameId"] == main:
                    before(asked["request"]["url"])
            except ResourceError as e:
                refused.append(e)
                order, about = "Fetch.failRequest", about | {"errorReason": "BlockedByClient"}
            with suppress(playwright.Error):  # The page may have moved on by now.
                line.send(order, about)

        line.on("Fetch.requestPaused", on_visit)
        line.send("Fetch.enable", {"patterns": [{"resourceType": "Document"}]})
        return tab

    def draw(self, url: str, before: Callable[[str], None]) -> Page:
        """The page once it has settled, with the data it fetched from its own site."""
        arrived: dict[str, Any] = {}
        refused: list[ResourceError] = []
        stuck = threading.Event()

        def stop() -> None:
            stuck.set()
            os.kill(self._pid, signal.SIGTERM)

        # A page can keep its own clock from ticking, so the time is kept out here.
        alarm = threading.Timer(DRAWING, stop)
        alarm.daemon = True
        alarm.start()
        try:
            tab = self._tab(before, refused)
            tab.on("response", lambda response: _keep(response, url, arrived))
            visit(tab, url, scroll=True)
            html, address = tab.content(), tab.url
        except (ResourceError, playwright.Error) as e:
            if stuck.is_set():
                raise _Stuck from None
            if refused:
                raise refused[0] from None
            if isinstance(e, ResourceError):
                raise
            raise ResourceError(f"Could not read {url}: {e.message.splitlines()[0]}") from None
        finally:
            with suppress(playwright.Error):  # Windows the page opened go too.
                for window in self._context.pages:
                    window.close()
            alarm.cancel()
        if site(address) != site(url):
            raise refused[0] if refused else ResourceError(f"{url} leads away from its site.")
        if len(html) > MOST_PAGE:
            raise ResourceError(f"{url} is larger than {MOST_PAGE // 1_000_000} MB once drawn.")
        return Page(html, address, arrived)


def _keep(response: Any, url: str, arrived: dict[str, Any]) -> None:
    """Remember the data a page fetches from its own site, by an address that fits other pages."""
    ours = site(response.url) == site(url) and not secret_in(response.url)
    json = "json" in response.headers.get("content-type", "")
    if not (ours and json) or response.request.method != "GET" or len(arrived) >= MOST_ANSWERS:
        return
    with suppress(playwright.Error):  # A response the page has already thrown away.
        body = response.body()
        if len(body) <= MOST_JSON and (data := read_json(body)) is not None:
            arrived[template(response.url, url)] = data
