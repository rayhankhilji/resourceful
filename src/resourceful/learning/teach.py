"""Finds an example value on a page and works out programs that would find it on the next page too."""

import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any, NamedTuple
from urllib.parse import urljoin

from .page import clean, label, norm, numbers
from .program import (
    DOUBTFUL,
    SIGNS,
    around,
    find,
    fits,
    goes_by,
    in_heading,
    locate,
    oddities,
    pooled,
    prints,
    run,
    same,
    signs,
    source,
)

# Set on half of SWDE, a public set of 80 real websites, and measured on the other half.
HEAT, PRIOR, AGREE, FLOOR = 1.0, 0.4, 3.0, 0.35
ALTERED = 2.5  # cost of an answer that is the right number without its sign, unit or format
CALLED = 1.5  # credit for a label that is what the field was called
SOME = 0.6  # credit for giving at least two different answers on the other pages
UNSETTLED = 0.7  # as sure as a field gets while a question about it is open
CLOSE = 0.6  # the same, before the answers have been weighed against each other
SPLIT = 0.35  # when the runner-up has this share of the winner's support, ask
MAX_TARGETS = 30
MAX_PROGRAMS = 2500
SEMANTIC = ("itemprop", "property", "name", "rel", "itemtype", "data-testid", "data-test", "data-qa", "data-cy",
            "data-field", "data-type", "data-th", "data-label", "data-title", "aria-label", "role", "headers",
            "for", "datatype", "typeof", "data-role", "data-name")  # fmt: skip
VALUE_ATTRS = {"href", "src", "content", "title", "alt", "value", "datetime", "class", "aria-label"}


def generated(name) -> bool:
    """css-1x2y3z, sc-bdVaJa, _3kq9a: names a build tool makes up afresh, so useless next month."""
    if re.search(r"^(css|sc|jsx|svelte|emotion|styles?)-[\w-]*\d|__[A-Za-z0-9_-]{5}$|^_", name):
        return True
    tail = re.split(r"[-_]", name)[-1]
    mixed = sum(
        1 for a, b in pairwise(tail) if a.isdigit() != b.isdigit() or (a.islower() and b.isupper())
    )
    return (len(tail) >= 5 and any(c.isdigit() for c in tail) and mixed >= 2) or bool(
        re.search(r"\d{3,}", name)
    )


# --- where does the value occur?


def _bounded(text, a, b):
    return not (
        (a > 0 and text[a - 1].isalnum() and text[a].isalnum())
        or (b < len(text) and text[b - 1].isalnum() and text[b].isalnum())
    )


def cuts(text, v):
    """Ways to get v out of a longer text, as (cut, cost)."""
    if text == v:
        return [(None, 0.0)]
    out = []
    low, want = text.casefold(), v.casefold()
    if len(low) != len(text):
        low, want = text, v
    at, tries = low.find(want), 0
    while at >= 0 and tries < 4:
        end = at + len(v)
        if _bounded(text, at, end):
            pre, post = text[:at], text[end:]
            afters = {None} if not pre.strip() else set()
            befores = {None} if not post.strip() else set()
            if pre.strip():
                if len(pre) <= 40:
                    afters.add(pre)
                for pattern in (r"\S+\s*$", r"[^\w\s]\s*$", r"\S+\s+\S+\s*$"):
                    m = re.search(pattern, pre)
                    if m:
                        afters.add(m.group())
            if post.strip():
                if len(post) <= 40:
                    befores.add(post)
                for pattern in (r"^\s*\S+", r"^\s*[^\w\s]", r"^\s"):
                    m = re.search(pattern, post)
                    if m:
                        befores.add(m.group())
            if (
                not pre.strip()
                and re.match(r"[\s,;(\[-]+\d", post)
                and not any(ch.isdigit() for ch in v)
            ):
                out.append(({"until": "digit"}, 0.6))  # "Austen, Jane, 1775-1817"
            # in a fixed order, so that the same lesson always makes the same recipe
            for a in sorted(afters, key=str):
                for b in sorted(befores, key=str):
                    c = {k: x for k, x in (("after", a), ("before", b)) if x}
                    if b and norm(b) == norm(post):
                        c["end"] = True  # the last "more" in the text, not the first
                    digits = any(ch.isdigit() for ch in (a or "") + (b or ""))
                    if c:
                        out.append((c, 0.5 + 0.25 * (len(c) - 1) + 0.5 * digits))
        at, tries = low.find(want, at + 1), tries + 1
    words = text.split()
    if v in words and len(words) <= 12:
        k = words.index(v)
        out.append(({"word": k}, 0.9 + 0.2 * k))
        if k >= len(words) - 2:
            out.append(({"word": k - len(words)}, 0.9))
    found = numbers(text)
    mine = numbers(v)
    if len(mine) == 1 and not any(c.isalpha() for c in v):
        for k, (n, a, b) in enumerate(found[:8]):
            if n == mine[0][0] or text[a:b] == v:
                out.append(({"number": k}, 0.45 + 0.2 * k))
                if k == len(found) - 1 and k:
                    out.append(({"number": -1}, 0.6))
    return out


