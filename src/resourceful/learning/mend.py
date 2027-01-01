"""Mends a recipe after a redesign, from what it used to answer. No model, and nothing trusted without proof.

A value that changed is no fault, so a field is only touched when its pages no longer answer it.
What is learned then has to give back old answers, and is added to the old way instead of replacing
it, because half the site may still look as it did.
"""

import json
import math
import re
from collections.abc import Iterable
from typing import Any, NamedTuple

from .page import clean, norm, numbers
from .program import (
    DOUBTFUL,
    SURE,
    Answer,
    _witnessed,
    answer,
    around,
    classes,
    rows_of,
    run,
    same,
    signs,
    use_rows,
)
from .rows import find_rows_again, on_page
from .teach import _right, caption, learn_field, named_like, programs, shape_of

MOST_WAYS = 3  # designs remembered for one field or list
STARTS = 4  # old answers a repair is learned from, each in turn
COMPARED = 400  # records of a list looked through for the remembered ones

GONE = "none of the remembered answers are on the remembered pages any more"
FEW = (
    "its old answer was found, but there are too few different ones to be sure it's the same thing"
)
NO_BETTER = "what was found doesn't read the remembered pages any better"
STUCK = "it says the same on every page, which it never did before"
ELSEWHERE = "it still reads something, but its old answers are now somewhere else on the page"
GUESS = "found only because this number changed in step with the old one, which is a guess"
RIVAL = "another number on the page changed in step with this one, so this may be a former price"
CROSSED = "the number it reads is now crossed out or labelled as a former one"
QUOTED = "its old answer is only in a review, or in data that the page itself doesn't show"
RESCALED = "the numbers are exactly ten, a hundred or a thousand times what they were"
RESIGNED = "it is the same number, but now with another sign, such as another currency"
RELABELLED = "its old label is still there and says something else"
PATCHY = "it gives other answers than before on some of the remembered pages"
TWO = "a second number is now printed next to it"
CHANGED = (
    "the page has changed around it, and its old answers can't show whether it's still the same"
)
SHORT = "none of the remembered rows are in it and it is much shorter, so it may be another list"
LONGER = "a longer list of the same kind is on the page, so this may be the wrong one"
LOST = "its old answers aren't in the rows any more"


class Verdict(NamedTuple):
    """What a test on old answers came to: "fine", "mended", "unsure" or "broken", and why."""

    state: str
    ways: list[dict[str, Any]]
    why: str = ""
    doubts: dict[str, str] = {}  # noqa: RUF012 - lists only: {field: why}; never changed


class Mark(NamedTuple):
    """One remembered answer, and what the field says on that page today."""

    page: Any
    old: str
    now: Answer
    right: bool
    weak: bool  # The page no longer answers as it used to.
    beside: dict[str, Any]  # The other answers remembered from that page.


# --- reading with several designs


def _bar(way: dict[str, Any]) -> float:
    """How sure a field is when all is well. One with an open question never gets further."""
    return min(SURE, way.get("most", 1.0))


def pick(name: str, page: Any, ways: list[dict[str, Any]]) -> dict[str, Any]:
    """The way of reading a field that fits this page. They are tried in order, and if two that fit
    disagree the field's own printed label decides, or else nobody does. A crossed out price never
    fits, so the way that reads the price of a sale can stand in for the usual one until it ends."""
    if len(ways) == 1:
        return ways[0]
    said = [(answer(page, way), way) for way in ways]
    fit = [
        (a, way) for a, way in said
        if a.value is not None and a.sure >= _bar(way) and not turned_former(name, page, way)
    ]  # fmt: skip
    if not fit:
        return max(said, key=lambda s: (s[0].value is not None, s[0].sure))[1]
    fit.sort(key=lambda s: s[0].sure < SURE)
    sure = [s for s in fit if s[0].sure >= SURE] or fit[:1]
    if all(same(a.value, sure[0][0].value) for a, _ in sure):
        return sure[0][1]
    told = [(a, way) for a, way in sure if _witnessed(page, way, a.value, None)]
    if told and all(same(a.value, told[0][0].value) for a, _ in told):
        return told[0][1]
    return sure[0][1] | {"most": DOUBTFUL}


def read_list(page: Any, ways: list[dict[str, Any]]) -> tuple[list[dict], dict[str, float]]:
    """The rows, by the first design that reads all of their fields here, or else the best."""
    best: tuple[int, list[dict], dict[str, float]] = (-1, [], {})
    for way in ways:
        rows, sure = use_rows(page, way)
        good = sum(sure.get(k, 0) >= _bar(f) for k, f in way["fields"].items())
        if rows and good == len(way["fields"]):
            return rows, sure
        if len(rows) * good > best[0]:
            best = (len(rows) * good, rows, sure)
    return best[1:]


