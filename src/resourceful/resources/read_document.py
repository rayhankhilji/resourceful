"""Turn documents into Markdown."""

import io
import re
import zipfile
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree

from pydantic import Field

from ..lib.lazy import Lazy
from ..lib.net import client, fetch, new_folder, slug, web_url
from ..lib.pages import INLINE_LIMIT, to_markdown
from ..registry import Check, ResourceError, resource

pdfium = Lazy("pypdfium2")

MAX_BYTES = 100_000_000
MAX_UNPACKED = 300_000_000
WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
DRAWING = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
SHEET = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
LINKED = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


def _table(rows: list[list[str]]) -> str:
    wide = max((len(r) for r in rows), default=0)
    if not wide:
        return ""
    lines = []
    for row in rows:
        cells = [" ".join(c.split()).replace("|", "\\|") for c in row] + [""] * (wide - len(row))
        lines.append(f"| {' | '.join(cells)} |")
    lines.insert(1, "|" + " --- |" * wide)
    return "\n".join(lines)


RAISED = re.compile(r"(?<=[\w)])[-−–+]?\d")


def _pdf_page(page: Any) -> str:
    """The text of a page, with 10²⁰ as 10^20 and not as 1020."""
    text = page.get_text_range()
    if page.count_chars() == len(text):  # Otherwise places in the text aren't places on the page.
        for at in reversed([m.start() for m in RAISED.finditer(text)]):
            _, low, _, high = page.get_charbox(at - 1)
            _, base, _, top = page.get_charbox(at + (not text[at].isdigit()))
            if top - base < 0.85 * (high - low) and base > low + 0.25 * (high - low) and top > high:
                text = f"{text[:at]}^{text[at:]}"
    return text.replace("\ufffe\r\n", "").replace("\ufffe", "").replace("\r\n", "\n")


def _pdf(data: bytes) -> str:
    try:
        document = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as e:
        raise ResourceError(f"This PDF can't be opened: {e}") from None
    pages = [_pdf_page(page.get_textpage()) for page in document]
    if not "".join(pages).strip():
        raise ResourceError(
            f"This PDF is {len(pages)} pages of pictures with no text in it, probably a scan."
        )
    return "\n\n".join(f"## Page {i}\n\n{text.strip()}" for i, text in enumerate(pages, 1))


def _numbered(names: list[str], pattern: str) -> list[str]:
    found = [(int(m[1]), n) for n in names if (m := re.fullmatch(pattern, n))]
    return [name for _, name in sorted(found)]


def _word(package: zipfile.ZipFile) -> str:
    body = ElementTree.fromstring(package.read("word/document.xml")).find(f"{WORD}body")

    def text(element) -> str:
        out = []
        for node in element.iter():
            if node.tag == f"{WORD}t":
                out.append(node.text or "")
            elif node.tag in (f"{WORD}tab", f"{WORD}br"):
                out.append(" ")
        return "".join(out).strip()

    blocks = []
    for block in body if body is not None else []:
        if block.tag == f"{WORD}tbl":
            rows = block.iter(f"{WORD}tr")
            blocks.append(_table([[text(c) for c in row.iter(f"{WORD}tc")] for row in rows]))
        elif block.tag == f"{WORD}p" and (said := text(block)):
            style = block.find(f"{WORD}pPr/{WORD}pStyle")
            name = style.get(f"{WORD}val", "") if style is not None else ""
            level = re.fullmatch(r"(?:Heading|heading)\s?(\d)", name)
            bullet = block.find(f"{WORD}pPr/{WORD}numPr") is not None
            mark = "# " if name == "Title" else "#" * int(level[1]) + " " if level else ""
            blocks.append((mark or ("- " if bullet else "")) + said)
    return "\n\n".join(blocks)


def _slides(package: zipfile.ZipFile) -> str:
    slides = []
    for i, name in enumerate(_numbered(package.namelist(), r"ppt/slides/slide(\d+)\.xml"), 1):
        paragraphs = ElementTree.fromstring(package.read(name)).iter(f"{DRAWING}p")
        lines = ["".join(t.text or "" for t in p.iter(f"{DRAWING}t")).strip() for p in paragraphs]
        slides.append(f"## Slide {i}\n\n" + "\n\n".join(line for line in lines if line))
    return "\n\n".join(slides)