def targets(page, v, scope=None):
    """Elements, text pieces and attributes that hold the value: (take, index, cut options, cost)."""
    out = []
    root = scope if scope is not None else 0
    numeric = len(numbers(v)) == 1 and not any(c.isalpha() for c in v)
    want = v.casefold()
    mine = numbers(v)[0][0] if numeric else None
    figure = next((c for c in v if c in "123456789"), "0")

    def holds(text):
        if want in text.casefold():
            return True
        return (
            numeric
            and len(text) < 300
            and figure in text
            and any(n == mine for n, _, _ in numbers(text))
        )

    # descend to the deepest elements holding it
    stack, deepest = [root], []
    while stack and len(deepest) < 200:
        i = stack.pop()
        kids = [k for k in page.children(i) if page.c1[k] > page.c0[k] and holds(page.text(k))]
        if kids:
            stack.extend(reversed(kids))
        elif holds(page.text(i)):
            deepest.append(i)
    exact, partial = [], []
    for i in deepest:
        text = page.text(i)
        if text == v or same(text, v):
            chain = [i]
            while (
                page.parent[chain[-1]] > 0
                and page.inside(page.parent[chain[-1]], root)
                and page.text(page.parent[chain[-1]]) == text
            ):
                chain.append(page.parent[chain[-1]])
            for j in dict.fromkeys((chain[-1], chain[0])):
                exact.append(
                    ("text", j, [(None, 0.0)] if text == v else cuts(text, v) or [(None, 0.0)], 0.0)
                )
        elif len(text) < 4000:
            c = cuts(text, v)
            if c:
                partial.append(("text", i, c, 0.2 + min(len(text) / 400, 2)))
            for n, piece in enumerate(page.own(i)[:12]):
                c = cuts(piece, v)
                if c:
                    partial.append((f"own{n}", i, c, 0.1 + 0.25 * n))
    # an exact answer whose element also holds a little more, e.g. <td>5 <sup>[1]</sup></td>
    out = (
        exact[:MAX_TARGETS]
        + sorted(partial, key=lambda t: t[3])[: MAX_TARGETS if len(exact) < 3 else 8]
    )
    seen = 0
    for i in range(root if root < len(page.els) else page.begin(root), page.last[root] + 1):
        for key, val in page.els[i].attrib.items():
            if len(val) > 600 or not (key in VALUE_ATTRS or key.startswith("data-")):
                continue
            text = norm(val)
            if text == v or (
                key in ("href", "src")
                and v.startswith(("http", "/"))
                and urljoin(page.base, val) == urljoin(page.base, v)
            ):
                c = [(None, 0.0)]
            elif want in text.casefold() and len(v) > 1:
                c = cuts(text, v)
            else:
                continue
            if c:
                extra = {
                    "content": 0.0,
                    "datetime": 0.1,
                    "class": 0.8,
                    "href": 0.4,
                    "src": 0.4,
                }.get(key, 0.6)
                if page.tag[i] == "meta" and key == "content":
                    extra = 0.3
                out.append(("@" + key, i, c, extra))
                seen += 1
        if seen > 40:
            break
    return out


# --- how could that place be found again?


def anchors(page, a, scope=None):
    """Ways to name an element by what it is, not where it is: (step, kind, cost)."""
    el, tag, out = page.els[a], page.tag[a], []

    def add(step, kind, cost):
        hits = find(page, step, scope)
        if a in hits:
            n = hits.index(a)
            if n <= 12:
                out.append(
                    (
                        step | {"n": n} if n else step,
                        kind,
                        cost + 0.45 * n + (0 if len(hits) == 1 or n else 0.1),
                    )
                )
            if len(hits) > 1 and n == len(hits) - 1:
                out.append((step | {"n": -1}, kind, cost + 0.7))

    name = el.get("id")
    if name and scope is None and page.by_id.get(name) == a:
        out.append(({"id": name}, "id", 3.5 if generated(name) or page.bulk_id(name) else 0.8))
    for key in SEMANTIC:
        val = el.get(key)
        if val and len(val) < 80:
            add(
                {"tag": tag, "attr": [key, val]},
                "attr",
                0.5 if key in ("itemprop", "property") else 1.4 if key == "rel" else 0.9,
            )
    for c in (el.get("class") or "").split()[:6]:
        add({"tag": tag, "class": c}, "class", 4.0 if generated(c) else 1.2)
    if tag in ("h1", "title", "main", "article", "time", "address", "h2"):
        add({"tag": tag}, "tag", 1.0 if tag in ("h1", "title") else 1.7)
    elif len(page.within(page.by_tag[tag], scope)) <= 40 and tag not in (
        "html",
        "body",
        "div",
        "span",
    ):
        add({"tag": tag}, "tag", 2.4)
    return out


def _steps_down(page, a, i):
    """Child-by-child path from a to i."""
    steps, cost = [], 0.0
    while i != a:
        p = page.parent[i]
        if a >= len(page.els) and not page.inside(p, a):
            p = a
        twins = [k for k in page.children(p) if page.tag[k] == page.tag[i]]
        n = twins.index(i)
        steps.append({"child": page.tag[i], "n": n} if n else {"child": page.tag[i]})
        cost += 0.35 + 0.25 * min(n, 6)
        i = p
    return steps[::-1], cost


