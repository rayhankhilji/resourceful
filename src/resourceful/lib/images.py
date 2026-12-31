"""Download images in bulk, throw out the bad ones, and lay them out so an agent can look."""

import colorsys
import io
import json
from collections import Counter
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from PIL import Image, ImageDraw, ImageFont, ImageOps

from ..registry import ResourceError
from .net import REFUSALS, client, discard_if_empty, fetch, slug
from .originals import originals

MAX_BYTES = 30_000_000
SHEET_LIMIT = 48
SortBy = Literal["none", "shape", "color", "size", "site"]
SORT_HELP = "Sort into subfolders by shape, main colour, resolution, or the site they came from"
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


def _open(data: bytes) -> tuple[str, tuple[int, int], Image.Image]:
    with Image.open(io.BytesIO(data)) as image:
        if image.format not in EXTENSIONS:
            raise ValueError(image.format)
        size, fmt = image.size, image.format
        image.draft("RGB", (640, 640))
        thumb = ImageOps.exif_transpose(image).convert("RGBA")
        thumb.thumbnail((256, 256))
    return fmt, size, thumb


def _get(http: httpx.Client, item: dict[str, Any], min_width: int):
    """The largest version of an image that really exists. None if there isn't a usable one."""
    best, refused = None, False
    links = dict.fromkeys(link for url in item["urls"] for link in originals(url))
    for url in links:
        try:
            referer = {"Referer": item["page"]} if item.get("page") else {}
            data = fetch(http, url, MAX_BYTES, attempts=2, headers=referer).content
            if b"<svg" in data[:1000] and not min_width:
                info = {**item, "image": url, "width": 0, "height": 0}
                return info, data, "SVG", None, None
            fmt, size, thumb = _open(data)
        except httpx.HTTPStatusError as e:
            refused = refused or e.response.status_code in REFUSALS
            continue
        except (httpx.HTTPError, httpx.InvalidURL, ResourceError, OSError, ValueError,
                SyntaxError, Image.DecompressionBombError):  # fmt: skip
            continue
        if best is None or size[0] > best[0]["width"]:
            info = {**item, "image": url, "width": size[0], "height": size[1]}
            if refused:
                info["original_refused"] = True
            best = info, data, fmt, thumb, _fingerprint(thumb)
        # Some servers answer a guess with a smaller picture. Only stop at one that's big enough.
        if size[0] >= (item.get("width") or 0) * 0.95:
            break
    return best if best and best[0]["width"] >= min_width else None


COLORS = ((15, "red"), (42, "orange"), (68, "yellow"), (165, "green"), (255, "blue"),
          (290, "purple"), (340, "pink"), (361, "red"))  # fmt: skip


def main_color(thumb: Image.Image) -> str:
    """The colour a person would name first."""
    flat = Image.new("RGB", thumb.size, "white")
    flat.paste(thumb, mask=thumb.getchannel("A") if thumb.mode == "RGBA" else None)
    raw = flat.resize((32, 32)).tobytes()
    votes: Counter[str] = Counter()
    for i in range(0, len(raw), 3):
        hue, saturation, value = colorsys.rgb_to_hsv(*(c / 255 for c in raw[i : i + 3]))
        if value < 0.2:
            votes["black"] += 1
        elif saturation < 0.18:
            votes["white" if value > 0.85 else "gray"] += 1
        elif 15 <= hue * 360 <= 65 and saturation < 0.45 and value > 0.55:
            votes["beige"] += 1
        else:
            name = next(name for limit, name in COLORS if hue * 360 < limit)
            votes["brown" if name == "orange" and value < 0.6 else name] += 1
    vivid = [(n, c) for c, n in votes.items() if c not in ("black", "white", "gray", "beige")]
    # People name the colour, not the background, unless there is hardly any.
    if vivid and max(vivid)[0] > 32 * 32 * 0.2:
        return max(vivid)[1]
    return votes.most_common(1)[0][0]


