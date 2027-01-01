"""Shared HTTP and file helpers, and the locks that keep learned tools off private networks."""

import contextlib
import ipaddress
import os
import queue
import random
import re
import selectors
import socket
import socketserver
import ssl
import tempfile
import threading
import time
import zlib
from base64 import b64encode
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit
from urllib.request import getproxies, proxy_bypass

import httpx

from ..registry import Blocked, ResourceError, network_policy

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"
)


def client(timeout: float = 20, **kwargs) -> httpx.Client:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip",  # The one kind that _unpacked can stop half way.
    }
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
MOST_PAGE = 15_000_000  # bytes


def in_time(seconds: float, work: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """What `work` returns, or TimeoutError. For steps that can wait for ever, a byte at a time."""
    done: queue.SimpleQueue = queue.SimpleQueue()

    def run() -> None:
        try:
            done.put((work(*args, **kwargs), None))
        except BaseException as e:  # noqa: BLE001 - it is raised again below
            done.put((None, e))

    threading.Thread(target=run, daemon=True).start()
    try:
        result, error = done.get(timeout=seconds)
    except queue.Empty:
        raise TimeoutError from None
    if error:
        raise error
    return result


def fetch(
    http: httpx.Client,
    url: str,
    max_bytes: int,
    attempts: int = 3,
    seconds: float = 300,
    **kwargs,
) -> httpx.Response:
    """GET that retries passing faults and gives up once the body passes max_bytes or `seconds`.

    A refusal is an answer, not a fault, so it is never retried.
    """
    for attempt in range(1, attempts + 1):
        try:
            return in_time(seconds, _fetch_once, http, url, max_bytes, seconds, **kwargs)
        except TimeoutError:
            raise ResourceError(f"{url} was still not complete after {seconds:.0f} s") from None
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


def _fetch_once(
    http: httpx.Client, url: str, max_bytes: int, seconds: float, **kwargs
) -> httpx.Response:
    until = time.monotonic() + seconds
    with http.stream("GET", url, **kwargs) as response:
        response.raise_for_status()
        body = _unpacked(response, url, max_bytes, until)
    # Passed on as raw bytes, because a header may hold characters that can't be encoded again.
    gone = (b"content-encoding", b"content-length")
    headers = [(k, v) for k, v in response.headers.raw if k.lower() not in gone]
    return httpx.Response(
        response.status_code, headers=headers, content=body, request=response.request
    )


def _unpacked(response: httpx.Response, url: str, max_bytes: int, until: float) -> bytes:
    """The body, never holding more than max_bytes: a few kilobytes can unpack to gigabytes.

    The site chose its headers and where `url` led to, so no error repeats those.
    """
    packing = response.headers.get("content-encoding", "identity").strip().lower()
    if packing not in ("identity", "", "gzip", "x-gzip", "deflate"):
        known = f": {packing}" if packing in ("br", "zstd", "compress") else ""
        raise ResourceError(f"{url} packs its answer in a way this can't read{known}")
    unpack = zlib.decompressobj(47) if packing not in ("identity", "") else None
    body = bytearray()
    for chunk in response.stream:  # As sent, not unpacked yet.
        try:
            # One byte more than allowed is enough to know that it is too much.
            body += unpack.decompress(chunk, max_bytes + 1 - len(body)) if unpack else chunk
        except zlib.error as e:
            raise httpx.DecodingError(str(e), request=response.request) from None
        if len(body) > max_bytes:
            raise ResourceError(f"{url} is larger than {max_bytes // 1_000_000} MB")
        if time.monotonic() > until:
            raise TimeoutError
    return bytes(body)


def fetch_page(http: httpx.Client, url: str, attempts: int = 3, **kwargs) -> httpx.Response:
    try:
        return fetch(http, url, MOST_PAGE, attempts, **kwargs)
    except httpx.HTTPStatusError as e:
        code = e.response.status_code
        if code in REFUSALS:
            raise Blocked(
                f"{url} refused the request (HTTP {code}). Retrying won't help."
            ) from None
        raise ResourceError(f"{url} answered with HTTP {code}") from None
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        # Until there is a connection the words are this machine's own, and then they may be the site's.
        why = f"{type(e).__name__} {e}" if isinstance(e, httpx.ConnectError) else type(e).__name__
        raise ResourceError(f"Could not load {url}: {why}".strip()) from None


def _replace(new: str, file: Path) -> None:
    """Windows refuses for a moment while another program has the old file open."""
    for wait in (0.01, 0.03, 0.1, 0.3, 1):
        try:
            return os.replace(new, file)
        except PermissionError:
            if os.name != "nt":
                raise
            time.sleep(wait * (1 + random.random()))
    os.replace(new, file)


def write(file: Path, data: bytes, over: bool = True) -> None:
    """All of it or nothing, for the user's eyes only, and never through a link left in its place.

    Runs at the same moment don't get in each other's way, and `over` says whether the last one wins.
    """
    file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle, new = tempfile.mkstemp(dir=file.parent, prefix=".new-")
    try:
        with open(handle, "wb") as out:
            out.write(data)
        if not over:
            try:
                return os.link(new, file)
            except FileExistsError:
                return None
            except OSError:
                pass  # Some disks have no links, and then the last one wins after all.
        _replace(new, file)
    finally:
        Path(new).unlink(missing_ok=True)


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


# --- For addresses a stranger may have chosen, which must never lead into a private network.

LOCAL_TOO = False  # Only the tests turn this on, because their website is on this machine.

# A name whose last part has no letter in front may be a number in disguise, such as 0x7f.1.
HOST = re.compile(r"(?:[a-z0-9_-]{1,63}\.)*[a-z][a-z0-9-]{0,62}")
ODD = re.compile(r"[\x00-\x1f\x7f-\xa0\\\u2028\u2029\ud800-\udfff]")
INSIDE = {"localhost", "local", "internal", "intranet", "lan", "home", "corp", "private", "arpa"}
CARRIED_V4 = ipaddress.ip_network("64:ff9b::/96")  # An IPv4 address, on a network without IPv4.
STAND_IN = ipaddress.ip_network(
    "198.18.0.0/15"
)  # Some VPN programs answer every lookup with these.
AZURE = ipaddress.ip_address("168.63.129.16")  # Looks public, but is every Azure machine's host.


def plain_address(url: str) -> str:
    """The address in the one spelling that every program reads alike, or a refusal.

    Browsers and Python disagree about backslashes, `name@host` and hosts such as 0x7f.1, and that
    is how an address can pass a check for one site and then visit another.
    """
    if ODD.search(url):
        raise ResourceError(f"{url[:80]!a} has characters that don't belong in an address.")
    try:
        parts = httpx.URL(url)
        host = parts.raw_host.decode("ascii").rstrip(".")
        parts = parts.copy_with(host=host)
    except (httpx.InvalidURL, ValueError):
        raise ResourceError(f"Not a web address: {url[:80]!r}") from None
    if parts.scheme not in ("http", "https") or not host:
        raise ResourceError(f"Not a web address: {url[:80]!r}")
    if parts.userinfo:
        raise ResourceError(
            f"The address for {host} has a name or password in it. Leave that part out."
        )
    _refuse_inside(host)
    return str(parts)


def _refuse_inside(host: str) -> None:
    """Judge a host by its spelling alone, before looking it up."""
    try:
        public = is_public(host)
    except ValueError:
        if not HOST.fullmatch(host):
            raise ResourceError(f"{host[:80]!r} isn't the name of a website.") from None
        public = "." in host and host.rpartition(".")[2] not in INSIDE
    if not public and not LOCAL_TOO:
        raise _inside()


def _inside() -> ResourceError:
    return ResourceError(
        "That address is on this machine or a private network. Learned tools only read public "
        "websites."
    )


def is_public(address: str) -> bool:
    """Is this numeric address on the open internet? ValueError if it isn't numeric."""
    ip = ipaddress.ip_address(address)
    if ip.version == 6:
        inner = ip.ipv4_mapped or ip.sixtofour or (ip.teredo or (None, None))[1]
        if ip in CARRIED_V4:
            inner = ipaddress.ip_address(int(ip) & 0xFFFFFFFF)
        if inner:
            return is_public(str(inner))
    if ip in STAND_IN:
        return True
    return ip.is_global and not (
        ip.is_multicast or ip.is_reserved or ip == AZURE or getattr(ip, "is_site_local", False)
    )


class Reach:
    """Where each name leads. Looked up once and then kept, so the answer can't change later.

    Behind a proxy the proxy looks names up, and this machine often can't. So there a failed lookup
    is no reason to refuse, but a name that is known to lead inside still is.
    """

    def __init__(self) -> None:
        self._known: dict[str, list[str]] = {}

    def way(self, scheme: str, host: str) -> tuple[str | None, list[str]]:
        """The proxy to go through, if there is one, and the checked addresses of the host."""
        _refuse_inside(host)
        proxy = getproxies().get(scheme) or getproxies().get("all")
        if proxy and proxy_bypass(host):
            proxy = None
        places = self._known.get(host)
        if places is None:
            places = self._look_up(host, 3 if proxy else 15)
            if not places and not proxy:
                raise httpx.ConnectError(f"no address found for {host}")
            self._known[host] = places
        if not LOCAL_TOO and not all(map(is_public, places)):
            raise _inside()
        return (proxy if not proxy or "://" in proxy else f"http://{proxy}"), places

    def _look_up(self, host: str, seconds: float) -> list[str]:
        try:
            found = in_time(seconds, socket.getaddrinfo, host, None, type=socket.SOCK_STREAM)
        except (OSError, UnicodeError):  # TimeoutError is an OSError.
            return []
        return list(dict.fromkeys(str(where[0]) for *_, where in found))


class PublicOnly(httpx.BaseTransport):
    """Connects to the very address that was checked. The site still sees its own name."""

    def __init__(self, reach: Reach) -> None:
        self._reach = reach
        self._tls = httpx.create_ssl_context()
        self._lines: dict[str, httpx.HTTPTransport] = {}

    def _line(self, name: str, proxy: str | None = None) -> httpx.HTTPTransport:
        """One for each host, so a connection to one name is never used for another."""
        if name not in self._lines:
            self._lines[name] = httpx.HTTPTransport(verify=self._tls, proxy=proxy)
        return self._lines[name]

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.raw_host.decode("ascii")
        proxy, places = self._reach.way(request.url.scheme, host)
        if proxy:
            return self._line(proxy, proxy).handle_request(request)
        for place in places:
            there = httpx.Request(
                request.method,
                request.url.copy_with(host=place),
                headers=request.headers,
                stream=request.stream,
                extensions=request.extensions | {"sni_hostname": host},
            )
            try:
                return self._line(host).handle_request(there)
            except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                failed = e
        raise failed

    def close(self) -> None:
        for line in self._lines.values():
            line.close()


class Door(socketserver.ThreadingTCPServer):
    """A proxy on this machine for a browser, which would otherwise look up names by itself.

    All that a page asks for comes through here, however it asks: redirects, frames, workers.
    """

    daemon_threads = True
    block_on_close = False
    request_queue_size = 64

    def __init__(self, reach: Reach) -> None:
        super().__init__(("127.0.0.1", 0), _Passage)
        self.reach = reach
        self.address = f"http://127.0.0.1:{self.server_address[1]}"
        threading.Thread(target=self.serve_forever, args=(0.05,), daemon=True).start()

    def handle_error(self, request: Any, client_address: Any) -> None:
        """A page that hung up is no news. The browser notices anything that matters."""

    def shut(self) -> None:
        self.shutdown()
        self.server_close()


class _Passage(socketserver.BaseRequestHandler):
    """One connection from the browser to one host."""

    server: Door

    def handle(self) -> None:
        self.request.settimeout(30)
        head, rest = self._head()
        method, target, _ = head[0].split(" ", 2)
        tunnel = method == "CONNECT"
        try:
            parts = urlsplit(plain_address(f"https://{target}" if tunnel else target))
            host, scheme = parts.hostname or "", parts.scheme
            port = parts.port or (443 if scheme == "https" else 80)
            proxy, places = self.server.reach.way(scheme, host)
        except ResourceError:
            self.request.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            return
        with self._connect(proxy, places, port) as there:
            if tunnel and not proxy:
                self.request.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
            else:
                there.sendall(self._onward(head, proxy, parts, port) + rest)
            self._carry(there)

    def _head(self) -> tuple[list[str], bytes]:
        got = b""
        while b"\r\n\r\n" not in got:
            more = self.request.recv(65536)
            if not more or len(got) > 200_000:
                raise ConnectionError
            got += more
        head, _, rest = got.partition(b"\r\n\r\n")
        return head.decode("latin-1").split("\r\n"), rest

    def _connect(self, proxy: str | None, places: list[str], port: int) -> socket.socket:
        if proxy:
            parts = urlsplit(proxy)
            there = socket.create_connection((parts.hostname, parts.port or 80), 20)
            if parts.scheme == "https":
                return ssl.create_default_context().wrap_socket(
                    there, server_hostname=parts.hostname
                )
            return there
        for place in places:
            with contextlib.suppress(OSError):
                return socket.create_connection((place, port), 20)
        raise ConnectionError

    def _onward(self, head: list[str], proxy: str | None, parts: Any, port: int) -> bytes:
        """The browser's request as the next machine should see it."""
        method, target, version = head[0].split(" ", 2)
        own = ("proxy-", "connection:")
        lines = [line for line in head[1:] if not line.lower().startswith(own)]
        if method == "CONNECT":
            host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
            target = f"{host}:{port}"
        else:
            lines.append("Connection: close")
            if not proxy:
                target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        if proxy and (login := urlsplit(proxy)).username:
            pair = f"{unquote(login.username)}:{unquote(login.password or '')}"
            lines.append(f"Proxy-Authorization: Basic {b64encode(pair.encode()).decode()}")
        return "\r\n".join([f"{method} {target} {version}", *lines, "", ""]).encode("latin-1")

    def _carry(self, there: socket.socket) -> None:
        """Pass everything on, both ways, until one side hangs up or goes quiet."""
        there.settimeout(60)
        other = {self.request: there, there: self.request}
        with selectors.DefaultSelector() as watch:
            for end in other:
                watch.register(end, selectors.EVENT_READ)
            while ready := watch.select(60):
                for key, _ in ready:
                    data = key.fileobj.recv(65536)
                    if not data:
                        return
                    other[key.fileobj].sendall(data)
