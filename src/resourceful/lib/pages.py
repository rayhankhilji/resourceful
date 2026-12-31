"""Turn a web page into text an agent can read."""

from dataclasses import dataclass

import httpx
from bs4 import BeautifulSoup

from ..registry import ResourceError
from .browser import NoBrowser, new_page, visit
from .lazy import Lazy
from .net import fetch_page

trafilatura = Lazy("trafilatura")

# Less text than this usually means the real content arrives with JavaScript.
THIN = 400
INLINE_LIMIT = 40_000


@dataclass(frozen=True)
class Text:
    url: str
    title: str
    markdown: str
    html: str
    rendered: bool = False


def to_markdown(html: str, url: str) -> str:
    """The main content as Markdown; for pages with no clear main content, everything visible."""
    article = trafilatura.extract(
        html, url=url, output_format="markdown", include_links=True, include_tables=True,
        include_formatting=True, favor_recall=True,
    )  # fmt: skip
    article = article or ""
    everything = trafilatura.html2txt(html) or ""
    return article if len(article) > max(THIN, len(everything) * 0.2) else everything


def _text(html: str, url: str, rendered: bool) -> Text:
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text(strip=True) if soup.title else ""
    markdown = to_markdown(html, url)
    # Extraction often drops the headline of landing pages, which is the most important line.
    heading = soup.find("h1")
    headline = " ".join(heading.get_text(" ").split()) if heading else ""
    if markdown and headline and headline not in markdown:
        markdown = f"# {headline}\n\n{markdown}"
    return Text(url, title, markdown, html, rendered)


def read_static(http: httpx.Client, url: str, attempts: int = 3) -> Text:
    response = fetch_page(http, url, attempts)
    kind = response.headers.get("content-type", "text/html").split(";")[0].strip()
    if kind in ("text/html", "application/xhtml+xml"):
        return _text(response.text, str(response.url), rendered=False)
    if kind.startswith("text/") or kind.endswith(("json", "xml")):
        return Text(str(response.url), "", response.text, "")
    raise ResourceError(f"{url} is a {kind} file, not a page. Download it directly instead.")


def read_rendered(page, url: str) -> Text:
    visit(page, url, scroll=True)
    return _text(page.content(), page.url, rendered=True)


def read(http: httpx.Client, url: str) -> tuple[Text, str | None]:
    """Read a page the quick way, or in a browser if that isn't enough. Returns any warning."""
    text = read_static(http, url)
    if not text.html or len(text.markdown) >= THIN:
        return text, None
    try:
        with new_page() as page:
            rendered = read_rendered(page, url)
    except NoBrowser:
        return text, "This page seems to need JavaScript, but no browser is available to run it."
    return max(rendered, text, key=lambda t: len(t.markdown)), None
