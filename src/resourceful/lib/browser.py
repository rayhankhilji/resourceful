"""A real browser, for pages that only exist once their JavaScript has run."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlsplit

from ..registry import Blocked, ResourceError, network_policy
from .lazy import Lazy
from .net import REFUSALS

if TYPE_CHECKING:
    from playwright.sync_api import Browser, Page, Playwright

playwright = Lazy("playwright.sync_api")

CHALLENGE = re.compile(
    r"^(just a moment|attention required|access denied|verify you are human)", re.IGNORECASE
)


ABSENT = re.compile(r"executable doesn't exist|is not found at", re.IGNORECASE)


class NoBrowser(ResourceError):
    """There is no browser here that starts, and none could be installed."""


def _installed() -> Iterator[dict[str, str]]:
    """Ways to start a browser that is already on this machine, best first."""
    if path := os.environ.get("RESOURCEFUL_BROWSER"):
        yield {"executable_path": path}
        return
    yield {}  # the one Playwright manages
    for path in ("/opt/pw-browsers/chromium", *map(shutil.which, ("chromium", "chromium-browser"))):
        if path and Path(path).is_file():
            yield {"executable_path": path}
    yield {"channel": "chrome"}
    yield {"channel": "msedge"}


def program() -> str | None:
    """The browser on this computer that other people's programs can start."""
    windows = [os.environ.get(k) for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
    places = [
        os.environ.get("RESOURCEFUL_BROWSER"),
        *map(
            shutil.which, ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")
        ),
        "/opt/pw-browsers/chromium",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        *(f"{w}/Google/Chrome/Application/chrome.exe" for w in windows if w),
        *(f"{w}/Microsoft/Edge/Application/msedge.exe" for w in windows if w),
    ]
    return next((p for p in places if p and Path(p).is_file()), None)


def _proxy() -> dict[str, dict[str, str]]:
    """Chromium only reads HTTPS_PROXY by itself on Linux."""
    address = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if sys.platform.startswith("linux") or not address:
        return {}
    parts = urlsplit(address)
    direct = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
    proxy = {"server": f"{parts.scheme}://{parts.hostname}:{parts.port or 80}",
             "bypass": ",".join(filter(None, ["localhost", "127.0.0.1", direct]))}  # fmt: skip
    if parts.username:
        proxy |= {"username": unquote(parts.username), "password": unquote(parts.password or "")}
    return {"proxy": proxy}


def _start(driver: Playwright, failed: list[str], **options) -> Browser | None:
    """With its own walls around each page if they can stand here. As root on Linux they can't."""
    for walls in (True, False):
        try:
            return driver.chromium.launch(chromium_sandbox=walls, **options, **_proxy())
        except playwright.Error as e:
            if ABSENT.search(e.message):
                break
            failed.append(e.message)
    return None


def _launch(driver: Playwright) -> Browser:
    failed: list[str] = []
    for options in _installed():
        if browser := _start(driver, failed, **options):
            return browser
    managed = os.environ.get("RESOURCEFUL_BROWSER") or os.environ.get(
        "PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD"
    )
    # One that is here but won't start has a reason, and another copy would meet the same one.
    if not failed and not managed:
        install()
        if browser := _start(driver, failed):
            return browser
    if failed:
        lines = [line.strip() for line in failed[-1].splitlines() if line.strip()]
        why = next((x for x in lines if "error" in x.lower() and "launch" not in x), lines[0])
        raise NoBrowser(
            f"This needs a browser. There is one here, but it doesn't start: {why[:300]} On Linux, "
            "missing system libraries can cause this: `npx playwright install-deps chromium` adds "
            "them."
        )
    raise NoBrowser(
        "This needs a browser and there is none here. Install Chrome, or set RESOURCEFUL_BROWSER to "
        "the path of a Chromium-based browser."
    )


def install() -> None:
    command = [sys.executable, "-m", "playwright", "install", "chromium", "--only-shell"]
    # Output goes to stderr: stdout belongs to the MCP protocol.
    subprocess.run(command, stdout=sys.stderr, stdin=subprocess.DEVNULL, timeout=600, check=False)


@contextmanager
def new_page(width: int = 1280, height: int = 800, **context) -> Iterator[Page]:
    with playwright.sync_playwright() as driver:
        browser = _launch(driver)
        try:
            yield browser.new_context(
                viewport={"width": width, "height": height}, locale="en-US", **context
            ).new_page()
        finally:
            browser.close()


def reason(error: Exception) -> str:
    """The browser's own code for what went wrong. Its full message may quote the page."""
    code = re.search(r"\bERR_[A-Z_]+|\bTimeout\b", str(error))
    return code.group() if code else "the browser gave up"


def visit(page: Page, url: str, scroll: bool = False) -> None:
    """Open a URL and wait for it to settle. `scroll` wakes up lazily loaded content."""
    try:
        response = page.goto(url, wait_until="domcontentloaded", timeout=30_000)
    except playwright.TimeoutError:
        raise ResourceError(f"{url} took more than 30 seconds to load") from None
    except playwright.Error as e:
        if "Download is starting" in e.message:
            raise ResourceError(f"{url} is a file to download, not a page") from None
        if "ERR_TUNNEL_CONNECTION_FAILED" in e.message:
            raise network_policy(urlsplit(url).hostname or url) from None
        if "ERR_HTTP_RESPONSE_CODE_FAILURE" in e.message:
            raise ResourceError(f"{url} answered with an error and an empty page") from None
        raise ResourceError(f"Could not load {url}: {reason(e)}") from None
    status = response.status if response else 200
    settle(page)
    if status in REFUSALS or CHALLENGE.match(page.title()):
        raise Blocked(f"{url} refused the browser (HTTP {status}). Retrying won't help.")
    if status >= 400:
        raise ResourceError(f"{url} answered with HTTP {status}")
    if scroll:
        for _ in range(25):  # The waiting is done out here, where no page can stop the clock.
            if not page.evaluate(
                """() => {
                    const more = scrollY + innerHeight < document.body.scrollHeight;
                    if (more) scrollBy(0, innerHeight);
                    return more;
                }"""
            ):
                break
            page.wait_for_timeout(120)
        page.evaluate("() => { scrollTo(0, 0); }")
        settle(page)


def settle(page: Page) -> None:
    """Wait for the network to go quiet, but not forever: some pages never stop talking."""
    try:
        page.wait_for_load_state("networkidle", timeout=5_000)
    except playwright.TimeoutError:
        pass
