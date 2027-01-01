"""Gets pages for a recipe: as sent, drawn in a browser, or straight from the data behind them.

A recipe may come from a stranger, and a site may send visitors anywhere. So every address is
checked before it is asked for, whoever chose it: it has to be public, on the site the recipe is
for, and allowed by robots.txt.
"""

import functools
import gzip
import mimetypes
import os
import re
import signal
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from itertools import pairwise
from pathlib import Path
from types import TracebackType
from typing import Any, Self
from urllib.parse import parse_qsl, quote, quote_plus, unquote, urldefrag, urlsplit

import httpx

from ..lib.browser import new_page, playwright, reason, visit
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
MOST_KEPT = 300_000  # elements, over all the pages held at once: about 200 MB
ELEMENT = 250  # bytes of text or data that take up as much memory as one element
MOST_DRAWN = 200_000_000  # bytes, unpacked, of everything one page in a browser asks for
EMPTY = "<html><body></body></html>"

ENDINGS = Path(__file__).parents[1] / "lib/suffixes.txt.gz"  # See scripts/suffixes.py.
# Shared hosts that aren't in that list. Every name there is a site of its own too.
_SHARED = (
    ".000webhostapp.com .amazonaws.com .atlassian.net .awsapprunner.com .azure.com "
    ".azureedge.net .b-cdn.net .backblazeb2.com .bigcartel.com .codesandbox.io .company.site "
    ".digitaloceanspaces.com .ecwid.com .fastly.net .firebaseio.com .ghost.io .github.dev "
    ".gitpod.io .glitch.me .googleusercontent.com .gradio.live .hashnode.dev .jimdosite.com "
    ".kinsta.cloud .koyeb.app .lhr.life .loca.lt .modal.run .mybigcommerce.com "
    ".mystrikingly.com .neocities.org .nip.io .oraclecloud.com .railway.app .run.app "
    ".serveo.net .shopifypreview.com .sourceforge.io .sslip.io .stackblitz.io .strikingly.com "
    ".substack.com .tiiny.site .tumblr.com .webcontainer.io .weebly.com .windows.net "
    ".wordpress.com .wpengine.com .zendesk.com"
)
SHARED = tuple(_SHARED.split())

NEVER = {"password", "passwd", "pwd", "pass", "passphrase", "secret", "token", "apikey", "jwt",
         "credential", "credentials", "otp", "signature", "hmac", "csrf", "xsrf"}  # fmt: skip
SESSION = {"session", "sess", "sid", "auth", "sig", "ticket"}  # Or the 118th session of a congress.
# What comes after one of these, in a path or as a name, lets in whoever has it.
LINKS = {"reset", "invite", "invitation", "share", "shared", "s", "token", "magic", "login", "signin",
         "sso", "auth", "verify", "confirm", "activate", "unsubscribe"}  # fmt: skip
LONG = 12  # characters, before a key or a session is taken for a secret
PASS = re.compile(
    r"eyJ[\w-]{5,}\.[\w-]{5,}\.[\w-]*"
)  # What many sites give a visitor who signs in.
EMAIL = re.compile(r"[\w.+-]+@(?:[\w-]+\.)*[a-z][\w-]*\.[a-z]{2,}", re.IGNORECASE)


@functools.cache
def _endings() -> frozenset[str]:
    return frozenset(gzip.decompress(ENDINGS.read_bytes()).decode().splitlines())


def _owner(host: str) -> str:
    """The part of a host that someone had to register: one word more than a public ending."""
    words, endings = host.split("."), _endings()
    for k in range(len(words) if "." in host else 0):
        here, above = ".".join(words[k:]), ".".join(words[k + 1 :])
        if f"!{here}" in endings:
            return here
        if here in endings or f"*.{above}" in endings:
            return ".".join(words[max(0, k - 1) :])
    return ".".join(words[-2:])


def site(url: str) -> str:
    """Who an address belongs to: shop.example.co.uk -> example.co.uk. Empty if it isn't one."""
    try:
        parts = urlsplit(plain_address(url))
    except ResourceError:
        return ""
    host = parts.hostname or ""
    if not host.rpartition(".")[2].isdigit() and ":" not in host and not host.endswith(SHARED):
        host = _owner(host)
    # Another port is another server, and may be someone else's.
    return f"{host}:{parts.port}" if parts.port else host


def _random(value: str) -> bool:
    """Zx9Qw7pLmN4t7Rb2, unlike top-10-laptops-of-2024."""
    mixed = any(len(x) >= 8 and re.search(r"\d", x) and re.search(r"[A-Za-z]", x)
                for x in re.split(r"[-_]", value))  # fmt: skip
    return mixed and bool(re.fullmatch(r"[\w-]{16,}", value))


