"""One value, back through the years, from public archives."""

import re
from typing import TYPE_CHECKING, Annotated, Any

import httpx
from pydantic import Field

from ..lib.net import web_url
from ..registry import Check, ResourceError, resource

if TYPE_CHECKING:
    from ..learning.page import Page
    from ..lib.archive import Copy


CUT_OFF = (
    "The archive stopped answering partway, so some dates are missing. Run the same call again in a "
    "few hours to fill them in. What was already read is kept."
)


def _day(stamp: str) -> str:
    return f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}"


@resource("timeline", "over", "years", "changed", "trend", "price", "track", "past", "graph", "chart",
          "used", "archive", "wayback", "since", "growth", "time", checks=[
    Check("Python versions", {"url": "https://www.python.org/downloads/", "since": "2015", "value": "3.6.3", "until": "20171215", "copies": 5},
          lambda r: (v := [h["value"] for h in r["history"] if h["value"]])[-1] == "3.6.3" and len(v) >= 3 and all(x.startswith("3.") for x in v)),
])  # fmt: skip
def value_history(
    url: Annotated[str, Field(description="The page that shows the value")],
    value: Annotated[str, Field(description="What it says now, copied exactly as shown")],
    since: Annotated[str, Field(description="Earliest year or date, such as 2015")] = "2013",
    until: Annotated[str, Field(description="Latest year or date")] = "",
    copies: Annotated[
        int, Field(description="How many points in time, up to 40", ge=2, le=40)
    ] = 12,
) -> dict[str, Any]:
    """See how one value on a web page changed over the years: a price, a version, a count, a name.

    Show it the value once. It reads old copies of the page from public archives and keeps track of
    the value through redesigns. Entries marked `likely` are not proven. Takes around a minute.
    """
    from ..learning.follow import follow, one_of_many, shown
    from ..learning.page import Page
    from ..lib.archive import Archives

    url = web_url(url)
    since, until = (re.sub(r"\D", "", d) for d in (since, until))
    if not value.strip():
        raise ResourceError("Say what the value is now, copied exactly as the page shows it.")
    archives = Archives()

    class Old:
        def __init__(self, copy: "Copy"):
            self.when, self.link, self._copy = copy.when, copy.link, copy

        def page(self) -> "Page | None":
            try:
                return Page(self._copy.read(), url)
            except (httpx.HTTPError, ResourceError, OSError, IndexError):
                return None  # Damaged or withheld. The others may be fine.

    found, source = archives.copies(url, since, until, copies)
    if not found:
        raise ResourceError(f"No public archive has copies of {url} from then.")

    def between(newer: str, older: str) -> list[Old]:
        try:
            extra, _ = archives.copies(url, older, newer, 4)
        except ResourceError:
            return []
        return [Old(c) for c in extra if older < c.when < newer]

    old = [Old(c) for c in found]
    first = old[0].page()
    said = first and shown(first, value)
    if not said and not until:
        first = _live(url)
        said = first and shown(first, value)
    if not first or not said:
        raise ResourceError(
            f"{value!r} isn't on the newest copy from that time, {_day(found[0].when)} "
            f"({found[0].link}). Give the value as it was then, or leave `until` out to start today."
        )
    if one_of_many(first, said):
        raise ResourceError(
            f"{value!r} is one row in a long list on this page, and rows move. Give a value the "
            "page shows on its own, such as the newest one at the top."
        )
    seen, breaks = follow(first, said, old, between)
    history = [
        {"date": _day(s.when), "value": s.value} | ({"note": s.how} if s.how else {})
        for s in sorted(seen, key=lambda s: s.when)
    ]
    return {
        "url": url,
        "history": history,
        "redesigns": [_day(b) for b in sorted(breaks)],
        "source": source,
        "newest_copy": found[0].link,
        **({"incomplete": CUT_OFF} if archives.refused else {}),
    }


def _live(url: str) -> "Page | None":
    from ..learning.load import Loader

    try:
        with Loader() as load:
            return load.page(url)
    except ResourceError:
        return None