# --- one field of a record


def _most(flags: Iterable[bool]) -> bool:
    """More than half?"""
    every = list(flags)
    return 2 * sum(every) > len(every)


def _agrees(page: Any, got: str | None, old: str) -> bool:
    """The same answer, where 1.6k is not 1.6M."""
    return _right(page, got, old) and (
        got.casefold() == old.casefold() or _times(got) == _times(old)
    )


def marks_of(name: str, ways: list[dict[str, Any]], facts: list[tuple[Any, dict]]) -> list[Mark]:
    out = []
    for page, values in facts:
        if values.get(name) in (None, ""):
            continue
        way, old = pick(name, page, ways), clean(values[name])
        now = answer(page, way)
        right = _agrees(page, now.value, old)
        weak = now.value is None or now.sure < _bar(way)
        beside = {k: v for k, v in values.items() if k != name and v not in (None, "")}
        out.append(Mark(page, old, now, right, weak, beside))
    return out


def mend(name: str, ways: list[dict[str, Any]], marks: list[Mark]) -> Verdict:
    """Is a field still right, and if the pages no longer answer it, where has it gone?"""
    if not marks:
        return Verdict("fine", ways)
    if _most(turned_former(name, m.page, pick(name, m.page, ways)) for m in marks):
        rival = _moving([(m.page, m.old, None) for m in marks], changed=True)
        return (
            Verdict("mended", [rival, *ways][:MOST_WAYS], GUESS)
            if rival
            else Verdict("unsure", ways, CROSSED)
        )
    weak = [m for m in marks if m.weak]
    if _rescaled(marks):
        return Verdict("unsure", ways, RESCALED)
    in_step = steady([(m.old, m.now.value) for m in marks])
    if in_step and not _most(m.right for m in marks):
        return Verdict("fine", ways)
    if not weak:
        return _changed(name, ways, marks)
    return _repaired(name, ways, marks, weak)


def _as_it_is(ways: list[dict[str, Any]], marks: list[Mark]) -> Verdict:
    """Leave it alone, and say so if it answers less surely than it did."""
    return Verdict("fine", ways, CHANGED if _most(m.weak for m in marks) else "")


def _changed(name: str, ways: list[dict[str, Any]], marks: list[Mark]) -> Verdict:
    """The pages answer, but not what they did. New values are no fault, unless they can't be that."""
    wrong = [m for m in marks if not m.right]
    told = [m for m in wrong if _witnessed(m.page, pick(name, m.page, ways), m.now.value, None)]
    if 2 * len(wrong) <= len(marks) or 2 * len(told) > len(wrong):
        return Verdict("fine", ways)  # most are as they were, or stand under the field's own label
    if len({m.now.value for m in marks}) == 1 and len({m.old for m in marks}) >= 3:
        return Verdict("unsure", ways, STUCK)
    field, _ = _found_again(name, ways, wrong)
    return Verdict("unsure", ways, ELSEWHERE) if field else Verdict("fine", ways)


def _repaired(
    name: str, ways: list[dict[str, Any]], marks: list[Mark], weak: list[Mark]
) -> Verdict:
    field, failed = _found_again(name, ways, weak)
    if field:
        why = _suspect(name, ways, field, weak)
        if why in (CROSSED, RELABELLED, QUOTED) and (
            rival := _moving(_triples(weak), changed=True)
        ):
            return Verdict("mended", [rival, *ways][:MOST_WAYS], GUESS)
        mix = _best_mix(name, ways, field | ({"most": DOUBTFUL} if why else {}), marks)
        if mix:
            return Verdict("mended", mix, why)
        failed = NO_BETTER
    if _most(m.right for m in marks) or 2 * len(weak) < len(marks):
        return _as_it_is(ways, marks)
    if guess := _moving(_triples(weak)):
        return Verdict("mended", [guess, *ways][:MOST_WAYS], GUESS)
    return Verdict("broken", ways, failed)


def _triples(marks: list[Mark]) -> list[tuple[Any, str, Any]]:
    return [(m.page, m.old, None) for m in marks]