def secret_in(url: str) -> str | None:
    """What looks like a password, a session, a key or a person. Those aren't for files."""
    parts = urlsplit(url)
    if "@" in parts.netloc:
        return "password"
    steps = [unquote(step) for part in (parts.path, parts.fragment) for step in part.split("/")]
    named = parse_qsl(parts.query, keep_blank_values=True) + parse_qsl(parts.fragment)
    for text in (*steps, *(t for pair in named for t in pair)):
        if PASS.search(text):
            return "what signs someone in"
        if EMAIL.fullmatch(text):
            return "an email address"
    for before, step in pairwise(steps):
        if before.lower() in LINKS and _random(step):
            return f"what comes after /{before}/"
    for name, value in named + re.findall(r";([\w.-]+)=([^;/]+)", parts.path):
        words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name).lower()
        words = set(re.split(r"[^a-z]+", words))
        whole = re.sub(r"[^a-z]", "", name.lower())
        mixed = len(value) >= LONG and re.search(r"\d", value) and re.search(r"[A-Za-z]", value)
        if value.startswith("{"):  # A place to fill in, not a value.
            continue
        if words & NEVER or whole.endswith(("token", "password", "secret", "apikey")):
            return name
        if (words & SESSION or "sess" in whole) and len(value) >= LONG:
            return name
        if (whole.endswith("key") or "code" in words) and mixed or words & LINKS and _random(value):
            return name
    return None


def refuse_secrets(*urls: str) -> None:
    for secret in filter(None, map(secret_in, urls)):
        raise ResourceError(
            f"The address has a private part, {secret}. A learned tool remembers its addresses "
            "and may be shared, so learn from the same page without that part."
        )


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
        asked = repr(now.get(differ[0], "")) if differ else here
        part = f" in {asked}" if asked != "''" else ""
        raise ResourceError(
            f"{page_url} differs from the page this tool was taught on{part}, and the tool doesn't "
            "know what that changes. Use learn_site on that page."
        )


def _data(answer: httpx.Response) -> Any:
    data = read_json(answer.content)
    if data is None:
        raise ResourceError("The site didn't answer with data this can read.")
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
        """Where the site sends a visitor is its own choice of words, so the address isn't told."""
        with suppress(ResourceError):
            if site(address := plain_address(url)) == home:
                return address
        raise ResourceError(f"{home} sends visitors to another site.")

    def _obey(self, url: str) -> None:
        host = urlsplit(url).netloc
        if host not in self._rules:
            about = {"site": site(url), "rules": True}
            self._rules[host] = robots(self.http, url, extensions=about)[0]
        if not self._rules[host].can_fetch(CRAWLER, url):
            raise Blocked(f"{site(url)} asks programs not to read that page (robots.txt).")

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
        sizes = {key: heft(page) for key, page in self._pages.items()}
        while sum(sizes.values()) > MOST_KEPT and len(sizes) > 1:
            oldest = next(iter(sizes))
            del sizes[oldest], self._pages[oldest]

    def _sent(self, url: str) -> Page:
        about = {"site": site(url)}
        response = fetch_page(self.http, url, seconds=SENDING, extensions=about)
        size = len(response.content)
        declared = response.headers.get("content-type", "text/html")
        kind = declared.split(";")[0].strip().lower()
        if kind.endswith("json"):
            return _sized(size, EMPTY, str(response.url), {"itself": _data(response)})
        if "html" not in kind and not kind.startswith("text/"):
            known = mimetypes.guess_extension(kind) or "different kind of"
            raise ResourceError(f"{url} is a {known} file, not a page.")
        text = response.text if "charset" in declared else response.content
        return _sized(size, text, str(response.url))

    def _drawn(self, url: str) -> Page:
        home = site(url)

        def before(address: str) -> None:
            parts = urlsplit(self._on_site(address, home))
            self._obey(parts.geturl())
            try:
                self._reach.way(parts.scheme, parts.hostname or "")
            except httpx.ConnectError:
                raise ResourceError(f"Could not find the server of {home}.") from None

        if not self._browser:
            self._browser = _Drawing(self._reach)
        try:
            return self._browser.draw(url, before)
        except _Stuck as e:
            self._browser.close()
            self._browser = None
            raise ResourceError(f"{url} {e}.") from None

    def _from_data(self, url: str, patterns: tuple[str, ...], like: str) -> Page:
        found, size = {}, 0
        if like:
            in_step(patterns, url, like)
        data = f"The data behind {url}"
        for pattern in patterns:
            address = self._on_site(fill(pattern, url), site(url))
            self._polite(address)
            about = {"site": site(url)}
            try:
                answer = fetch(self.http, address, MOST_JSON, seconds=SENDING, extensions=about)
            except httpx.HTTPStatusError as e:
                raise ResourceError(f"{data} answered HTTP {e.response.status_code}") from None
            except (httpx.HTTPError, httpx.InvalidURL) as e:
                raise ResourceError(f"Could not read {data}: {type(e).__name__}") from None
            found[pattern] = _data(answer)
            size += len(answer.content)
        return _sized(size, EMPTY, url, found)