def places(page, i, scope=None):
    """Programs-without-take that lead to element i: (steps, kind, cost)."""
    root = scope if scope is not None else -1
    within = (
        (lambda a: a >= 0 and page.inside(a, scope)) if scope is not None else (lambda a: a > root)
    )
    out = (
        [([s], k, c) for s, k, c in anchors(page, i, scope)] if i != scope else [([], "self", 0.3)]
    )
    a, up = page.parent[i], 1
    tag = page.tag[i]
    while within(a) and up <= 7:
        found = sorted(anchors(page, a, scope), key=lambda x: x[2])[:5]
        if found:
            down, dcost = _steps_down(page, a, i)
            inside = page.within(page.by_tag[tag], a)
            rel = [(down, dcost)]
            n = inside.index(i)
            if n <= 8 and len(down) > 1:
                rel.append(([{"tag": tag, "n": n} if n else {"tag": tag}], 0.5 + 0.35 * n))
            for step, _, c in anchors_in(page, i, a):
                rel.append(([step], 0.3 + c * 0.5))
            for step, kind, c in found:
                for r, rc in rel:
                    out.append(([step, *r], kind, c + rc + 0.05 * up))
        a, up = page.parent[a], up + 1
    out += _columns(page, i, scope)
    text = page.chunks[page.c0[i]] if page.c0[i] < page.c1[i] else ""
    if page.owner[page.c0[i]] == i if text else False:
        t = label(text.partition(":")[0]) if ":" in text[:60] else ""
        if _wordy(t):
            hits = page.opens().get(t, [])
            hits = page.within(hits, scope) if scope is not None else hits
            if i in hits and hits.index(i) < 5:
                n = hits.index(i)
                out.append(
                    (
                        [{"opens": t, "n": n} if n else {"opens": t}],
                        "label",
                        0.5 + 0.5 * n + _label_cost(t),
                    )
                )
    # from a label nearby, e.g. <th>Capital</th><td>Paris</td>
    first = page.c0[i]
    lo = page.c0[scope] if scope is not None else 0
    for back, k in enumerate(range(first - 1, max(lo, first - 5) - 1, -1)):
        t = label(page.chunks[k])
        if not _wordy(t):
            continue
        owners = [
            j
            for j in page.labels().get(t, ())
            if page.c0[j] <= k < page.c1[j] and page.inside(j, scope)
        ]
        if not owners:
            continue
        j = owners[0]
        as_label = page.tag[j] in ("dt", "th", "label")
        hits = [h for h in page.labels()[t] if not as_label or page.tag[h] == page.tag[j]]
        hits = page.within(hits, scope) if scope is not None else hits
        if j not in hits:
            continue
        n = hits.index(j)
        if n > 4 or j >= i or page.last[j] >= i:
            continue
        step = {"label": t} | ({"tag": page.tag[j]} if as_label else {}) | ({"n": n} if n else {})
        cost = 0.7 + 0.5 * back + 0.5 * n + _label_cost(t)
        after = [x for x in page.by_tag[tag] if x > page.last[j] and page.inside(x, scope)]
        if i not in after:
            continue
        m = after.index(i)
        if m < 5:
            then = {"follow": tag} | ({"n": m} if m else {})
            if page.c1[j] == page.c0[i]:
                then["next"] = True
            out.append(([step, then], "label", cost + 0.3 * m))
        a, up = page.parent[j], 1
        while a >= 0 and page.last[a] < i:
            a, up = page.parent[a], up + 1
        if within(a) and up <= 5:
            down, dcost = _steps_down(page, a, i)
            out.append(([step, {"up": up}, *down], "label", cost + 0.2 * up + 0.5 * dcost))
    # last resort: the exact spot
    if scope is None:
        body = page.by_tag.get("body", [0])[0]
        if body < i:
            steps, c = _steps_down(page, body, i)
            out.append((steps, "path", 3.0 + c * 0.6))
    elif page.inside(i, scope):
        steps, c = _steps_down(page, scope, i)
        out.append((steps, "path", 1.6 + c * 0.6))
    return out


def _columns(page, i, scope):
    """The cell under a heading, in this row or in the row that begins with a given name."""
    cell, row = page.up_to(i, ("td", "th")), page.up_to(i, ("tr",))
    if cell is None or row is None or scope is not None and row != scope:
        # in a list, a cell may have begun in a row above the record
        if cell is None or scope is None or not page.grid(scope):
            return []
        row = scope
    named = page.grid(row) or {}
    head = next((h for h, c in named.items() if c == cell), None)
    if head is None:
        return []
    down, cost = _steps_down(page, cell, i)
    steps = [{"col": head}, *down]
    if scope is not None:
        return [(steps, "head", 0.1 + cost)]
    first = next(iter(named.values()))
    name = label(page.text(first))
    hits = page.labels().get(name, ())
    if first == cell or not _wordy(name) or first not in hits or hits.index(first) > 4:
        return []
    n = hits.index(first)
    start = {"label": name, "n": n} if n else {"label": name}
    return [([start, *steps], "label", 0.5 + cost + 0.5 * n)]


def anchors_in(page, i, a):
    out = []
    el, tag = page.els[i], page.tag[i]
    for c in (el.get("class") or "").split()[:4]:
        hits = find(page, {"tag": tag, "class": c}, a)
        n = hits.index(i)
        if n <= 6:
            step = {"tag": tag, "class": c}
            out.append(
                (step | {"n": n} if n else step, "class", (4.0 if generated(c) else 1.0) + 0.5 * n)
            )
    return out


def _label_cost(t):
    """Real labels are short and have no figures in them."""
    return (1.6 if any(c.isdigit() for c in t) else 0) + 0.45 * max(0, len(t.split()) - 3)


def _wordy(t):
    return t not in ("http", "https") and 1 < len(t) <= 40 and sum(c.isalpha() for c in t) >= 2


def sayings(page, v, scope=None):
    """'The text right after the text that says Price'. Survives almost any change of markup."""
    out = []
    lo, hi = (0, len(page.chunks)) if scope is None else (page.c0[scope], page.c1[scope])
    want, hits = v.casefold(), 0
    numeric = len(numbers(v)) == 1 and not any(c.isalpha() for c in v)
    for k in range(lo, hi):
        chunk = page.chunks[k]
        if len(chunk) > 2000 or not (
            want in norm(chunk).casefold() or (numeric and len(chunk) < 200)
        ):
            continue
        options = cuts(norm(chunk), v)
        if not options:
            continue
        hits += 1
        if hits > 25:
            break
        for d in (-1, -2, -3, 1, 2):
            j = k + d
            if not lo <= j < hi or len(page.chunks[j]) > 200:
                continue
            t = label(page.chunks[j])
            where = page.said().get(t)
            if not where or not _wordy(t):
                continue
            where = [x for x in where if lo <= x < hi]
            n = where.index(j)
            if n > 4:
                continue
            for c, cost in options:
                p = {"said": t, "skip": -d}
                if n:
                    p["n"] = n
                if c:
                    p["cut"] = c
                out.append(
                    (
                        k,
                        p,
                        "said",
                        0.8
                        + _label_cost(t)
                        + (0.5 if d < 0 else 0.9) * (abs(d) - (d < 0))
                        + 0.5 * n
                        + cost,
                    )
                )
    return out


