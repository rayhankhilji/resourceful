"""Find the moment in hours of video.

The idea, retrieving moments across many long videos, is from VideoRAG by HKUDS
(https://github.com/HKUDS/VideoRAG). This is our own code: it searches what is said, so it needs
no graphics card, no paid model and no model with a non-commercial licence.
"""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import parse_qs, urlsplit

from pydantic import Field

from .. import search
from ..borrowed.catalogue import home
from ..lib.lazy import Lazy
from ..registry import Blocked, Check, ResourceError, resource
from .video import YOUTUBE, ZOO, base_options, explain
from .watch import Segments, _local, clock, video_transcript

yt_dlp = Lazy("yt_dlp")

# Said in other words, but about the same thing.
SAME_IDEA = 0.55
NEARBY = 40  # seconds within which two moments are the same one


def _expand(video: str, limit: int) -> list[str]:
    """A playlist or channel becomes its videos. Anything else is already one video."""
    host, path = urlsplit(video).hostname or "", urlsplit(video).path
    if not host.endswith(YOUTUBE) or not path.startswith(("/playlist", "/@", "/channel/", "/c/")):
        return [video]
    url = video if path.startswith("/playlist") or path.count("/") > 1 else f"{video}/videos"
    try:
        with yt_dlp.YoutubeDL(base_options() | {"extract_flat": True, "playlistend": limit}) as ydl:
            entries = ydl.extract_info(url, download=False).get("entries") or []
    except yt_dlp.utils.YoutubeDLError as e:
        raise explain(e) from None
    return [e["url"] for e in entries if e.get("url")]


def _spoken(video: str) -> dict[str, Any]:
    """What is said, kept on disk so asking a second question is instant."""
    path = _local(video)
    stamp = f"{path}{path.stat().st_mtime_ns}" if path else video
    kept = home() / "transcripts" / f"{hashlib.sha256(stamp.encode()).hexdigest()[:24]}.json"
    if kept.is_file():
        return json.loads(kept.read_text("utf-8"))
    found = video_transcript(video, folder=str(kept.with_suffix("")))
    lines = []
    for line in Path(found["file"]).read_text("utf-8").splitlines():
        stamp, _, text = line[1:].partition("] ")
        seconds = 0
        for part in stamp.split(":"):
            seconds = seconds * 60 + int(part)
        lines.append((seconds, text))
    result = {"title": found["title"], "lines": lines}
    kept.write_text(json.dumps(result), "utf-8")
    return result


def moments(lines: Segments) -> Segments:
    """Overlapping stretches, so nothing is missed for falling across a boundary."""
    if len(lines) < 2:
        return lines
    return [(lines[i][0], f"{lines[i][1]} {lines[i + 1][1]}") for i in range(len(lines) - 1)]


def _link(video: str, second: float) -> str:
    host = urlsplit(video).hostname or ""
    if not host.endswith(YOUTUBE):
        return video
    code = parse_qs(urlsplit(video).query).get("v", [urlsplit(video).path.split("/")[-1]])[0]
    return f"https://youtu.be/{code}?t={int(second)}"


def _quote(text: str, asked: set[str], limit: int = 320) -> str:
    """The part of the text around the words that matched."""
    said = text.split()
    hits = [i for i, word in enumerate(said) if asked & set(search.words(word))]
    start = max(0, (hits[0] if hits else 0) - 12)
    quote = " ".join(said[start:])
    return ("…" if start else "") + (quote if len(quote) <= limit else quote[:limit] + "…")


@resource("moment", "timestamp", "when", "lecture", "podcast", "long", "hours", "playlist",
          "channel", "says", "mention", "quote", "inside", "where", "rag", checks=[
    Check("one video", {"videos": [ZOO], "queries": ["elephant trunks"]},
          lambda r: r["moments"][0]["second"] < 20 and "trunk" in r["moments"][0]["said"]),
])  # fmt: skip
def search_videos(
    videos: Annotated[
        list[str],
        Field(
            description="Video links, file paths, or a YouTube playlist or channel", min_length=1
        ),
    ],
    queries: Annotated[
        list[str],
        Field(description="What to look for, worded 2 or 3 different ways", min_length=1),
    ],
    count: Annotated[int, Field(description="How many moments", ge=1, le=50)] = 8,
    max_videos: Annotated[int, Field(description="Most videos to go through", ge=1, le=100)] = 20,
) -> dict[str, Any]:
    """Find the exact moments something is talked about, across hours of video or audio.

    Searches what is said in every video at once and returns the time, a quote and a link that
    starts there. Follow up with watch_video, using start and end, to see a moment.
    """
    found = list(dict.fromkeys(v for given in videos for v in _expand(given, max_videos)))
    skipped = [f"{v}: not reached, max_videos is {max_videos}" for v in found[max_videos:]]
    spoken, refusals = {}, []

    def listen(video: str) -> None:
        try:
            spoken[video] = _spoken(video)
        except ResourceError as e:
            refusals.append(isinstance(e, Blocked))
            skipped.append(f"{video}: {e}")

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(listen, found[:max_videos]))
    if not spoken:
        problem = Blocked if refusals and all(refusals) else ResourceError
        raise problem("None of these videos could be read. " + " ".join(skipped)[:1500])

    places = {
        f"{video}\n{i}": (video, second, text)
        for video in found
        if video in spoken
        for i, (second, text) in enumerate(moments(spoken[video]["lines"]))
    }
    index = search.Index(
        search.Entry(key, ((1, text),), text, ()) for key, (_, _, text) in places.items()
    )
    scores: dict[str, float] = {}
    for query in queries:
        # Something is always the closest, so it has to be close to count.
        found_here = [m for m in index.find(query, count * 4) if m.shared or m.alike > SAME_IDEA]
        for rank, match in enumerate(found_here):
            scores[match.name] = scores.get(match.name, 0) + 1 / (rank + 5)
    asked = {w for q in queries for w in search.words(q)}
    chosen: list[dict[str, Any]] = []
    for key in sorted(scores, key=lambda k: -scores[k]):
        video, second, text = places[key]
        near = any(m["video"] == video and abs(m["second"] - second) <= NEARBY for m in chosen)
        if not near:
            chosen.append({"title": spoken[video]["title"], "at": clock(second), "second": second,
                           "said": _quote(text, asked), "link": _link(video, second),
                           "video": video})  # fmt: skip
        if len(chosen) == count:
            break
    result = {"searched": len(spoken), "moments": chosen}
    if not chosen:
        result["note"] = "Nobody says that. Try other words, or watch_video if it is only shown."
    return result | ({"skipped": skipped} if skipped else {})