def _found_again(
    name: str, ways: list[dict[str, Any]], marks: list[Mark]
) -> tuple[dict[str, Any] | None, str]:
    """A way to read these pages that gives the old answers back, or why there is none.

    It counts if two different answers come from the same place, or if the field's own label is
    printed there. One answer, such as "In stock", may be anywhere.
    """
    # the slower look also finds 12,25 € for €12.25
    found = [m for m in marks if on_page(m.page, m.old) or programs(m.page, m.old)]
    best: tuple[tuple, dict[str, Any], int] | None = None
    figure = ways[0].get("as") == "number"
    for k, start in enumerate(found[:STARTS]):
        examples = [(m.page, m.old, None) for m in [start, *found[:k], *found[k + 1 :]]]
        rest = [(m.page, None) for m in marks if m is not start]
        others = {other: clean(v) for other, v in start.beside.items()}
        got = learn_field(examples, rest, name, others, figure)
        if not got:
            continue
        field = got["field"]
        read = [(m, answer(m.page, field).value) for m in marks]
        hits = [(m.old.casefold(), got) for m, got in read if _agrees(m.page, got, m.old)]
        if hits:
            field["shape"] = shape_of([got for _, got in hits])  # it may be written differently now
        different = len({old for old, _ in hits})
        rank = (different, len(hits), -k)
        if best is None or rank > best[0]:
            best = (rank, field, different)
    if not best:
        return None, GONE
    (_, hits, _), field, different = best
    if 2 * hits < len(marks) or different < 2 and not _own_label(name, ways, field):
        return None, FEW
    return field | {k: ways[0][k] for k in ("as",) if k in ways[0]}, ""


def _labels(way: dict[str, Any]) -> set[str]:
    """What it is called on the page, or in the data behind it."""
    first = way["programs"][0]["do"]
    if "json" in first:
        return {str(k) for k in first["at"][-1:] if isinstance(k, str) and k != "*"}
    return {t for p in way.get("witness", ()) if (t := caption(None, p))}


def _own_label(name: str, ways: list[dict[str, Any]], field: dict[str, Any]) -> bool:
    """Is it printed under the label it had before, or under its own name?"""
    known = set().union(*map(_labels, ways))
    return any(t in known or named_like(name, t) for t in _labels(field))


def _suspect(
    name: str, ways: list[dict[str, Any]], field: dict[str, Any], marks: list[Mark]
) -> str:
    """Old answers can turn up as "was £20", in a price history or beside another product.
    Why this may be one of those, or nothing."""
    now = [answer(m.page, field) for m in marks]
    told = [m for m in marks if m.now.value is not None and not m.right]
    # "Regular price" and "excl. VAT" are fine where they always were, but not as something new.
    always = QUIETER.search(json.dumps([name, ways, [m.old for m in marks]]))
    words = FORMER if always else QUIETER
    if _most(_crossed(m.page, a.place, field, words) for m, a in zip(marks, now)):
        return CROSSED
    if _most(_quoted(m.page, a.place, m.old) for m, a in zip(marks, now)):
        return QUOTED
    if 2 * len(told) > len(marks) and any(map(_labels, ways)) and not _own_label(name, ways, field):
        return RELABELLED
    if _most(_resigned(m.page, a.place, m.old) for m, a in zip(marks, now)):
        return RESIGNED
    if _moving(_triples(marks), changed=True):
        return RIVAL
    worded = not all(_big(m.old) for m in marks)
    other = [a for m, a in zip(marks, now) if a.value and not _agrees(m.page, a.value, m.old)]
    return PATCHY if worded and 5 * len(other) >= len(marks) else ""


def _quoted(page: Any, place: Any, old: str) -> bool:
    """Is a price only in what a visitor wrote, or in old data beside a page with other prices?"""
    sign = set(signs(old))
    if not sign or not _big(old):
        return False
    if isinstance(place, int):
        i = page.owner[place]
        return bool(REVIEW.search(" ".join([*classes(page, i), *around(page, i)])))
    shown = [c for c in page.chunks if len(c) <= 14 and _big(c) and sign & set(signs(c))]
    return bool(shown) and not any(same(norm(c), old) for c in shown)


def _resigned(page: Any, place: Any, old: str) -> bool:
    """£249 isn't €249, even if only the number is read."""
    now, before = signs(page.chunks[place]) if isinstance(place, int) else [], signs(old)
    return bool(now and before) and not set(now) & set(before)