def json_programs(page, v, scope=None, name=None):
    """Paths to the value in embedded JSON."""
    out, hits = [], [0]
    numeric = len(numbers(v)) == 1 and not any(c.isalpha() for c in v)
    wantn = numbers(v)[0][0] if numeric else None

    def walk(data, path, doc, depth):
        if hits[0] > 40 or depth > 14:
            return
        if isinstance(data, dict):
            for k, x in data.items():
                walk(x, [*path, (k, data)], doc, depth + 1)
        elif isinstance(data, list):
            for k, x in enumerate(data[:400]):
                walk(x, [*path, (k, data)], doc, depth + 1)
        elif data is not None and not isinstance(data, bool):
            text = clean(data) if not (isinstance(data, str) and len(data) > 3000) else ""
            if (
                text == v
                or text.casefold() == v.casefold()
                or numeric
                and isinstance(data, (int, float))
                and data == wantn
            ):
                options = [(None, 0.0)]
            elif (
                text
                and v in text
                and len(v) > 2
                or (
                    numeric
                    and text
                    and len(text) < 60
                    and wantn in [n for n, _, _ in numbers(text)]
                )
            ):
                options = [(c, x + 0.3) for c, x in cuts(text, v)[:4]]
            else:
                return
            hits[0] += 1
            for steps, cost in generalize(path):
                for c, extra in options:
                    p = {"json": doc, "at": steps}
                    if c:
                        p["cut"] = c
                    out.append(
                        (doc + str([k for k, _ in path]), p, "json " + doc.split()[0], cost + extra)
                    )

    docs = page.json() if scope is None else {name: scope}
    for doc, data in docs.items():
        hits[0] = 0
        walk(data, [], doc, 0)
    return out


def generalize(path):
    """A list position or an id-like key can be named three ways: by place, by what it is, or 'any'."""
    variants = [([], 0.4)]
    for k, holder in path:
        options = [(k, 0.05)]
        if isinstance(k, int):
            options = [(k, 0.25 + 0.3 * min(k, 6))]
            item = holder[k]
            if isinstance(item, dict):
                for key in (
                    "@type",
                    "name",
                    "type",
                    "key",
                    "label",
                    "title",
                    "id",
                    "property",
                    "slug",
                    "itemprop",
                ):
                    val = item.get(key)
                    if isinstance(val, list) and val and isinstance(val[0], str):
                        val = val[0]
                    if isinstance(val, str) and len(val) < 60:
                        firsts = [
                            x
                            for x in holder
                            if isinstance(x, dict)
                            and (
                                x.get(key) == val
                                or (isinstance(x.get(key), list) and val in x[key])
                            )
                        ]
                        if firsts and firsts[0] is item:
                            options.append(
                                ({"where": [key, val]}, 0.1 if key in ("@type", "type") else 0.2)
                            )
                options.append(("*", 0.7))
        elif generated(k) or ":" in k or len(k) > 30 or k.isdigit() or "/" in k:
            options = [(k, 1.2), ("*", 0.5)]
        variants = [([*steps, s], c + x) for steps, c in variants for s, x in options]
        if len(variants) > 24:
            variants = sorted(variants, key=lambda v: v[1])[:24]
    return variants


class Guess(NamedTuple):
    """One way to read the value, and how far-fetched it is."""

    spot: Any  # where on the taught page it reads
    do: dict
    kind: str
    cost: float


def programs(page, v, scope=None):
    """Every program that gives this value on this page, cheapest first."""
    out = []
    if isinstance(scope, (dict, list)):
        out = json_programs(page, v, scope, "row")
    elif v:
        for take, i, options, cost in targets(page, v, scope):
            spots = sorted(places(page, i, scope), key=lambda x: x[2])[:60]
            where = _spot(page, take, i)
            for steps, kind, c in spots:
                for how, extra in sorted(options, key=lambda x: x[1])[:6]:
                    p = {"at": steps}
                    if take != "text":
                        p["take"] = take
                    if how:
                        p["cut"] = how
                    out.append((where, p, kind, c + cost + extra))
        out += sayings(page, v, scope)
        if scope is None:
            out += json_programs(page, v)
    # taking a piece out of a sentence is a guess when the value also stands alone somewhere
    alone = any("cut" not in p for _, p, _, _ in out)
    out = [Guess(w, p, k, c + (0.5 if alone and "cut" in p else 0)) for w, p, k, c in out]
    out.sort(key=lambda g: g.cost)
    kept, seen, bare = [], set(), SIGNS.sub("", v).strip().casefold()
    for g in out:
        key = repr(g.do)
        if key in seen:
            continue
        seen.add(key)
        got = run(page, g.do, scope)
        if got == v or _same_url(page, got, v):
            kept.append(g)
        elif same(got, v):
            kept.append(
                g._replace(
                    cost=g.cost + (0.7 if got.casefold() in (v.casefold(), bare) else ALTERED)
                )
            )
        if len(kept) >= MAX_PROGRAMS:
            break
    return sorted(kept, key=lambda g: g.cost)


def _spot(page, take, i):
    """Tooltips and alt texts repeat each other, so together they are one witness."""
    if take == "text":
        return page.c0[i]
    if take[:3] == "own":
        return [k for k in range(page.c0[i], page.c1[i]) if page.owner[k] == i][int(take[3:])]
    if page.tag[i] == "meta":
        return f"{take}{i}"
    return "tooltip" if take in ("@title", "@alt") else take


def _same_url(page, a, b):
    return (
        bool(a) and b.startswith(("http", "/")) and urljoin(page.base, a) == urljoin(page.base, b)
    )


# --- what is it called on the page?


def _words(text):
    return [w for w in re.split(r"[\W_\d]+", text.casefold()) if len(w) >= 3]


def named_like(name, text):
    """Is a label what the field was called? "publicado" and "Publicado en", "bugs" and "BugReports"."""
    return any(
        a == b or min(len(a), len(b)) >= 4 and (a.startswith(b) or b.startswith(a))
        for a in _words(name)
        for b in _words(text)
    )


