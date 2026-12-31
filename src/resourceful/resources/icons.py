"""Icons from every major open source icon set."""

import json
from concurrent.futures import ThreadPoolExecutor
from html import escape
from typing import Annotated, Any

import httpx
from pydantic import Field

from ..lib.browser import new_page
from ..lib.lazy import Lazy
from ..lib.net import client, fetch, new_folder
from ..registry import Check, ResourceError, resource

playwright = Lazy("playwright.sync_api")

API = "https://api.iconify.design"


def _picture(svgs: list[str], path) -> None:
    cells = "".join(f"<div><b>{i}</b>{svg}</div>" for i, svg in enumerate(svgs, 1))
    style = """body{margin:0;padding:12px;display:grid;grid-template-columns:repeat(8,1fr);gap:8px;
        background:#fff;color:#111;font:12px sans-serif} svg{width:64px;height:64px}
        div{border:1px solid #ddd;border-radius:6px;padding:8px;text-align:center}
        b{display:block;text-align:left;color:#888}"""
    with new_page(900, 300, java_script_enabled=False) as page:
        page.set_content(f"<style>{style}</style>{cells}")
        page.screenshot(path=path, full_page=True)


@resource("icon", "svg", "logo", "symbol", "glyph", "material", "lucide", "tabler", "ui", "design",
          checks=[
    Check("search", {"query": "rocket", "count": 16},
          lambda r: r["saved"] == 16 and r["preview"] and all(i["license"] for i in r["icons"])),
    Check("one set", {"query": "arrow", "count": 5, "icon_set": "tabler"},
          lambda r: {i["set"] for i in r["icons"]} == {"Tabler Icons"}),
])  # fmt: skip
def find_icons(
    query: Annotated[str, Field(description="One or two words, e.g. rocket", min_length=1)],
    count: Annotated[int, Field(description="How many", ge=1, le=96)] = 24,
    icon_set: Annotated[
        str | None,
        Field(description="Stick to one set so icons match, e.g. lucide, tabler, ph, simple-icons"),
    ] = None,
    folder: Annotated[str | None, Field(description="Where to save; a new folder if empty")] = None,
) -> dict[str, Any]:
    """Find open source icons as SVG files, from 200+ sets including Material, Lucide and Tabler.

    Saves the SVGs with each one's licence, plus a numbered picture of them all. Use the
    simple-icons set for company logos.
    """
    params = {"query": query, "limit": max(32, count)} | ({"prefix": icon_set} if icon_set else {})
    try:
        with client() as http:
            found = fetch(http, f"{API}/search", 5_000_000, params=params).json()
            names = found["icons"][:count]
            if not names:
                raise ResourceError(f"No icons for {query!r}. Try one simpler word.")
            with ThreadPoolExecutor(8) as pool:
                svgs = list(pool.map(
                    lambda n: fetch(http, f"{API}/{n.replace(':', '/')}.svg", 1_000_000).text, names
                ))  # fmt: skip
    except httpx.HTTPError as e:
        raise ResourceError(f"The icon library isn't answering: {e}") from None
    target = new_folder(folder, f"{query} icons")
    icons = []
    for i, (name, svg) in enumerate(zip(names, svgs, strict=True), 1):
        prefix = name.split(":")[0]
        details = found["collections"].get(prefix, {})
        file = target / f"{i:02d}-{name.replace(':', '-')}.svg"
        file.write_text(svg, encoding="utf-8")
        icons.append({"name": name, "set": details.get("name", prefix), "file": str(file),
                      "license": details.get("license", {}).get("title", "")})  # fmt: skip
    (target / "manifest.json").write_text(json.dumps(icons, indent=2), encoding="utf-8")
    result: dict[str, Any] = {"folder": str(target), "saved": len(icons), "icons": icons}
    try:
        _picture(svgs, target / "preview.png")
        result["preview"] = str(target / "preview.png")
    except (ResourceError, playwright.Error) as e:
        result["warning"] = f"No preview picture: {escape(str(e))}"
    return result
