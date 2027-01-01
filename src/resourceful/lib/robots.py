"""What a site asks programs to stay away from. Obeyed whenever pages are visited in numbers."""

from urllib.parse import urljoin
from urllib.robotparser import RobotFileParser

import httpx

from ..registry import ResourceError
from .net import fetch

CRAWLER = "Mozilla/5.0 (compatible; site-reader/0.2)"


def robots(http: httpx.Client, root: str) -> tuple[RobotFileParser, list[str]]:
    """The rules, and where the site says its sitemaps are."""
    rules = RobotFileParser()
    try:
        rules.parse(fetch(http, urljoin(root, "/robots.txt"), 1_000_000).text.splitlines())
    except (httpx.HTTPError, ResourceError):
        rules.parse([])
    return rules, rules.site_maps() or [urljoin(root, "/sitemap.xml")]