def caption(page, p):
    """The printed label a program starts from, if the value is the very next thing after it."""
    if "said" in p:
        return p["said"] if p.get("skip", 1) == 1 else None
    at = p["at"] if "json" not in p else []
    if not at:
        return None
    if "opens" in at[0]:
        return at[0]["opens"]
    if head := next((s["col"] for s in at if "col" in s), None):
        return head
    return at[0]["label"] if len(at) > 1 and at[1].get("next") else None


def _marked_up(page, t):
    """Is this text printed the way labels are: in a <th> or <dt>, or with a colon after it?"""
    if any(page.chunks[k].rstrip().endswith(":") for k in page.said().get(t, ())):
        return True
    tags = ("dt", "th", "td", "label", "strong", "b")
    return bool(page.opens().get(t)) or any(page.tag[i] in tags for i in page.labels().get(t, ()))


def _of_title(page, t):
    """A label that repeats words of the page's own title belongs to this page alone."""
    title = " ".join(page.text(i) for i in page.by_tag.get("h1", ()))
    return bool(title) and all(named_like(w, title) for w in _words(t) or [t])


def own_labels(page, pool, name, others, siblings):
    """The labels this value goes by on the page, or none if it stands without one."""
    cost = {}
    for g in pool:
        t = caption(page, g.do)
        if t and t not in others and not _of_title(page, t):
            cost[t] = min(g.cost, cost.get(t, 99))
    called = {t for t in cost if named_like(name, t) and not any(c.isdigit() for c in t)}
    if called:
        return called
    real = {
        t: c for t, c in cost.items()
        if siblings and _marked_up(page, t) and all(prints(x, t) for x, _ in siblings)
    }  # fmt: skip
    return {t for t, c in real.items() if c <= min(real.values()) + 0.75}


# --- which of them is right?


UNIT_AFTER = re.compile(r"\s?([^\W\d_]{1,3}|%)(?!\w)")  # cm, kg
UNIT = re.compile(r"[-+~<>≤≥]?\s?\d[\d.,\s]*[^\W\d_]{1,8}[²³]?")  # 200 cm, 96.0 kg


def shape_of(values, examples=()):
    """What values look like, from all that were seen. The fine points are only known from those
    that somebody vouched for."""
    examples = examples or values
    letters = [any(c.isalpha() for c in v) for v in values]
    digits = [any(c.isdigit() for c in v) for v in values]
    longest = max(len(v) for v in values)
    marks = set.intersection(*(set(signs(v)) for v in values))
    figures = all(
        sum(c.isdigit() for c in v) > sum(c.isalpha() for c in v) or d and bool(signs(v))
        for v, d in zip(values, digits)
    )
    return {
        "max": max(24, 3 * longest) if figures else max(60, 6 * longest) if longest < 60 else 5000,
        # "76ers" does not mean every team has a number, but "$5.99" does mean every price has one
        "digits": figures,
        **({"count": max(len(numbers(v)) for v in examples)} if figures else {}),
        "odd": sorted(set().union(*(oddities(v, "number") for v in examples))),
        # and "From £5" does not mean every price has words
        "letters": False
        if not any(letters)
        else True
        if all(letters) and not any(digits)
        else None,
        **({"url": True} if all(v.startswith(("http", "/")) for v in values) else {}),
        **({"unit": True} if all(UNIT.fullmatch(v) for v in values) else {}),
        **({"signs": sorted(marks)} if marks and all(digits) else {}),
    }


@dataclass
class Candidate:
    """A guess, and how it did on pages where nobody said what the answer is."""

    guess: Guess
    cost: float
    said: tuple  # its answer on each sibling
    label: str | None = None
    prior: float = 0.0
    fair: float = 1.0  # less for what looks like part of the site rather than of this page
    trust: float = 1.0
    agree: float | None = None
    heard: float | None = None


@dataclass
class Case:
    """Everything known about one wanted value."""

    examples: list  # [(page, value, scope)]
    siblings: list  # [(page, scope)], without answers
    name: str = ""
    others: dict = field(default_factory=dict)  # {name: value} also wanted from the taught page
    labels: set = field(default_factory=set)

    @property
    def taught(self):
        return self.examples[0]

    def only_here(self, t):
        """Does no other page print this label, nor one of its words, as in "Starbucks address"?"""
        if not self.siblings or any(goes_by(page, t) for page, _ in self.siblings):
            return False
        said = " ".join(page.text(0).casefold() for page, _ in self.siblings)
        more = [w for w in _words(t) if not named_like(self.name, w)]
        return any(w not in said for w in more)

    def nameless(self, u):
        """Doesn't this sibling print the value's label? Then it has no such value either."""
        return bool(self.labels) and not any(prints(self.siblings[u][0], t) for t in self.labels)


def learn_field(examples, siblings=(), name="", others=None, loose=False):
    """examples: [(page, value, scope)], siblings: [(page, scope)] without answers.

    Independent programs that agree on pages nobody labelled are what counts as proof.
    `name` is what the field was called, `others` is what else was wanted from the first page, and
    `loose` accepts the bare number for a value shown with a sign or unit.
    Returns {"field": ..., "proof": ..., "doubt": ...} or None.
    """
    case = Case(list(examples), list(siblings), name, others or {})
    pool = _pool(case, loose)
    if not pool:
        return None
    page, _, scope = case.taught
    if not isinstance(scope, (dict, list)):
        case.labels = own_labels(
            page, [g for g, _ in pool], name, set(map(label, case.others.values())), case.siblings
        )
    found = _candidates(case, pool)
    _drop_mute_labels(case, found)
    support = _weigh(case, found)
    found.sort(key=lambda c: -(c.prior**PRIOR) * c.trust)
    chosen = _choose(case, found)
    best = chosen[0]
    made = _field(case, found, chosen)
    if not isinstance(scope, (dict, list)):
        made |= _known_by(case, pool, chosen)
    return {
        "field": made,
        "proof": {
            "agree": best.agree,
            "heard": best.heard,
            "kinds": sorted({c.guess.kind for c in chosen}),
            "tried": len(pool),
        },
        "doubt": None if _settled(case, found) else _doubt(support, found),
        "constant": _constant(case, best),
    }


