"""Refresh the list of endings under which anyone can have a name, such as co.uk and github.io.

Run it now and then, before a release: python scripts/suffixes.py
"""

import gzip
from pathlib import Path

import httpx

SOURCE = "https://publicsuffix.org/list/public_suffix_list.dat"
TARGET = Path(__file__).parents[1] / "src/resourceful/lib/suffixes.txt.gz"
NOTICE = f"""\
// This is the Public Suffix List, shortened to its rules, one on each line.
// The full list, which is its source code form, is at {SOURCE}
"""


def pack(text: str) -> bytes:
    """The list with its licence and version, but without the other comments."""
    head, _, _ = text.partition("// Instructions on pulling")
    if "Mozilla Public" not in head or "VERSION" not in head:
        raise SystemExit("The list doesn't begin with its licence any more. Look at it first.")
    rules = [line.split()[0] for line in text.splitlines() if line[:2] not in ("", "//")]
    if len(rules) < 9000:
        raise SystemExit(f"Only {len(rules)} rules. Something is wrong with this list.")
    plain = sorted({r if r.isascii() else r.encode("idna").decode() for r in rules})
    return gzip.compress("\n".join([head.strip(), NOTICE, *plain]).encode(), 9, mtime=0)


if __name__ == "__main__":
    answer = httpx.get(SOURCE, timeout=60, follow_redirects=True).raise_for_status()
    TARGET.write_bytes(pack(answer.text))
    print(f"{TARGET.name}: {TARGET.stat().st_size // 1000} KB")
