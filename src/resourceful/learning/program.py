"""Runs a recipe on a page. A recipe is data; this file is everything it is able to do."""

import re
from bisect import bisect_left, bisect_right
from typing import NamedTuple
from urllib.parse import urljoin

from .page import clean, label, norm, number, numbers

FIRST = {"up", "sib", "follow", "col"}


def locate(page, steps, scope=None):
    """Follow the steps to one element. Returns its index, or None."""
    cur = scope
    for s in steps:
        page.check_time()
        if cur is None and not FIRST.isdisjoint(s):
            return None  # these start from another element, and there is none
        if "id" in s:
            i = page.by_id.get(s["id"])
            if i is None or not page.inside(i, scope):
                return None
            cur = i
        elif "label" in s:
            hits = page.labels().get(s["label"], ())
            hits = page.within(hits, scope) if scope is not None else hits
            if s.get("tag"):
                hits = [i for i in hits if page.tag[i] == s["tag"]]
            cur = _nth(hits, s.get("n", 0))
        elif "opens" in s:
            hits = page.opens().get(s["opens"], ())
            hits = page.within(hits, scope) if scope is not None else hits
            cur = _nth(hits, s.get("n", 0))
        elif "child" in s:
            kids = page.children(cur) if cur is not None else page.by_tag.get("body", [])[:1]
            cur = _nth([i for i in kids if page.tag[i] == s["child"]], s.get("n", 0))
        elif "col" in s:  # the cell under this heading, which may have begun in a row above
            row = page.up_to(cur, ("tr",))
            cur = (page.grid(row) or {}).get(s["col"]) if row is not None else None
        elif "up" in s:
            for _ in range(s["up"]):
                cur = page.parent[cur]
                if cur < 0 or not (cur == scope or page.inside(cur, scope)):
                    return None
        elif "sib" in s:  # the k-th sibling after this one
            p = page.parent[cur] if scope is None or page.inside(page.parent[cur], scope) else scope
            kids = page.children(p) if p >= 0 else []
            k = kids.index(cur) + s["sib"] if cur in kids else -1
            cur = kids[k] if 0 <= k < len(kids) else None
        elif "follow" in s:
            before, end = cur, page.last[cur]
            hits = page.by_tag.get(s["follow"], ())
            hits = [i for i in hits if i > end] if len(hits) < 40 else hits[_after(hits, end) :]
            if scope is not None:
                hits = [i for i in hits if i <= page.last[scope]]
            cur = _nth(hits, s.get("n", 0))
            if s.get("next") and cur is not None and page.c0[cur] != page.c1[before]:
                return None  # something else is printed between the two, such as a dash
        else:
            cur = _nth(find(page, s, cur), s.get("n", 0))
        if cur is None:
            return None
    return cur


def _after(hits, end):
    return bisect_right(hits, end)


def _nth(hits, n):
    return hits[n] if -len(hits) <= n < len(hits) else None


def find(page, s, scope):
    """Every element matching a tag, a class or an attribute, inside scope."""
    if "class" in s:
        hits = page.within(page.by_class.get(s["class"], []), scope)
    elif "attr" in s:
        hits = page.within(page.attr_hits(*s["attr"]), scope)
    else:
        return page.within(page.by_tag.get(s["tag"], []), scope)
    if "tag" in s:
        hits = [i for i in hits if page.tag[i] == s["tag"]]
    return hits


def dig(data, steps):
    """Walk into JSON. A step is a key, an index, {"where": [key, value]} or "*" (first that works)."""
    for k, s in enumerate(steps):
        if isinstance(s, dict):
            key, want = s["where"]
            items = (
                data
                if isinstance(data, list)
                else list(data.values())
                if isinstance(data, dict)
                else []
            )
            for item in items[:5000]:
                got = item.get(key) if isinstance(item, dict) else None
                if got == want or (isinstance(got, list) and want in got):
                    out = dig(item, steps[k + 1 :])
                    if out is not None:
                        return out
            return None
        if s == "*":
            items = (
                data if isinstance(data, list) else data.values() if isinstance(data, dict) else []
            )
            for item in list(items)[:500]:
                out = dig(item, steps[k + 1 :])
                if out is not None:
                    return out
            return None
        if isinstance(data, dict):
            data = data.get(s)
        elif isinstance(data, list) and isinstance(s, int) and -len(data) <= s < len(data):
            data = data[s]
        else:
            return None
        if data is None:
            return None
    return data


