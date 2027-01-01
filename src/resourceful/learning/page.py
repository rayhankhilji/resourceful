"""A web page as flat arrays: elements, text chunks and embedded JSON. Nothing here runs page code."""

import json
import re
import unicodedata
from bisect import bisect_left
from html import unescape
from urllib.parse import urljoin

import lxml.html

SKIP = {"script", "style", "noscript", "template", "svg", "iframe"}
INLINE = {
    "a", "abbr", "b", "bdi", "bdo", "cite", "code", "em", "font", "i", "kbd", "mark", "q", "s",
    "small", "span", "strong", "sub", "sup", "time", "u", "var", "wbr", "data", "label",
}  # fmt: skip
WS = re.compile(r"\s+")
NUMBER = re.compile(r"\d[\d,.]*\d|\d")
ASSIGN = re.compile(
    r"(?:(?:var|let|const)\s+|window\.|self\.|globalThis\.)([A-Za-z_$][\w$.]*)\s*=\s*(?=[\[{])"
)
HIDDEN = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u200e\u200f\u2060\ufeff\u00ad"), None)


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
    m = NUMBER.search(text)
    return _num(m.group(), text[: m.start()]) if m else None


def _num(s, before=""):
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
    if re.search(r"(?:^|[\s(£$€])[-\u2212]$|^[-\u2212][£$€]?$", before):
        value = -value
    return int(value) if value.is_integer() else value


def numbers(text):
    return [(_num(m.group(), text[: m.start()]), m.start(), m.end()) for m in NUMBER.finditer(text)]


class Page:
    """els[i] in document order; last[i] is the last descendant; chunks are the text pieces."""

    def __init__(self, html, url="", xhr=None):
        self.url = url
        self.xhr = xhr or {}  # {url: parsed json}
        if isinstance(html, str):
            html = html.encode("utf-8", "replace")
            parser = lxml.html.HTMLParser(
                encoding="utf-8", remove_comments=True, remove_pis=True, huge_tree=True
            )
        else:
            parser = lxml.html.HTMLParser(remove_comments=True, remove_pis=True, huge_tree=True)
        try:
            root = lxml.html.document_fromstring(html or b"<html></html>", parser=parser)
        except Exception:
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
        self._start = {}
        self._json = None
        self.scripts = []
        self._walk(root)

    def _walk(self, root):
        els, last, parent, tags = self.els, self.last, self.parent, self.tag
        chunks, owner, sep, c0, c1 = self.chunks, self.owner, self.sep, self.c0, self.c1
        gap = True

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
            i = len(els)
            els.append(el)
            last.append(i)
            parent.append(up)
            tags.append(tag)
            c0.append(len(chunks))
            c1.append(0)
            self.by_tag.setdefault(tag, []).append(i)
            cls = el.get("class")
            if cls:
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
        v = len(self.last)
        self._start[v] = a
        self.last.append(self.last[b])
        self.parent.append(-1)
        self.tag.append("")
        self.c0.append(self.c0[a])
        self.c1.append(self.c1[b])
        return v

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
                data = _loads(body)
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
                for m in list(ASSIGN.finditer(body))[:20]:
                    data = _decode(body, m.end())
                    if data:
                        docs.setdefault("var " + m.group(1), data)
        if ld:
            docs["ld+json"] = ld
        for url, data in self.xhr.items():
            docs["xhr " + url] = data
        self._json = docs
        return docs


_DECODER = json.JSONDecoder(strict=False)


def _loads(text):
    text = text.strip().removeprefix("<!--").removesuffix("-->").strip().rstrip(";")
    text = text.removeprefix("//<![CDATA[").removesuffix("//]]>").strip()
    try:
        return json.loads(text, strict=False)
    except (ValueError, RecursionError):
        return None


def _decode(text, at):
    try:
        return _DECODER.raw_decode(text, at)[0]
    except (ValueError, RecursionError):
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
    if "&" in text and ";" in text:
        text = unescape(text)
    return norm(text)
