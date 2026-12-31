"""Video downloads, through yt-dlp."""

import os
import re
import subprocess
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit

import imageio_ffmpeg
from pydantic import Field

from ..lib.lazy import Lazy
from ..lib.net import discard_if_empty, new_folder, web_url
from ..registry import Blocked, Check, ResourceError, network_policy, resource

yt_dlp = Lazy("yt_dlp")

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
    if re.search(
        r"[Tt]unnel connection failed: 40[37]|CONNECT tunnel failed, response 40[37]", message
    ):
        site = re.match(r"\[([^\]:]+)", message)
        return network_policy(site[1] if site else "this site")
    if "not a bot" in message:
        return Blocked(
            "YouTube wants a signed-in account for this video from this network. This is common "
            "on cloud machines. The user can export cookies.txt from a browser signed in to "
            "YouTube and set RESOURCEFUL_COOKIES to its path. Retrying right away won't help."
        )
    if re.search(
        r"authentication is required|logged-in|registered users|log ?in required", message
    ):
        return Blocked(
            "This site only shows that video to signed-in users. The user can export cookies.txt "
            "from a browser signed in to it and set RESOURCEFUL_COOKIES to its path."
        )
    if re.search(r"HTTP Error (401|403|429)|request has been blocked", message):
        return Blocked(
            "The site refused this request from this network. This is common on cloud machines. "
            "Try again later, or the user can set RESOURCEFUL_COOKIES to a cookies.txt exported "
            f"from a browser signed in to that site. Details: {message.split(' (caused by')[0]}"
        )
    return ResourceError(message.split("; please report")[0])


def _seconds(clock: tuple[str, ...]) -> float:
    hours, minutes, seconds = clock
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def media_length(path: Path) -> float:
    ffmpeg = [imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-nostdin", "-i", str(path)]
    probe = subprocess.run(
        ffmpeg, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False
    )
    length = re.search(r"Duration: (\d+):(\d+):([\d.]+)", probe.stderr)
    if not length:
        raise ResourceError(f"{path} is not a video or audio file that can be read.")
    return _seconds(length.groups())


def _assert_plays(path: Path, seconds: float | None) -> None:
    """Decode the end of the file. A cut-off or corrupt download fails here, not later."""
    ffmpeg = [imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-nostdin"]
    probe = subprocess.run(
        [*ffmpeg, "-v", "info", "-sseof", "-3", "-i", str(path), "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
    )  # fmt: skip
    # ffmpeg exits happily on a cut-off file, so read what it says and how far it really got.
    clock = r"(\d+):(\d+):([\d.]+)"
    length = re.search(rf"Duration: {clock}", probe.stderr)
    decoded = re.findall(rf"time={clock}", probe.stderr)
    actual = _seconds(length.groups()) if length else 0
    end = _seconds(decoded[-1]) if decoded else 0
    if probe.returncode or "partial file" in probe.stderr or end < min(3, actual) / 2 or not end:
        path.unlink()
        raise ResourceError("The download was damaged, so it was deleted. Try once more.")
    if seconds and actual < seconds * 0.95 - 2:
        path.unlink()
        raise ResourceError(
            f"Only {actual:.0f} of {seconds:.0f} seconds arrived, so it was deleted. Try once more."
        )


def _plays_for(seconds: float):
    return lambda r: abs(r["videos"][0]["seconds"] - seconds) <= 2


ZOO = "https://www.youtube.com/watch?v=jNQXAC9IVRw"
CHECKS = [
    Check("YouTube video", {"url": ZOO}, _plays_for(19)),
    # Some videos are guarded more than others. This one is refused more often than the first.
    Check("YouTube video, stricter", {"url": "https://www.youtube.com/watch?v=aircAruvnKk",
                                      "max_height": 144}, _plays_for(1120)),
    Check("YouTube audio", {"url": ZOO, "audio_only": True}, _plays_for(19)),
    Check("X", {"url": "https://x.com/SpaceX/status/1845442658397049011", "max_height": 480},
          _plays_for(59)),
    Check("TikTok", {"url": "https://www.tiktok.com/@barudakhb_/video/6984138651336838402"},
          _plays_for(18)),
    Check("Instagram", {"url": "https://www.instagram.com/reel/Chunk8-jurw/"},
          lambda r: r["videos"][0]["megabytes"] > 0),
    Check("Twitch clip", {"url": "https://clips.twitch.tv/FaintLightGullWholeWheat",
                          "max_height": 480}, _plays_for(32)),
    Check("SoundCloud", {"url": "https://soundcloud.com/jaimemf/youtube-dl-test-video-a-y-baw/s-8Pjrp",
                         "audio_only": True}, _plays_for(10)),
    Check("Streamable", {"url": "https://streamable.com/moo"}, _plays_for(12)),
]  # fmt: skip


@resource("youtube", "yt", "x", "twitter", "tiktok", "instagram", "twitch", "soundcloud", "mp4", "mp3",
          "audio", "clip", "save", checks=CHECKS)  # fmt: skip
def download_video(
    url: Annotated[str, Field(description="Link to the video or the post containing it")],
    max_height: Annotated[
        int, Field(description="Highest resolution to fetch, e.g. 720 or 2160", ge=144)
    ] = 1080,
    audio_only: Annotated[bool, Field(description="Save just the sound, as m4a")] = False,
    folder: Annotated[str | None, Field(description="Where to save; a new folder if empty")] = None,
) -> dict[str, Any]:
    """Download a video from YouTube, X, TikTok, Instagram, Twitch and many other sites.

    Saves an mp4 (or m4a with audio_only) and returns its path. If a post holds several videos,
    up to 10 are saved. Playlists, channels and live broadcasts are not supported. Some sites,
    such as Reddit and Vimeo, need the user to provide a login.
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
            if any(
                (e or {}).get("live_status") in ("is_live", "is_upcoming")
                or (e or {}).get("is_live")
                for e in info.get("entries") or [info]
            ):
                raise ResourceError("That is a live broadcast. It can be downloaded once it ends.")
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
            _assert_plays(path, entry.get("duration"))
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
