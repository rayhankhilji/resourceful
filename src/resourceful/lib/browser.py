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


class NoBrowser(ResourceError):
    """There is no browser here and none could be installed."""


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


def _launch(driver: Playwright) -> Browser:
    proxy = _proxy()
    for options in _installed():
        try:
            return driver.chromium.launch(**options, **proxy)
        except playwright.Error:
            continue
    if not os.environ.get("RESOURCEFUL_BROWSER"):
        install()
        try:
            return driver.chromium.launch(**proxy)
        except playwright.Error:
            pass
    raise NoBrowser(
        "This needs a browser and none would start. Install Chrome, or set RESOURCEFUL_BROWSER to "
        "the path of a Chromium-based browser. On Linux, missing system libraries can also cause "
        "this: `npx playwright install-deps chromium` adds them."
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
        raise ResourceError(f"Could not load {url}: {e.message.splitlines()[0]}") from None
    status = response.status if response else 200
    settle(page)
    if status in REFUSALS or CHALLENGE.match(page.title()):
        raise Blocked(f"{url} refused the browser (HTTP {status}). Retrying won't help.")
    if status >= 400:
        raise ResourceError(f"{url} answered with HTTP {status}")
    if scroll:
        page.evaluate(
            """async () => {
                for (let i = 0; i < 25 && scrollY + innerHeight < document.body.scrollHeight; i++) {
                    scrollBy(0, innerHeight);
                    await new Promise(done => setTimeout(done, 120));
                }
                scrollTo(0, 0);
            }"""
        )
        settle(page)


def settle(page: Page) -> None:
    """Wait for the network to go quiet, but not forever: some pages never stop talking."""
    try:
        page.wait_for_load_state("networkidle", timeout=5_000)
    except playwright.TimeoutError:
        pass
