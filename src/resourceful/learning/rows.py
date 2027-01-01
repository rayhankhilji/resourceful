"""Learns lists: which parts of a page are the records, and how to read each one."""

import math

from .page import clean
from .program import rows_of, same, use_rows
from .teach import _steps_down, anchors, generalize, generated, json_programs, learn_field, targets


def _where(page, v, scope=None):
    """Elements that hold a value in any way."""
    return list(dict.fromkeys(i for _, i, _, _ in targets(page, v, scope)))


def on_page(page, v):
    """Is the value anywhere a list could be read from?"""
    return bool(_where(page, v) or json_programs(page, v))


def _up(page, i):
    out = [i]
    while page.parent[out[-1]] >= 0:
        out.append(page.parent[out[-1]])
    return out


def _shared(page, a, b):
    """The classes two records have in common, or none."""
    ca, cb = ((page.els[x].get("class") or "").split() for x in (a, b))
    return [c for c in ca if c in cb]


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
            return page.tag[k] == page.tag[ra] and all(
                c in (page.els[k].get("class") or "").split() for c in shared
            )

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
    return best


def row_specs(page, g):
    """Ways to say which elements are records."""
    ra, rb, common = g["a"], g["b"], g["in"]
    tag, out = page.tag[ra], []
    run = {"run": True} if g["run"] else {}
    for c in _shared(page, ra, rb):
        out.append(({"each": {"tag": tag, "class": c}, **run}, 0.6 + 3 * generated(c)))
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
        holders.append((steps, 3 + c))
    if not run:
        for steps, c in sorted(holders, key=lambda h: h[1])[:4]:
            out.append(({"in": steps, "each": {"tag": tag}, "direct": True}, 1.0 + c))
    return out


def learn_rows(page, rows, siblings=()):
    """page: a list page; rows: two (or more) of its records; siblings: other list pages."""
    raw = rows
    rows = [{k: clean(v) for k, v in r.items() if v not in (None, "")} for r in rows]
    options = _json_rows(page, rows)
    for g in find_rows(page, rows[0], rows[1]):
        for spec, cost in row_specs(page, g):
            options.append((spec, cost + 2 * (sum(map(len, rows[:2])) - g["score"]), None))
    best = None
    for spec, cost, _ in sorted(options, key=lambda o: o[1])[:12]:
        scopes = rows_of(page, spec)
        if len(scopes) < 2:
            continue
        mine = []
        for row in rows:  # which record is which example?

            def held(s):
                return sum(bool(programs_quick(page, v, s, spec)) for v in row.values())

            mark = [(held(s), -k, s) for k, s in enumerate(scopes[:400])]
            top = max(mark)
            if top[0] == 0:
                break
            mine.append((row, top[2]))
        if len(mine) < len(rows) or _key(mine[0][1]) == _key(mine[1][1]):
            continue
        ids = {_key(s) for _, s in mine}
        rest = [s for s in scopes if _key(s) not in ids]
        step = max(1, len(rest) // 8)
        extra = [(page, s) for s in rest[::step][:8]]
        for sib in siblings:
            there = rows_of(sib, spec)
            extra += [(sib, s) for s in there[:: max(1, len(there) // 4)][:4]]
        fields, report = {}, {}
        for name in rows[0]:
            examples = [(page, r[name], s) for r, s in mine if name in r]
            got = learn_field(examples, extra)
            if got:
                if any(isinstance(v, (int, float)) for v in (raw[0].get(name), raw[1].get(name))):
                    got["field"]["as"] = "number"
                fields[name] = got["field"]
                report[name] = got["proof"] | {"doubt": got["doubt"] and got["doubt"]["options"]}
        if not fields:
            continue
        recipe = {"rows": dict(spec), "fields": fields}
        out, _ = use_rows(page, recipe)
        full = [sum(r[f] is not None for f in fields) / len(rows[0]) for r in out]
        filled = sum(full) / len(full) if full else 0
        solid = sum(f >= 0.6 for f in full)
        repeats = 1 - len({repr(r) for r in out}) / len(out) if out else 0
        nested = (
            sum(b <= page.last[a] for a, b in zip(scopes, scopes[1:])) / len(scopes)
            if "json" not in spec and not spec.get("run")
            else 0
        )
        score = (
            -3 * (repeats + nested)
            + 4 * len(fields) / len(rows[0])
            + 2 * filled
            + 0.35 * math.log2(1 + solid)
            - 0.25 * cost
        )
        if best is None or score > best[0]:
            best = (score, recipe, report | {"_rows": len(out), "_filled": round(filled, 2)})
    if not best:
        return None, {"failed": "no repeating structure holds both rows"}
    _, recipe, report = best
    # a record without its most reliable field is an advert or a header
    filled = {f: sum(r[f] is not None for r in use_rows(page, recipe)[0]) for f in recipe["fields"]}
    top = max(filled, key=filled.get)
    if filled[top] == report["_rows"] or filled[top] >= 0.8 * report["_rows"]:
        recipe["rows"]["need"] = top
    return recipe, report


def find_rows_again(page, rows):
    """After a redesign: look for two records we already know, and learn the page afresh from them."""
    found = [
        r for r in rows if sum(bool(_where(page, clean(v))) for v in r.values() if v) >= len(r) / 2
    ]
    for k in range(min(4, len(found) - 1)):
        recipe, _ = learn_rows(page, [found[k], found[k + 1]])
        if not recipe or set(recipe["fields"]) != set(rows[0]):
            continue
        said = [set(map(clean, r.values())) for r in use_rows(page, recipe)[0]]
        known = [set(map(clean, r.values())) for r in found]
        if sum(any(len(k & s) * 2 > len(k) for s in said) for k in known) * 2 > len(known):
            return recipe
    return None


def _key(s):
    return id(s) if isinstance(s, (dict, list)) else s


def programs_quick(page, v, scope, spec):
    if "json" in spec:
        return json_programs(page, v, scope, spec["json"])
    if v.casefold() in page.text(scope).casefold():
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
                        out.append(
                            (
                                {"json": doc, "at": steps},
                                cost + 2 * (len(rows[0]) * 2 - sum(hits)),
                                None,
                            )
                        )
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
