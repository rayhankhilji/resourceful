"""Video downloads, through yt-dlp."""

import os
import re
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit

import imageio_ffmpeg
import yt_dlp
from pydantic import Field

from ..net import discard_if_empty, new_folder, web_url
from ..registry import ResourceError, resource

YOUTUBE = ("youtube.com", "youtu.be", "youtube-nocookie.com")
SINGLE_VIDEO_PATHS = ("/watch", "/shorts/", "/live/", "/embed/", "/v/", "/clip/")


class _Quiet:
    """yt-dlp must never print: stdout belongs to the MCP protocol."""

    def debug(self, message): ...

    info = warning = error = debug


def base_options() -> dict[str, Any]:
    options: dict[str, Any] = {
        "logger": _Quiet(),
        "noprogress": True,
        "js_runtimes": {"deno": {}, "node": {}},
        "socket_timeout": 20,
        "compat_opts": {"no-certifi"},  # use the system's certificates, like everything else
    }
    if cookies := os.environ.get("RESOURCEFUL_COOKIES"):
        path = Path(cookies).expanduser()
        if not path.is_file():
            raise ResourceError(f"RESOURCEFUL_COOKIES points to a missing file: {path}")
        options["cookiefile"] = str(path)
    return options


def explain(error: Exception) -> ResourceError:
    message = str(error).removeprefix("ERROR: ")
    if "not a bot" in message:
        return ResourceError(
            "YouTube wants a signed-in account for this video from this network. This is common "
            "on cloud machines. The user can export cookies.txt from a browser signed in to "
            "YouTube and set RESOURCEFUL_COOKIES to its path. Retrying right away won't help."
        )
    if re.search(r"HTTP Error (401|403|429)", message):
        return ResourceError(
            "The site refused this request from this network. This is common on cloud machines. "
            "Try again later, or the user can set RESOURCEFUL_COOKIES to a cookies.txt exported "
            f"from a browser signed in to that site. Details: {message.split(' (caused by')[0]}"
        )
    return ResourceError(message.split("; please report")[0])


@resource("youtube", "yt", "x", "twitter", "tiktok", "instagram", "vimeo", "reddit", "mp4", "mp3",
          "audio", "clip", "save")  # fmt: skip
def download_video(
    url: Annotated[str, Field(description="Link to the video or the post containing it")],
    max_height: Annotated[
        int, Field(description="Highest resolution to fetch, e.g. 720 or 2160", ge=144)
    ] = 1080,
    audio_only: Annotated[bool, Field(description="Save just the sound, as m4a")] = False,
    folder: Annotated[str | None, Field(description="Where to save; a new folder if empty")] = None,
) -> dict[str, Any]:
    """Download a video from YouTube, X, TikTok, Instagram, Vimeo, Reddit or 1000+ other sites.

    Saves an mp4 (or m4a with audio_only) and returns its path. If a post holds several videos,
    up to 10 are saved. Playlists and channels are not supported.
    """
    url = web_url(url)
    parts = urlsplit(url)
    host = (parts.hostname or "").removeprefix("www.").removeprefix("m.")
    if host in YOUTUBE and host != "youtu.be" and not parts.path.startswith(SINGLE_VIDEO_PATHS):
        raise ResourceError("That is a YouTube channel or playlist. Pass one video's URL.")

    options = base_options() | {
        "noplaylist": True,
        "playlist_items": "1-10",
        "ffmpeg_location": imageio_ffmpeg.get_ffmpeg_exe(),
        "windowsfilenames": True,
    }
    if audio_only:
        options["format"] = "ba[ext=m4a]/ba/b"
        options["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": "m4a"}]
    else:
        # Within the height limit, prefer codecs that play everywhere.
        options["format"] = f"bv*[height<={max_height}]+ba/b[height<={max_height}]/bv*+ba/b"
        options["format_sort"] = ["res", "vcodec:h264", "acodec:aac"]
        options["merge_output_format"] = "mp4"
        options["postprocessors"] = [{"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"}]

    target = None
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False)
            target = new_folder(folder, info.get("title") or "video")
            ydl.params["outtmpl"]["default"] = str(target / "%(title).80B [%(id)s].%(ext)s")
            info = ydl.process_ie_result(info, download=True)
    except yt_dlp.utils.YoutubeDLError as e:
        if target:
            discard_if_empty(target)
        raise explain(e) from None

    videos = []
    for entry in info.get("entries") or [info]:
        for done in (entry or {}).get("requested_downloads") or []:
            path = Path(done["filepath"])
            videos.append({
                "file": str(path),
                "title": entry.get("title"),
                "author": entry.get("uploader") or entry.get("channel"),
                "seconds": entry.get("duration"),
                "width": None if audio_only else done.get("width") or entry.get("width"),
                "height": None if audio_only else done.get("height") or entry.get("height"),
                "megabytes": round(path.stat().st_size / 1e6, 1),
                "page": entry.get("webpage_url"),
            })  # fmt: skip
    if not videos:
        raise ResourceError("There is no downloadable video at that link.")
    return {"folder": str(target), "videos": videos}