def _sheets(package: zipfile.ZipFile) -> str:
    names = package.namelist()
    shared = []
    if "xl/sharedStrings.xml" in names:
        for item in ElementTree.fromstring(package.read("xl/sharedStrings.xml")):
            shared.append("".join(t.text or "" for t in item.iter(f"{SHEET}t")))
    links = {
        r.get("Id"): r.get("Target", "").removeprefix("/xl/")
        for r in ElementTree.fromstring(package.read("xl/_rels/workbook.xml.rels"))
    }
    blocks = []
    for sheet in ElementTree.fromstring(package.read("xl/workbook.xml")).iter(f"{SHEET}sheet"):
        name = f"xl/{links.get(sheet.get(LINKED), '')}"
        if name not in names:
            continue
        rows = []
        for row in ElementTree.fromstring(package.read(name)).iter(f"{SHEET}row"):
            cells: list[str] = []
            for cell in row.iter(f"{SHEET}c"):
                column = 0
                for letter in re.match(r"[A-Z]*", cell.get("r", ""))[0]:
                    column = column * 26 + ord(letter) - 64
                cells += [""] * (min(column, 16_384) - 1 - len(cells))
                value = cell.findtext(f"{SHEET}v") or ""
                if cell.get("t") == "s":
                    value = shared[int(value)] if value else ""
                elif cell.get("t") == "inlineStr":
                    value = "".join(t.text or "" for t in cell.iter(f"{SHEET}t"))
                cells.append(value)
            if any(cells):
                rows.append(cells)
        blocks.append(f"## {sheet.get('name')}\n\n{_table(rows)}")
    return "\n\n".join(blocks)


def _book(package: zipfile.ZipFile) -> str:
    listing = next((n for n in package.namelist() if n.endswith(".opf")), None)
    if not listing:
        raise ResourceError("This isn't a readable e-book.")
    book, base = ElementTree.fromstring(package.read(listing)), Path(listing).parent
    files = {
        i.get("id"): unquote(i.get("href", "")) for i in book.iter() if i.tag.endswith("}item")
    }
    order = [files.get(i.get("idref")) for i in book.iter() if i.tag.endswith("}itemref")]
    chapters = [(base / name).as_posix() for name in order if name]
    have = set(package.namelist())
    return "\n\n".join(
        to_markdown(package.read(c).decode("utf-8", "replace"), "") for c in chapters if c in have
    )


def convert(data: bytes) -> tuple[str, str]:
    """The kind of document, judged by what is in it rather than its name, and its text."""
    if data[:1024].lstrip().startswith(b"%PDF"):
        return "pdf", _pdf(data)
    if not data.startswith(b"PK"):
        raise ResourceError(
            "This isn't a PDF, Word, PowerPoint, Excel or EPUB file. For a web page use read_page. "
            "Old .doc, .ppt and .xls files have to be saved in the newer format first."
        )
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as package:
            if sum(f.file_size for f in package.infolist()) > MAX_UNPACKED:
                raise ResourceError("This file unpacks to over 300 MB, so it was not opened.")
            names = set(package.namelist())
            for kind, sign, reader in (
                ("word", "word/document.xml", _word),
                ("powerpoint", "ppt/presentation.xml", _slides),
                ("excel", "xl/workbook.xml", _sheets),
                ("epub", "META-INF/container.xml", _book),
            ):
                if sign in names:
                    return kind, reader(package)
    except (zipfile.BadZipFile, ElementTree.ParseError, KeyError) as e:
        raise ResourceError(f"This file is damaged or locked with a password: {e}") from None
    raise ResourceError("This is a zip file, not a document.")


@resource("pdf", "word", "docx", "powerpoint", "pptx", "slides", "excel", "xlsx", "epub", "ebook",
          "book", "convert", "markdown", "report", "paper", "extract", "text", checks=[
    Check("PDF from a link", {"document": "https://arxiv.org/pdf/1706.03762"},
          lambda r: "Attention" in r["text"] and r["kind"] == "pdf"),
])  # fmt: skip
def read_document(
    document: Annotated[str, Field(description="Link to a document, or its path")],
    folder: Annotated[str | None, Field(description="Where to save; a new folder if empty")] = None,
) -> dict[str, Any]:
    """Read a PDF, Word, PowerPoint, Excel or EPUB file as Markdown, from a link or a path.

    Tables stay tables, and pages, slides and sheets are labelled.
    """
    path = Path(document).expanduser()
    if re.match(r"https?://", document) or not path.is_file():
        if path.is_absolute() or document.startswith(("~", ".")):
            raise ResourceError(f"There is no file at {path}")
        url = web_url(document)
        with client(timeout=60) as http:
            data = fetch(http, url, MAX_BYTES).content
        title = Path(unquote(urlsplit(url).path)).stem or "document"
    else:
        data, title = path.read_bytes(), path.stem
    kind, text = convert(data)
    file = new_folder(folder, title) / f"{slug(title)}.md"
    file.write_text(text, encoding="utf-8")
    result = {"kind": kind, "characters": len(text), "file": str(file)}
    if len(text) > INLINE_LIMIT:
        result["note"] = f"Cut to {INLINE_LIMIT} characters here. The file has everything."
    return result | {"text": text[:INLINE_LIMIT]}