def cut(text, c):
    """The wanted piece of a longer text, or None if the text isn't built as expected."""
    if not c or not text:
        return text or None
    if "near" in c and not any(word in text.casefold() for word in c["near"]):
        return None  # "1 Trustee(s)" says nothing about employees
    if "number" in c:
        found = numbers(text)
        k = c["number"]
        if not -len(found) <= k < len(found):
            return None
        _, a, b = found[k]
        if re.match(r"[kKMB](?!\w)", text[b:]):
            b += 1  # 7.04k isn't 7.04
        # 2.1.0-alpha1 is not version 2.1.0
        return None if "." in text[a:b] and re.match(r"[-+][A-Za-z]", text[b:]) else text[a:b]
    if "word" in c:
        words = text.split()
        k = c["word"]
        return words[k] if -len(words) <= k < len(words) else None
    if "until" in c:
        k = next((k for k, ch in enumerate(text) if ch.isdigit()), len(text))
        return norm(text[:k]).rstrip(" ,;([-") or None
    if "after" in c:
        _, hit, text = text.partition(c["after"])
        if not hit:
            return None
    if "before" in c:
        text, hit, _ = (text.rpartition if c.get("end") else text.partition)(c["before"])
        if not hit:
            return None
    return norm(text) or None


def source(page, p, scope=None):
    """The text a program reads, before anything is cut from it, and where that is on the page."""
    if "json" in p:
        data = page.json().get(p["json"]) if scope is None else scope
        value = dig(data, p["at"]) if data is not None else None
        if value is None or isinstance(value, (dict, list)):
            return None, None
        return clean(value), p["json"]
    if isinstance(scope, dict):
        return None, None  # a record from data isn't anywhere on the page
    if "said" in p:  # the piece of text k places after the piece that says exactly this
        lo, hi = (0, len(page.chunks)) if scope is None else (page.c0[scope], page.c1[scope])
        k = _nth([k for k in page.said().get(p["said"], ()) if lo <= k < hi], p.get("n", 0))
        k = None if k is None else k + p.get("skip", 1)
        return (None, None) if k is None or not lo <= k < hi else (norm(page.chunks[k]), k)
    i = locate(page, p["at"], scope)
    if i is None or "is" in p and not set(p["is"]) & set(classes(page, i)):
        return None, None
    take = p.get("take", "text")
    if take == "text":
        text = page.text(i)
        return (text, page.c0[i]) if len(text) <= 20_000 else (None, None)
    if take[0] == "@":
        el = page.els[i] if i < len(page.els) else {}
        return norm(el.get(take[1:])), f"{take}{i}"
    own = [k for k in range(page.c0[i], page.c1[i]) if page.owner[k] == i]
    k = _nth(own, int(take[3:]))  # "own2": the element's third direct piece of text
    return (None, None) if k is None else (norm(page.chunks[k]), k)


def run(page, p, scope=None):
    """One program on one page -> text or None. Never raises on a strange page."""
    return cut(source(page, p, scope)[0], p.get("cut"))


def prints(page, t):
    return t in page.said() or t in page.opens() or t in page.columns()


def goes_by(page, t):
    """Is this label on the page, for one or for several?"""
    return any(prints(page, x) for x in (t, t.removesuffix("s"), f"{t}s"))


def classes(page, i):
    return (page.els[i].get("class") or "").split() if i < len(page.els) else []


def around(page, i):
    """The names of everything an element sits in, closest first."""
    out, i = [], page.parent[i]
    while i >= 0:
        if name := page.els[i].get("id"):
            out.append(f"#{name}")
        out += [f".{c}" for c in classes(page, i)[:2]]
        i = page.parent[i]
    return list(dict.fromkeys(out))


SIGNS = re.compile(r"[%$€£¥₹₩₽]|\b(?:USD|EUR|GBP|CHF|SEK|NOK|DKK|PLN|kr)\b", re.IGNORECASE)


def signs(text):
    return sorted({s.casefold() for s in SIGNS.findall(text)})


CUT_OFF = re.compile(r"(?:…|\.\.\.)$")
SIZED = re.compile(r"\d\s?[kKMB](?!\w)")  # 7k, 1.2 M
DOTTED = re.compile(r"(?<![\d.])\d{1,3}\.\d{3}(?![\d.])")  # 8.400, which may be either


