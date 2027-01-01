"""Prove that every resource works, by using it for real and checking what comes back."""

import json
import os
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from .registry import BLOCKED_EXIT, Check, all_resources

TIMEOUT = 180
ICONS = {"ok": "✅", "blocked": "🚧", "broken": "❌"}
MEANING = {
    "ok": "works",
    "blocked": "the site refused this machine; the code may be fine",
    "broken": "needs fixing",
}


@dataclass(frozen=True)
class Outcome:
    resource: str
    check: str
    status: str
    seconds: float
    detail: str = ""


def run_check(resource: str, check: Check) -> Outcome:
    """Run in a separate process, exactly as a user would, so a hang or crash stays contained."""
    command = [sys.executable, "-m", "resourceful", "use", resource]
    command += ["--json", json.dumps(check.params)]
    started = time.monotonic()

    def outcome(status: str, detail: str = "") -> Outcome:
        elapsed = round(time.monotonic() - started, 1)
        return Outcome(resource, check.name, status, elapsed, " ".join(detail.split())[:400])

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        try:
            done = subprocess.run(
                [*command, "--dir", folder],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=TIMEOUT,
                stdin=subprocess.DEVNULL,
                # Nothing remembered from before, which could hide that a site stopped working.
                env=os.environ | {"RESOURCEFUL_HOME": str(Path(folder) / "home")},
                check=False,
            )
        except subprocess.TimeoutExpired:
            return outcome("broken", f"Gave up after {TIMEOUT} seconds")
        if done.returncode == BLOCKED_EXIT:
            return outcome("blocked", done.stderr)
        if done.returncode:
            return outcome("broken", done.stderr[-400:])
        try:
            result = json.loads(done.stdout)
            good = check.expect(result)
        except Exception as e:  # noqa: BLE001 - malformed results are what we are here to catch
            return outcome("broken", f"Unexpected result: {type(e).__name__}: {e}")
        if not good:
            return outcome("broken", f"Ran, but the result is wrong: {done.stdout[:300]}")
        return outcome("ok", result.get("warning", ""))


def run_checks(names: list[str] | None = None) -> list[Outcome]:
    jobs = [
        (r.name, check)
        for r in all_resources().values()
        if not names or r.name in names
        for check in r.checks
    ]
    with ThreadPoolExecutor(4) as pool:
        return list(pool.map(lambda job: run_check(*job), jobs))


def as_text(outcomes: list[Outcome]) -> str:
    lines = []
    for o in outcomes:
        lines.append(f"{ICONS[o.status]} {o.resource}: {o.check} ({o.seconds}s)")
        if o.detail:
            lines.append(f"     {o.detail}")
    working = sum(o.status == "ok" for o in outcomes)
    lines.append(f"\n{working} of {len(outcomes)} working")
    return "\n".join(lines)


def as_markdown(outcomes: list[Outcome]) -> str:
    working = sum(o.status == "ok" for o in outcomes)
    lines = [f"**{working} of {len(outcomes)} checks working**", ""]
    lines += ["| | Resource | Check | Time | Detail |", "|---|---|---|---|---|"]
    for o in outcomes:
        # Details can quote web pages, so keep them from being read as markup or mentions.
        detail = o.detail.replace("`", "'").replace("|", "/")
        detail = f"`{detail}`" if detail else ""
        lines.append(
            f"| {ICONS[o.status]} | `{o.resource}` | {o.check} | {o.seconds}s | {detail} |"
        )
    lines += ["", " · ".join(f"{ICONS[s]} {MEANING[s]}" for s in ICONS)]
    return "\n".join(lines)