def _known_by(case, pool, chosen):
    """What tells the value from the words around it: the names it goes by, the label that comes
    after it, and whether it stands in a heading."""
    page, value, scope = case.taught
    called = {t for g, _ in pool for t in _starts(g.do) if named_like(case.name, t)}
    called -= {label(v) for v in case.others.values()}
    called = {t for t in case.labels if named_like(case.name, t)} | {
        t for t in called if not _label_cost(t) and prints(page, t) and not _of_title(page, t)
        and not case.only_here(t)
    } or case.labels  # fmt: skip
    at = [(x, source(x, c.guess.do, s)[1]) for c in chosen for x, _, s in case.examples]
    after = {label(c) for x, k in at if isinstance(k, int) for c in x.chunks[k + 1 : k + 3]}
    values = {label(v) for v in (value, *(o for c in chosen for o in c.said if o))}
    never = [
        t for t in after - values
        if scope is None and case.siblings and _wordy(t) and _marked_up(page, t)
        and all(prints(x, t) for x, _ in case.siblings)
    ]  # fmt: skip
    return {
        **({"called": sorted(called)[:8]} if called else {}),
        **({"never": sorted(never)} if never else {}),
        **({} if any(in_heading(x, k) for x, k in at) else {"plain": True}),
    }


def _starts(p):
    """Every printed label a program leans on, however far from it the value is."""
    if "said" in p:
        return [p["said"]] if p.get("skip", 1) > 0 else []
    steps = p["at"] if "json" not in p else []
    return [s[k] for s in steps for k in ("label", "opens", "col") if k in s]


def keep_apart(fields):
    """An empty value is followed by the next field's label, which is then no value."""
    names = {
        k: {*f.get("called", ()), *(t for w in f.get("witness", ()) if (t := caption(None, w)))}
        for k, f in fields.items()
    }
    for k, f in fields.items():
        others = set().union(*(names[o] for o in fields if o != k)) - names[k]
        if never := {*f.get("never", ()), *others}:
            f["never"] = sorted(never)[:40]


def _pool(case, loose):
    """The programs that give the right answer on the examples, each with what it got wrong."""
    page, value, scope = case.taught
    pool = programs(page, value, scope)
    if loose:
        pool = [
            g._replace(cost=g.cost - ALTERED) if run(page, g.do, scope) != value else g
            for g in pool
        ]
    elif sum(run(page, g.do, scope) == value for g in pool) >= 3:
        # never 8.1 for ">=8.1" when all of it can be had
        pool = [
            g
            for g in pool
            if run(page, g.do, scope) in (value, SIGNS.sub("", value).strip())
            or _same_url(page, run(page, g.do, scope), value)
        ]
    pool = _whole_first(page, pool, scope, label(value), map(label, case.others.values()))
    pool = [g for g in pool if not _anothers(case, caption(page, g.do))] or pool
    pool = [g._replace(cost=max(0.0, g.cost + _name_cost(case, caption(page, g.do)))) for g in pool]
    more = case.examples[1:]
    if not more:
        return [(g, 0.0) for g in pool]
    marks = [sum(_right(x, run(x, g.do, s), v) for x, v, s in more) for g in pool]
    top = max(marks, default=0)
    return [
        (g, 3 * (top - m) / len(more)) for g, m in zip(pool, marks) if top and m >= max(1, top - 1)
    ]


def _name_cost(case, t):
    """A label that is what the field was called is good news, and a word of the title bad news."""
    if not t:
        return 0
    return -CALLED if named_like(case.name, t) else CALLED * _of_title(case.taught[0], t)


def _whole_first(page, pool, scope, value, others):
    """ "Easy" isn't the first word of "Easy pancakes" if the whole of that was wanted as well."""
    longer = [t for t in others if t != value and value in t]
    if not longer:
        return pool
    kept = [
        g for g in pool if "cut" not in g.do
        or not any(t in (source(page, g.do, scope)[0] or "").casefold() for t in longer)
    ]  # fmt: skip
    return kept or pool


def _anothers(case, t):
    """Is this the label of another wanted field?"""
    return bool(t) and not named_like(case.name, t) and any(named_like(o, t) for o in case.others)


def _candidates(case, pool):
    """What each program says on the siblings. Programs that only repeat another are left out."""
    page = case.taught[0]
    shape = shape_of([v for _, v, _ in case.examples])
    out, groups = [], defaultdict(int)
    for g, wrong in pool:
        said = tuple(run(x, g.do, s) for x, s in case.siblings)
        # under one heading things are of one kind, even if "26 (LTS)" looks unlike "27"
        said = tuple(o if g.kind == "head" or fits(shape, o) else None for o in said)
        t = caption(page, g.do) if case.labels else None
        t = t if t in case.labels else None
        key = (said, g.kind, g.spot, t)
        groups[key] += 1
        if groups[key] > (1 if case.siblings else 3):
            continue
        out.append(Candidate(g, g.cost + wrong, said, t, math.exp(-HEAT * (g.cost + wrong))))
        if len(out) >= 500:
            break
    return out


def _drop_mute_labels(case, found):
    """A label is no use as a witness if the value can't be had from it on the other pages too, or
    if it has another name and says the same everywhere. One that is only on this page may still be
    heard, but a page without it isn't missing anything."""
    for t in list(case.labels):
        printed = [u for u, (x, _) in enumerate(case.siblings) if prints(x, t)]
        mine = [c for c in found if c.label == t]
        heard = max((sum(c.said[u] is not None for u in printed) for c in mine), default=0)
        said = {canon(o) for c in mine for o in c.said if o} - {canon(case.taught[1])}
        mute = 2 * heard < len(printed) or printed and not said and not named_like(case.name, t)
        if mute:
            for c in mine:
                c.label = None
        if mute or case.only_here(t):
            case.labels.discard(t)