def oddities(text, kind=None):
    """What makes a text something else than it seems. Most of it only matters to a number."""
    signs = {"cut": CUT_OFF} | ({"size": SIZED, "dot": DOTTED} if kind == "number" else {})
    return {name for name, sign in signs.items() if sign.search(text)}


def empty(text):
    """A dash or a dot where a value would be."""
    return not any(c.isalnum() for c in text)


def fits(shape, text):
    """Does a value look like the ones this field had before? Cheap, and catches most wrong turns."""
    if text is None or not shape and not text:
        return False
    if not shape:
        return True
    if len(text) > shape["max"]:
        return False
    if empty(text) and (shape["digits"] or shape["letters"] is not False):
        return False
    if shape["digits"] and not any(c.isdigit() for c in text):
        return False
    if shape["letters"] is False and any(c.isalpha() for c in text):
        return False
    if shape["letters"] is True and not any(c.isalpha() for c in text):
        return False
    return not shape.get("url") or "/" in text or "." in text


def same(a, b):
    """Two readings of the same fact: equal as text, or as numbers if both are nearly only a number."""
    if a is None or b is None:
        return False
    if a == b or a.casefold() == b.casefold():
        return True
    if (
        len(a) < 24
        and len(b) < 24
        and a[-1:].isdigit() | b[-1:].isdigit() | (a[:1].isdigit() and b[:1].isdigit())
    ):
        la = [c for c in a if c.isalpha()]
        lb = [c for c in b if c.isalpha()]
        if len(la) <= 3 and len(lb) <= 3:
            x, y = numbers(a), numbers(b)
            return len(x) == len(y) == 1 and x[0][0] == y[0][0]
    return False


ECHO = 0.5  # What a second way to the same spot adds, next to a second spot.
SURE = 0.75  # Below this a value is marked as unsure.
DOUBTFUL = 0.5  # As sure as it gets when something that should confirm a value doesn't.


def pooled(spots):
    """{spot: [weights]} -> one weight. Ways that lead to one spot are copies of one witness."""
    return sum(max(ws) + ECHO * (sum(ws) - max(ws)) for ws in spots.values())


class Answer(NamedTuple):
    value: str | None
    sure: float  # 0-1
    place: object = None  # where on this page it was read


def answer(page, field, scope=None):
    """Every program votes, and what the field is known by has to agree."""
    votes, silent, odd = [], {}, []
    for k, p in enumerate(field["programs"]):
        w, spot = p.get("w", 1.0), p.get("spot", 100 + k)
        out, place = _said(page, field, p["do"], scope)
        if any(spot in spots and not same(value, out) for value, spots, _ in votes):
            w *= ECHO  # the strongest speaks for the spot, and a weaker copy only objects
        if out is None or not fits(field.get("shape"), out):
            # silence weighs a lot from a program that was never silent before
            silent.setdefault(spot, []).append(w * p.get("miss", 0.5))
            if out is not None and not empty(out):
                odd.append((out, p["kind"], w, place))
            continue
        for value, spots, _ in votes:
            if same(value, out):
                spots.setdefault(spot, []).append(w)
                break
        else:
            votes.append((out, {spot: [w]}, place))
    if not votes:
        return _odd_one(page, field, odd, scope)
    value, spots, place = max(votes, key=lambda v: pooled(v[1]))
    against = [{k: w for k, w in v[1].items()} for v in votes if v[1] is not spots]
    said, named = _witnessed(page, field, value, scope), _named(page, field)
    if said is False:  # the field's own label knows better, if another program agrees with it
        for v in votes:
            if _witnessed(page, field, v[0], scope):
                (value, spots, place), said = v, True
        against = [v[1] for v in votes if v[1] is not spots]
    if said:  # copies that point at the same spot can't contradict the label printed there
        against = [{k: w for k, w in other.items() if k not in spots} for other in against]
    else:
        against.append(silent)
    backing = pooled(spots) + bool(said)  # its printed label is a witness of its own
    sure = backing / (backing + sum(map(pooled, against)))
    if sure < SURE and (said is False or not named):
        return Answer(None, 0.0)
    if said is False or not named or not _fitting(page, field, value, scope):
        sure = min(sure, DOUBTFUL)
    if _contested(page, field, value, scope):
        sure = min(sure, field.get("most", 1.0))
    return Answer(value, round(sure, 3), place)


