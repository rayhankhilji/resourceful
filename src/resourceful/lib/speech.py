"""Speech to text, on this machine, with Whisper."""

import subprocess
from pathlib import Path

import imageio_ffmpeg

from ..registry import ResourceError

MODELS = {"fast": "base", "best": "small"}


def load(quality: str = "fast"):
    from faster_whisper import WhisperModel  # slow to import, so only when needed

    try:
        return WhisperModel(MODELS[quality], device="cpu", compute_type="int8")
    except Exception as e:
        raise ResourceError(f"The speech model could not be downloaded: {e}") from e


def transcribe(path: Path, quality: str) -> tuple[str, list[tuple[float, str]]]:
    """Returns the language and (start second, text) pairs."""
    import numpy as np

    ffmpeg = [imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-nostdin", "-i", str(path)]
    audio = subprocess.run(
        [*ffmpeg, "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
        capture_output=True, check=False,
    ).stdout  # fmt: skip
    if not audio:
        raise ResourceError("There is no sound in this video to transcribe.")
    model, sound = load(quality), np.frombuffer(audio, np.float32)
    segments, info = model.transcribe(sound, vad_filter=True)
    found = [(s.start, s.text.strip()) for s in segments]
    if not found:
        # The filter drops singing. Listen again without it, keeping only what sounds like words.
        segments, info = model.transcribe(sound, condition_on_previous_text=False)
        found = [(s.start, s.text.strip()) for s in segments if s.no_speech_prob < 0.5]
    return info.language, found
