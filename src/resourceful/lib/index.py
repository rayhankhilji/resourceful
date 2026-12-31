"""Search tens of millions of images with no server, no key and no limit.

The index is a pile of small static files. A search downloads the few files its words need and
does the matching here, on the user's machine, so searches cost nobody anything. `scripts/index/build.py`
makes the files:

  words/{shard}.bin   for each word, the numbers of the images described with it
  images/{block}.bin  the images themselves, similar subjects next to each other
  meta.json           how many images there are; public domain ones come first
"""

from __future__ import annotations

import itertools
import json
import os
import re
import unicodedata
import zlib
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx

from ..registry import ResourceError
from .lazy import Lazy
from .net import client, fetch

np = Lazy("numpy")

HOME = "https://index.resourceful.ink"
SHARDS = 16384
BLOCK = 320
PUBLIC_DOMAIN = "https://pd12m.s3.us-west-2.amazonaws.com/images/"

STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "been",
        "being",
        "by",
        "for",
        "from",
        "has",
        "have",
        "in",
        "into",
        "is",
        "it",
        "its",
        "of",
        "off",
        "on",
        "or",
        "our",
        "over",
        "that",
        "the",
        "their",
        "them",
        "there",
        "these",
        "they",
        "this",
        "to",
        "was",
        "we",
        "were",
        "which",
        "while",
        "who",
        "will",
        "with",
        "you",
        "your",
        "image",
        "images",
        "photo",
        "photos",
        "photograph",
        "photography",
        "picture",
        "pictures",
        "pic",
        "pics",
        "shows",
        "showing",
        "shown",
        "depicts",
        "depicting",
        "features",
        "featuring",
        "appears",
        "possibly",
        "various",
        "several",
        "stock",
        "royalty",
        "free",
        "com",
        "www",
        "http",
        "https",
        "jpg",
        "png",
    ]
)


def words(text: str) -> list[str]:
    """The searchable words of a text, with plurals and accents folded. Changing this means
    rebuilding the index."""
    if not text.isascii():
        text = unicodedata.normalize("NFKD", text)
        text = "".join(c for c in text if not unicodedata.combining(c))
    found = []
    for word in re.findall(r"[^\W_]+", text.lower()):
        if len(word) < 2 or len(word) > 24 or word in STOPWORDS:
            continue
        if len(word) > 3 and word[-1] == "s" and word[-2] not in "siu":
            if word.endswith("ies") and len(word) > 4:
                word = word[:-3] + "y"
            elif word.endswith(("ches", "shes", "xes", "sses", "zes")):
                word = word[:-2]
            else:
                word = word[:-1]
        found.append(word)
    return found


def key(word: str) -> int:
    """A stable 64-bit FNV-1a hash."""
    value = 0xCBF29CE484222325
    for byte in word.encode():
        value = (value ^ byte) * 0x100000001B3 & 0xFFFFFFFFFFFFFFFF
    return value


def pack(numbers: np.ndarray) -> bytes:
    """Sorted numbers as gaps, seven bits to a byte."""
    gaps = np.diff(numbers.astype(np.int64), prepend=0)
    size = np.ones(len(gaps), np.int64)
    for bits in (7, 14, 21, 28):
        size += gaps >= 1 << bits
    ends = np.cumsum(size)
    out = np.zeros(ends[-1] if len(ends) else 0, np.uint8)
    for i in range(5):
        rows = size > i
        more = (size[rows] > i + 1).astype(np.uint8) << 7
        out[ends[rows] - size[rows] + i] = (gaps[rows] >> (7 * i) & 127).astype(np.uint8) | more
    return out.tobytes()


def unpack(data: bytes) -> np.ndarray:
    raw = np.frombuffer(data, np.uint8)
    if not len(raw):
        return np.zeros(0, np.int64)
    last = np.flatnonzero(raw < 128)
    first = np.concatenate(([0], last[:-1] + 1))
    place = np.arange(len(raw)) - np.repeat(first, last - first + 1)
    values = (raw & 127).astype(np.int64) << (7 * place)
    return np.cumsum(np.add.reduceat(values, first))


def pack_shard(lists: dict[int, np.ndarray]) -> bytes:
    bodies = [pack(numbers) for numbers in lists.values()]
    head = np.array([len(bodies)], "<u8").tobytes() + np.array(list(lists), "<u8").tobytes()
    return zlib.compress(
        head + np.array([len(b) for b in bodies], "<u8").tobytes() + b"".join(bodies), 9
    )


