"""Build the image index that `resourceful.lib.index` searches.

    python scripts/index/harvest.py                    # filtered rows of COYO-700M into co/
    python scripts/index/build.py PD12M_DIR CO_DIR OUT

PD12M (12 million public domain images, CDLA-Permissive-2.0) is all permanently hosted. COYO-700M
(CC-BY-4.0, a crawl of the open web) is cut down to large, well-composed, unwatermarked images that
two separate detectors both call safe.
"""

import json
import re
import shutil
import sys
import zlib
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
from resourceful.lib.index import BLOCK, PUBLIC_DOMAIN, SHARDS, key, pack_shard, words

PREFIX = re.compile(
    r"^(the|this|an?)\s+(\w+[- ]){0,3}?(image|photo|photograph|picture)s?\s+"
    r"(shows?|depicts?|features?|displays?|captures?|is of|contains?)\s+", re.IGNORECASE)  # fmt: skip
UNSAFE = re.compile(
    r"\b(porn\w*|sex\w*|nud\w*|naked|topless|erotic\w*|xxx|nsfw|hentai|lingerie|bikini\w*|boobs?|"
    r"tits?|ass|escorts?|fetish\w*|bdsm|milfs?|upskirt|underwear|panties|thong|teens?|lolita|loli|"
    r"gore|beheading|onlyfans|playboy|stripper\w*|camgirl\w*)\b", re.IGNORECASE)  # fmt: skip
TIERS = 3
COMMON_ENOUGH = 400
GROUPS = 16
hashes: dict[str, int] = {}


def prepare(job: tuple[str, str, str]) -> None:
    """One source file into cleaned lines, word hashes, and a quality score."""
    kind, source, out = job
    table = pq.read_table(source).to_pydict()
    lines, flat, sizes, quality, prints = [], [], [], [], []
    for i in range(len(table["url"])):
        url, width, height = table["url"][i], table["width"][i] or 0, table["height"][i] or 0
        text = table["caption" if kind == "public" else "text"][i] or ""
        text = " ".join(text.split())
        if width < 800 or not url or "\t" in url or UNSAFE.search(text):
            continue
        if kind == "public":
            if not url.startswith(PUBLIC_DOMAIN):
                continue
            url, text = url[len(PUBLIC_DOMAIN) :], PREFIX.sub("", text)
            text = text[:1].upper() + text[1:]
            credit, print_ = table["source"][i] or "", table["hash"][i][:16]
            quality.append(min(width, height))
        else:
            if UNSAFE.search(url) or sum(c.isascii() for c in text) < len(text) * 0.7:
                continue
            credit, print_ = "", table["image_phash"][i]
            quality.append(table["aesthetic_score_laion_v2"][i]
                           + 8 * table["clip_similarity_vitl14"][i])  # fmt: skip
        found = list(dict.fromkeys(words(text)))
        for word in found:
            if word not in hashes:
                hashes[word] = key(word)
            flat.append(hashes[word])
        sizes.append(len(found))
        prints.append(int(print_, 16))
        text = text if len(text) <= 220 else text[:220].rsplit(" ", 1)[0]
        lines.append(f"{url}\t{width}\t{height}\t{' '.join(credit.split())}\t{text}")
    np.savez(out + ".npz", flat=np.array(flat, np.uint64), sizes=np.array(sizes, np.uint8),
             quality=np.array(quality, np.float32), prints=np.array(prints, np.uint64))  # fmt: skip
    pq.write_table(pa.table({"line": pa.array(lines, pa.large_string())}), out + ".parquet")


def write_blocks(job: tuple[Path, int, list[str]]) -> int:
    folder, first, lines = job
    total = 0
    for i in range(0, len(lines), BLOCK):
        data = zlib.compress("\n".join(lines[i : i + BLOCK]).encode(), 9)
        (folder / f"{first + i // BLOCK}.bin").write_bytes(data)
        total += len(data)
    return total


def write_words(job: tuple[Path, str]) -> tuple[int, int]:
    folder, part = job
    keys, images = np.fromfile(part + ".keys", np.uint64), np.fromfile(part + ".images", np.int32)
    order = np.lexsort((images, keys, keys % SHARDS))
    keys, images = keys[order], images[order]
    starts = np.flatnonzero(np.concatenate(([True], keys[1:] != keys[:-1])))
    ends = np.append(starts[1:], len(keys))
    shards: dict[int, dict[int, np.ndarray]] = {}
    for a, b in zip(starts.tolist(), ends.tolist(), strict=True):
        if b - a >= 2:
            shards.setdefault(int(keys[a] % SHARDS), {})[int(keys[a])] = images[a:b]
    total = largest = 0
    for shard, lists in shards.items():
        data = pack_shard(lists)
        (folder / f"{shard}.bin").write_bytes(data)
        total, largest = total + len(data), max(largest, len(data))
    return total, largest


