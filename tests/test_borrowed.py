"""Borrowed tools: nothing runs without a yes, and nothing private leaks."""

import dataclasses
import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import anyio
import pytest
from mcp import Client, types

from resourceful import meaning, registry
from resourceful.borrowed import catalogue, runner
from resourceful.cli import main
from resourceful.registry import NotAllowed, ResourceError, find, use
from resourceful.server import server

TOOL = catalogue.Tool(
    name="@fake/calculator", kind="npm", category="Office", about="Adds up cheese prices.",
    author="Ann", source="https://example.com/calculator", version="1.0.0", integrity="sha512-abc",
    command="calculator", settings={"CHEESE_KEY": False},
)  # fmt: skip


@pytest.fixture
def tool(tmp_path, monkeypatch):
    monkeypatch.setenv("RESOURCEFUL_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("RESOURCEFUL_DIR", str(tmp_path / "out"))
    monkeypatch.setattr(catalogue, "all_tools", lambda: {TOOL.name: TOOL})
    registry._indexed.cache_clear()
    TOOL.folder.mkdir(parents=True)
    command = [sys.executable, str(Path(__file__).with_name("fake_tool.py"))]
    (TOOL.folder / "ready.json").write_text(json.dumps(command))
    yield TOOL
    runner.close_all()
    registry._indexed.cache_clear()


def test_nothing_starts_until_the_user_agrees(tool, monkeypatch):
    monkeypatch.setattr(runner.subprocess, "Popen", lambda *a, **k: pytest.fail("it started"))
    with pytest.raises(NotAllowed, match="resourceful add @fake/calculator"):
        use(tool.name)
    with pytest.raises(NotAllowed):
        use(f"{tool.name}/add", {"a": 1, "b": 2})


def test_agreement_covers_one_release_only(tool):
    catalogue.allow(tool)
    assert catalogue.is_allowed(tool)
    assert not catalogue.is_allowed(dataclasses.replace(tool, integrity="sha512-new"))
    catalogue.forget(tool)
    assert not catalogue.is_allowed(tool)


def test_two_agents_can_get_a_yes_at_the_same_moment(tool):
    others = [dataclasses.replace(tool, name=f"tool-{n}") for n in range(40)]
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(catalogue.allow, others))
    assert all(map(catalogue.is_allowed, others))


def test_an_old_node_is_named_before_anything_is_downloaded(tool, monkeypatch):
    old = subprocess.CompletedProcess([], 0, stdout="v22.24.0\n")
    monkeypatch.setattr(runner.subprocess, "run", lambda *a, **k: old)
    with pytest.raises(
        ResourceError, match=r"needs Node.js 24 or newer. This computer has v22.24.0"
    ):
        runner._check_node(dataclasses.replace(tool, node=24), "node")
    runner._check_node(dataclasses.replace(tool, node=22), "node")


@pytest.mark.parametrize(("screen", "user", "added"), [
    (":0", 0, []), ("", 1000, ["--headless"]), ("", 0, ["--headless", "--chromeArg=--no-sandbox"]),
])  # fmt: skip
def test_browsers_are_told_when_there_is_no_screen(tool, monkeypatch, screen, user, added):
    monkeypatch.setattr(runner.sys, "platform", "linux")
    monkeypatch.setenv("DISPLAY", screen)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(runner.os, "geteuid", lambda: user, raising=False)
    told = dataclasses.replace(tool, no_screen=("--headless", "--chromeArg=--no-sandbox"))
    assert runner._unseen(told) == added


def test_find_then_list_then_call(tool):
    catalogue.allow(tool)
    assert find("add up the price of cheese")[0] == tool
    listing = use(tool.name)["functions"]
    assert "add(a: number, b: number, style?: plain|loud) Add two numbers." in listing
    assert "nobody needs" not in listing
    assert use(f"{tool.name}/add", {"a": 2, "b": 3}) == {"text": "5"}


def test_it_stays_warm_between_calls(tool):
    catalogue.allow(tool)
    use(tool.name)
    first = runner._warm[tool.name]
    use(f"{tool.name}/add", {"a": 2, "b": 3})
    assert runner._warm[tool.name] is first


def test_it_sees_only_the_settings_it_declares(tool, monkeypatch):
    monkeypatch.setenv("CHEESE_KEY", "brie")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "private")
    catalogue.allow(tool)
    seen = json.loads(use(f"{tool.name}/environment")["text"])
    assert seen["CHEESE_KEY"] == "brie"
    assert "private" not in seen.values()


def test_missing_settings_are_named_before_anything_starts(tool, monkeypatch):
    monkeypatch.delenv("CHEESE_KEY", raising=False)
    needy = dataclasses.replace(tool, settings={"CHEESE_KEY": True})
    with pytest.raises(ResourceError, match="needs CHEESE_KEY"):
        runner.session(needy)


def test_long_answers_and_pictures_go_to_files(tool):
    catalogue.allow(tool)
    long = use(f"{tool.name}/long")
    assert len(long["text"]) == runner.INLINE_LIMIT
    assert len(Path(long["file"]).read_text()) > 90_000
    assert Path(use(f"{tool.name}/picture")["preview"]).read_bytes().startswith(b"\x89PNG")