def _best_mix(
    name: str, ways: list[dict[str, Any]], field: dict[str, Any], marks: list[Mark]
) -> list[dict[str, Any]] | None:
    """The new way with the old ones, or alone, if that is better than before and nowhere worse."""

    def points(mix: list[dict[str, Any]]) -> list[int]:
        out = []
        for m in marks:
            now = answer(m.page, pick(name, m.page, mix))
            held = not m.weak and same(now.value, m.now.value)
            good = held or _agrees(m.page, now.value, m.old)
            out.append((1 + (now.sure >= SURE)) if good else 0)
        return out

    before, best = points(ways), None
    for mix in ([field, *ways][:MOST_WAYS], [*ways[: MOST_WAYS - 1], field], [field]):
        after = points(mix)
        fair = all(a >= b for a, b in zip(after, before)) and sum(after) > sum(before)
        if fair and (best is None or sum(after) > best[0]):
            best = (sum(after), mix)
    return best[1] if best else None


# --- numbers that changed


def _big(text: str) -> float | None:
    """'12.3k' -> 12300"""
    ns = numbers(text)
    if len(ns) != 1 or not ns[0][0] or ns[0][0] < 0:
        return None
    return ns[0][0] * _times(text)


def _times(text: str) -> float:
    """What the k, M or B after a number stands for. '1.80 m' is a length."""
    ns = numbers(text)
    size = re.match(r"\s?([kKMB])(?![^\W\d_])", text[ns[0][2] :]) if len(ns) == 1 else None
    return {"k": 1e3, "M": 1e6, "B": 1e9}[size[1].replace("K", "k")] if size else 1


def steady(pairs: list[tuple[str, str | None]]) -> bool:
    """Did the new numbers change in step with the old? Then it's the same quantity, later on."""
    both = [(a, b) for old, new in pairs if (a := _big(old)) and (b := _big(new or ""))]
    if len(both) < 3 or len(both) < 0.75 * len(pairs):
        return False
    scale = _scale([a for a, _ in both])
    _, spread = _drift([math.log(b / a) for a, b in both])
    return scale > math.log(3) and spread < min(0.15 * scale, 0.4)


def _rescaled(marks: list[Mark]) -> bool:
    """Another unit, or a dot for thousands that is now read as a decimal point."""
    both = [(a, b) for m in marks if (a := _big(m.old)) and (b := _big(m.now.value or ""))]
    steps = [abs(math.log10(b / a)) for a, b in both if a != b]
    exact = sum(s > 0.9 and abs(s - round(s)) < 1e-9 for s in steps)
    return exact >= 2 and 2 * exact > len(steps)


def _scale(values: list[float]) -> float:
    """How far apart they are. Numbers that are all alike can't show that two things go together."""
    return math.log(max(values) / min(values))


