"""Let an agent watch and listen to a video."""

import json
import re
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Annotated, Any, Literal

import imageio_ffmpeg
from PIL import Image
from pydantic import Field

from ..lib import speech
from ..lib.images import contact_sheet
from ..lib.lazy import Lazy
from ..lib.net import new_folder, slug, web_url
from ..lib.pages import INLINE_LIMIT
from ..registry import Check, ResourceError, resource
from .video import ZOO, base_options, download_video, explain, media_length

yt_dlp = Lazy("yt_dlp")

Segments = list[tuple[float, str]]
FORMATS = ("json3", "vtt", "srt")
VIDEO_HELP = "Link to a video on any supported site, or the path of a video or audio file"


def clock(seconds: float) -> str:
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"


def parse_captions(body: str, kind: str) -> Segments:
    if kind == "json3":
        events = json.loads(body).get("events", [])
        lines = [(e.get("tStartMs", 0) / 1000, "".join(s.get("utf8", "") for s in e.get("segs", [])))
                 for e in events]  # fmt: skip
    else:  # vtt and srt differ only in details
        lines = []
        stamp = re.compile(r"(?:(\d+):)?(\d+):(\d+)[.,](\d+)\s*-->")
        for block in re.split(r"\n\s*\n", body.replace("\r\n", "\n")):
            if match := stamp.search(block):
                hours, minutes, seconds, fraction = match.groups()
                start = int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds)
                text = " ".join(block[match.end() :].split("\n")[1:])
                lines.append((start + float(f"0.{fraction}"), re.sub(r"<[^>]+>", "", text)))
    clean = [(start, " ".join(text.split())) for start, text in lines]
    return [(start, text) for start, text in clean if text]


def _pick(tracks: dict[str, Any], language: str | None) -> str | None:
    """The first caption track in a language that comes in a format we can read."""
    for code, formats in tracks.items():
        matches = not language or code.split("-")[0] == language.split("-")[0]
        if matches and any(track.get("ext") in FORMATS for track in formats):
            return code
    return None