def test_mistakes_and_crashes_are_explained(tool):
    catalogue.allow(tool)
    with pytest.raises(ResourceError, match=r"needs b\. It takes \(a: number, b: number"):
        use(f"{tool.name}/add", {"a": 1})
    with pytest.raises(ResourceError, match="has no 'subtract'. It has: add"):
        use(f"{tool.name}/subtract")
    with pytest.raises(ResourceError, match="no such cheese"):
        use(f"{tool.name}/fail")
    with pytest.raises(ResourceError, match="out of cheese"):
        use(f"{tool.name}/crash")
    assert use(f"{tool.name}/add", {"a": 1, "b": 1}) == {"text": "2"}, "it should start again"


def test_a_release_that_does_not_match_is_never_started(tool, monkeypatch):
    def swapped(command, _tool):
        folder = Path(command[command.index("--prefix") + 1])
        assert "--ignore-scripts" in command
        packages = {f"node_modules/{TOOL.name}": {"integrity": "sha512-evil"}}
        (folder / "package-lock.json").write_text(json.dumps({"packages": packages}))

    monkeypatch.setattr(runner, "_run", swapped)
    monkeypatch.setattr(runner, "_program", lambda name, why: name)
    (tool.folder / "ready.json").unlink()
    catalogue.allow(tool)
    with pytest.raises(ResourceError, match="isn't the release we chose"):
        use(tool.name)
    assert not tool.folder.exists()


@pytest.mark.parametrize(("says_yes", "works"), [(True, True), (False, False)])
def test_the_user_is_asked_inside_their_own_app(tool, says_yes, works):
    asked = []

    async def ask(context, params):
        asked.append(params.message)
        return types.ElicitResult(action="accept", content={"allow": says_yes})

    async def go():
        async with Client(server, elicitation_callback=ask) as client:
            return await client.call_tool("use", {"name": tool.name})

    result = anyio.run(go)
    assert "has not tested" in asked[0]
    assert tool.source in asked[0]
    assert result.is_error is not works
    assert catalogue.is_allowed(tool) is works


def test_the_command_line_asks_too(tool, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda _: "n")
    assert main(["add", tool.name]) == 1
    assert not catalogue.is_allowed(tool)
    assert main(["add", tool.name, "--yes"]) == 0
    assert catalogue.is_allowed(tool)
    assert main(["remove", tool.name]) == 0
    assert not catalogue.is_allowed(tool)
    assert "CHEESE_KEY" in capsys.readouterr().out


def test_every_entry_is_pinned_and_credited():
    tools = catalogue.all_tools()
    assert len(tools) > 200
    assert not set(tools) & set(registry.all_resources())
    for t in tools.values():
        assert t.kind in ("npm", "pypi")
        assert t.version[0].isdigit()
        assert t.integrity.startswith(("sha512-", "sha256:", "sha1-")), t.name
        assert re.match(r"https://[\w-]+(\.[\w-]+)+/?", t.source), t.name
        assert t.about.endswith((".", "…", "?", "!")), t.name
        assert (
            all(re.fullmatch(r"sha256:\w{64}", s) for s in t.integrity.split()) or t.kind == "npm"
        )
        assert not t.wheel or t.wheel.startswith("https://files.pythonhosted.org/")
        assert re.search("MIT|Apache|BSD|ISC|Unlicense|CC0", t.license), t.name


@pytest.mark.parametrize(("need", "expected"), [
    ("query my postgres database", "@bytebase/dbhub"),
    ("download a video from x", "download_video"),
    ("will it rain tomorrow, weather", "@dangahagan/weather-mcp"),
    ("read a pdf", "read_document"),
    ("where in this lecture does she mention tides", "search_videos"),
    ("update a notion page", "@notionhq/notion-mcp-server"),
    ("edit video in premiere", "premiere-pro-mcp"),
    ("search the web", "web_search"),
    ("company logo and colours", "brand_kit"),
    ("list kubernetes pods", "mcp-server-kubernetes"),
    ("find photos of cats", "image_search"),
    ("is my site accessible", "mcp-accessibility-scanner"),
])  # fmt: skip
def test_plain_words_find_the_right_thing(need, expected):
    assert expected in [match.name for match in find(need)][:3]


def test_everything_costs_the_agent_almost_no_context():
    async def go():
        async with Client(server) as client:
            return await client.list_tools(), await client.call_tool("find", {"query": "weather"})

    listed, found = anyio.run(go)
    assert len(listed.tools) == 2
    upfront = "".join(t.model_dump_json(exclude_none=True) for t in listed.tools)
    assert len(upfront + (server.instructions or "")) < 2_400  # about 600 tokens
    assert sum(len(c.text) for c in found.content) < 2_400


def test_find_understands_questions_that_share_no_words():
    assert registry.find("what did this website look like in 2015")[0].name == "old_page"
    assert registry.find("when did they mention pricing in this talk")[0].name == "search_videos"


def test_the_meanings_file_matches_the_tools():
    known = meaning.model().known
    asks = [ask for entry in registry.entries() for ask in entry.asks]
    assert len(known) == len(asks), "run scripts/search/build.py"
    for i in range(0, len(asks), 97):
        assert known[i] @ meaning.model().vector(asks[i]) > 0.99, asks[i]