def _drift(steps: list[float]) -> tuple[float, float]:
    """The usual change, and how much the changes differ from it."""
    middle = sorted(steps)[len(steps) // 2]
    return middle, sum(abs(s - middle) for s in steps) / len(steps)


def _moving(facts: list[tuple[Any, str, Any]], changed: bool = False) -> dict[str, Any] | None:
    """Stars, prices and downloads change. But if old was 900, 40k, 3k and one spot now reads 1k,
    52k, 4k, that may be it. facts: [(page, old value, record)].

    `changed` passes over the places that still give the old numbers. It only casts doubt, which takes
    less than finding an answer.
    """
    old = [(p, n, scope) for p, v, scope in facts if (n := _big(v))]
    if len(old) < 3 or _scale([n for _, n, _ in old]) < math.log(1.2 if changed else 3):
        return None
    base, was, record = max(old, key=lambda o: o[1])
    best = None
    for text in _figures(base, record, was):
        for _, do, kind, cost in programs(base, text, record)[:60]:
            read = [(_big(run(p, do, scope) or ""), n) for p, n, scope in old]
            steps = [math.log(now / n) for now, n in read if now]
            if len(steps) < max(3, 0.75 * len(old)):
                continue
            if changed and 2 * sum(abs(s) < 0.004 for s in steps) > len(steps):
                continue
            if _scale([now for now, _ in read if now]) < 0.5 * _scale([n for _, n, _ in old]):
                continue  # A number that hardly changes from page to page isn't following anything.
            _, spread = _drift(steps)
            # a rival has to be closely tied to the old number to cast doubt on it
            if spread < (0.15 if changed else 0.3) * _scale([n for _, n, _ in old]):
                rank = spread + 0.12 * cost - 0.2 * len(steps)
                if spread < 0.8 and (best is None or rank < best[0]):
                    best = (rank, do, kind)
    if not best:
        return None
    return {
        "programs": [{"do": best[1], "kind": best[2], "w": 1.0, "miss": 0.5}],
        "shape": {"max": 60, "digits": True, "letters": None},
        "most": DOUBTFUL,
    }


def _figures(page: Any, record: Any, was: float) -> list[str]:
    """The short texts with one number that could be what `was` has become."""
    if isinstance(record, (dict, list)):
        texts = [clean(v) for v in _leaves(record)]
    else:
        lo, hi = (0, len(page.chunks)) if record is None else (page.c0[record], page.c1[record])
        texts = [norm(c) for c in page.chunks[lo:hi]]
        texts += [clean(v) for v in _leaves(page.json())] if record is None else []
    near = (t for t in texts if len(t) <= 60 and (n := _big(t)) and 0.5 <= n / was <= 12)
    return list(dict.fromkeys(near))[:40]


def _leaves(data: Any, depth: int = 0) -> list[Any]:
    if depth > 8 or not isinstance(data, (dict, list)):
        return [] if data is None or isinstance(data, (dict, list, bool)) else [data]
    inside = data.values() if isinstance(data, dict) else data[:50]
    return [leaf for x in inside for leaf in _leaves(x, depth + 1)]


_FORMER = (
    "was|old|before|former|formerly|previous|previously|history|rrp|msrp|list price|compare at|statt|"
    "uvp|avant|antes|strike|struck|strikethrough|crossed"
)
FORMER = re.compile(rf"\b({_FORMER})\b", re.IGNORECASE)
# Also what stands by a price that isn't the one to pay, though many shops always say it.
QUIETER = re.compile(
    rf"\b({_FORMER}|regular price|excl|excluding|exkl|zzgl|ex vat|ex tax|hors taxes?)\b",
    re.IGNORECASE,
)
REVIEW = re.compile(r"review|comment|testimonial", re.IGNORECASE)


def _former(words: str, which: re.Pattern[str] = FORMER) -> bool:
    """Is this a name for what something used to cost? wasPrice and old-price are."""
    return bool(which.search(re.sub(r"(?<=[a-z])(?=[A-Z])|[-_]", " ", words)))


def _crossed(page: Any, place: Any, way: dict[str, Any], words: re.Pattern[str] = FORMER) -> bool:
    """Is the number at this place shown as a former one?"""
    if kept := re.fullmatch(r"(@[a-z-]+?)(\d+)", str(place)):
        return _former(f"{kept[1]} {page.els[int(kept[2])].get(kept[1][1:])}"[:60], words)
    if not isinstance(place, int):  # data has only its names to go by
        do = way["programs"][0]["do"]
        return "json" in do and _former(" ".join(s for s in do["at"] if isinstance(s, str)), words)
    if not any(c.isdigit() for c in page.chunks[place]):
        return False
    own, before = (norm(c) for c in (page.chunks[place], page.chunks[max(0, place - 1)]))
    # "Was £20" before "£15" says nothing about the £15, but "Was" on its own does
    if len(own) <= 40 and _former(own, words):
        return True
    if len(before) <= 40 and not numbers(before) and _former(before, words):
        return True
    i = page.owner[place]
    for _ in range(4):
        if i < 0 or page.tag[i] in ("body", "tr", "li", "article", "section"):
            return False
        if page.tag[i] in ("s", "del", "strike") or _former(" ".join(classes(page, i)), words):
            return True
        i = page.parent[i]
    return False


def turned_former(name: str, page: Any, way: dict[str, Any]) -> bool:
    """Is this field's number now crossed out? Not if the old price is what was asked for."""
    meant = json.dumps([name, way["programs"], way.get("within", [])])
    if _former(meant) or re.search(r'"(s|del|strike)"', meant):
        return False
    figure = (way.get("shape") or {}).get("digits")
    return bool(figure) and _crossed(page, answer(page, way).place, way)


# --- lists


class Pair(NamedTuple):
    """A remembered row, and the record on the page that is the same thing today."""

    old: dict[str, str]
    record: Any
    now: dict[str, Answer]

    def right(self, name: str) -> bool:
        return name in self.old and same(self.now[name].value, self.old[name])


def _pairs(page: Any, way: dict[str, Any], old: list[dict[str, Any]]) -> list[Pair]:
    rows = [{k: clean(v) for k, v in r.items() if v not in (None, "")} for r in old]
    best: dict[int, tuple[int, Pair]] = {}
    for record in rows_of(page, way["rows"])[:COMPARED]:
        now = {name: answer(page, field, record) for name, field in way["fields"].items()}
        for k, row in enumerate(rows):
            pair = Pair(row, record, now)
            held = sum(map(pair.right, row.keys() & now.keys()))
            if held and 2 * held >= len(row) and held > best.get(k, (0,))[0]:
                best[k] = (held, pair)
    return [pair for _, (_, pair) in sorted(best.items())]


def _cells(pairs: list[Pair]) -> int:
    return sum(p.now[name].sure >= SURE and p.right(name) for p in pairs for name in p.now)


def mend_list(page: Any, ways: list[dict[str, Any]], old: list[dict[str, Any]]) -> Verdict:
    """Is this still the list it was, and if not, where are the rows we remember?"""
    rows, sure = read_list(page, ways)
    way = next((w for w in ways if use_rows(page, w)[0] == rows), ways[0])
    sick = [k for k, f in way["fields"].items() if sure.get(k, 0) < _bar(f)]
    pairs = _pairs(page, way, old) if rows else []
    if rows and not sick and pairs:
        doubts = _odd_columns(page, way, pairs)
        return Verdict("unsure" if doubts else "fine", ways, "", doubts)
    again = find_rows_again(page, old)
    if again is None or _cells(now := _pairs(page, again, old)) <= _cells(pairs):
        if rows and not sick and 2 * len(rows) >= len(old):
            return Verdict("fine", ways)  # nothing but new rows
        if rows and not sick:
            return Verdict("unsure", ways, SHORT, dict.fromkeys(way["fields"], SHORT))
        return Verdict("broken", ways, NO_BETTER if again else GONE)
    return _new_list(page, ways, again, now)


def _new_list(
    page: Any, ways: list[dict[str, Any]], again: dict[str, Any], pairs: list[Pair]
) -> Verdict:
    """The list as it is now, with every column that isn't beyond doubt marked."""
    doubts = dict.fromkeys(again["fields"], LONGER) if _longer_outside(page, again) else {}
    fields = {}
    for name, before in ways[0]["fields"].items():
        found = again["fields"].get(name)
        known = [p for p in pairs if name in p.old and (not found or p.right(name))]
        seen = [(page, p.old[name], p.record) for p in known]
        other = _moving(seen, changed=True) if found else _moving(seen)
        crossed = found and _most(_crossed(page, p.now[name].place, found) for p in known)
        if other and (crossed or not found):
            found, doubts[name] = other, GUESS
        elif crossed or other or not found:
            doubts[name] = CROSSED if crossed else RIVAL if other else LOST
        fields[name] = (found or before) | {k: before[k] for k in ("as",) if k in before}
        if name in doubts:
            fields[name]["most"] = DOUBTFUL
    made = {"rows": again["rows"], "fields": fields}
    return Verdict("mended", [made, *ways][:MOST_WAYS], next(iter(doubts.values()), ""), doubts)


def _odd_columns(page: Any, way: dict[str, Any], pairs: list[Pair]) -> dict[str, str]:
    """Rows we know are there, but a column that doesn't say what it did may not be right any more."""
    out = {}
    for name in way["fields"]:
        known = [p for p in pairs if name in p.old and p.now[name].value is not None]
        said = [p.now[name].value for p in known]
        if len(known) < 3:
            continue
        both = [(p.old[name], p.now[name].value) for p in known]
        if _most(_crossed(page, p.now[name].place, way["fields"][name]) for p in known):
            out[name] = CROSSED
        elif _most(len(numbers(o)) == 1 < len(numbers(n)) and o in n for o, n in both):
            out[name] = TWO
        elif 2 * sum(p.right(name) for p in known) >= len(known):
            continue
        elif len(set(said)) == 1 and len({o for o, _ in both}) >= 3:
            out[name] = STUCK
        elif not all(_big(o) for o, _ in both):
            out[name] = PATCHY
    return out


def _longer_outside(page: Any, way: dict[str, Any]) -> bool:
    """Are there more prices beside these records than in them? Then it isn't the main list."""
    records = rows_of(page, way["rows"])
    marked = [set(f["shape"]["signs"]) for f in way["fields"].values()
              if "signs" in (f.get("shape") or {})]  # fmt: skip
    if not marked or "json" in way["rows"]:
        return False
    inside = {k for r in records for k in range(page.c0[r], page.c1[r])}
    priced = [
        k for k, c in enumerate(page.chunks)
        if len(c) <= 24 and _big(c) and any(set(signs(c)) >= marks for marks in marked)
    ]  # fmt: skip
    return sum(k not in inside for k in priced) > sum(k in inside for k in priced)
