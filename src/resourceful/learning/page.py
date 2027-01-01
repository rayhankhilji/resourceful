"""A web page as flat arrays: elements, text chunks and embedded JSON. Nothing here runs page code."""

import json
import re
import unicodedata
from bisect import bisect_left
from collections import Counter, defaultdict
from contextlib import contextmanager
from functools import lru_cache
from itertools import islice
from math import isfinite
from time import monotonic
from urllib.parse import urljoin

import lxml.etree
import lxml.html

from ..registry import ResourceError

MOST_ELEMENTS = 400_000  # About 300 MB of memory. The longest real pages have 300,000.
MOST_ATTRIBUTES = 2000  # On one element. The parser's work grows with the square of these.
DEEPEST = 1000  # Elements inside elements. Browsers stop at 512, the parser at 2048.
DEEPEST_DATA = 60  # Lists and objects inside each other, in JSON.
MOST_CLASSES = 5000  # characters
NUMBERED = " #"  # "type #2" is the second of two columns with the heading "type"
MOST_COVERED = 1_000_000  # Places in all the tables. One cell can claim to cover a million.
LONGEST = 20  # seconds to read one page with one recipe
SKIP = {"script", "style", "noscript", "template", "svg", "iframe"}
INLINE = {
    "a", "abbr", "b", "bdi", "bdo", "cite", "code", "em", "font", "i", "kbd", "mark", "q", "s",
    "small", "span", "strong", "sub", "sup", "time", "u", "var", "wbr", "data", "label",
}  # fmt: skip
WS = re.compile(r"\s+")
NUMBER = re.compile(r"\d[\d,.]*\d|\d")
# "24 301 stars": spaces join digits only if the whole text is one number in groups of three.
GROUPED = re.compile(r"\D{0,12}?([1-9]\d{0,2}(?: \d{3})+(?:[.,]\d{1,2})?)\D{0,12}")
ASSIGN = re.compile(
    r"(?<![\w$.])(?:(?:var|let|const)\s+|window\.|self\.|globalThis\.)"
    r"([A-Za-z_$][\w$.]{0,80})\s*=\s*(?=[\[{])"
)
ATTRIBUTE = rb"""[\s/]*+[^\s/>][^\s/>=]*+(?:\s*+=\s*+(?:"[^"]*+"?|'[^']*+'?|[^\s>"'][^\s>]*+)?)?+"""
ATTRIBUTES = re.compile(ATTRIBUTE)
TAG = re.compile(rb"<[a-zA-Z][^\s>/]*+(?:" + ATTRIBUTE + rb")*+")
NOTE = re.compile(r"\[\w{1,3}\]")  # Wikipedia's footnote marks
HIDDEN = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u200e\u200f\u2060\ufeff\u00ad"))
HIDDEN |= dict.fromkeys(range(0xD800, 0xE000))  # half an emoji, cut in two by a script


@lru_cache(
    maxsize=1000, typed=True
)  # Learning reads the same few pieces of text many thousands of times.
def norm(text) -> str:
    """The one way text is compared and returned: whitespace collapsed, invisible characters gone."""
    if not text:
        return ""
    text = str(text)
    if not text.isascii():
        text = unicodedata.normalize("NFC", text.translate(HIDDEN)).replace("\u00a0", " ")
    return WS.sub(" ", text).strip()


def number(text):
    """'£1,234.50' -> 1234.5; None if there is no number. Handles 1.234,50 when unambiguous."""
    found = numbers(text)
    return found[0][0] if found else None


def _num(s, before=""):
    s = s.replace(" ", "")
    if "," in s and "." in s:
        s = (
            s.replace(".", "").replace(",", ".")
            if s.rfind(",") > s.rfind(".")
            else s.replace(",", "")
        )
    elif "," in s:
        s = (
            s.replace(",", "")
            if re.fullmatch(r"\d{1,3}(,\d{2,3})*,\d{3}", s)
            else s.replace(",", ".")
        )
    elif s.count(".") > 1:
        s = s.replace(".", "")
    try:
        value = float(s)
    except ValueError:
        return None
    if not isfinite(value):
        return None
    if re.search(r"(?:^|[\s(£$€])[-\u2212]$|^[-\u2212][£$€]?$", before):
        value = -value
    return int(value) if value.is_integer() else value


