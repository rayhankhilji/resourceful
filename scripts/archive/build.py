"""Builds the table of contents that lets value_history find a page in Common Crawl in one step.

Each crawl has an index of about 150 MB, sorted by address. This reads each one once, over a single
connection, and keeps the address found at every 64 KB. Run it again to add newer crawls:

    uv run python scripts/archive/build.py
"""

import json
import lzma
import sys
import time
from collections import defaultdict
from itertools import pairwise
from pathlib import Path

import httpx

OUT = Path(__file__).parents[2] / "src/resourceful/words/crawls.bin"
DATA = "https://data.commoncrawl.org/cc-index/collections/{}/indexes/cluster.idx"
STEP = 1 << 16
PER_YEAR = 4


def contents(http: httpx.Client, crawl: str) -> dict:
    """The first whole address after each 64 KB mark. Only as much of it as tells it apart."""
    keys, at, tail = [], 0, b""
    with http.stream("GET", DATA.format(crawl)) as response:
        response.raise_for_status()
        for chunk in response.iter_raw(STEP):
            tail += chunk
            while len(tail) >= 8 * STEP:  # Some lines are longer than a step.
                start = 0 if at == 0 else tail.index(b"\n") + 1
                keys.append(tail[start : start + 400].split(b" ")[0].decode("latin-1"))
                tail, at = tail[STEP:], at + STEP
    size = at + len(tail)
    return {"crawl": crawl, "size": size, "keys": [shorten(a, b) for a, b in pairwise(["", *keys])]}


def shorten(before: str, key: str) -> str:
    """Enough of the address to sort it after the one before, which is all a contents page needs."""
    same = next(
        (i for i, (a, b) in enumerate(zip(before, key, strict=False)) if a != b), len(before)
    )
    return key[: same + 8]


def main() -> None:
    kept = json.loads(lzma.decompress(OUT.read_bytes())) if OUT.exists() else []
    http = httpx.Client(
        timeout=120, headers={"User-Agent": "Mozilla/5.0 (compatible; site-reader/0.2)"}
    )
    years = defaultdict(list)
    listed = http.get("https://index.commoncrawl.org/collinfo.json").raise_for_status().json()
    for row in listed:
        if row["id"][8:12].isdigit() and row["id"] >= "CC-MAIN-2013":
            years[row["id"][8:12]].append(row["id"])
    wanted = [ids[i * len(ids) // PER_YEAR] for ids in years.values() for i in range(PER_YEAR)]
    for crawl in sorted(set(wanted) - {k["crawl"] for k in kept}, reverse=True):
        started = time.monotonic()
        try:
            kept.append(contents(http, crawl))
        except httpx.HTTPError as e:
            print(f"{crawl}: {e!r}", flush=True)
            time.sleep(30)
            continue
        kept.sort(key=lambda k: k["crawl"], reverse=True)
        OUT.write_bytes(lzma.compress(json.dumps(kept, separators=(",", ":")).encode(), preset=6))
        print(f"{crawl}: {len(kept[0]['keys'])} marks, {OUT.stat().st_size} bytes, "
              f"{time.monotonic() - started:.0f}s", flush=True)  # fmt: skip
        time.sleep(2)


if __name__ == "__main__":
    sys.exit(main())