def _shelf(info: dict[str, Any], thumb: Image.Image | None, sort_by: SortBy) -> str:
    """The subfolder an image belongs in."""
    if sort_by == "none":
        return ""
    if sort_by == "site":
        host = urlsplit(info.get("page") or info["image"]).hostname or "unknown"
        return slug(host.removeprefix("www."))
    if thumb is None:
        return "vector"
    if sort_by == "color":
        return main_color(thumb)
    width, height = info["width"], info["height"]
    if sort_by == "shape":
        return (
            "landscape"
            if width > height * 1.1
            else "portrait"
            if height > width * 1.1
            else "square"
        )
    long = max(width, height)
    return (
        "4k" if long >= 3840 else "large" if long >= 1920 else "medium" if long >= 1000 else "small"
    )


def save_images(
    items: Iterable[dict[str, Any]],
    folder: Path,
    count: int,
    min_width: int = 0,
    dedupe: bool = True,
    sort_by: SortBy = "none",
) -> dict[str, Any]:
    """Save good images at full size, in order, with manifest.json and contact-sheet.jpg.

    Each item needs `urls` (best first) and may carry `title`, `page`, and anything else worth
    keeping in the manifest. Items with a `group` go in a subfolder of that name, and `count`
    applies to each group.
    """
    waiting = list(items)
    total = len(waiting)
    saved, thumbs, prints = [], [], []
    per_group: Counter[str] = Counter()
    skipped = {"unavailable_or_too_small": 0, "duplicate": 0}
    with client() as http, ThreadPoolExecutor(12) as pool:
        while waiting:
            open_items = [i for i in waiting if per_group[i.get("group", "")] < count]
            batch, waiting = open_items[:24], open_items[24:]
            for result in pool.map(lambda item: _get(http, item, min_width), batch):
                if result is None:
                    skipped["unavailable_or_too_small"] += 1
                    continue
                info, data, fmt, thumb, fingerprint = result
                group = info.pop("group", "")
                if per_group[group] >= count:
                    continue
                if dedupe and fingerprint and any(_same(fingerprint, p) for p in prints):
                    skipped["duplicate"] += 1
                    continue
                per_group[group] += 1
                n = len(saved) + 1
                shelf = Path(slug(group) if group else "", _shelf(info, thumb, sort_by))
                extension = EXTENSIONS.get(fmt, "svg")
                name = shelf / f"{n:03d}-{slug(info.get('title') or 'image', 50)}.{extension}"
                (folder / shelf).mkdir(parents=True, exist_ok=True)
                (folder / name).write_bytes(data)
                info.pop("urls")
                saved.append({"file": name.as_posix(), **info})
                if thumb:
                    thumbs.append((str(n), group, thumb))
                    prints.append(fingerprint)
    if not saved:
        discard_if_empty(folder)
        raise ResourceError(
            f"None of the {total} candidate images could be saved. "
            "Try a different query or a smaller min_width."
        )
    (folder / "manifest.json").write_text(
        json.dumps(saved, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    result = {
        "folder": str(folder),
        "saved": len(saved),
        "skipped": skipped,
        "manifest": str(folder / "manifest.json"),
    }
    if reduced := sum(image.get("original_refused", False) for image in saved):
        result["note"] = (
            f"{reduced} of these are smaller copies, because the site refused to hand over the "
            "original just now. They are marked original_refused in the manifest."
        )
    folders = Counter(str(Path(image["file"]).parent.as_posix()) for image in saved)
    if set(folders) != {"."}:
        result["folders"] = dict(folders.most_common())
    if thumbs:
        # With several groups, show some of each.
        each = max(1, SHEET_LIMIT // len({group for _, group, _ in thumbs}))
        shown: Counter[str] = Counter()
        picked = []
        for number, group, thumb in thumbs:
            shown[group] += 1
            if shown[group] <= each and len(picked) < SHEET_LIMIT:
                picked.append((number, thumb))
        sheet = folder / "contact-sheet.jpg"
        contact_sheet([t for _, t in picked], [n for n, _ in picked]).save(sheet, quality=82)
        result["preview"] = str(sheet)
    images = [{**image, "file": str(folder / image["file"])} for image in saved]
    return result | {"images": images}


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
