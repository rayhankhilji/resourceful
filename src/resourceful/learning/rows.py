"""Learns lists: which parts of a page are the records, and how to read each one."""

import math
from itertools import pairwise
from weakref import WeakKeyDictionary

from .page import clean
from .program import (
    DOUBTFUL,
    _record,
    built_alike,
    classes,
    find,
    locate,
    rows_of,
    same,
    use_rows,
)
from .teach import (
    UNSETTLED,
    _steps_down,
    anchors,
    generalize,
    generated,
    json_programs,
    keep_apart,
    learn_field,
    sayings,
    settle,
    targets,
)

_WHERE = WeakKeyDictionary()  # {page: {value: elements}}, as every step asks again


def _where(page, v):
    """Elements that hold a value in any way."""
    known = _WHERE.setdefault(page, {})
    if v not in known:
        known[v] = list(dict.fromkeys(i for _, i, _, _ in targets(page, v)))
    return known[v]


def on_page(page, v):
    """Is the value anywhere it could be read from?"""
    return bool(_where(page, v) or json_programs(page, v) or sayings(page, v))


def _up(page, i):
    out = [i]
    while page.parent[out[-1]] >= 0:
        out.append(page.parent[out[-1]])
    return out


def _shared(page, a, b):
    """The classes two records have in common, or none."""
    return [c for c in classes(page, a) if c in classes(page, b)]


def find_rows(page, one, two):
    """Which elements are the records, given the values of two of them? Best guesses first."""
    spots = [{f: _where(page, v)[:25] for f, v in row.items()} for row in (one, two)]
    fields = [f for f in one if spots[0][f] and spots[1].get(f) and one[f] != two.get(f)]
    guesses = {}
    for f in sorted(fields, key=lambda f: len(spots[0][f]) * len(spots[1][f]))[:3]:
        for a in spots[0][f]:
            line = _up(page, a)
            for b in spots[1][f]:
                if a == b:
                    continue
                other = _up(page, b)
                common = next((x for x in line if x in set(other)), None)
                if common is None or a == common or b == common:
                    continue
                ra, rb = line[line.index(common) - 1], other[other.index(common) - 1]
                if page.tag[ra] != page.tag[rb] or (ra, rb) in guesses:
                    continue
                guesses[ra, rb] = _score_rows(page, common, ra, rb, spots)
    ranked = sorted((g for g in guesses.values() if g), key=lambda g: -g["score"])
    return ranked[:4]


def _score_rows(page, common, ra, rb, spots):
    def held(lo, hi, row):
        return sum(any(lo <= i <= hi for i in at) for at in row.values())

    whole = held(ra, page.last[ra], spots[0]) + held(rb, page.last[rb], spots[1])
    size = page.last[ra] - ra + 1
    best = {"in": common, "a": ra, "b": rb, "run": False, "score": whole - size / 5000}
    if whole < sum(map(len, spots)):
        # perhaps one record is several siblings, like a story and its points on Hacker News
        kids = page.children(common)
        shared = _shared(page, ra, rb)

        def head(k):
            return page.tag[k] == page.tag[ra] and all(c in classes(page, k) for c in shared)

        ends = []
        for r in (ra, rb):
            k = kids.index(r)
            j = k
            while j + 1 < len(kids) and not head(kids[j + 1]) and j - k < 8:
                j += 1
            ends.append(page.last[kids[j]])
        more = held(ra, ends[0], spots[0]) + held(rb, ends[1], spots[1])
        if shared and more > whole:
            best |= {"run": True, "score": more - 0.5 - size / 5000}
    if not best["run"]:
        best["inner"] = [_smallest(page, r, at.values()) for r, at in zip((ra, rb), spots)]
    return best


def _smallest(page, r, spots):
    """The innermost element that still holds every value this record holds.

    Some pages put one record in a wrapper of its own and the next three in a shared one.
    """
    need = [at for at in spots if any(r <= i <= page.last[r] for i in at)]
    while True:
        down = [
            k
            for k in page.children(r)
            if all(any(k < i <= page.last[k] for i in at) for at in need)
        ]
        if not down:
            return r
        r = down[0]


