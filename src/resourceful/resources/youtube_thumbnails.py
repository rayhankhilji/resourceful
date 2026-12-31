"""Every thumbnail from a YouTube channel."""

import re
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import Field

from ..lib.images import save_images
from ..lib.lazy import Lazy
from ..lib.net import new_folder, web_url
from ..registry import Check, ResourceError, resource
from .video import base_options, explain

yt_dlp = Lazy("yt_dlp")


def channel_url(channel: str) -> str:
    """Normalise '@name', a channel link, or a link to one of its tabs."""
    channel = channel.strip()
    if channel.startswith("@"):
        channel = f"https://www.youtube.com/{channel}"
    parts = urlsplit(web_url(channel))
    match = re.match(r"/(@[^/]+|(?:channel|c|user)/[^/]+)", parts.path)
    if not (parts.hostname or "").endswith("youtube.com") or not match:
        raise ResourceError(
            "Pass a channel, like https://www.youtube.com/@veritasium or just @veritasium"
        )
    return f"https://www.youtube.com/{match[1]}"


def _sharp(count: int):
    return lambda r: r["saved"] == count and all(i["width"] >= 480 for i in r["images"])


CHECKS = [
    Check("newest videos", {"channel": "@veritasium", "count": 12}, _sharp(12)),
    Check("shorts", {"channel": "@MrBeast", "count": 5, "kind": "shorts"}, _sharp(5)),
]


@resource("yt", "channel", "cover", "inspiration", "titles", "views", checks=CHECKS)
def youtube_thumbnails(
    channel: Annotated[str, Field(description="Channel URL or @handle")],
    count: Annotated[int, Field(description="How many, newest first", ge=1, le=500)] = 30,
    kind: Annotated[Literal["videos", "shorts", "streams"], Field(description="Which tab")] = (
        "videos"
    ),
    folder: Annotated[str | None, Field(description="Where to save; a new folder if empty")] = None,
) -> dict[str, Any]:
    """Collect the thumbnails of a YouTube channel's videos at the highest resolution available.

    Saves the images, a manifest with each video's title, link and view count, and a numbered
    contact sheet so you can see them all at once.
    """
    base = channel_url(channel)
    options = base_options() | {"extract_flat": True, "playlist_items": f"1-{count}"}
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(f"{base}/{kind}", download=False)
    except yt_dlp.utils.YoutubeDLError as e:
        raise explain(e) from None

    items = [
        {
            "urls": [
                f"https://i.ytimg.com/vi/{video['id']}/{size}.jpg"
                for size in ("maxresdefault", "sddefault", "hqdefault")
            ],
            "title": video.get("title"),
            "page": video.get("url"),
            "views": video.get("view_count"),
            "seconds": video.get("duration"),
        }
        for video in info.get("entries") or []
    ]
    if not items:
        raise ResourceError(f"{base} has no {kind}.")
    name = info.get("channel") or base.rsplit("/", 1)[-1]
    target = new_folder(folder, f"{name} thumbnails")
    return {"channel": name, **save_images(items, target, count, dedupe=False)}
