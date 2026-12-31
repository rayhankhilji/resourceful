"""The website and README say what the code says."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from resourceful import registry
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


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node")
def test_the_search_box_finds_what_an_agent_finds():
    asked = [
        "watch a youtube video", "query my postgres database", "make a diagram", "photos of lighthouses",
        "weather forecast", "read a pdf", "test a page for accessibility", "k8s", "edit an excel spreadsheet",
        "search the web", "notion", "play chess", "qwertyuiop",
    ]  # fmt: skip
    code = (PUBLIC / "app.js").read_text("utf-8")
    code = code[code.index("const { objects, tools }") : code.index("const PICTURES")]
    script = f"globalThis.window={{}};{(PUBLIC / 'tools.js').read_text('utf-8')}{code}"
    script += f";console.log(JSON.stringify({json.dumps(asked)}.map(q=>match(q).map(t=>t.name))))"
    run = subprocess.run(
        ["node", "-"], input=script, capture_output=True, encoding="utf-8", check=True
    )
    for query, names in zip(asked, json.loads(run.stdout), strict=True):
        assert names == [match.name for match in registry.find(query)], query
