"""Run a borrowed command-line program: no shell, no keyboard, in a folder of its own."""

import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import IO, Any

from ..lib.net import discard_if_empty, new_folder
from ..registry import ResourceError
from .catalogue import Tool, home

INLINE_LIMIT = 12_000
LONGEST = 600
# Plain text, and no questions: nobody is there to answer them.
PLAIN = {"CI": "1", "NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "120", "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}  # fmt: skip
COLOUR = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*\x07|[@-Z\\-_])")
TAKES = 'args (a list, as you would type them after its name), input? (text it reads), folder? (where it runs and saves)'  # fmt: skip


def run(tool: Tool, command: list[str], params: dict[str, Any], env: dict[str, str]) -> Any:
    args, text, folder = _checked(tool, params)
    env = env | PLAIN | _helpers(tool, env)
    if not args and text is None:
        return _help(tool, command, env)
    place = new_folder(folder, tool.name)
    before = _files(place)
    try:
        code, out, said = _start(tool, [*command, *args], env, place, text)
    except ResourceError:
        discard_if_empty(place)
        raise
    made = [f for f, about in _files(place).items() if before.get(f) != about]
    if code and not out.strip() and not made:
        discard_if_empty(place)
        raise ResourceError(f"{tool.name} failed: {said.strip()[-1500:] or f'exit code {code}'}")
    result: dict[str, Any] = {"text": out[:INLINE_LIMIT]}
    if len(out) > INLINE_LIMIT:
        whole = place / "printed.txt"
        whole.write_text(out, "utf-8")
        result |= {"file": str(whole), "note": f"Cut to {INLINE_LIMIT} characters. All of it is in the file."}  # fmt: skip
    if code:
        result["exit_code"] = code  # Checkers use this to say that they found something.
    if said.strip():
        result["messages"] = said.strip()[-1500:]
    if made:
        result |= {"folder": str(place), "files": [str(f.relative_to(place)) for f in made[:50]]}
        if len(made) > 50:
            result["files_made"] = len(made)
        pictures = (f for f in made if f.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"))
        if picture := next((f for f in pictures if 0 < f.stat().st_size < 4_000_000), None):
            result["preview"] = str(picture)
    elif not folder and "file" not in result:
        shutil.rmtree(place, ignore_errors=True)
    return result


def _checked(tool: Tool, params: dict[str, Any]) -> tuple[list[str], str | None, str | None]:
    args, text, folder = (params.get(k) for k in ("args", "input", "folder"))
    if isinstance(args, str):
        try:
            args = shlex.split(args, posix=sys.platform != "win32")
        except ValueError as e:
            raise ResourceError(f"args can't be split into words ({e}). Give a list.") from None
    plain = isinstance(args or [], list) and all(
        isinstance(a, str | int | float) for a in args or []
    )
    if set(params) - {"args", "input", "folder"} or not plain:
        raise ResourceError(f"{tool.name} takes {TAKES}. For example {tool.usage}")
    return [str(a) for a in args or []], None if text is None else str(text), folder


def _helpers(tool: Tool, env: dict[str, str]) -> dict[str, str]:
    """What it expects to find on this computer, or a clear word on what is missing."""
    more, path = {}, env.get("PATH", "")
    missing = [n for n in tool.needs if n != "chrome" and not shutil.which(n, path=path)]
    if "ffmpeg" in missing and (ours := _ffmpeg()):
        more["PATH"] = os.pathsep.join((str(ours), path))
        missing.remove("ffmpeg")
    if "chrome" in tool.needs:
        from ..lib.browser import program

        if browser := program():
            more |= dict.fromkeys(
                ("CHROME_PATH", "PUPPETEER_EXECUTABLE_PATH", "CHROME_BIN"), browser
            )
        else:
            missing.append("Chrome")
    if missing:
        raise ResourceError(
            f"{tool.name} needs {', '.join(missing)}, which this computer doesn't have."
        )
    return more


def _ffmpeg() -> Path | None:
    """The copy that comes with Resourceful, under the name other programs look for."""
    import imageio_ffmpeg

    try:
        real = Path(imageio_ffmpeg.get_ffmpeg_exe())
    except RuntimeError:
        return None
    here = home() / "borrowed" / "bin" / ("ffmpeg.exe" if sys.platform == "win32" else "ffmpeg")
    if not here.exists():
        here.parent.mkdir(parents=True, exist_ok=True)
        try:
            here.symlink_to(real)
        except OSError:
            shutil.copy2(real, here)
    return here.parent


def _help(tool: Tool, command: list[str], env: dict[str, str]) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as empty:
        for flag in ("--help", "-h"):
            code, out, said = _start(tool, [*command, flag], env, Path(empty), None, 60)
            if not code and (out + said).strip():
                break
    text = (out.strip() or said.strip())[:INLINE_LIMIT]
    return {"next": f"Call use again with {TAKES}. For example {tool.usage}", "help": text}


def _start(
    tool: Tool,
    command: list[str],
    env: dict[str, str],
    place: Path,
    text: str | None,
    longest: int | None = None,
) -> tuple[int, str, str]:
    """Its exit code, what it printed, and what it said on the side."""
    longest = longest or LONGEST
    apart = {"start_new_session": True} if os.name == "posix" else {}
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as said:
        try:
            process = subprocess.Popen(
                command, env=env, cwd=place, stdout=out, stderr=said,
                stdin=subprocess.DEVNULL if text is None else subprocess.PIPE, **apart,
            )  # fmt: skip
        except OSError as e:
            raise ResourceError(f"{tool.name} could not be started: {e}") from None
        try:
            process.communicate(None if text is None else text.encode(), timeout=longest)
        except subprocess.TimeoutExpired:
            _stop(process)
            raise ResourceError(
                f"{tool.name} was stopped after {longest} seconds. {_read(said)[-500:]}"
            ) from None
        except BaseException:
            _stop(process)
            raise
        return process.returncode, _read(out), _read(said)


def _stop(process: subprocess.Popen) -> None:
    """It, and everything it started."""
    if os.name == "posix":
        os.killpg(process.pid, signal.SIGKILL)
    else:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True, check=False
        )
    process.wait()


def _read(file: IO[bytes], most: int = 20_000_000) -> str:
    file.seek(0)
    return COLOUR.sub("", file.read(most).decode("utf-8", "replace")).replace("\r\n", "\n")


def _files(folder: Path) -> dict[Path, tuple[int, int]]:
    """Every file with its time and size, except in hidden folders, which hold caches."""
    found = {}
    for top, folders, names in os.walk(folder):
        folders[:] = sorted(f for f in folders if f != "node_modules" and f[0] != ".")
        for name in sorted(names):
            file = Path(top) / name
            try:
                about = file.stat()
            except OSError:
                continue
            found[file] = (about.st_mtime_ns, about.st_size)
            if len(found) >= 20_000:
                return found
    return found