def row_specs(page, g):
    """Ways to say which elements are records."""
    ra, rb, common = g["a"], g["b"], g["in"]
    tag, out = page.tag[ra], []
    run = {"run": True} if g["run"] else {}
    for c in _shared(page, ra, rb):
        out.append(({"each": {"tag": tag, "class": c}, **run}, 0.6 + 3 * generated(c)))
    a, b = g.get("inner", (ra, rb))
    if (a, b) != (ra, rb) and page.tag[a] == page.tag[b]:
        for c in _shared(page, a, b):
            out.append(({"each": {"tag": page.tag[a], "class": c}}, 0.7 + 3 * generated(c)))
    for key in ("itemtype", "itemprop", "role", "data-testid", "data-component-type"):
        val = page.els[ra].get(key)
        if val and val == page.els[rb].get(key):
            out.append(({"each": {"tag": tag, "attr": [key, val]}, **run}, 0.4))
    holders = [([s], c) for s, _, c in anchors(page, common)[:5]]
    if page.parent[common] > 0:
        for s, _, c in anchors(page, page.parent[common])[:4]:
            down, dc = _steps_down(page, page.parent[common], common)
            holders.append(([s, *down], c + dc))
    if not holders:
        body = page.by_tag.get("body", [0])[0]
        steps, c = _steps_down(page, body, common)
        holders.append(([{"child": "body"}, *steps], 3 + c))
    if not run:
        for steps, c in sorted(holders, key=lambda h: h[1])[:4]:
            out.append(({"in": steps, "each": {"tag": tag}, "direct": True}, 1.0 + c))
    return out


def learn_rows(page, rows, more=()):
    """page: a list page; rows: two (or more) of its records; more: [(page, row)] from others."""
    wanted = [(page, r) for r in rows] + list(more)
    figures = {k for _, r in wanted for k, v in r.items() if _figure(v)}
    wanted = [(p, {k: clean(v) for k, v in r.items() if v not in (None, "")}) for p, r in wanted]
    rows = [r for p, r in wanted if p is page]
    best, finder = None, _Finder()
    for spec, cost in sorted(_options(page, rows), key=lambda o: o[1])[:16]:
        examples = finder.examples(wanted, spec)
        if not examples:
            continue
        fields, report = _learn_fields(page, spec, examples, figures)
        if not fields:
            continue
        recipe = {"rows": dict(spec), "fields": fields}
        out, _ = use_rows(page, recipe)
        left = _left_out(page, spec, fields)
        score = _score(page, spec, out, len(rows[0]), fields) - 0.25 * cost
        score -= 3 * left / (len(out) + left) if left else 0
        if best is None or score > best[0]:
            best = (score, recipe, report)
    if not best:
        return None, {"failed": "no repeating structure holds both rows"}
    _, recipe, report = best
    _name_table(recipe)
    _find_needed(page, recipe)
    ours, *others = lists_alike(page, recipe["rows"]) or [None]
    if any(map(page.hidden, others)) and not page.hidden(ours):
        recipe["rows"]["shown"] = True  # each tab has such a list, and the open one is wanted
    return recipe, report


def _left_out(page, spec, fields):
    """How many neighbours of the records read just like them, but aren't taken for records?

    Every other row of a striped table has a class of its own, which both examples may share.
    """
    if "json" in spec or spec.get("run"):
        return 0
    hits = rows_of(page, spec)
    tags = {page.tag[i] for i in hits}
    near = {k for p in {page.parent[i] for i in hits} for k in page.children(p)}.difference(hits)
    near = [k for k in near if page.tag[k] in tags and page.grid(k) != {}]
    reads = ([a.sure >= DOUBTFUL for a in _record(page, fields, k).values()] for k in near[:400])
    return sum(sum(sure) >= 0.6 * len(fields) for sure in reads)


def _rivals(name, field, examples, rest):
    """Other columns that say the same in every example, and something else in another row."""
    mine = (field["programs"][0]["do"].get("at") or [{}])[0]
    mine = mine.get("col") if isinstance(mine, dict) else None
    if not mine or mine == name.replace("_", " ").casefold():
        return []

    def cells(page, scope):
        return {h: page.text(c) for h, c in (page.grid(scope) or {}).items()}

    agree = [{h for h, t in cells(p, s).items() if same(t, v)} for p, v, s in examples]
    others = [cells(p, s) for p, s in rest]
    return [
        {"at": [{"col": h}]} for h in sorted(set.intersection(*agree) - {mine})
        if any(h in row and mine in row and not same(row[h], row[mine]) for row in others)
    ]  # fmt: skip