def numbers(text):
    """Every number in a text, with where it starts and ends."""
    whole = GROUPED.fullmatch(text)
    spans = [whole.span(1)] if whole else [m.span() for m in NUMBER.finditer(text)]
    found = [(_num(text[a:b], text[max(0, a - 3) : a]), a, b) for a, b in spans]
    return [f for f in found if f[0] is not None]


class Page:
    """els[i] in document order; last[i] is the last descendant; chunks are the text pieces."""

    def __init__(self, html, url="", xhr=None):
        self.url = url
        self.xhr = xhr or {}  # {url: parsed json}
        if html[:2] in (b"\xff\xfe", b"\xfe\xff"):
            html = html.decode("utf-16", "replace")
        if isinstance(html, str):
            html = html.encode("utf-8", "replace")
            _refuse_too_many(html)
            parser = lxml.html.HTMLParser(
                encoding="utf-8", remove_comments=True, remove_pis=True, huge_tree=True
            )
        else:
            _refuse_too_many(html)
            parser = lxml.html.HTMLParser(remove_comments=True, remove_pis=True, huge_tree=True)
        try:
            root = lxml.html.document_fromstring(html or b"<html></html>", parser=parser)
        except (lxml.etree.LxmlError, ValueError):
            root = lxml.html.document_fromstring(b"<html><body></body></html>")
        self.base = url
        self.els, self.last, self.parent, self.tag = [], [], [], []
        self.chunks, self.owner, self.sep = [], [], []
        self.c0, self.c1 = [], []
        self.by_tag, self.by_class, self.by_id = {}, {}, {}
        self._attr = {}
        self._text = {}
        self._labels = None
        self._said = None
        self._opens = None
        self._bag = None
        self._id_heads = None
        self._grids = {}
        self._columns = None
        self._covered = 0
        self._cell_labels = {}
        self._start = {}
        self._spans = {}
        self._until = None
        self._json = None
        self.scripts = []
        self._walk(root)

    def _walk(self, root):
        els, last, parent, tags = self.els, self.last, self.parent, self.tag
        chunks, owner, sep, c0, c1 = self.chunks, self.owner, self.sep, self.c0, self.c1
        gap, deep = True, 0

        def add(text, who):
            nonlocal gap
            if text and not text.isspace():
                chunks.append(text)
                owner.append(who)
                sep.append(gap)
                gap = False
            elif text:
                gap = True

        stack = [(root, -1, False)]
        while stack:
            el, up, done = stack.pop()
            if done:
                i = up
                deep -= 1
                last[i] = len(els) - 1
                c1[i] = len(chunks)
                if tags[i] not in INLINE:
                    gap = True
                if el.tail and parent[i] >= 0:
                    add(el.tail, parent[i])
                continue
            tag = el.tag
            if not isinstance(tag, str):
                if el.tail and up >= 0:
                    add(el.tail, up)
                continue
            if tag == "base" and el.get("href") and self.base == self.url:
                self.base = urljoin(self.url, el.get("href"))
            if tag in SKIP:
                if tag == "script":
                    self.scripts.append(el)
                if el.tail and up >= 0:
                    add(el.tail, up)
                continue
            i, deep = len(els), deep + 1
            if i >= MOST_ELEMENTS or deep > DEEPEST:
                raise _too_big()
            els.append(el)
            last.append(i)
            parent.append(up)
            tags.append(tag)
            c0.append(len(chunks))
            c1.append(0)
            self.by_tag.setdefault(tag, []).append(i)
            cls = el.get("class")
            if cls and len(cls) <= MOST_CLASSES:
                for c in dict.fromkeys(cls.split()):
                    self.by_class.setdefault(c, []).append(i)
            name = el.get("id")
            if name:
                self.by_id.setdefault(name, i)
            if tag not in INLINE:
                gap = True
            stack.append((el, i, True))
            if el.text:
                add(el.text, i)
            stack.extend((child, i, False) for child in reversed(el))

    # --- text

    def join(self, a, b):
        chunks, sep = self.chunks, self.sep
        return norm("".join((" " + chunks[k]) if sep[k] else chunks[k] for k in range(a, b)))

    def text(self, i):
        got = self._text.get(i)
        if got is None:
            got = self._text[i] = self.join(self.c0[i], self.c1[i])
        return got

    def own(self, i):
        """The element's direct text pieces, skipping what is inside its children."""
        return [norm(self.chunks[k]) for k in range(self.c0[i], self.c1[i]) if self.owner[k] == i]

    # --- structure

    def begin(self, scope):
        """First element inside scope. A scope is an element, or a run of siblings made by span()."""
        return self._start.get(scope, scope + 1)

    def inside(self, i, scope):
        return scope is None or self.begin(scope) <= i <= self.last[scope]

    def span(self, a, b):
        """Treat sibling elements a..b as one, for records spread over several table rows."""
        if (a, b) in self._spans:
            return self._spans[a, b]
        v = self._spans[a, b] = len(self.last)
        self._start[v] = a
        self.last.append(self.last[b])
        self.parent.append(-1)
        self.tag.append("")
        self.c0.append(self.c0[a])
        self.c1.append(self.c1[b])
        return v

    # --- time

    @contextmanager
    def time_limit(self):
        """For as long as this lasts, a recipe that takes too long to read the page is stopped."""
        self._until = monotonic() + LONGEST
        try:
            yield
        finally:
            self._until = None

    def check_time(self):
        if self._until and monotonic() > self._until:
            raise ResourceError(f"Reading this page took more than {LONGEST} seconds.")

    def bulk_id(self, name):
        """Is this one of hundreds of ids stamped out by a machine, like Wikipedia's mwlQ?"""
        if self._id_heads is None:
            self._id_heads = {}
            for n in self.by_id:
                self._id_heads[n[:2]] = self._id_heads.get(n[:2], 0) + 1
        return self._id_heads.get(name[:2], 0) > max(100, 0.25 * len(self.by_id))

    def children(self, i):
        out, k, end = [], self.begin(i), self.last[i]
        while k <= end:
            out.append(k)
            k = self.last[k] + 1
        return out

    def within(self, hits, scope):
        if scope is None:
            return hits
        a = bisect_left(hits, self.begin(scope))
        b = bisect_left(hits, self.last[scope] + 1)
        return hits[a:b]

    def attr_hits(self, key, value):
        table = self._attr.get(key)
        if table is None:
            table = self._attr[key] = {}
            for i, el in enumerate(self.els):
                v = el.get(key)
                if v is not None:
                    table.setdefault(v, []).append(i)
        return table.get(value, [])

    def labels(self):
        """Short texts -> elements that say exactly that (outermost of any wrapper chain)."""
        if self._labels is None:
            table = self._labels = {}
            for i in range(len(self.els)):
                n = self.c1[i] - self.c0[i]
                if 0 < n <= 4:
                    p = self.parent[i]
                    if (
                        p >= 0
                        and self.c0[p] == self.c0[i]
                        and self.c1[p] == self.c1[i]
                        and self.tag[p] != "body"
                    ):
                        continue
                    t = label(self.text(i))
                    if 0 < len(t) <= 60:
                        table.setdefault(t, []).append(i)
        return self._labels

    def said(self):
        """Short pieces of text -> where they are among the chunks."""
        if self._said is None:
            table = self._said = {}
            for k, c in enumerate(self.chunks):
                if len(c) < 200:
                    t = label(c)
                    if 0 < len(t) <= 60:
                        table.setdefault(t, []).append(k)
        return self._said

    def opens(self):
        """'Engine: 4.4L V-8' -> {"engine": [element]}: elements that start by naming themselves."""
        if self._opens is None:
            table = self._opens = {}
            for i in range(len(self.els)):
                k = self.c0[i]
                if k < self.c1[i] and self.owner[k] == i and ":" in self.chunks[k][:60]:
                    t = label(self.chunks[k].partition(":")[0])
                    if t:
                        table.setdefault(t, []).append(i)
        return self._opens

    def bag(self):
        """Every distinct piece of text, to tell page content from site furniture."""
        if self._bag is None:
            self._bag = {norm(c).casefold() for c in self.chunks if len(c) < 400}
        return self._bag

    # --- tables

    def grid(self, row):
        """{column heading: cell} for a table row, counting cells that began in a row above.

        {} if the row is no record (headings, or one cell across the whole table). None if this is
        not a row, or its table has no headings.
        """
        if row >= len(self.els) or self.tag[row] != "tr":
            return None
        table = self.up_to(row, ("table",))
        if table is None:
            return None
        if table not in self._grids:
            self._grids[table] = self._lay_out(table)
        return self._grids[table].get(row)

    def columns(self):
        """Every column heading on the page, as `grid` names them."""
        if self._columns is None:
            lines = (self.grid(r) or {} for r in self.by_tag.get("tr", ()))
            self._columns = {name for line in lines for name in line}
        return self._columns

    def hidden(self, i):
        """Is this in a part of the page that a visitor can't see, like a tab that isn't open?"""
        while i >= 0:
            style = (self.els[i].get("style") or "").replace(" ", "").casefold()
            if "display:none" in style or self.els[i].get("hidden") is not None:
                return True
            i = self.parent[i]
        return False

    def up_to(self, i, tags):
        """The closest element of these kinds around i, or i itself."""
        while i >= 0 and self.tag[i] not in tags:
            i = self.parent[i]
        return i if i >= 0 else None

    def _lay_out(self, table):
        rows = [r for r in self.within(self.by_tag["tr"], table) if self.up_to(r, ("table",)) == table] \
            if "tr" in self.by_tag else []  # fmt: skip
        lines = self._lines(rows)
        top = []
        for r in rows:
            if not self._heads(r, lines[r]):
                break
            top.append(lines[r])
        names = self._names([line for line in top if len(set(line.values())) > 1])
        if not names:
            return {}
        headings = {self._says(line) for line in top}
        out = {}
        for k, r in enumerate(rows):
            cells = set(lines[r].values())
            again = self._says(lines[r]) in headings
            across = len(cells) == 1 and len(lines[r]) >= max(3, len(names) // 2)
            out[r] = {} if k < len(top) or again or across else self._named(names, lines[r])
        return out

    def _named(self, names, line):
        """A cell across two columns of one heading is the first of them, and there is no second."""
        out, seen = {}, set()
        for n, c in line.items():
            part = (c, names.get(n, "").partition(NUMBERED)[0])
            if n in names and not (NUMBERED in names[n] and part in seen):
                out[names[n]] = c
            seen.add(part)
        return out

    def _says(self, line):
        """What the cells of a row say, each of them once however many columns it covers."""
        return tuple(self._cell_label(c) for c in dict.fromkeys(line.values()))

    def _cell_label(self, cell):
        if cell not in self._cell_labels:
            self._cell_labels[cell] = label(NOTE.sub("", self.text(cell)))
        return self._cell_labels[cell]

    def _heads(self, row, line):
        inside = self.up_to(row, ("thead", "table"))
        cells = set(line.values())
        return (
            self.tag[inside] == "thead" or bool(cells) and all(self.tag[c] == "th" for c in cells)
        )

    def _lines(self, rows):
        """Which cell covers each column of each row."""

        def span(cell, key):
            n = self.els[cell].get(key) or "1"
            return max(1, min(int(n), 1000)) if n.isdecimal() and len(n) < 5 else 1

        out, held = {}, {}
        for r in rows:
            cells = [c for c in self.children(r) if self.tag[c] in ("td", "th")][::-1]
            line, k, reach = {}, 0, max(held, default=-1)
            while cells or k <= reach:
                if self._covered + k > MOST_COVERED:
                    raise _too_big()
                if k in held:
                    left, line[k] = held.pop(k)
                    if left > 1:
                        held[k] = (left - 1, line[k])
                    k += 1
                elif cells:
                    c = cells.pop()
                    for _ in range(span(c, "colspan")):
                        line[k] = c
                        if span(c, "rowspan") > 1:
                            held[k] = (span(c, "rowspan") - 1, c)
                        k += 1
                else:
                    k += 1
            self._covered += k
            out[r] = line
        return out

    def _names(self, top):
        """A name for each column. Ones that share a heading also get the heading above it, and if
        that is no help either, a number."""
        said = {}
        for line in top:
            for n, c in line.items():
                text = self._cell_label(c)
                if text and text not in said.setdefault(n, []):
                    said[n].append(text)
        said = {n: texts for n, texts in said.items() if texts}
        lasts = Counter(texts[-1] for texts in said.values())
        names = {n: t[-1] if lasts[t[-1]] == 1 else " > ".join(t) for n, t in said.items()}
        alike = defaultdict(list)
        for n in sorted(names):
            alike[names[n]].append(n)
        return {
            n: f"{name}{NUMBERED}{k + 1}" if len(columns) > 1 else name
            for name, columns in alike.items() if len(name) <= 80
            for k, n in enumerate(columns)
        }  # fmt: skip

    # --- embedded data

    def json(self):
        """Every JSON document in the page, by a name that should survive to sibling pages."""
        if self._json is not None:
            return self._json
        docs, ld = {}, []
        for el in self.scripts:
            body = el.text or ""
            kind = (el.get("type") or "").lower()
            if not body or len(body) > 8_000_000:
                continue
            if "json" in kind:
                data = read_json(body)
                if data is None:
                    continue
                if "ld+json" in kind:
                    for d in data if isinstance(data, list) else [data]:
                        graph = d.get("@graph") if isinstance(d, dict) else None
                        ld.extend(graph if isinstance(graph, list) else [d])
                else:
                    name = el.get("id") or el.get("data-target") or el.get("class") or "json"
                    docs.setdefault("#" + name, data)
            elif len(body) < 3_000_000 and ("{" in body or "[" in body):
                for m in islice(ASSIGN.finditer(body), 20):
                    data = _decode(body, m.end())
                    if data:
                        docs.setdefault("var " + m.group(1), data)
        if ld:
            docs["ld+json"] = ld
        for url, data in self.xhr.items():
            docs["xhr " + url] = data
        self._json = docs
        return docs


def _too_big():
    return ResourceError(
        f"This page has more than {MOST_ELEMENTS:,} elements, or is built in a way that would take "
        "far too long to read."
    )


def _refuse_too_many(html):
    """Before parsing, because nothing can stop the parser once it has begun."""
    if html.count(b"<") - html.count(b"</") > MOST_ELEMENTS:
        raise _too_big()
    for tag in TAG.finditer(html):
        long = tag.end() - tag.start() > 2 * MOST_ATTRIBUTES
        if long and len(ATTRIBUTES.findall(tag.group())) > MOST_ATTRIBUTES:
            raise _too_big()


_DECODER = json.JSONDecoder(strict=False)


def read_json(text):
    """What a JSON document says. None if it can't be read, or is nested deeper than any real one."""
    try:
        if isinstance(text, bytes):
            text = text.decode(json.detect_encoding(text), "replace")
        text = text.strip().removeprefix("<!--").removesuffix("-->").strip().rstrip(";")
        text = text.removeprefix("//<![CDATA[").removesuffix("//]]>").strip()
        return _shallow(json.loads(text, strict=False))
    except (ValueError, RecursionError):
        return None


def _decode(text, at):
    try:
        return _shallow(_DECODER.raw_decode(text, at)[0])
    except (ValueError, RecursionError):
        return None


def _shallow(data):
    """The same data, or None if following it all the way down could be more than Python can do."""
    level = [[data]]
    for _ in range(DEEPEST_DATA):
        level = [
            inner
            for outer in level
            for inner in (outer.values() if isinstance(outer, dict) else outer)
            if isinstance(inner, (dict, list))
        ]
        if not level:
            return data
    return None


def label(text) -> str:
    return norm(text).rstrip(" :*").casefold()


def clean(value) -> str:
    """Text of a JSON value or attribute."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value)
    return norm(text)