HEADINGS = {"th", "dt", "label", "h1", "h2", "h3", "h4", "h5", "h6"}


def in_heading(page, place):
    """Is this piece of text in a heading or a label?"""
    if not isinstance(place, int):
        return False
    i = page.up_to(page.owner[place], HEADINGS | {"td", "dd", "li", "p", "div", "body"})
    return i is not None and page.tag[i] in HEADINGS


def _said(page, field, do, scope):
    """What one program reads, and where. After an empty value comes the next label, which isn't it."""
    text, place = source(page, do, scope)
    out = cut(text, do.get("cut"))
    if out is not None and (
        label(out) in field.get("never", ()) or field.get("plain") and in_heading(page, place)
    ):
        return None, place
    return out, place


def _named(page, field):
    """Does the page print any of the names this goes by?"""
    return "called" not in field or any(goes_by(page, t) for t in field["called"])


def _contested(page, field, value, scope):
    """Is a question about this field still open? Not on a page where every rival says the same."""
    if "rivals" not in field:
        return "most" in field
    return not all(same(_said(page, field, do, scope)[0], value) for do in field["rivals"])


def _odd_one(page, field, odd, scope):
    """ "Free" where a price was: worth telling, but never as something to rely on."""
    for out, kind, w, place in odd if _named(page, field) else ():
        backed = w >= 1 or any(same(out, o) and k != kind for o, k, _, _ in odd)
        if len(out) <= 60 and backed and _witnessed(page, field, out, scope) is not False:
            return Answer(out, 0.1, place)
    return Answer(None, 0.0)


def _witnessed(page, field, value, scope):
    """Does the field's own printed label say so? None if it says nothing."""
    heard = (_said(page, field, w, scope)[0] for w in field.get("witness", ()))
    heard = next((h for h in heard if h is not None), None)
    return None if heard is None else same(heard, value)


def _other_unit(page, do, value, scope):
    """Is this 340 mm, where it used to be cm?"""
    unit = do.get("cut", {}).get("unit")
    if not unit or not same(run(page, do, scope), value):
        return False
    after = source(page, do, scope)[0].partition(value)[2]
    return not re.match(rf"\s?{re.escape(unit)}(?!\w)", after, re.IGNORECASE)


def _fitting(page, field, value, scope):
    """Has it the usual sign or unit, and is it where such values usually are?"""
    shape = field.get("shape") or {}
    if "signs" in shape and not set(shape["signs"]) & set(signs(value)):
        return False
    if shape.get("unit") and not any(c.isalpha() for c in value):
        return False
    if len(numbers(value)) > shape.get("count", 100):
        return False  # two prices, where there was one
    if "odd" in shape and oddities(value, field.get("as")) - set(shape["odd"]):
        return False
    if any(_other_unit(page, p["do"], value, scope) for p in field["programs"]):
        return False
    after = label(run(page, field["then"][0], scope)) if "then" in field else ""
    if any(c.isdigit() for c in after) and after != field["then"][1]:
        return False  # a second figure follows, where there was only ever one
    if field.get("witness") or not field.get("within"):
        return True
    for do in (p["do"] for p in field["programs"]):
        if "at" in do and "json" not in do and same(run(page, do, scope), value):
            # the first price on the page may be another product's
            here = around(page, locate(page, do["at"], scope))
            return sum(x in here for x in field["within"]) >= 0.6 * len(field["within"])
    return True


def read(page, field, scope=None):
    """-> (value, how sure: 0-1)."""
    return answer(page, field, scope)[:2]


def convert(value, kind, base):
    if value is None:
        return None
    if kind == "number":
        return number(value)
    if kind == "url":
        return urljoin(base, value)
    return value


def _record(page, fields, scope=None):
    """Every field of one record. Two that read the very same words can't both be right."""
    got = {name: answer(page, field, scope) for name, field in fields.items()}
    for a, b in ((a, b) for a in got for b in got if a < b):
        x, y = got[a], got[b]
        if x.value is None or x.place is None or x.place != y.place or x.value != y.value:
            continue
        if b not in fields[a].get("twins", ()):
            weaker = a if x.sure < y.sure else b
            got[weaker] = got[weaker]._replace(sure=min(got[weaker].sure, DOUBTFUL))
    return got


