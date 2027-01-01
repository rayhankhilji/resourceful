"""Copy what the website shows from the code, so the two can't disagree.

uv run python scripts/site_data.py [CHECK_REPORT.txt]
"""

import json
import re
import shutil
import sys
import zlib
from pathlib import Path

from resourceful import meaning, registry, search
from resourceful.borrowed import catalogue

ROOT = Path(__file__).parents[1]
PUBLIC = ROOT / "site/public"
OBJECTS = {
    "Built in": "key", "Documents": "page", "Search and reading": "glass", "Developer docs": "book",
    "Databases": "tin", "Browsers and testing": "flask", "Design and media": "pencil",
    "Image, video and voice models": "camera", "Games and 3D": "die", "Code and builds": "hammer",
    "Cloud and servers": "cloud", "Office and notes": "clip", "Websites and shops": "shop",
    "Public data": "globe", "Science and maps": "compass", "Words and languages": "type",
}  # fmt: skip


def extra(text: str, *already: str) -> str:
    """The words the search also looks at, without the ones the page has anyway."""
    return " ".join(sorted(set(search.words(text)) - set(search.words(" ".join(already)))))


def write_meanings() -> None:
    """What the search box loads once someone uses it: the meanings, and the words of every ask."""
    entries, raw = registry.entries(), meaning.FILE.read_bytes()
    if len(meaning.model().known) != sum(len(e.asks) for e in entries):
        sys.exit("words/meaning.bin is older than the tools. Run scripts/search/build.py first.")
    # Words in a text that counts for at least as much would change nothing.
    asks = []
    for e in entries:
        already = (text for weight, text in e.texts if weight >= (1.5 if e.ours else 2))
        asks.append([len(e.asks), extra(" ".join(e.asks), *already)])
    (PUBLIC / "asks.json").write_text(json.dumps(asks, separators=(",", ":")), "utf-8")
    # Cloudflare doesn't compress binary files, so do it here. Another zlib may pack it differently,
    # which isn't worth a new copy in git.
    packed = PUBLIC / "meaning.bin"
    if not packed.exists() or zlib.decompress(packed.read_bytes()) != raw:
        packed.write_bytes(zlib.compress(raw, 9))


def main() -> None:
    tools = [
        {
            "name": r.name,
            "about": r.summary,
            "group": "Built in",
            "more": " ".join(r.tags),
            "also": r.description.partition("\n\n")[2],
        }
        for r in registry.all_resources().values()
    ]
    tools += [
        {
            "name": t.name,
            "about": t.about,
            "group": t.category,
            "by": t.author,
            "source": t.source,
            "also": extra(" ".join(t.advertises).replace("_", " "), t.about, t.category),
        }
        for t in catalogue.all_tools().values()
    ]
    words = {
        "ignored": " ".join(sorted(search._IGNORED)),
        "vague": " ".join(sorted(search._VAGUE)),
        "same": search._SAME,
    }
    data = {"objects": OBJECTS, "words": words, "tools": tools}
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    (PUBLIC / "tools.js").write_text(f"window.TOOLS={text}\n", "utf-8")
    write_meanings()
    shutil.copytree(ROOT / "brand/objects", PUBLIC / "objects", dirs_exist_ok=True)
    for name in ("crow-standing", "crow-empty"):
        shutil.copy(ROOT / f"brand/{name}.svg", PUBLIC / f"{name}.svg")
    print(len(tools), "tools on the site")
    if len(sys.argv) > 1:
        checks = [
            [m[2], m[3], {"✅": 1, "🚧": 2, "❌": 3}[m[1]]]
            for m in re.finditer(
                r"^(✅|🚧|❌) (\w+): (.+?) \([\d.]+s\)",
                Path(sys.argv[1]).read_text("utf-8"),
                re.MULTILINE,
            )
        ]
        file = PUBLIC / "data.js"
        old = file.read_text("utf-8")
        before, _, after = old.partition('"checks":')
        _, end = json.JSONDecoder().raw_decode(after)
        file.write_text(
            before + '"checks":' + json.dumps(checks, ensure_ascii=False) + after[end:], "utf-8"
        )
        print(sum(c[2] == 1 for c in checks), "of", len(checks), "checks working")


if __name__ == "__main__":
    main()
