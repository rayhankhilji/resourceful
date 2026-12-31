"""Shared HTTP and file helpers."""

import os
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from ..registry import Blocked, ResourceError, network_policy

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"
)


def client(timeout: float = 20, **kwargs) -> httpx.Client:
    headers = {"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"}
    headers.update(kwargs.pop("headers", {}))
    return httpx.Client(follow_redirects=True, timeout=timeout, headers=headers, **kwargs)


def web_url(url: str) -> str:
    """Accept 'example.com' as well as full URLs; refuse anything that isn't http(s)."""
    url = url.strip()
    if "://" not in url:
        url = f"https://{url}"
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ResourceError(f"Not a web address: {url!r}")
    return url


REFUSALS = (401, 403, 429)
TEMPORARY = (500, 502, 503, 504)


def fetch(
    http: httpx.Client, url: str, max_bytes: int, attempts: int = 3, **kwargs
) -> httpx.Response:
    """GET that retries passing faults and gives up once the body passes max_bytes.

    A refusal is an answer, not a fault, so it is never retried.
    """
    for attempt in range(1, attempts + 1):
        try:
            return _fetch_once(http, url, max_bytes, **kwargs)
        except httpx.HTTPStatusError as e:
            if e.response.status_code not in TEMPORARY or attempt == attempts:
                raise
        except httpx.ProxyError as e:
            if re.match(r"40[37]\b", str(e)):
                raise network_policy(urlsplit(url).hostname or url) from None
            if attempt == attempts:
                raise
        except httpx.TransportError:
            if attempt == attempts:
                raise
        time.sleep(0.5 * 2**attempt)
    raise AssertionError("unreachable")


def _fetch_once(http: httpx.Client, url: str, max_bytes: int, **kwargs) -> httpx.Response:
    with http.stream("GET", url, **kwargs) as response:
        response.raise_for_status()
        body = bytearray()
        for chunk in response.iter_bytes():
            body += chunk
            if len(body) > max_bytes:
                raise ResourceError(f"{url} is larger than {max_bytes // 1_000_000} MB")
    headers = {k: v for k, v in response.headers.items() if k.lower() != "content-encoding"}
    return httpx.Response(
        response.status_code, headers=headers, content=bytes(body), request=response.request
    )


def fetch_page(http: httpx.Client, url: str, attempts: int = 3) -> httpx.Response:
    try:
        return fetch(http, url, 15_000_000, attempts)
    except httpx.HTTPStatusError as e:
        code = e.response.status_code
        if code in REFUSALS:
            raise Blocked(
                f"{url} refused the request (HTTP {code}). Retrying won't help."
            ) from None
        raise ResourceError(f"{url} answered with HTTP {code}") from None
    except httpx.HTTPError as e:
        raise ResourceError(f"Could not load {url}: {type(e).__name__} {e}".strip()) from None


def slug(text: str, limit: int = 60) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:limit].strip("-") or "untitled"


def base_folder() -> Path:
    default = "~/Downloads/resourceful"
    return Path(os.environ.get("RESOURCEFUL_DIR") or default).expanduser().resolve()


def new_folder(folder: str | None, name: str) -> Path:
    """The folder the caller asked for, or a fresh one that never overwrites earlier results."""
    if folder:
        path = Path(folder).expanduser().resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path
    base = base_folder()
    base.mkdir(parents=True, exist_ok=True)
    n = 1
    while True:
        path = base / (slug(name) if n == 1 else f"{slug(name)}-{n}")
        try:
            path.mkdir()
            return path
        except FileExistsError:
            n += 1


def discard_if_empty(folder: Path) -> None:
    """Tidy up after a failure without touching anything that was saved."""
    try:
        folder.rmdir()
    except OSError:
        pass
