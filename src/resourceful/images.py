"""Download images in bulk, throw out the bad ones, and lay them out so an agent can look."""

import io
import json
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
from PIL import Image, ImageDraw, ImageFont, ImageOps

from .net import client, discard_if_empty, fetch, slug
from .registry import ResourceError

MAX_BYTES = 30_000_000
SHEET_LIMIT = 48
EXTENSIONS = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp", "GIF": "gif", "AVIF": "avif"}


def _fingerprint(image: Image.Image) -> tuple[int, float]:
    """A difference hash plus shape: near-identical pictures get near-identical values."""
    small = image.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
    px = small.tobytes()
    bits = 0
    for y in range(8):
        for x in range(8):
            bits = bits << 1 | (px[y * 9 + x] > px[y * 9 + x + 1])
    return bits, image.width / image.height


def _same(a: tuple[int, float], b: tuple[int, float]) -> bool:
    return (a[0] ^ b[0]).bit_count() <= 4 and abs(a[1] - b[1]) < 0.1


def _get(http: httpx.Client, item: dict[str, Any], min_width: int):
    """Try each URL for an item in turn. Returns (item, bytes, format, thumb, print) or None."""
    for url in item["urls"]:
        try:
            referer = {"Referer": item["page"]} if item.get("page") else {}
            data = fetch(http, url, MAX_BYTES, attempts=2, headers=referer).content
            with Image.open(io.BytesIO(data)) as image:
                if image.format not in EXTENSIONS or image.width < min_width:
                    continue
                size, fmt = image.size, image.format
                image.draft("RGB", (640, 640))
                thumb = ImageOps.exif_transpose(image).convert("RGBA")
                thumb.thumbnail((480, 480))
        except (httpx.HTTPError, httpx.InvalidURL, ResourceError, OSError, ValueError,
                SyntaxError, Image.DecompressionBombError):  # fmt: skip
            continue
        info = {**item, "image": url, "width": size[0], "height": size[1]}
        return info, data, fmt, thumb, _fingerprint(thumb)
    return None


def save_images(
    items: Iterable[dict[str, Any]],
    folder: Path,
    count: int,
    min_width: int = 0,
    dedupe: bool = True,
) -> dict[str, Any]:
    """Save up to `count` good images, in order, with manifest.json and contact-sheet.jpg.

    Each item needs `urls` (best first) and may carry `title`, `page`, and anything else worth
    keeping in the manifest.
    """
    items = list(items)
    saved, thumbs, prints = [], [], []
    skipped = {"unavailable_or_too_small": 0, "duplicate": 0}
    with client() as http, ThreadPoolExecutor(12) as pool:
        for start in range(0, len(items), 24):
            if len(saved) >= count:
                break
            batch = items[start : start + 24]
            for result in pool.map(lambda item: _get(http, item, min_width), batch):
                if len(saved) >= count:
                    break
                if result is None:
                    skipped["unavailable_or_too_small"] += 1
                    continue
                info, data, fmt, thumb, fingerprint = result
                if dedupe and any(_same(fingerprint, p) for p in prints):
                    skipped["duplicate"] += 1
                    continue
                n = len(saved) + 1
                name = f"{n:03d}-{slug(info.get('title') or 'image', 50)}.{EXTENSIONS[fmt]}"
                (folder / name).write_bytes(data)
                info.pop("urls")
                saved.append({"file": name, **info})
                thumbs.append(thumb)
                prints.append(fingerprint)
    if not saved:
        discard_if_empty(folder)
        raise ResourceError(
            f"None of the {len(items)} candidate images could be saved. "
            "Try a different query or a smaller min_width."
        )
    (folder / "manifest.json").write_text(json.dumps(saved, indent=2, ensure_ascii=False))
    sheet = folder / "contact-sheet.jpg"
    contact_sheet(thumbs[:SHEET_LIMIT]).save(sheet, quality=82)
    return {
        "folder": str(folder),
        "saved": len(saved),
        "skipped": skipped,
        "manifest": str(folder / "manifest.json"),
        "preview": str(sheet),
        "images": [{**image, "file": str(folder / image["file"])} for image in saved],
    }


def contact_sheet(
    thumbs: list[Image.Image],
    labels: list[str] | None = None,
    columns: int = 6,
    cell: tuple[int, int] = (256, 192),
) -> Image.Image:
    """A labelled grid. By default the labels are numbers matching the file name prefixes."""
    columns = min(columns, len(thumbs))
    (cell_w, cell_h), gap = cell, 6
    rows = -(-len(thumbs) // columns)
    sheet = Image.new(
        "RGB", (columns * (cell_w + gap) + gap, rows * (cell_h + gap) + gap), "#808080"
    )
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=20)
    for i, thumb in enumerate(thumbs):
        x, y = gap + i % columns * (cell_w + gap), gap + i // columns * (cell_h + gap)
        fitted = ImageOps.contain(thumb, (cell_w, cell_h))
        spot = (x + (cell_w - fitted.width) // 2, y + (cell_h - fitted.height) // 2)
        sheet.paste(fitted, spot, fitted)
        label = labels[i] if labels else str(i + 1)
        draw.rectangle((x, y, x + 12 + draw.textlength(label, font=font), y + 26), fill="black")
        draw.text((x + 6, y + 1), label, fill="white", font=font)
    return sheet
