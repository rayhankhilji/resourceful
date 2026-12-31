"""Break things on purpose, and make sure nobody is told they worked."""

import json
import os
import subprocess
import sys

import httpx
import imageio_ffmpeg
import pytest
from conftest import picture

from resourceful import health, net, registry
from resourceful.cli import main
from resourceful.registry import BLOCKED_EXIT, Blocked, Check, Resource, ResourceError, use
from resourceful.resources import image_search, video


@pytest.fixture
def fake(monkeypatch):
    """Swap in a resource called 'fake' that runs the given function."""

    def install(fn):
        params = registry.create_model("fake")
        entry = Resource("fake", "Fake.", (), fn, params, ())
        monkeypatch.setitem(registry.all_resources() and registry._resources, "fake", entry)

    return install


def test_every_resource_has_a_live_check():
    assert all(r.checks for r in registry.all_resources().values())
    with pytest.raises(RuntimeError, match="at least one check"):
        registry.resource(checks=[])(dict)


def test_a_crash_becomes_an_explanation(fake):
    fake(lambda: {}["missing"])
    with pytest.raises(ResourceError, match="hit a bug in Resourceful"):
        use("fake")


@pytest.mark.parametrize("content", [None, b""])
def test_missing_or_empty_files_are_never_returned(fake, tmp_path, content):
    path = tmp_path / "x.mp4"
    if content is not None:
        path.write_bytes(content)
    fake(lambda: {"videos": [{"file": str(path)}]})
    with pytest.raises(ResourceError, match="not saved correctly"):
        use("fake")


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    path = tmp_path_factory.mktemp("clip") / "clip.mp4"
    source = "testsrc=duration=20:size=320x240:rate=10"
    command = [imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", source]
    subprocess.run([*command, "-movflags", "+faststart", str(path)], check=True)
    return path.read_bytes()


def test_good_video_passes(clip, tmp_path):
    path = tmp_path / "good.mp4"
    path.write_bytes(clip)
    video._assert_plays(path, 20)
    assert path.exists()


@pytest.mark.parametrize(
    ("damage", "seconds"),
    [
        (lambda data: data[: len(data) // 2], 20),
        (lambda data: data[: len(data) * 99 // 100], 20),
        (lambda data: b"<html>Sorry</html>", 20),
        (lambda data: data, 60),
    ],
    ids=["cut in half", "last 1% missing", "not a video", "too short"],
)
def test_damaged_video_is_caught_and_removed(clip, tmp_path, damage, seconds):
    path = tmp_path / "bad.mp4"
    path.write_bytes(damage(clip))
    with pytest.raises(ResourceError, match="deleted"):
        video._assert_plays(path, seconds)
    assert not path.exists()


def _http(monkeypatch, *statuses):
    monkeypatch.setattr(net.time, "sleep", lambda s: None)
    answers, calls = iter(statuses), []

    def handler(request):
        calls.append(request)
        status = next(answers)
        if status is None:
            raise httpx.ConnectError("down")
        return httpx.Response(status, text="hi")

    return httpx.Client(transport=httpx.MockTransport(handler)), calls


def test_passing_faults_are_retried(monkeypatch):
    http, calls = _http(monkeypatch, None, 503, 200)
    assert net.fetch(http, "https://a.com", 100).text == "hi"
    assert len(calls) == 3


@pytest.mark.parametrize("status", [401, 403, 429])
def test_refusals_are_respected_not_retried(monkeypatch, status):
    http, calls = _http(monkeypatch, status, 200)
    with pytest.raises(Blocked):
        net.fetch_page(http, "https://a.com")
    assert len(calls) == 1


def test_image_search_falls_back_and_says_so(monkeypatch):
    def hit(title):
        return {"title": title, "page": "https://a.com", "image": "https://a.com/1.jpg",
                "width": 900, "height": 600, "license": "by"}  # fmt: skip

    monkeypatch.setattr(image_search, "_web", lambda q, n: [hit("Teams logo")] * 10)
    monkeypatch.setattr(image_search, "_openverse", lambda q, n: [hit("Lighthouse")])
    result = use("image_search", {"query": "lighthouse"})
    assert [r["title"] for r in result["images"]] == ["Lighthouse"]
    assert "open-licence libraries only" in result["warning"]


def _check(site, expect, path="/a.jpg"):
    return health.run_check(
        "collect_images", Check("c", {"urls": [f"{site.url}{path}"]}, expect)
    ).status


def test_health_checks_tell_good_from_bad(site, monkeypatch):
    site.pages["/a.jpg"] = ("image/jpeg", picture(1))
    assert _check(site, lambda r: r["saved"] == 1) == "ok"
    assert _check(site, lambda r: r["saved"] == 2) == "broken"
    assert _check(site, lambda r: r["no such key"]) == "broken"
    assert _check(site, lambda r: True, "/missing.jpg") == "broken"
    monkeypatch.setattr(health, "TIMEOUT", 0.01)
    assert _check(site, lambda r: True) == "broken"


def test_blocked_has_its_own_exit_code(fake, capsys):
    def refuse():
        raise Blocked("no")

    fake(refuse)
    assert main(["use", "fake"]) == BLOCKED_EXIT


def test_report_cannot_be_hijacked_by_page_text():
    outcome = health.Outcome("r", "c", "broken", 1.0, "`| @someone |` <img>")
    row = health.as_markdown([outcome]).splitlines()[4]
    assert row.count("|") == 6
    assert "`'/ @someone /' <img>`" in row


def test_real_stdio_server_with_a_bare_environment():
    """What an MCP client really does: start a process that inherits almost nothing."""
    keep = ("PATH", "SYSTEMROOT", "TEMP", "USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA")
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    version = {"protocolVersion": "2025-06-18", "capabilities": {},
               "clientInfo": {"name": "t", "version": "1"}}  # fmt: skip
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": version},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    with subprocess.Popen(
        [sys.executable, "-m", "resourceful", "mcp"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env=env, text=True, encoding="utf-8",
    ) as process:  # fmt: skip
        for message in messages:
            process.stdin.write(json.dumps(message) + "\n")
        process.stdin.flush()
        # Anything but JSON on stdout would break the connection, and fail here.
        replies = [json.loads(process.stdout.readline()) for _ in range(2)]
        process.stdin.close()
        process.wait(timeout=20)
    assert [t["name"] for t in replies[1]["result"]["tools"]] == ["find", "use"]
