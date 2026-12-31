"""Search YouTube."""

from typing import Annotated, Any, Literal

from pydantic import Field

from ..lib.lazy import Lazy
from ..registry import Check, ResourceError, resource
from .video import base_options, explain

yt_dlp = Lazy("yt_dlp")


@resource("yt", "videos", "find", "tutorial", "channel", "popular", "views", checks=[
    Check("search", {"query": "how lighthouses work", "count": 10},
          lambda r: len(r["videos"]) == 10
          and sum("lighthouse" in v["title"].lower() for v in r["videos"]) >= 6),
])  # fmt: skip
def youtube_search(
    query: Annotated[str, Field(description="What to look for", min_length=1)],
    count: Annotated[int, Field(description="How many results", ge=1, le=100)] = 20,
    sort: Annotated[Literal["relevance", "newest"], Field(description="Order")] = "relevance",
) -> dict[str, Any]:
    """Search YouTube and get titles, links, channels, view counts and lengths.

    Follow up with video_transcript, watch_video or download_video.
    """
    kind = "ytsearchdate" if sort == "newest" else "ytsearch"
    try:
        with yt_dlp.YoutubeDL(base_options() | {"extract_flat": True}) as ydl:
            found = ydl.extract_info(f"{kind}{count}:{query}", download=False)
    except yt_dlp.utils.YoutubeDLError as e:
        raise explain(e) from None
    videos = [
        {"title": v.get("title"), "url": v.get("url"), "channel": v.get("channel"),
         "views": v.get("view_count"), "seconds": v.get("duration")}
        for v in found.get("entries") or []
    ]  # fmt: skip
    if not videos:
        raise ResourceError(f"No videos found for {query!r}. Try fewer or broader words.")
    return {"videos": videos}