def unpack_shard(data: bytes, wanted: int) -> np.ndarray:
    raw = zlib.decompress(data)
    count = int(np.frombuffer(raw, "<u8", 1)[0])
    keys = np.frombuffer(raw, "<u8", count, 8)
    sizes = np.frombuffer(raw, "<u8", count, 8 + 8 * count)
    at = np.flatnonzero(keys == np.uint64(wanted))
    if not len(at):
        return np.zeros(0, np.int64)
    start = 8 + 16 * count + int(sizes[: at[0]].sum())
    return unpack(raw[start : start + int(sizes[at[0]])])


def _get(http: httpx.Client, path: str) -> bytes | None:
    try:
        home = os.environ.get("RESOURCEFUL_INDEX", HOME).rstrip("/")
        return fetch(http, f"{home}/{path}", 30_000_000).content
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            return None
        raise


def _score(asked: list[str], line: str) -> tuple[float, dict[str, Any]]:
    url, width, height, credit, caption = line.split("\t", 4)
    said = words(caption)
    where = {word: said.index(word) for word in asked if word in said}
    found = len(where) / len(asked)
    together = sum(where.get(b, -9) - where.get(a, 99) == 1 for a, b in itertools.pairwise(asked))
    early = sum(1 / (2 + place) for place in where.values()) / len(asked)
    score = 4 * found + together / len(asked) + 1.5 * early - 0.004 * len(said)
    public = not url.startswith("http")
    return score, {
        "image": PUBLIC_DOMAIN + url if public else url,
        "title": caption,
        "page": "",
        "width": int(width),
        "height": int(height),
        "license": "public domain" if public else "unknown",
        **({"credit": credit} if credit else {}),
        "found": found,
    }


def search(query: str, count: int, public_domain: bool = False) -> list[dict[str, Any]]:
    """The best matches for a query, best first."""
    asked = list(dict.fromkeys(words(query)))[:8]
    if not asked:
        raise ResourceError(f"{query!r} has no words to search for.")
    with client() as http, ThreadPoolExecutor(16) as pool:
        shards = pool.map(lambda w: _get(http, f"words/{key(w) % SHARDS}.bin"), asked)
        lists = [
            unpack_shard(shard, key(word)) if shard else np.zeros(0, np.int64)
            for word, shard in zip(asked, shards, strict=True)
        ]
        # Words nobody uses, such as a typo, shouldn't sink the rest of the query.
        weights = [1 / np.log2(4 + len(numbers)) if len(numbers) else 0 for numbers in lists]
        if not any(weights):
            return []
        images, at = np.unique(np.concatenate(lists), return_inverse=True)
        score = np.bincount(at, np.repeat(weights, [len(n) for n in lists]))
        public = json.loads(_get(http, "meta.json") or b"{}").get("public_domain", 0)
        if public_domain:
            images, score = images[images < public], score[images < public]
        if not len(images):
            return []
        # An image with every word is worth far more than any number with most of them.
        full = score >= score.max() * 0.999
        worth = np.where(full, 1000.0, 0.0)
        if full.sum() < count and len(asked) > 1:
            worth[np.argsort(-score, kind="stable")[: full.sum() + count * 3]] += 1
        # Blocks hold similar subjects, so the ones with most matches are most on topic.
        blocks = []
        for half in (images < public, images >= public):
            total = np.bincount(images[half] // BLOCK, worth[half]) if half.any() else np.zeros(1)
            best = np.argsort(-total, kind="stable")[: max(8, count // 5)]
            blocks += best[total[best] > 0].tolist()
        lines = []
        for block in pool.map(lambda b: _get(http, f"images/{b}.bin"), blocks):
            lines += zlib.decompress(block).decode().split("\n") if block else []
    results = sorted((_score(asked, line) for line in lines if line), key=lambda r: -r[0])
    best = results[0][1]["found"] if results else 0
    good = [r for _, r in results if r["found"] >= best - 0.01]
    if len(good) < count and len(asked) > 2:
        # Too few have everything, so let in those missing one word.
        good += [r for _, r in results if best - 1.01 / len(asked) <= r["found"] < best - 0.01]
    if public_domain:
        good = [r for r in good if r["license"] == "public domain"]
    return [{k: v for k, v in r.items() if k != "found"} for r in good[:count]]
