"""Past copies of a page, from two public archives.

The Wayback Machine has the most, but cuts off busy networks. Common Crawl publishes its copies as
plain files, so a copy can be read straight out of the middle of one, with no search service at all.
Both are free for everyone, so this uses one connection and waits between requests.
"""

import functools
import gzip
import hashlib
import json
import lzma
import os
import time
import zlib
from bisect import bisect_right
from collections.abc import Callable, Iterator
from itertools import pairwise
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import quote, urlsplit

import httpx

from ..borrowed.catalogue import home
from ..registry import Blocked, ResourceError
from .net import client, fetch
from .robots import CRAWLER

CRAWL = "https://data.commoncrawl.org/"
CONTENTS = Path(__file__).parents[1] / "words/crawls.bin"
PAUSE = 0.7
NO_MORE = (
    "Neither archive is answering now: the Wayback Machine had nothing or refused, and Common Crawl "
    "limits how much one network may read. Try again in a few hours. What was already read is kept."
)
MARK = 1 << 16


class Copy(NamedTuple):
    when: str  # 20190617153914
    link: str  # Where a person can see it.
    read: Callable[[], bytes]


def spread(items: list, count: int) -> list:
    """`count` of them, evenly spaced, with the first and the last."""
    if len(items) <= count:
        return items
    if count < 2:
        return items[:1]
    return [items[round(i * (len(items) - 1) / (count - 1))] for i in range(count)]


class Archives:
    def __init__(self) -> None:
        self.http = client(timeout=40, headers={"User-Agent": CRAWLER})
        self._last = 0.0
        self.refused = False  # Once told no, it stops asking.

    def _wait(self, pause: float) -> None:
        time.sleep(max(0, self._last + pause - time.monotonic()))
        self._last = time.monotonic()

    def copies(self, url: str, since: str, until: str, count: int) -> tuple[list[Copy], str]:
        """Newest first, and the name of the archive they came from."""
        try:
            found = self._wayback(url, since, until, count)
            if found:
                found[0].read()  # It may list copies and then refuse to hand them over.
                return found, "Wayback Machine"
        except (httpx.HTTPError, ResourceError):
            pass
        return self._crawled(url, since, until, count), "Common Crawl"

    def _wayback(self, url: str, since: str, until: str, count: int) -> list[Copy]:
        self._wait(PAUSE)
        query = {"url": url, "output": "json", "fl": "timestamp", "filter": "statuscode:200",
                 "collapse": "timestamp:6", "from": since, "to": until}  # fmt: skip
        answer = fetch(self.http, "https://web.archive.org/cdx/search/cdx", 20_000_000, 1,
                       params=query)  # fmt: skip
        stamps = [row[0] for row in answer.json()[1:]] if answer.content.strip() else []
        return [
            Copy(s, f"https://web.archive.org/web/{s}/{url}", functools.cache(
                lambda s=s: self._get(f"https://web.archive.org/web/{s}id_/{url}", 1.5)))
            for s in spread(stamps, count)[::-1]
        ]  # fmt: skip

    def _get(self, url: str, pause: float) -> bytes:
        self._wait(pause)
        return fetch(self.http, url, 15_000_000, 1).content

    # --- Common Crawl

    def _part(self, path: str, start: int, end: int) -> bytes:
        name = hashlib.sha256(f"{path} {start} {end}".encode()).hexdigest()[:32]
        kept = home() / "archive" / name
        if kept.is_file():
            return kept.read_bytes()  # The past doesn't change, so never ask twice.
        if self.refused:
            raise Blocked(NO_MORE)
        self._wait(PAUSE)
        try:
            got = fetch(self.http, CRAWL + path, 30_000_000, 2,
                        headers={"Range": f"bytes={start}-{end - 1}"})  # fmt: skip
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                raise ResourceError("Common Crawl no longer has this copy.") from None
            self.refused = True
            raise Blocked(NO_MORE) from None
        kept.parent.mkdir(parents=True, exist_ok=True)
        new = kept.with_suffix(f".{os.getpid()}")
        new.write_bytes(got.content)
        new.replace(kept)
        return got.content

    def _crawled(self, url: str, since: str, until: str, count: int) -> list[Copy]:
        key = sort_key(url)
        crawls = [c for c in contents() if since[:4] <= c["crawl"][8:12] <= (until[:4] or "9999")]
        found = []
        for crawl in spread(crawls, count):
            try:
                rows = [r for r in self._look_up(crawl, key) if r.get("status") == "200"]
            except Blocked:
                if found:
                    break
                raise
            except (httpx.HTTPError, ValueError, zlib.error, OSError):
                continue
            rows = [
                r for r in rows if since <= r["time"] and (not until or r["time"] <= until + "~")
            ]
            if rows:
                row = rows[-1]
                link = f"https://index.commoncrawl.org/{crawl['crawl']}-index?url={quote(url)}"
                found.append(Copy(row["time"], link, functools.cache(
                    lambda row=row: self._record(row))))  # fmt: skip
        return sorted(found, reverse=True, key=lambda c: c.when)

    def _look_up(self, crawl: dict[str, Any], key: str) -> Iterator[dict[str, Any]]:
        """Every copy of one address in one crawl: one read to find the block, and one to open it."""
        mark = max(0, bisect_right(crawl["keys"], key) - 1)
        # Some marks were shortened, so start one early if the address could be just before this one.
        start = max(0, mark * MARK - 2048)
        wanted = (key + " ").encode()
        path = f"cc-index/collections/{crawl['crawl']}/indexes/"
        text = self._part(path + "cluster.idx", start, min(crawl["size"], start + MARK + 8192))
        lines = [x for x in text.split(b"\n")[1 if start else 0 : -1] if b"\t" in x]
        for line, after in pairwise([*lines, b"~"]):
            if after < wanted or (line > wanted and not line.startswith(wanted)):
                continue
            file, offset, length = line.split(b"\t")[1:4]
            block = self._part(path + file.decode(), int(offset), int(offset) + int(length))
            for row in gzip.decompress(block).split(b"\n"):
                if row.startswith(wanted):
                    stamp, about = row[len(wanted) :].split(b" ", 1)
                    yield json.loads(about) | {"time": stamp.decode()}

    def _record(self, row: dict[str, Any]) -> bytes:
        start = int(row["offset"])
        record = gzip.decompress(self._part(row["filename"], start, start + int(row["length"])))
        return record.split(b"\r\n\r\n", 2)[2]


@functools.cache
def contents() -> list[dict[str, Any]]:
    """Where each crawl keeps each part of the alphabet. Built by scripts/archive/build.py."""
    return json.loads(lzma.decompress(CONTENTS.read_bytes()))


def sort_key(url: str) -> str:
    """https://www.example.com/A?b -> com,example)/a?b, which keeps a site's pages together."""
    parts = urlsplit(url)
    host = (parts.hostname or "").removeprefix("www.")
    path = parts.path.lower().rstrip("/") or "/"
    query = "?" + "&".join(sorted(parts.query.lower().split("&"))) if parts.query else ""
    return ",".join(reversed(host.split("."))) + ")" + path + query