def arrange(parts: list[str], first: int, out: Path, work: Path, pool) -> int:
    """Number one source's images by quality tier, then subject, and write their blocks."""
    # One file at a time: all the words at once would need more memory than most machines have.
    sizes, quality, prints = (
        np.concatenate([np.load(p + ".npz")[k] for p in parts])
        for k in ("sizes", "quality", "prints")
    )
    keep = np.zeros(len(sizes), bool)
    keep[np.unique(prints, return_index=True)[1]] = True
    keep &= sizes > 0

    # The subject of an image is its least common word that is still reasonably common.
    tally = [np.unique(np.load(p + ".npz")["flat"], return_counts=True) for p in parts]
    vocabulary, inverse = np.unique(np.concatenate([v for v, _ in tally]), return_inverse=True)
    counts = np.bincount(inverse, np.concatenate([c for _, c in tally]))
    del tally, inverse
    rank = np.empty(len(counts), np.int32)
    rank[np.lexsort((counts, counts < COMMON_ENOUGH))] = np.arange(len(counts))
    subject = np.full(len(sizes), 2**31 - 1, np.int32)
    done = 0
    for p in parts:
        data = np.load(p + ".npz")
        size = data["sizes"].astype(np.int64)
        starts = (np.cumsum(size) - size)[size > 0]
        ranks = rank[np.searchsorted(vocabulary, data["flat"])]
        subject[done : done + len(size)][size > 0] = np.minimum.reduceat(ranks, starts)
        done += len(size)

    chosen = np.flatnonzero(keep)
    tier = np.empty(len(chosen), np.int8)
    tier[np.argsort(-quality[chosen], kind="stable")] = (
        np.arange(len(chosen)) * TIERS // len(chosen)
    )
    chosen = chosen[np.lexsort((-quality[chosen], subject[chosen], tier))]
    number = np.full(len(sizes), -1, np.int64)
    number[chosen] = np.arange(len(chosen)) + first
    print(len(sizes), "read,", len(chosen), "kept,", len(vocabulary), "words", flush=True)

    done = 0
    for p in parts:
        data = np.load(p + ".npz")
        flat, size = data["flat"], data["sizes"].astype(np.int64)
        images = np.repeat(number[done : done + len(size)], size)
        done += len(size)
        group = flat % np.uint64(GROUPS)
        for g in range(GROUPS):
            rows = (group == g) & (images >= 0)
            with (work / f"{g}.keys").open("ab") as k, (work / f"{g}.images").open("ab") as i:
                flat[rows].tofile(k)
                images[rows].astype(np.int32).tofile(i)

    lines = pa.concat_tables([pq.read_table(p + ".parquet") for p in parts])["line"]
    lines = lines.combine_chunks()
    step = BLOCK * 200
    jobs = ((out / "images", (first + i) // BLOCK, lines.take(pa.array(chosen[i : i + step])).to_pylist())
            for i in range(0, len(chosen), step))  # fmt: skip
    total = 0
    while batch := [j for j in (next(jobs, None) for _ in range(16)) if j]:
        total += sum(pool.map(write_blocks, batch))
    print("images:", round(total / 1e6), "MB", flush=True)
    return -(-(first + len(chosen)) // BLOCK) * BLOCK, len(chosen)


def main() -> None:
    public, web, out = (Path(a) for a in sys.argv[1:4])
    work = out.parent / "work"
    shutil.rmtree(out, ignore_errors=True)
    for folder in (work, out / "words", out / "images"):
        folder.mkdir(parents=True, exist_ok=True)
    for old in [*work.glob("*.keys"), *work.glob("*.images")]:
        old.unlink()
    jobs = [(kind, str(f), str(work / f"{kind}-{f.stem}"))
            for kind, folder in (("public", public), ("web", web))
            for f in sorted(folder.glob("*.parquet"))]  # fmt: skip
    with ProcessPoolExecutor(4) as pool:
        list(pool.map(prepare, [j for j in jobs if not Path(j[2] + ".parquet").exists()]))
        print("prepared", flush=True)
        end, pd = arrange([j[2] for j in jobs if j[0] == "public"], 0, out, work, pool)
        _, co = arrange([j[2] for j in jobs if j[0] == "web"], end, out, work, pool)
    with ProcessPoolExecutor(2) as pool:
        sizes = list(
            pool.map(write_words, [(out / "words", str(work / str(g))) for g in range(GROUPS)])
        )
    print("words:", round(sum(t for t, _ in sizes) / 1e6), "MB, largest", max(m for _, m in sizes))
    (out / "meta.json").write_text(json.dumps({"images": pd + co, "public_domain": end}))
    # Let web pages search too, and let caches keep files: numbers only change on a rebuild.
    (out / "_headers").write_text(
        "/*\n  Access-Control-Allow-Origin: *\n  Cache-Control: public, max-age=86400\n"
    )
    print("total images", pd + co, "files", sum(1 for _ in out.rglob("*.*")))


if __name__ == "__main__":
    main()
