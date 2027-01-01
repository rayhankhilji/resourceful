"""The website and README say what the code says."""

import json
import re
import shutil
import subprocess
import zlib
from pathlib import Path

import pytest

from resourceful import meaning, registry
from resourceful.borrowed import catalogue

ROOT = Path(__file__).parents[1]
PUBLIC = ROOT / "site/public"


def shown() -> dict:
    return json.loads((PUBLIC / "tools.js").read_text("utf-8").removeprefix("window.TOOLS="))


def test_the_site_lists_every_tool():
    names = {t["name"] for t in shown()["tools"]}
    assert names == set(registry.all_resources()) | set(catalogue.all_tools())


def test_every_kind_of_tool_has_a_picture():
    objects = shown()["objects"]
    assert {t["group"] for t in shown()["tools"]} == set(objects)
    for name in objects.values():
        assert (PUBLIC / f"objects/{name}.svg").read_text("utf-8") == (
            ROOT / f"brand/objects/{name}.svg"
        ).read_text("utf-8")


def test_the_readme_has_the_right_numbers():
    text = (ROOT / "README.md").read_text("utf-8")
    built_in, borrowed = len(registry.all_resources()), len(catalogue.all_tools())
    assert f"{built_in} tools built in, and {borrowed} more" in text
    assert all(f"| `{name}` |" in text for name in registry.all_resources())
    for name, count in re.findall(r"alt=\"\"><br>([^<]+)</a><br>(\d+)</td>", text):
        assert int(count) == sum(t.category == name for t in catalogue.all_tools().values()), name


def test_the_search_box_loads_the_meanings_we_ship():
    packed = (PUBLIC / "meaning.bin").read_bytes()
    assert zlib.decompress(packed) == meaning.FILE.read_bytes(), "run scripts/site_data.py"


def in_the_browser(asked: list[str], before: str = "await loadMeanings()") -> list[dict]:
    """What the search box does with each question, run with Node."""
    code = (PUBLIC / "app.js").read_text("utf-8")
    code = code[code.index("const { objects, tools") : code.index("const PICTURES")]
    script = f"""globalThis.window = {{}};
    globalThis.fetch = async path => new Response(require("fs").readFileSync({json.dumps(str(PUBLIC))} + path));
    {(PUBLIC / "tools.js").read_text("utf-8")}
    {code}
    (async () => {{
      {before};
      console.log(JSON.stringify({json.dumps(asked)}.map(q => ({{
        found: find(q).map(t => t.name), scores: match(q).map(([t, score]) => [t.name, score]) }}))));
    }})();"""
    run = subprocess.run(
        ["node", "-"], input=script, capture_output=True, encoding="utf-8", check=True
    )
    return json.loads(run.stdout)


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node")
def test_the_search_box_finds_what_an_agent_finds(monkeypatch):
    monkeypatch.setattr(registry, "learned", dict)  # The site can't know what was made here.
    questions = json.loads((ROOT / "scripts/search/questions.json").read_text("utf-8"))
    asked = [q["q"] for q in questions] + [
        "watch a youtube video", "query my postgres database", "make a diagram", "k8s", "read a pdf",
        "notion", "qwertyuiop", "yt-dlp-mcp", "web_search", "constructor", "show me all the tools",
        "a", "?!", "日本語", "Café menü, naïve résumé", "snake_case & C++ 🎬 𝒳y", "é" * 100, "q" * 100,
    ]  # fmt: skip
    for query, shown in zip(asked, in_the_browser(asked), strict=True):
        matches = registry.match(query)
        assert shown["found"] == [tool.name for tool in registry.find(query)], query
        assert [name for name, _ in shown["scores"]] == [m.name for m in matches], query
        assert [s for _, s in shown["scores"]] == pytest.approx([m.score for m in matches]), query


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node")
def test_the_search_box_works_without_the_meanings():
    video, nothing = in_the_browser(["watch a youtube video", "qwertyuiop"], before="")
    assert video["found"][0] == "watch_video"
    assert nothing["found"] == []