def use(page, recipe):
    """The whole recipe on a page -> {"field": value}, {"field": sureness}."""
    with page.time_limit():
        got = _record(page, recipe["fields"])
    out = {k: convert(a.value, recipe["fields"][k].get("as"), page.base) for k, a in got.items()}
    return out, {k: a.sure for k, a in got.items()}


MOST_ROWS = 5000


def rows_of(page, spec):
    """The records of a list, as scopes: elements, or runs of siblings when "run" is set."""
    if "json" in spec:
        docs = page.json()
        data = dig(docs[spec["json"]], spec["at"]) if spec["json"] in docs else None
        if not isinstance(data, list):
            return []
        return [x for x in data if isinstance(x, dict)][:MOST_ROWS]
    hits = []
    for where in _containers(page, spec.get("in"), spec.get("shown")):
        found = find(page, spec["each"], where)
        hits += [i for i in found if not spec.get("direct") or page.parent[i] == where]
    if spec.get("run"):
        out, mates = [], {}
        for a, b in zip(hits[:MOST_ROWS], [*hits[1:], len(page.els)]):
            up = page.parent[a]
            if up not in mates:
                mates[up] = page.children(up)
            out.append(page.span(a, mates[up][bisect_left(mates[up], b) - 1]))
        return out
    hits = [i for i in hits if page.grid(i) != {}]  # column headings are no record
    heads = set(spec.get("heads") or ())
    table = lambda i: page.up_to(i, ("table",))
    right = {table(i) for i in hits if heads and heads <= set(page.grid(i) or ())}
    ours = [i for i in hits if table(i) in right]  # not the rows of the table beside it
    return (ours or hits or _under(page, heads))[:MOST_ROWS]


def _under(page, heads):
    """The rows of the longest table with these column headings, when it isn't where it was."""
    tables = {}
    for i in page.by_tag.get("tr", ()) if heads else ():
        if set(heads) <= set(page.grid(i) or ()):
            tables.setdefault(page.up_to(i, ("table",)), []).append(i)
    return max(tables.values(), key=len, default=[])


def _containers(page, steps, shown=False):
    """Where the records are: the whole page, one place, or every place that repeats an id."""
    if not steps:
        return [None]
    if shown:
        return [i for i in built_alike(page, steps) if not page.hidden(i)][:1]
    if len(steps) == 1 and "id" in steps[0]:
        return page.attr_hits("id", steps[0]["id"])
    where = locate(page, steps)
    return [] if where is None else [where]


def built_alike(page, steps):
    """Every place that fits these steps, not only the first. One table may be there for each tab."""
    first = {k: v for k, v in steps[0].items() if k != "n"} if steps else {}
    if first.keys().isdisjoint(("class", "attr", "tag")):
        return []
    places = (locate(page, steps[1:], i) for i in find(page, first, None))
    return [i for i in places if i is not None]