def _weigh(case, found):
    """Truth by agreement. Returns what each answer on each sibling has going for it."""
    n = len(case.siblings)
    if not n:
        return []
    _fairness(case, found)
    nameless = [case.nameless(u) for u in range(n)]
    for c in found:
        c.trust = c.fair
    # every turn sides more with the leader, so a close race shows only before the first
    first = [_tally(found, u) for u in range(n)]
    for _ in range(2):
        support = [_tally(found, u) for u in range(n)]
        for c in found:
            agree = []
            for u, o in enumerate(c.said):
                sums = support[u]
                if nameless[u]:
                    agree.append(1.0 if o is None else 0.0)
                elif o is None:  # neither right nor wrong, unless everyone else has an answer
                    agree.append(0.25 if sums else 0.5)
                else:
                    agree.append(sums[canon(o)] / sum(sums.values()))
            there = [o is not None for o, gone in zip(c.said, nameless) if not gone]
            c.agree = sum(agree) / n
            c.heard = sum(there) / len(there) if there else 0.0
            c.trust = (0.15 + c.agree) ** AGREE * (0.3 + 0.7 * c.heard) * c.fair
    return [
        {} if gone else {what: (w, close.get(what, 0)) for what, w in now.items()}
        for gone, now, close in zip(nameless, support, first)
    ]


def _tally(found, u):
    """{answer: weight} on one sibling, where every spot has a say and its copies add little."""
    votes = defaultdict(lambda: defaultdict(dict))
    for c in found:
        if c.said[u] is not None:
            kinds = votes[canon(c.said[u])][c.guess.spot]
            kinds[c.guess.kind] = max(kinds.get(c.guess.kind, 0), c.prior * c.trust)
    return {
        what: pooled({spot: list(kinds.values()) for spot, kinds in spots.items()})
        for what, spots in votes.items()
    }


def _fairness(case, found):
    """Words that are the same on every page of the site are rarely what was asked for."""
    n, page = len(case.siblings), case.taught[0]
    known = {canon(v) for _, v, _ in case.examples}
    bags = [x.bag() for x, _ in case.siblings] + [page.bag()]
    half = max(2, (n + 1) / 2)
    varies = [
        max(0, len({canon(o) for o in c.said if o is not None}) - 1) / max(1, n - 1) for c in found
    ]
    most = max(varies)
    for c, vary in zip(found, varies):
        if most >= 0.4:
            fresh = sum(
                sum(o.casefold() in b for b in bags) < half
                for o in c.said
                if o is not None and canon(o) not in known
            )
            change = SOME + (1 - SOME) * vary / most if vary else 0
            c.fair = (FLOOR + (1 - FLOOR) * change) * (0.65 + 0.35 * fresh / n)
        if "cut" in c.guess.do and _furniture(case, c.guess.do):
            c.fair *= 0.15


def _furniture(case, p):
    """A piece of a sentence every page has, like the 100 of "free delivery over $100"."""
    page, _, scope = case.taught
    here = source(page, p, scope)[0]
    there = [source(x, p, s)[0] for x, s in case.siblings]
    there = [t for t in there if t is not None]
    return len(there) > 1 and all(t == here for t in there)


def _choose(case, found, keep=5):
    """The best, and others that say the same by other means."""
    best, chosen = found[0], [found[0]]
    solo = not best.heard
    for c in found[1:]:
        if len(chosen) >= keep:
            break
        if case.siblings:
            both = [(a, b) for a, b in zip(best.said, c.said) if a is not None and b is not None]
            if not both and not solo:
                continue
            if sum(canon(a) == canon(b) for a, b in both) < 0.75 * len(both):
                continue
        if sum(x.guess.kind == c.guess.kind for x in chosen) < 2:
            chosen.append(c)
    return chosen


def _field(case, found, chosen):
    """What goes into the recipe."""
    best, shown = chosen[0], [v for _, v, _ in case.examples]
    peak = best.prior * best.trust
    spots = list(dict.fromkeys(c.guess.spot for c in chosen))
    out = {
        "programs": [
            {
                "do": _with_words(case, c.guess.do),
                "kind": c.guess.kind,
                "w": round(min(1, max(0.05, (c.prior * c.trust / peak) ** 0.5)), 3),
                "miss": 0.5 if c.heard is None else round(0.1 + 0.6 * c.heard, 2),
                "spot": spots.index(c.guess.spot),
            }
            for c in chosen
        ],
        "shape": shape_of(shown + [o for o in best.said if o], shown),
    }
    witness = [c for c in found if c.label and _bears_out(case, c, best)]
    witness = sorted(witness, key=lambda c: c.cost)[:3]
    if witness:
        out["witness"] = [_with_words(case, c.guess.do) for c in witness]
    elif within := _within(case, chosen):
        out["within"] = within
    if then := next((t for c in witness if (t := _then(case, c))), None):
        out["then"] = then
    return out


def _bears_out(case, witness, best):
    """A label that isn't the field's own name has to agree with the answer on most other pages,
    and a piece of what it says proves nothing."""
    both = [(a, b) for a, b in zip(witness.said, best.said) if a is not None and b is not None]
    agreed = sum(canon(a) == canon(b) for a, b in both)
    do = witness.guess.do
    piece = "cut" in do and any("col" in step for step in do.get("at", ()))
    return named_like(case.name, witness.label) or not piece and 2 * agreed >= len(both)


def _then(case, c):
    """What is printed after the value, if that is the same on every page we have seen."""
    if "said" not in c.guess.do:
        return None
    p = {
        "said": c.guess.do["said"],
        "skip": c.guess.do.get("skip", 1) + 1,
        "n": c.guess.do.get("n", 0),
    }
    page, _, scope = case.taught
    spoke = [(x, s) for (x, s), o in zip(case.siblings, c.said) if o is not None]
    after = {label(run(x, p, s)) for x, s in [(page, scope), *spoke]}
    return [p, after.pop()] if len(spoke) >= 3 and len(after) == 1 and "" not in after else None