def _sized(size: int, *args: Any) -> Page:
    page = Page(*args)
    page.size = size
    return page


def heft(page: Page) -> int:
    """How much memory a page takes, counted in elements."""
    return len(page.els) + getattr(page, "size", 0) // ELEMENT


class _Stuck(Exception):
    """The browser had to be stopped from outside, and why."""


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

    def _tab(
        self,
        before: Callable[[str], None],
        refused: list[ResourceError],
        count: Callable[..., None],
    ) -> Any:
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

        line.on("Network.dataReceived", lambda some: count(some["requestId"], some["dataLength"]))
        line.on("Network.responseReceived",
                lambda got: count(got["requestId"], 0, got["response"]["url"]))  # fmt: skip
        line.send("Network.enable", {"maxTotalBufferSize": 0, "maxResourceBufferSize": 0})
        line.on("Fetch.requestPaused", on_visit)
        line.send("Fetch.enable", {"patterns": [{"resourceType": "Document"}]})
        return tab

    def draw(self, url: str, before: Callable[[str], None]) -> Page:
        """The page once it has settled, with the data it fetched from its own site."""
        arrived: dict[str, Any] = {}
        refused: list[ResourceError] = []
        stopped: list[str] = []
        sizes: dict[str, int] = {}  # unpacked, which is known here before it fills our own memory
        names: dict[str, str] = {}

        def stop(why: str) -> None:
            stopped.append(why)
            os.kill(self._pid, signal.SIGTERM)

        def count(request: str, size: int, address: str = "") -> None:
            names[request] = address or names.get(request, "")
            sizes[names[request]] = sizes.get(names[request], 0) + size
            if sum(sizes.values()) > MOST_DRAWN and not stopped:
                stop(f"asks for more than {MOST_DRAWN // 1_000_000} MB")

        # A page can keep its own clock from ticking, so the time is kept out here.
        alarm = threading.Timer(DRAWING, stop, [f"kept the browser busy for over {DRAWING} s"])
        alarm.daemon = True
        alarm.start()
        try:
            tab = self._tab(before, refused, count)
            tab.on("response", lambda response: _keep(response, url, arrived, sizes))
            visit(tab, url, scroll=True)
            html, address = tab.content(), tab.url
        except (ResourceError, playwright.Error) as e:
            if stopped:
                raise _Stuck(stopped[0]) from None
            if refused:
                raise refused[0] from None
            if isinstance(e, ResourceError):
                raise
            raise ResourceError(f"Could not read {url}: {reason(e)}") from None
        finally:
            with suppress(playwright.Error):  # Windows the page opened go too.
                for window in self._context.pages:
                    window.close()
            alarm.cancel()
        if site(address) != site(url):
            raise refused[0] if refused else ResourceError(f"{url} leads away from its site.")
        if len(html) > MOST_PAGE:
            raise ResourceError(f"{url} is larger than {MOST_PAGE // 1_000_000} MB once drawn.")
        return _sized(
            len(html) + sum(s for s in sizes.values() if s <= MOST_JSON), html, address, arrived
        )


def _keep(response: Any, url: str, arrived: dict[str, Any], sizes: dict[str, int]) -> None:
    """Remember the data a page fetches from its own site, by an address that fits other pages."""
    ours = site(response.url) == site(url) and not secret_in(response.url)
    json = "json" in response.headers.get("content-type", "")
    if not (ours and json) or response.request.method != "GET" or len(arrived) >= MOST_ANSWERS:
        return
    with suppress(playwright.Error):  # A response the page has already thrown away.
        response.finished()
        if sizes.get(response.url, 0) > MOST_JSON:
            return
        body = response.body()
        if len(body) <= MOST_JSON and (data := read_json(body)) is not None:
            arrived[template(response.url, url)] = data