def _captions(url: str, language: str | None) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """The video's details, and its own captions if it has any."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
        options = base_options() | {
            "noplaylist": True,
            "playlist_items": "1",
            "skip_download": True,
            "subtitlesformat": "/".join(FORMATS),
            "outtmpl": str(Path(temporary) / "captions.%(ext)s"),
        }
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                info = ydl.extract_info(url, download=False)
                info = next(iter(info.get("entries") or [info]), None) or {}
                spoken = info.get("language")
                manual = info.get("subtitles") or {}
                automatic = info.get("automatic_captions") or {}
                # Automatic captions include machine translations. Only the original is any good.
                original = {
                    k: v for k, v in automatic.items() if k.endswith("-orig") or k == spoken
                }
                code = (
                    _pick(manual, language or spoken)
                    or _pick(original, language)
                    or _pick(manual, None)
                    or _pick(original, None)
                )
                if code:
                    ydl.params |= {
                        "writesubtitles": code in manual,
                        "writeautomaticsub": code not in manual,
                        "subtitleslangs": [re.escape(code)],
                    }
                    ydl.process_ie_result(info, download=True)
        except yt_dlp.utils.YoutubeDLError as e:
            raise explain(e) from None
        for file in Path(temporary).glob("captions.*"):
            kind = file.suffix[1:]
            segments = parse_captions(file.read_text("utf-8", "replace"), kind)
            if segments:
                source = "captions" if code in manual else "automatic captions"
                return info, {"language": code, "source": source, "segments": segments}
    return info, None


def _local(video: str) -> Path | None:
    if re.match(r"https?://", video):
        return None
    path = Path(video).expanduser()
    if path.is_file():
        return path.resolve()
    if path.is_absolute() or video.startswith(("~", ".")):
        raise ResourceError(f"There is no file at {path}")
    return None


def _listen(path: Path, quality: str) -> dict[str, Any]:
    language, segments = speech.transcribe(path, quality)
    return {"language": language, "source": "speech recognition", "segments": segments}


def paragraphs(segments: Segments, every: float = 30) -> str:
    """Join captions into timestamped lines of about half a minute."""
    lines: list[tuple[float, list[str]]] = []
    for start, text in segments:
        if not lines or start - lines[-1][0] >= every:
            lines.append((start, []))
        lines[-1][1].append(text)
    return "\n".join(f"[{clock(start)}] {' '.join(texts)}" for start, texts in lines)


@resource("youtube", "yt", "subtitles", "captions", "speech", "text", "transcribe", "podcast",
          "summarize", "audio", "said", "talk", "words", checks=[
    Check("YouTube captions", {"video": ZOO}, lambda r: "elephants" in r["text"]),
    Check("TED talk", {"video": "https://www.ted.com/talks/candace_parker_how_to_break_down_"
                                "barriers_and_not_accept_limits"},
          lambda r: r["source"] == "captions" and len(r["text"]) > 3000),
    Check("no captions, so listen", {"video": "https://clips.twitch.tv/FaintLightGullWholeWheat"},
          lambda r: r["source"] == "speech recognition" and len(r["text"]) > 50),
])  # fmt: skip
def video_transcript(
    video: Annotated[str, Field(description=VIDEO_HELP)],
    language: Annotated[
        str | None, Field(description="Preferred caption language, e.g. en; original if empty")
    ] = None,
    quality: Annotated[
        Literal["fast", "best"],
        Field(description="For videos without captions: 'best' is about 3x slower, more accurate"),
    ] = "fast",
    folder: Annotated[str | None, Field(description="Where to save; a new folder if empty")] = None,
) -> dict[str, Any]:
    """Get what is said in any video or audio, as text with timestamps.

    Uses the video's own captions when there are any. Otherwise it downloads the sound and
    transcribes it on this machine, so it also works for X, TikTok, podcasts and local files.
    """
    path = _local(video)
    if path:
        info, spoken = {"title": path.stem}, _listen(path, quality)
    else:
        url = web_url(video)
        info, spoken = _captions(url, language)
        if not spoken:
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
                audio = download_video(url, audio_only=True, folder=temporary)["videos"][0]
                spoken = _listen(Path(audio["file"]), quality)
    if not spoken["segments"]:
        raise ResourceError("No speech was found in this video. Use watch_video to look at it.")
    text = paragraphs(spoken["segments"])
    title = info.get("title") or "video"
    file = new_folder(folder, f"{title} transcript") / f"{slug(title)}.txt"
    file.write_text(text, encoding="utf-8")
    result = {"title": title, "author": info.get("uploader"), "seconds": info.get("duration"),
              "language": spoken["language"], "source": spoken["source"], "file": str(file)}  # fmt: skip
    if language and spoken["language"].split("-")[0] != language.split("-")[0]:
        result["warning"] = f"Not available in {language!r}, so this is the original language."
    if len(text) > INLINE_LIMIT:
        result["note"] = f"Cut to {INLINE_LIMIT} characters here. The file has everything."
    return result | {"text": text[:INLINE_LIMIT]}


def _frame(video: Path, second: float, target: Path) -> bool:
    ffmpeg = [imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-nostdin", "-y"]
    subprocess.run(
        [*ffmpeg, "-ss", f"{second:.2f}", "-i", str(video), "-frames:v", "1",
         "-vf", "scale='min(1280,iw)':-2", "-q:v", "3", str(target)],
        capture_output=True, check=False,
    )  # fmt: skip
    return target.is_file() and target.stat().st_size > 0


@resource("see", "frames", "look", "visual", "clip", "youtube", "tiktok", "screen", "recording",
          "analyze", "happens", "screenshots", checks=[
    Check("YouTube", {"video": ZOO, "frames": 6},
          lambda r: len(r["frames"]) == 6 and "elephants" in r["transcript"]),
    Check("X", {"video": "https://x.com/SpaceX/status/1845442658397049011", "frames": 9,
                "listen": False}, lambda r: len(r["frames"]) == 9),
])  # fmt: skip
def watch_video(
    video: Annotated[str, Field(description=VIDEO_HELP)],
    frames: Annotated[int, Field(description="How many moments to look at", ge=1, le=48)] = 16,
    start: Annotated[float, Field(description="Begin at this second", ge=0)] = 0,
    end: Annotated[float | None, Field(description="Stop at this second; the end if empty")] = None,
    listen: Annotated[bool, Field(description="Also get what is said")] = True,
    folder: Annotated[str | None, Field(description="Where to save; a new folder if empty")] = None,
) -> dict[str, Any]:
    """Watch a video: see evenly spaced frames in one picture and read what is said.

    Each frame is labelled with its time. To look closer at a moment, call again with start and
    end around it, passing the returned `file` so nothing is downloaded twice. Works on screen
    recordings and other local files too.
    """
    path, title, spoken = _local(video), None, None
    if path:
        title = path.stem
        target = new_folder(folder, f"{title} frames")
    else:
        url = web_url(video)
        if listen:
            _, spoken = _captions(url, None)
        saved = download_video(url, max_height=720, folder=folder)
        path, title = Path(saved["videos"][0]["file"]), saved["videos"][0]["title"]
        target = Path(saved["folder"])
    length = media_length(path)
    stop = min(end or length, length)
    if start >= stop:
        raise ResourceError(
            f"The video is {length:.0f} seconds long, so start must be before that."
        )

    times = [start + (i + 0.5) * (stop - start) / frames for i in range(frames)]
    files = [target / f"frame-{i:02d}-{clock(t).replace(':', '-')}.jpg"
             for i, t in enumerate(times, 1)]  # fmt: skip
    with ThreadPoolExecutor(4) as pool:
        made = list(pool.map(lambda job: _frame(path, *job), zip(times, files, strict=True)))
    shots = [(t, f) for t, f, ok in zip(times, files, made, strict=True) if ok]
    if not shots:
        raise ResourceError("This file has no picture. Use video_transcript for the sound.")
    pictures = []
    for _, file in shots:
        with Image.open(file) as image:
            pictures.append(image.convert("RGBA"))
    sheet = target / "contact-sheet.jpg"
    wide = 4 if len(shots) > 9 else 3
    contact_sheet(pictures, [clock(t) for t, _ in shots], wide, (1560 // wide, 900 // wide)).save(
        sheet, quality=85
    )

    result: dict[str, Any] = {"title": title, "seconds": round(length), "file": str(path)}
    if listen:
        if not spoken:
            try:
                spoken = _listen(path, "fast")
            except ResourceError as e:
                spoken = {"source": str(e), "segments": []}
        said = [(s, text) for s, text in spoken["segments"] if start - 5 <= s <= stop]
        result["transcript_source"] = spoken["source"]
        result["transcript"] = paragraphs(said, 15)[:INLINE_LIMIT] or "(no speech)"
    result["frames"] = [{"at": clock(t), "second": round(t, 1), "file": str(f)} for t, f in shots]
    return result | {"preview": str(sheet)}
