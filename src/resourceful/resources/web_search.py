"""Search the web, and read what it finds in the same step."""

import time
from concurrent.futures import ThreadPoolExecutor
from typing import Annotated, Any, Literal

from pydantic import Field

from ..lib.lazy import Lazy
from ..lib.net import client
from ..lib.pages import read_static
from ..registry import Blocked, Check, ResourceError, resource

ddgs = Lazy("ddgs")
ddgs_errors = Lazy("ddgs.exceptions")

PAGE_LIMIT = 6_000


@resource("google", "bing", "duckduckgo", "internet", "news", "online", "look", "up", "answer",
          "research", "current", "latest", checks=[
    Check("search", {"query": "Fresnel lens lighthouse history"},
          lambda r: len(r["results"]) >= 5 and "fresnel" in str(r["results"]).lower()),
    Check("search and read", {"query": "Python programming language", "read": 2},
          lambda r: any(len(p.get("text", "")) > 500 for p in r["results"])),
])  # fmt: skip
def web_search(
    query: Annotated[str, Field(description="What to look for", min_length=1)],
    count: Annotated[int, Field(description="How many results", ge=1, le=50)] = 10,
    read: Annotated[int, Field(description="Also read this many of the pages", ge=0, le=8)] = 0,
    since: Annotated[
        Literal["any", "day", "week", "month", "year"], Field(description="How recent")
    ] = "any",
) -> dict[str, Any]:
    """Search the web with no key and no account, and optionally read the top pages at once.

    Tries several search engines. For a page that needs JavaScript, follow up with read_page.
    """
    limit = None if since == "any" else since[0]
    found = _search(query, count, limit) or _search(query, count, limit, wait=1)
    if not found:
        raise ResourceError(f"Nothing found for {query!r}. Try fewer or other words.")
    results = [{"title": r["title"], "url": r["href"], "about": r["body"]} for r in found]

    def add_text(result: dict[str, Any]) -> None:
        try:
            result["text"] = read_static(http, result["url"], attempts=1).markdown[:PAGE_LIMIT]
        except Exception as e:  # noqa: BLE001 - one bad page must not lose the search
            result["unread"] = str(e)[:200]

    with client(timeout=10) as http, ThreadPoolExecutor(8) as pool:
        list(pool.map(add_text, results[:read]))
    return {"results": results}


def _search(query: str, count: int, limit: str | None, wait: float = 0) -> list[dict[str, str]]:
    """One search. Engines sometimes answer with an empty page, so nothing found is worth a retry."""
    time.sleep(wait)
    try:
        found = ddgs.DDGS().text(query, max_results=count, timelimit=limit)
    except ddgs_errors.DDGSException as e:
        if "No results" in str(e):
            return []
        raise Blocked(f"The search engines refused this machine for now: {e}") from None
    return [r for r in found if "duckduckgo.com/y.js" not in r["href"]]  # Those are adverts.