def use_rows(page, recipe):
    """A list recipe on a page -> [{"field": value}], {"field": how sure, over all rows}.

    A row that isn't sure of something says so itself: {"price": "Free", "unsure": ["price"]}.
    """
    need, fields = recipe["rows"].get("need"), recipe["fields"]
    with page.time_limit():
        read = [_record(page, fields, scope) for scope in rows_of(page, recipe["rows"])]
    rows = []
    for got in read:
        row = {
            k: convert(a.value, fields[k].get("as"), page.base) if a.sure else None
            for k, a in got.items()
        }
        if any(v is not None for v in row.values()) and not (need and row.get(need) is None):
            rows.append((row, {k: a.sure for k, a in got.items() if row[k] is not None}))
    sure = {}
    for name in fields:
        marks = sorted(s[name] for _, s in rows if name in s)
        if marks:
            sure[name] = marks[len(marks) // 2]
    for row, marks in rows:
        unsure = [k for k, s in marks.items() if s < SURE <= sure[k]]
        if unsure:
            row["unsure"] = unsure
    return [row for row, _ in rows], sure


def titled(url, values):
    """The values with the page's address, which makes way for a field that is itself called url."""
    name = next(n for n in ("url", "page", "page_url", "page_address") if n not in values)
    return {name: url, **values}


# --- is this a recipe at all? It may come from a stranger, so every part is checked before use.

SHORT, LONG = 200, 2000  # The longest name or label, and the longest address or piece of text.


def _text(x, most=SHORT):
    return isinstance(x, str) and 0 < len(x) <= most


def _whole(x, low, high):
    return isinstance(x, int) and not isinstance(x, bool) and low <= x <= high


def _share(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and 0 <= x <= 1


def _pair(x):
    return isinstance(x, list) and len(x) == 2 and all(isinstance(t, str) for t in x)


def _nth_ok(x):
    return _whole(x, -1, 5000)


def _flag(x):
    return isinstance(x, bool)


def _words(x, most=20):
    return isinstance(x, list) and 0 < len(x) <= most and all(_text(t) for t in x)


# What names each kind of step or cut, and everything that may stand beside it.
STEPS = {
    "id": {"id": _text},
    "label": {"label": _text, "tag": _text, "n": _nth_ok},
    "opens": {"opens": _text, "n": _nth_ok},
    "col": {"col": _text},
    "child": {"child": _text, "n": _nth_ok},
    "up": {"up": lambda x: _whole(x, 1, 50)},
    "sib": {"sib": lambda x: _whole(x, -50, 50)},
    "follow": {"follow": _text, "n": _nth_ok, "next": _flag},
    "class": {"class": _text, "tag": _text, "n": _nth_ok},
    "attr": {"attr": lambda x: _pair(x) and _text(x[0]) and len(x[1]) <= SHORT, "tag": _text, "n": _nth_ok},
    "tag": {"tag": _text, "n": _nth_ok},
}  # fmt: skip
CUTS = {
    "number": {"number": lambda x: _whole(x, -1, 100), "near": _words, "unit": _text},
    "word": {"word": lambda x: _whole(x, -12, 100)},
    "until": {"until": lambda x: x == "digit"},
    "after": {"after": _text, "before": _text, "end": _flag, "near": _words},
    "before": {"before": _text, "end": _flag, "near": _words},
}


def _parts(x, kinds, what):
    """Is x one of these kinds, with nothing unknown in it?"""
    if not isinstance(x, dict):
        return f"{what} isn't a group of named parts"
    allowed = next((parts for kind, parts in kinds.items() if kind in x), None)
    if allowed is None:
        return f"{what} is of a kind that doesn't exist"
    for key, value in x.items():
        if key not in allowed:
            return f"{what} has an unknown part {str(key)[:40]!r}"
        if not allowed[key](value):
            return f"{what} has a {key!r} that makes no sense"
    return None


def _bad_steps(steps, what="a place"):
    if not isinstance(steps, list) or len(steps) > 25:
        return f"{what} isn't a short list of steps"
    return next((why for s in steps if (why := _parts(s, STEPS, "a step"))), None)


def _bad_path(steps):
    """A path into JSON: keys, positions, "*" or {"where": [key, value]}."""
    if not isinstance(steps, list) or len(steps) > 25:
        return "a path into data isn't a short list of steps"
    wide = sum(s == "*" or isinstance(s, dict) for s in steps)
    if steps.count("*") > 2 or wide > 4:
        return "a path into data asks for too much work"
    for s in steps:
        if isinstance(s, dict):
            if set(s) != {"where"} or not _pair(s["where"]) or max(map(len, s["where"])) > SHORT:
                return "a path into data has a 'where' that makes no sense"
        elif not (isinstance(s, str) and len(s) <= LONG or _whole(s, -5000, 5000)):
            return "a path into data has a step that makes no sense"
    return None


ATTRIBUTE = re.compile(r"@[A-Za-z_:][\w:.-]*", re.ASCII)


def _bad_program(p):
    if not isinstance(p, dict):
        return "a program isn't a group of named parts"
    extra = {"cut"}
    if "json" in p:
        extra |= {"json", "at"}
        why = None if _text(p["json"], LONG) else "a program reads data with no name"
        why = why or _bad_path(p.get("at"))
    elif "said" in p:
        extra |= {"said", "skip", "n"}
        fine = (
            _text(p["said"])
            and _whole(p.get("skip", 1), -50, 50)
            and _whole(p.get("n", 0), -1, 5000)
        )
        why = None if fine else "a program looks beside words that make no sense"
    else:
        extra |= {"at", "take", "is"}
        if "is" in p and not _words(p["is"]):
            return "a program wants a kind of element that makes no sense"
        why = _bad_steps(p.get("at"))
        take = p.get("take", "text")
        if not why and not (
            take == "text"
            or _text(take) and (ATTRIBUTE.fullmatch(take) or take[:3] == "own" and take[3:].isdecimal() and len(take) < 7)
        ):  # fmt: skip
            why = "a program takes something that doesn't exist"
    if why:
        return why
    if unknown := set(p) - extra:
        return f"a program has an unknown part {str(min(unknown, key=str))[:40]!r}"
    return _parts(p["cut"], CUTS, "a cut") if p.get("cut") else None


SHAPE = {
    "max": lambda x: _whole(x, 1, 100_000),
    "digits": _flag,
    "letters": lambda x: x is None or _flag(x),
    "url": _flag,
    "unit": _flag,
    "signs": _words,
    "count": lambda x: _whole(x, 0, 1000),
    "odd": lambda x: x == [] or _words(x),
}


def _bad_shape(shape):
    if not isinstance(shape, dict) or not {"max", "digits", "letters"} <= set(shape):
        return "a field's shape is missing a part"
    good = all(k in SHAPE and SHAPE[k](v) for k, v in shape.items())
    return None if good else "a field's shape makes no sense"


def valid(field: dict) -> str | None:
    """None if this is a field the interpreter can read, otherwise a short reason why not."""
    if not isinstance(field, dict):
        return "a field isn't a group of named parts"
    if unknown := set(field) - {
        "programs",
        "shape",
        "as",
        "witness",
        "within",
        "then",
        "twins",
        "most",
        "rivals",
        "never",
        "called",
        "plain",
    }:
        return f"a field has an unknown part {str(min(unknown, key=str))[:40]!r}"
    if "as" in field and field["as"] not in ("number", "url"):
        return "a field is of a kind that doesn't exist"
    programs = field.get("programs")
    if not isinstance(programs, list) or not 0 < len(programs) <= 8:
        return "a field needs between 1 and 8 programs"
    for p in programs:
        if not isinstance(p, dict) or set(p) - {"do", "kind", "w", "miss", "spot"} or "do" not in p:
            return "a program has missing or unknown parts"
        if not _whole(p.get("spot", 0), 0, 100):
            return "a program's spot makes no sense"
        w = p.get("w", 1)
        if not _text(p.get("kind")) or not _share(w) or not w or not _share(p.get("miss", 0)):
            return "a program's weight or kind makes no sense"
        if why := _bad_program(p["do"]):
            return why
    for part in ("witness", "rivals"):
        more = field.get(part, [])
        if not isinstance(more, list) or len(more) > 4:
            return f"a field's {part} aren't a short list of programs"
        if why := next((why for p in more if (why := _bad_program(p))), None):
            return why
    if "then" in field:
        then = field["then"]
        if (
            not isinstance(then, list)
            or len(then) != 2
            or _bad_program(then[0])
            or not _text(then[1])
        ):
            return "what follows a field makes no sense"
    if not all(_words(field[k], 40) for k in ("within", "twins", "never", "called") if k in field):
        return "a field's surroundings make no sense"
    if not isinstance(field.get("plain", True), bool):
        return "a field has a switch that isn't true or false"
    if not _share(field.get("most", 1)):
        return "a field's doubt makes no sense"
    return _bad_shape(field["shape"]) if field.get("shape") else None


def valid_rows(rows: dict) -> str | None:
    """None if this says which parts of a page are records, otherwise a short reason why not."""
    if not isinstance(rows, dict):
        return "its rows aren't a group of named parts"
    known = (
        {"json", "at", "need"}
        if "json" in rows
        else {"each", "in", "direct", "run", "need", "heads", "shown"}
    )
    if unknown := set(rows) - known:
        return f"its rows have an unknown part {str(min(unknown, key=str))[:40]!r}"
    if "heads" in rows and not _words(rows["heads"], 40):
        return "its rows are under headings that make no sense"
    if "need" in rows and not _text(rows["need"]):
        return "its rows need a field that makes no sense"
    if "json" in rows:
        return _bad_path(rows.get("at")) if _text(rows["json"], LONG) else "its rows have no name"
    if not all(isinstance(rows.get(k, True), bool) for k in ("direct", "run", "shown")):
        return "its rows have a switch that isn't true or false"
    each = {k: STEPS[k] for k in ("class", "attr", "tag")}
    return _bad_steps(rows.get("in", [])) or _parts(rows.get("each"), each, "what its rows are")