def _figure(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _options(page, rows):
    """Every way to say which parts of the page are records, with how far-fetched it is."""
    out = _json_rows(page, rows)
    for g in find_rows(page, rows[0], rows[1]):
        missed = sum(map(len, rows[:2])) - g["score"]
        out += [(spec, cost + 2 * missed) for spec, cost in row_specs(page, g)]
    return out


class _Finder:
    """Says which record is which example. Remembers, as most rules name the same records."""

    def __init__(self):
        self.seen = {}

    def examples(self, wanted, spec):
        """[(page, row, record)], or nothing unless each row has a record of its own."""
        out, scopes = [], {}
        for page, row in wanted:
            there = scopes.setdefault(id(page), None) or rows_of(page, spec)
            scopes[id(page)] = there
            close = [
                (self._close(page, row, there[k], spec), -k)
                for k in self._likely(page, row, there, spec)
            ]
            held, k = max(close, default=(0, 0))
            if not held:
                return []
            out.append((page, row, there[-k]))
        return out if len({(id(p), _key(p, s)) for p, _, s in out}) == len(wanted) else []

    def _likely(self, page, row, scopes, spec):
        """A quick look at every record, so that only a few need a close one."""
        if "json" in spec:
            return range(min(len(scopes), 400))
        marks = [(self._rough(page, row, s), -k) for k, s in enumerate(scopes)]
        return [-k for n, k in sorted(marks, reverse=True)[:5] if n]

    def _rough(self, page, row, scope):
        text = _told(page, scope)
        return sum(
            v.casefold() in text or any(page.inside(i, scope) for i in _where(page, v))
            for v in row.values()
        )

    def _close(self, page, row, scope, spec):
        held = 0
        for v in row.values():
            key = (id(page), v, _key(page, scope))
            if key not in self.seen:
                self.seen[key] = _holds(page, v, scope, spec)
            held += self.seen[key]
        return held


def _learn_fields(page, spec, examples, figures):
    """One recipe for each field, tested on up to eight of the page's other records."""
    taken = {_key(page, s) for p, _, s in examples if p is page}
    rest = [s for s in rows_of(page, spec) if _key(page, s) not in taken]
    extra = [(page, s) for s in rest[:: max(1, len(rest) // 8)][:8]]
    fields, report, first = {}, {}, examples[0][1]
    for name in first:
        shown = [(p, r[name], s) for p, r, s in examples if name in r]
        others = {k: v for k, v in first.items() if k != name}
        got = learn_field(shown, extra, name, others, name in figures)
        if got:
            field = got["field"]
            _settle(field, shown, extra)
            if name in figures:
                field["as"] = "number"
            twins = [k for k in others if all(r.get(k) == r.get(name) for _, r, _ in examples)]
            if twins:
                field["twins"] = twins
            settle(field, got["doubt"])
            if not got["doubt"] and (
                rivals := _rivals(name, field, shown, [(page, s) for s in rest[:200]])
            ):
                field |= {"most": UNSETTLED, "rivals": rivals[:3]}
            fields[name] = field
            report[name] = got["proof"] | {"doubt": got["doubt"] and got["doubt"]["options"]}
    keep_apart(fields)
    return fields, report


def _settle(field, examples, extra):
    """In a table with headings only a column's heading names it. Elsewhere the kind of element
    does, if a record without this value has something of another kind in its place."""
    headed = [
        p
        for p in field["programs"]
        if any("col" in s for s in p["do"].get("at", ()) if isinstance(s, dict))
    ]
    if headed:
        field["programs"] = headed
        return
    for p in field["programs"]:
        if "at" in p["do"] and "json" not in p["do"] and (kind := _kind(p["do"], examples, extra)):
            p["do"]["is"] = kind


def _kind(do, examples, extra):
    """The classes every example has, if some other record's answer has only classes that belong
    to something else in the examples."""
    ends = [(page, locate(page, do["at"], s)) for page, _, s in examples]
    if any(i is None or page.tag[i] in ("td", "th") for page, i in ends):
        return None
    kinds = [classes(page, i) for page, i in ends]
    common = [c for c in kinds[0] if all(c in k for k in kinds) and not generated(c)]
    known = {
        c for page, _, s in examples for e in range(page.begin(s), page.last[s] + 1)
        for c in classes(page, e)
    }  # fmt: skip
    for page, s in extra if common else ():
        i = locate(page, do["at"], s)
        there = set(classes(page, i)) if i is not None else set()
        if there & known and not there & set(common):
            return common
    return None


def _score(page, spec, out, wanted, fields):
    """More fields and fuller, different records are better. Records inside records are worse."""
    full = [sum(r[f] is not None for f in fields) / wanted for r in out]
    filled = sum(full) / len(full) if full else 0
    repeats = 1 - len({repr(r) for r in out}) / len(out) if out else 0
    nested = 0
    if "json" not in spec and not spec.get("run"):
        scopes = rows_of(page, spec)
        nested = sum(b <= page.last[a] for a, b in pairwise(scopes)) / len(scopes)
    solid = sum(f >= 0.6 for f in full)
    return (
        4 * len(fields) / wanted + 2 * filled + 0.35 * math.log2(1 + solid) - 3 * (repeats + nested)
    )


def _name_table(recipe):
    """A table whose columns are all read by heading can be known by those headings as well."""
    firsts = [f["programs"][0]["do"].get("at") or [{}] for f in recipe["fields"].values()]
    heads = [next((s["col"] for s in at if "col" in s), None) for at in firsts if at]
    if "json" not in recipe["rows"] and sum(map(bool, heads)) > 1:
        recipe["rows"]["heads"] = sorted({h for h in heads if h})


def lists_alike(page, spec):
    """If this reads the first of several lists that are built alike, all of them."""
    alike = built_alike(page, spec.get("in"))
    alike = [i for i in alike if len(find(page, spec["each"], i)) > 1]
    return alike if alike[:1] == [locate(page, spec.get("in", []))] else []


def _find_needed(page, recipe):
    """A record without its most reliable field is an advert or a header."""
    out = use_rows(page, recipe)[0]
    filled = {f: sum(r[f] is not None for r in out) for f in recipe["fields"]}
    top = max(filled, key=filled.get)
    if filled[top] >= 0.8 * len(out):
        recipe["rows"]["need"] = top


def find_rows_again(page, rows):
    """After a redesign: look for two records we already know, and learn the page afresh from them.

    Values that changed since can't be found, so it may come back without some of the fields. It
    needs at least half of them, and most of the known records that are still there.
    """
    names = list(dict.fromkeys(k for r in rows for k in r))
    there = [
        {k: v for k, v in r.items() if v not in (None, "") and on_page(page, clean(v))}
        for r in rows
    ]
    there = [r for r in there if 2 * len(r) >= len(names)]
    fullest = sorted(pairwise(there), key=lambda two: -len(two[0].keys() & two[1].keys()))
    best, most = None, 0
    for one, two in fullest[:4]:
        shared = [k for k in names if k in one and k in two]
        if 2 * len(shared) < len(names):
            continue
        recipe, _ = learn_rows(page, [{k: r[k] for k in shared} for r in (one, two)])
        if not recipe or 2 * len(recipe["fields"]) < len(names):
            continue
        cells = _found_cells(page, recipe, [r for r in there if r.keys() & recipe["fields"].keys()])
        if cells > most:
            best, most = recipe, cells
    return best


def _found_cells(page, recipe, known):
    """How many known values it reads, each in the record it belongs to. 0 if it misses most."""
    said = [set(map(clean, r.values())) for r in use_rows(page, recipe)[0]]
    wanted = [{clean(v) for k, v in r.items() if k in recipe["fields"]} for r in known]
    held = [max((len(w & s) for s in said), default=0) for w in wanted]
    found = [h for h, w in zip(held, wanted) if 2 * h > len(w)]
    return sum(found) if 2 * len(found) > len(known) else 0


def _key(page, scope):
    """The same for the same record, however often the page is asked for its records."""
    return (page.begin(scope), page.last[scope]) if isinstance(scope, int) else id(scope)


def _told(page, scope):
    """All that a record says, with the cells it shares with the rows above it."""
    shared = (c for c in (page.grid(scope) or {}).values() if not page.inside(c, scope))
    return " ".join(map(page.text, (scope, *shared))).casefold()


def _holds(page, v, scope, spec):
    if "json" in spec:
        return bool(json_programs(page, v, scope, spec["json"]))
    if v.casefold() in _told(page, scope):
        return True
    return bool(targets(page, v, scope))


def _json_rows(page, rows):
    """Lists of objects in embedded JSON that hold the example rows."""
    out = []

    def leaves(x, depth=0):
        if isinstance(x, dict):
            for y in x.values():
                yield from leaves(y, depth + 1)
        elif isinstance(x, list):
            for y in x[:50]:
                yield from leaves(y, depth + 1)
        elif x is not None:
            yield clean(x)

    def has(item, row):
        got = set(leaves(item))
        return sum(any(same(v, g) for g in got if g) for v in row.values())

    def walk(data, path, doc, depth):
        if depth > 12:
            return
        if isinstance(data, list) and len(data) > 1:
            dicts = [x for x in data[:200] if isinstance(x, dict)]
            if len(dicts) > 1:
                need = 0.7 * len(rows[0])
                hits = [max((has(x, r) for x in dicts), default=0) for r in rows[:2]]
                if min(hits) >= max(1, need):
                    for steps, cost in generalize(path)[:3]:
                        missed = len(rows[0]) * 2 - sum(hits)
                        out.append(({"json": doc, "at": steps}, cost + 2 * missed))
        for k, x in (
            data.items()
            if isinstance(data, dict)
            else enumerate(data[:60])
            if isinstance(data, list)
            else ()
        ):
            walk(x, [*path, (k, data)], doc, depth + 1)

    for doc, data in page.json().items():
        walk(data, [], doc, 0)
    return out
