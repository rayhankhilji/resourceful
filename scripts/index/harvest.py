"""Pull the rows worth keeping from COYO-700M into co/. Needs pyarrow, fsspec and aiohttp."""

import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import fsspec
import pyarrow.compute as pc
import pyarrow.parquet as pq

COL = [
    "url",
    "text",
    "width",
    "height",
    "image_phash",
    "word_count",
    "watermark_score",
    "nsfw_score_opennsfw2",
    "nsfw_score_gantman",
    "clip_similarity_vitl14",
    "aesthetic_score_laion_v2",
]
STOCK = "shutterstock|alamy|gettyimages|istockphoto|dreamstime|depositphotos|123rf|stock\\.adobe|bigstock|agefotostock|vectorstock"


def one(k):
    n, rg = k
    out = Path(f"co/{n:03d}-{rg}.parquet")
    if out.exists():
        return 0
    u = f"https://huggingface.co/datasets/kakaobrain/coyo-700m/resolve/main/data/part-{n:05d}-17da4908-939c-46e5-91d0-15f256041956-c000.snappy.parquet"
    for t in range(4):
        try:
            f = pq.ParquetFile(fsspec.open(u, block_size=8 << 20).open())
            g = f.read_row_group(rg, columns=COL)
            break
        except IndexError:
            return 0
        except Exception as e:  # noqa: BLE001 - any network failure is worth another try
            if t == 3:
                print(k, str(e)[:100], flush=True)
                return 0
            time.sleep(3 * (t + 1))
    A = pc.and_
    c = [
        pc.greater_equal(g["width"], 1000),
        pc.greater_equal(g["height"], 600),
        pc.less(g["watermark_score"], 0.3),
        pc.less(g["nsfw_score_opennsfw2"], 0.03),
        pc.less(g["nsfw_score_gantman"], 0.03),
        pc.greater(g["clip_similarity_vitl14"], 0.2),
        pc.greater(g["aesthetic_score_laion_v2"], 5.0),
        pc.greater_equal(g["word_count"], 3),
        pc.invert(pc.match_substring_regex(g["url"], STOCK)),
    ]
    m = c[0]
    for x in c[1:]:
        m = A(m, x)
    g = g.filter(m).select(
        [
            "url",
            "text",
            "width",
            "height",
            "image_phash",
            "clip_similarity_vitl14",
            "aesthetic_score_laion_v2",
        ]
    )
    pq.write_table(g, str(out) + ".tmp", compression="zstd")
    Path(str(out) + ".tmp").rename(out)
    return g.num_rows


if __name__ == "__main__":
    ks = [(n, r) for n in range(0, 128, 3) for r in range(8)]
    tot = 0
    t = time.time()
    with ProcessPoolExecutor(10) as p:
        for i, x in enumerate(p.map(one, ks)):
            tot += x
            if i % 20 == 19:
                print(i + 1, "/", len(ks), tot, round(time.time() - t), flush=True)
    print("done", tot, flush=True)
