"""Follows one value back through old copies of its page, learning each old design from the one after it."""

import re
from collections.abc import Callable
from typing import Any, NamedTuple

from .mend import _big
from .page import Page, clean, label, norm
from .program import read, same
from .teach import learn_field

SURE = 0.75
COMPANY = 0.15  # share of the old neighbouring words that a guess must still have around it
CLEAR = 2  # and how many times better than any rival that has to be
FAR = 0.8
NEXT = 4  # older copies used to prove what was learned from a single one
GUESSED = "likely: the page was redesigned here, and this is what looks most like the old value"
CLOSER = 4  # extra copies looked at around each redesign


class Seen(NamedTuple):
    when: str
    value: str | None
    how: str = ""  # Empty when sure. Otherwise why not.


FIGURES = r"\d+(?:,\d{3})*(?:\.\d+)*"
VERSION = r"\d+(?:\.\d+)+"  # Two dots or more, so never a bare number.


def form(value: str) -> re.Pattern[str]:
    """v26.14.0 -> v\\d+.\\d+.\\d+, and $1,299 -> $\\d+. What a value looks like, whatever it says."""
    parts = re.findall(r"\d+(?:,\d{3})+(?!\d)|\d+|[^\W\d_]+|\s+|[\W_]", value)
    digits = any(c.isdigit() for c in value)
    out = ""
    for p in parts:
        if p[0].isdigit():
            # 1.8.4 may have been 1.6.6.2, and $20 may have been $19.99.
            out = out.removesuffix(r"\.") if out.endswith(FIGURES + r"\.") else out + FIGURES
        elif p.isspace():
            out += r"\s"
        elif p[0].isalpha():
            out += re.escape(p) if digits and len(p) <= 3 else r"[^\W\d_]+"
        else:
            out += re.escape(p)
    # Sites add and drop a "v" or a currency sign, so what comes before the first figure may go.
    if digits and (lead := re.match(r"[^\d\s]{1,3}(?=\d)", value)):
        rest = form(value[lead.end() :]).pattern.removeprefix(r"(?<![\w.])")
        return re.compile(rf"(?<![\w.])(?:{re.escape(lead.group())})?{rest}")
    if re.search(r"\d\.\d+\.\d", value):
        out = out.replace(FIGURES, VERSION)
    return re.compile(r"(?<![\w.])" + out + r"(?![\w]|[.,]\d)")


def _around(page: Page, value: str) -> set[str]:
    """The words printed close to a value."""
    near: set[str] = set()
    for k, c in enumerate(page.chunks):
        if value in norm(c):
            for j in range(max(0, k - 3), min(len(page.chunks), k + 4)):
                near |= {w for w in re.findall(r"[^\W\d_]{3,}", label(page.chunks[j]))}
    return near


class Follower:
    def __init__(self, page: Page, value: str, older: list[Page]):
        self.value = clean(value)
        self.page = page
        self.form = form(self.value)
        self.strict = any(c.isdigit() for c in self.value)
        got = learn_field([(page, self.value, None)], [(p, None) for p in older])
        self.fields = [got["field"]] if got else []
        self.guessed: list[dict[str, Any]] = []  # Fields that began as a guess.

    def like(self, text: str | None) -> bool:
        return bool(text) and (not self.strict or bool(self.form.fullmatch(text)))

    def try_read(self, page: Page) -> tuple[str | None, str]:
        """What a design we already know says, if it is sure and looks right."""
        for field in reversed(self.fields):
            value, sure = read(page, field)
            if sure >= SURE and self.like(value):
                return value, GUESSED if any(field is g for g in self.guessed) else ""
        return None, ""

    def same_value(self, page: Page, older: list[Page]) -> str | None:
        """A new design that shows the very value we had just before. The best proof there is."""
        got = learn_field([(page, self.value, None)], [(p, None) for p in older])
        if not got:
            return None
        said = [read(p, got["field"]) for p in older]
        good = [v for v, _ in said if self.like(v)]
        # It has to keep working on older copies, and the words next to it should be familiar.
        if older and len(good) * 2 < len(older):
            return None
        value, _ = read(page, got["field"])
        if not same(value, self.value):
            return None
        self.fields.append(got["field"])
        return value

    def same_form(self, page: Page, older: list[Page]) -> str | None:
        """No shared value, so look for one of the same form in the same company."""
        if not self.strict:
            return None
        known = _around(self.page, self.value)
        found = list(
            dict.fromkeys(m.group() for c in page.chunks for m in self.form.finditer(norm(c)))
        )
        ranked = []
        for text in found[:12]:
            got = learn_field([(page, text, None)], [(p, None) for p in older])
            if not got:
                continue
            kept = sum(self.like(read(p, got["field"])[0]) for p in older)
            company = len(known & _around(page, text)) / max(1, len(known))
            far = _far(self.value, text)
            if far <= FAR and kept * 2 >= len(older):
                ranked.append((company, text, got["field"]))
        ranked.sort(key=lambda r: -r[0])
        # Two that fit equally well means we don't know, and a wrong history is worse than a gap.
        if not ranked or ranked[0][0] < COMPANY or ranked[0][0] < CLEAR * (ranked + [(0,)])[1][0]:
            return None
        self.fields.append(ranked[0][2])
        self.guessed.append(ranked[0][2])
        return ranked[0][1]

    def saw(self, page: Page, value: str) -> None:
        self.page, self.value = page, value


def _far(a: str, b: str) -> float:
    """0 for neighbours such as v24 and v22, towards 1 for numbers that have nothing in common."""
    x, y = (_big(re.search(r"\d+(?:,\d{3})*(?:\.\d+)?", t).group()) for t in (a, b))
    if not x or not y:
        return 0.5
    return 1 - min(x, y) / max(x, y)


def follow(
    first: Page | None, value: str, copies: list[Any], between: Callable[[str, str], list[Any]]
) -> tuple[list[Seen], list[str]]:
    """copies: newest first, each with .when and .page(). between(new, old): more copies from then."""
    pages = [(c.when, c.page()) for c in copies]
    pages = [(w, p) for w, p in pages if p is not None]
    if not pages:
        return [], []
    walker = Follower(first or pages[0][1], value, [p for _, p in pages[:NEXT]])
    if not walker.fields:
        return [], []
    seen, breaks, before = [], [], None
    for k, (when, page) in enumerate(pages):
        older = [p for _, p in pages[k + 1 : k + 1 + NEXT]]
        said, how = walker.try_read(page)
        if said is None:
            breaks.append(when)
            said = walker.same_value(page, older)
            if said is None and before:
                # The value changed in the same gap as the design, so look at copies inside the gap.
                for closer in between(before, when)[:CLOSER]:
                    inner = closer.page()
                    if inner is None:
                        continue
                    got, doubt = walker.try_read(inner)
                    got = got or walker.same_value(inner, [page, *older])
                    if got:
                        walker.saw(inner, got)
                        seen.append(Seen(closer.when, got, doubt))
                        said, how = walker.try_read(page)
                        if said and not how:
                            break
                said = said or walker.same_value(page, older)
            if said is None and (said := walker.same_form(page, older)):
                how = GUESSED
        seen.append(Seen(when, said, how or ("" if said else "not on this copy")))
        if said:
            walker.saw(page, said)
        before = when
    return seen, breaks
