"""Documents, web search and searching inside videos, without the internet."""

import io
import zipfile

import pytest

from resourceful.registry import Blocked, ResourceError, use
from resourceful.resources import search_videos as inside
from resourceful.resources.read_document import convert

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
S = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
R = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'


def package(**files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        for name, text in files.items():
            z.writestr(name.replace("__", "/").replace("_DOT_", "."), text)
    return data.getvalue()


@pytest.fixture(autouse=True)
def folders(tmp_path, monkeypatch):
    monkeypatch.setenv("RESOURCEFUL_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("RESOURCEFUL_DIR", str(tmp_path / "out"))


def test_word_keeps_headings_lists_and_tables():
    def p(text, style=""):
        return f"<w:p><w:pPr>{style}</w:pPr><w:r><w:t>{text}</w:t></w:r></w:p>"

    body = (
        p("Plan", '<w:pStyle w:val="Heading2"/>') + p("Buy cheese", "<w:numPr/>")
        + f"<w:tbl><w:tr><w:tc>{p('Item')}</w:tc><w:tc>{p('Cost')}</w:tc></w:tr>"
        + f"<w:tr><w:tc>{p('Brie')}</w:tc><w:tc>{p('4')}</w:tc></w:tr></w:tbl>"
    )  # fmt: skip
    data = package(word__document_DOT_xml=f"<w:document {W}><w:body>{body}</w:body></w:document>")
    kind, text = convert(data)
    assert kind == "word"
    assert text == "## Plan\n\n- Buy cheese\n\n| Item | Cost |\n| --- | --- |\n| Brie | 4 |"


def test_slides_come_in_order():
    slides = {
        f"ppt__slides__slide{i}_DOT_xml": f"<s {A}><a:p><a:r><a:t>Talk {i}</a:t></a:r></a:p></s>"
        for i in (10, 2, 1)
    }
    _, text = convert(package(ppt__presentation_DOT_xml="<x/>", **slides))
    assert text.index("Talk 1\n") < text.index("Talk 2\n") < text.index("Talk 10")


def test_excel_keeps_empty_cells_in_place():
    rows = '<row><c r="A1" t="s"><v>0</v></c><c r="C1"><v>7</v></c></row>'
    data = package(
        xl__workbook_DOT_xml=f'<w {S} {R}><sheets><sheet name="Costs" r:id="q"/></sheets></w>',
        xl___rels__workbook_DOT_xml_DOT_rels='<r><x Id="q" Target="worksheets/sheet1.xml"/></r>',
        xl__sharedStrings_DOT_xml=f"<sst {S}><si><t>Brie</t></si></sst>",
        xl__worksheets__sheet1_DOT_xml=f"<w {S}><sheetData>{rows}</sheetData></w>",
    )
    assert convert(data) == ("excel", "## Costs\n\n| Brie |  | 7 |\n| --- | --- | --- |")


@pytest.mark.parametrize(
    ("data", "says"),
    [
        (b"<html>", "read_page"),
        (b"%PDF-1.7 rubbish", "can't be opened"),
        (package(notes="hi"), "a zip file, not a document"),
        (package(word__document_DOT_xml="<broken"), "damaged"),
        (b"PK rubbish", "damaged"),
    ],
)
def test_files_that_are_not_documents_are_explained(data, says):
    with pytest.raises(ResourceError, match=says):
        convert(data)


def test_a_raised_number_in_a_pdf_is_not_glued_to_the_one_before():
    """10 to the power of 20 must not come out as 1020."""
    draw = b"BT /F 12 Tf 50 100 Td (Cost 10) Tj /F 8 Tf 5 Ts (20) Tj /F 12 Tf 0 Ts ( in 2024) Tj ET"
    parts = [
        b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 200]/Contents 4 0 R/Resources<</Font<</F 5 0 R>>>>>>",
        b"<</Length %d>>stream\n%s\nendstream" % (len(draw), draw),
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]  # fmt: skip
    body = b"".join(b"%d 0 obj%sendobj\n" % (i, p) for i, p in enumerate(parts, 1))
    data = b"%PDF-1.4\n" + body + b"trailer<</Root 1 0 R/Size 6>>\n%%EOF"
    assert "Cost 10^20 in 2024" in convert(data)[1]


def test_a_document_is_read_from_disk_and_saved(tmp_path):
    file = tmp_path / "talk.pptx"
    slide = f"<s {A}><a:p><a:r><a:t>Hello</a:t></a:r></a:p></s>"
    file.write_bytes(package(ppt__presentation_DOT_xml="<x/>", ppt__slides__slide1_DOT_xml=slide))
    result = use("read_document", {"document": str(file)})
    assert result["kind"] == "powerpoint"
    assert "Hello" in result["text"]
    with pytest.raises(ResourceError, match="no file"):
        use("read_document", {"document": str(tmp_path / "gone.pdf")})


def test_web_search_reads_pages_and_survives_a_bad_one(site, monkeypatch):
    site.pages["/a"] = ("text/html", b"<h1>Tides</h1><p>" + b"The moon pulls the sea. " * 40)
    hits = [
        {"title": "Tides", "href": f"{site.url}/a", "body": "moon"},
        {"title": "Gone", "href": f"{site.url}/gone", "body": ""},
    ]
    fake = type("Fake", (), {"text": lambda self, q, **k: hits})
    monkeypatch.setattr("ddgs.DDGS", fake)
    good, bad = use("web_search", {"query": "tides", "read": 2})["results"]
    assert "moon pulls the sea" in good["text"]
    assert "404" in bad["unread"]


def test_web_search_tries_an_empty_page_again_and_drops_adverts(monkeypatch):
    real = {"title": "Tides", "href": "https://example.com", "body": "moon"}
    answers = [[], [{**real, "href": "https://duckduckgo.com/y.js?ad_domain=x"}, real]]
    fake = type("Fake", (), {"text": lambda self, q, **k: answers.pop(0)})
    monkeypatch.setattr("ddgs.DDGS", fake)
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    found = use("web_search", {"query": "tides"})["results"]
    assert [r["url"] for r in found] == ["https://example.com"]


LECTURES = {
    "a.mp3": [
        (0, "Welcome to the course"),
        (30, "The tides follow the moon"),
        (60, "Any questions"),
    ],
    "b.mp3": [(0, "Cheese is made of milk"), (30, "Rennet makes it set"), (60, "Then it ages")],
}


@pytest.fixture
def lectures(monkeypatch):
    def spoken(video):
        if video not in LECTURES:
            raise Blocked("it wants a login")
        return {"title": video, "lines": LECTURES[video]}

    monkeypatch.setattr(inside, "_spoken", spoken)


def test_the_right_moment_in_the_right_video(lectures):
    found = use("search_videos", {"videos": list(LECTURES), "queries": ["moon tides", "the sea"]})
    assert found["searched"] == 2
    first = found["moments"][0]
    assert (first["video"], first["at"]) in {("a.mp3", "0:00"), ("a.mp3", "0:30")}
    assert "moon" in first["said"]
    assert all(m["video"] == "a.mp3" for m in found["moments"])


def test_unreadable_videos_are_listed_not_hidden(lectures):
    found = use("search_videos", {"videos": ["b.mp3", "private.mp3"], "queries": ["rennet"]})
    assert found["moments"][0]["video"] == "b.mp3"
    assert "wants a login" in found["skipped"][0]
    with pytest.raises(Blocked):
        use("search_videos", {"videos": ["private.mp3"], "queries": ["rennet"]})
    nothing = use("search_videos", {"videos": ["b.mp3"], "queries": ["submarines"]})
    assert "Nobody says that" in nothing["note"]


def test_links_open_at_the_moment():
    assert inside._link("https://www.youtube.com/watch?v=abc", 75) == "https://youtu.be/abc?t=75"
    assert inside._link("https://youtu.be/abc", 5) == "https://youtu.be/abc?t=5"
    assert inside._link("https://example.com/v.mp4", 5) == "https://example.com/v.mp4"