def _with_words(case, p):
    """For a figure cut from a short phrase, keep the words around it that every page repeats."""
    page, value, scope = case.taught
    if "cut" not in p or not {"number", "after", "before"} & set(p["cut"]):
        return p
    text = source(page, p, scope)[0]
    if len(text) > 60:
        return p
    said = [run(x, p, s) for x, s in case.siblings]
    there = [source(x, p, s)[0] if o else None for (x, s), o in zip(case.siblings, said)]
    stems = {
        w[: max(4, len(w) - 2)] for w in _words(text.casefold().replace(value.casefold(), " ", 1))
    }
    near = sorted(w for w in stems if all(w in t.casefold() for t in there if t))
    words = {"near": near} if near else {}
    if "number" in p["cut"]:
        after = [t.partition(o)[2] for t, o in zip([text, *there], [value, *said]) if t]
        units = {(m := UNIT_AFTER.match(t)) and m[1].casefold() for t in after}
        if len(units) == 1 and None not in units:
            words["unit"] = units.pop()
    return p | {"cut": p["cut"] | words} if words else p


def _within(case, chosen):
    """The closest named containers of the value that other pages have as well."""
    page, _, scope = case.taught
    p = next((c.guess.do for c in chosen if "at" in c.guess.do and "json" not in c.guess.do), None)
    if p is None or scope is not None:
        return []
    names = around(page, locate(page, p["at"]))
    return [
        x for x in names if not generated(x[1:]) and not any(ch.isdigit() for ch in x)
        and len(x) < 80 and any(x[1:] in (s.by_id if x[0] == "#" else s.by_class) for s, _ in case.siblings)
    ][:5]  # fmt: skip


def _constant(case, best):
    """What it said on every other page, if that was one and the same thing."""
    said = {canon(o): o for o in best.said if o is not None}
    return next(iter(said.values())) if len(said) == 1 and len(case.siblings) > 1 else None


def _settled(case, found):
    """A printed label says which of two answers is meant, unless it could be either of two labels."""
    exact = case.labels & {case.name.replace("_", " ").casefold()}
    labelled = [c for c in found if c.label in (exact or case.labels)]
    first = found[0] if exact else labelled[0] if labelled else None
    return bool(labelled) and all(
        canon(a) == canon(b)
        for c in labelled
        for a, b in zip(first.said, c.said)
        if a is not None and b is not None
    )


def _doubt(support, found):
    """What else the answer could be, and the sibling where that is hardest to tell: the one worth
    asking about."""
    open_ = []  # [(how close, sibling, the answer, another)]
    for u, sums in enumerate(support):
        first, *rest = sorted(sums, key=lambda k: -sums[k][0]) or [None]
        for other in rest:
            late, early = (sums[other][k] / max(sums[first][k], 1e-9) for k in (0, 1))
            if late > SPLIT or early > CLOSE:
                open_.append((max(late, min(early, 1 / max(early, 1e-9))), u, first, other))
    if not open_:
        return None
    open_.sort(key=lambda o: -o[0])

    def says(u, what):
        return next(c for c in found if c.said[u] is not None and canon(c.said[u]) == what)

    split, sibling, first, _ = open_[0]
    options = [first, *(o[3] for o in open_ if o[1] == sibling)]
    rivals = [says(u, x).guess.do for _, u, *both in open_ for x in both]
    return {
        "sibling": sibling,
        "options": [says(sibling, o).said[sibling] for o in options],  # as printed
        "split": round(split, 2),
        "rivals": [p for k, p in enumerate(rivals) if p not in rivals[:k]][:3],
    }


def _right(page, got, v):
    return got is not None and (same(got, v) or _same_url(page, got, v))


def canon(text):
    t = text.casefold()
    if len(t) < 24:
        ns = numbers(t)
        if len(ns) == 1 and sum(c.isalpha() for c in t) <= 3:
            return str(ns[0][0])
    return t


def settle(field, doubt):
    """While a question about a field is open, it is unsure wherever that makes a difference."""
    if field.get("twins") and "witness" not in field:
        field["most"] = UNSETTLED  # nothing tells it from the other field
    elif doubt:
        field["most"] = round(min(UNSETTLED, 1 - doubt["split"] / 2), 2)
        field["rivals"] = doubt["rivals"]


def learn(examples, siblings=()):
    """examples: [(page, {"field": value})] -> recipe, report."""
    recipe, report = {"fields": {}}, {}
    first = {name: clean(v) for name, v in examples[0][1].items()}
    for name, value in examples[0][1].items():
        rows = [
            (p, clean(vals[name]), None) for p, vals in examples if vals.get(name) not in (None, "")
        ]
        figure = isinstance(value, (int, float)) and not isinstance(value, bool)
        others = {k: v for k, v in first.items() if k != name}
        got = (
            learn_field(rows, [(s, None) for s in siblings], name, others, figure) if rows else None
        )
        if not got:
            report[name] = {
                "failed": "the value is not on the page as text, attribute or embedded data"
            }
            continue
        made = got["field"]
        if figure:
            made["as"] = "number"
        elif isinstance(value, str) and value.startswith(("http://", "https://")):
            made["as"] = "url"
        twins = [
            k
            for k in first
            if k != name and all(vals.get(k) == vals.get(name) for _, vals in examples)
        ]
        if twins:
            made["twins"] = twins
        constant = got["constant"] if "called" not in made else None
        if not siblings and len(examples) < 2 or constant:
            made["most"] = DOUBTFUL  # nothing shows that it finds more than this one answer
        else:
            settle(made, got["doubt"])
        recipe["fields"][name] = made
        report[name] = {**got["proof"], "doubt": got["doubt"], "constant": constant}
    keep_apart(recipe["fields"])
    return recipe, report
