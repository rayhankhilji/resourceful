"""Finds an example value on a page and works out programs that would find it on the next page too."""

import math
import re
from collections import defaultdict
from urllib.parse import urljoin

from .page import clean, label, norm, numbers
from .program import find, fits, run, same

# Set on half of SWDE, a public set of 80 real websites, and measured on the other half.
HEAT, PRIOR, AGREE, FLOOR = 1.0, 0.4, 3.0, 0.35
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
        1
        for a, b in zip(tail, tail[1:])
        if a.isdigit() != b.isdigit() or (a.islower() and b.isupper())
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
            for a in afters:
                for b in befores:
                    c = {k: x for k, x in (("after", a), ("before", b)) if x}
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

    def holds(text):
        if want in text.casefold():
            return True
        return (
            numeric and len(text) < 300 and any(n == numbers(v)[0][0] for n, _, _ in numbers(text))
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
        hits = page.labels()[t]
        hits = page.within(hits, scope) if scope is not None else hits
        if j not in hits:
            continue
        n = hits.index(j)
        if n > 4 or j >= i or page.last[j] >= i:
            continue
        step = {"label": t, "n": n} if n else {"label": t}
        cost = 0.7 + 0.5 * back + 0.5 * n + _label_cost(t)
        after = [x for x in page.by_tag[tag] if x > page.last[j] and page.inside(x, scope)]
        if i not in after:
            continue
        m = after.index(i)
        if m < 5:
            out.append(
                ([step, {"follow": tag, "n": m} if m else {"follow": tag}], "label", cost + 0.3 * m)
            )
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
    return 1 < len(t) <= 40 and sum(c.isalpha() for c in t) >= 2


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


def programs(page, v, scope=None):
    """Every program that gives exactly this value on this page, cheapest first."""
    out = []
    if isinstance(scope, (dict, list)):
        out = json_programs(page, v, scope, "row")
    elif v:
        for take, i, options, cost in targets(page, v, scope):
            where = _attr_place(page, take, i) if take[0] == "@" else page.c0[i] if take == "text" else [
                k for k in range(page.c0[i], page.c1[i]) if page.owner[k] == i][int(take[3:])]  # fmt: skip
            spots = sorted(places(page, i, scope), key=lambda x: x[2])[:60]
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
    out = [(w, p, k, c + (0.5 if alone and "cut" in p else 0)) for w, p, k, c in out]
    out.sort(key=lambda x: x[3])
    kept, seen = [], set()
    for where, p, kind, cost in out:
        key = repr(p)
        if key in seen:
            continue
        seen.add(key)
        got = run(page, p, scope)
        if got is not None and (same(got, v) or _same_url(page, got, v)):
            kept.append(
                (where, p, kind, cost + (0.7 if got != v and got.casefold() == v.casefold() else 0))
            )
            if len(kept) >= MAX_PROGRAMS:
                break
    return kept


def _attr_place(page, take, i):
    """Tooltips and alt texts repeat each other, so together they are one witness."""
    return (
        f"{take}{i}" if page.tag[i] == "meta" else "tooltip" if take in ("@title", "@alt") else take
    )


def _same_url(page, a, b):
    return b.startswith(("http", "/")) and urljoin(page.base, a) == urljoin(page.base, b)


# --- which of them is right?


def shape_of(values):
    letters = [any(c.isalpha() for c in v) for v in values]
    return {
        "max": max(60, 6 * max(len(v) for v in values))
        if max(len(v) for v in values) < 60
        else 5000,
        # "76ers" does not mean every team has a number, but "$5.99" does mean every price has one
        "digits": all(sum(c.isdigit() for c in v) > sum(c.isalpha() for c in v) for v in values),
        "letters": True if all(letters) else False if not any(letters) else None,
        **({"url": True} if all(v.startswith(("http", "/")) for v in values) else {}),
    }


def learn_field(examples, siblings=(), keep=5, negatives=()):
    """examples: [(page, value, scope)], siblings: [(page, scope)] without answers.

    Independent programs that agree on pages nobody labelled are what counts as proof.
    Returns {"field": ..., "proof": ..., "doubt": ...} or None.
    """
    page, value, scope = examples[0]
    pool = programs(page, value, scope)
    if len(examples) > 1:

        def score(p):
            return sum(_right(x, run(x, p, s), v) for x, v, s in examples[1:])

        marks = [score(p) for _, p, _, _ in pool]
        top = max(marks, default=0)
        if top == 0:
            return None
        pool = [(*c, m / (len(examples) - 1)) for c, m in zip(pool, marks) if m >= max(1, top - 1)]
        top /= len(examples) - 1
    else:
        pool = [(*c, 1.0) for c in pool]
        top = 1.0
    if not pool:
        return None
    shape = shape_of([v for _, v, _ in examples])
    # what each says on the unlabelled pages
    rows, groups = [], {}
    for where, p, kind, cost, fit in pool:
        said = tuple(run(x, p, s) for x, s in siblings)
        said = tuple(o if fits(shape, o) else None for o in said)
        key = (said, kind, where)
        if key in groups and (len(siblings) or groups[key] > 2):
            groups[key] += 1
            continue
        groups[key] = groups.get(key, 0) + 1
        rows.append(
            {"where": where, "p": p, "kind": kind, "cost": cost + 3 * (top - fit), "said": said}
        )
        if len(rows) > 500:
            break
    known = {v.casefold() for _, v, _ in examples}
    n = len(siblings)
    for r in rows:
        r["prior"] = math.exp(-HEAT * r["cost"])
    if n:
        # furniture: the same words on every page of the site are rarely what was asked for
        bags = [x.bag() for x, _ in siblings] + [page.bag()]
        half = max(2, (n + 1) / 2)
        for r in rows:
            fresh = 0
            for o in r["said"]:
                if o is not None and o.casefold() not in known:
                    fresh += sum(o.casefold() in b for b in bags) < half
            r["fresh"] = fresh / n
            r["vary"] = max(0, len({canon(o) for o in r["said"] if o is not None}) - 1) / max(
                1, n - 1
            )
        most = max(r["vary"] for r in rows)
        if most >= 0.4:
            for r in rows:
                r["trust"] = (
                    FLOOR + (1 - FLOOR) * (SOME + (1 - SOME) * r["vary"] / most)
                    if r["vary"]
                    else FLOOR
                ) * (0.65 + 0.35 * r["fresh"])
        for r in rows:
            r["trust"] = r["fair"] = r.get("trust", 1.0)
        # truth by agreement: every place on the page votes, and other routes to the same place add a little
        for _ in range(2):
            support = []
            for u in range(n):
                tally = defaultdict(lambda: defaultdict(float))
                for r in rows:
                    if r["said"][u] is not None:
                        t = tally[canon(r["said"][u])]
                        key = (r["where"], r["kind"])
                        t[key] = max(t[key], r["prior"] * r["trust"])
                sums = {k: pooled(t) for k, t in tally.items()}
                support.append((sums, sum(sums.values()) or 1.0))
            for r in rows:
                agree = []
                for u, o in enumerate(r["said"]):
                    sums, total = support[u]
                    # silence is neither right nor wrong, unless everyone else has an answer
                    agree.append(sums[canon(o)] / total if o is not None else 0.25 if sums else 0.5)
                r["agree"] = sum(agree) / n
                r["heard"] = sum(o is not None for o in r["said"]) / n
                r["trust"] = (0.15 + r["agree"]) ** AGREE * (0.3 + 0.7 * r["heard"]) * r["fair"]
    else:
        for r in rows:
            r["trust"], r["agree"], r["heard"] = 1.0, None, None
    rows.sort(key=lambda r: -(r["prior"] ** PRIOR) * r["trust"])
    if n and rows[0]["heard"] == 0:
        solo = True
    else:
        solo = False
    best = rows[0]
    chosen, kinds = [best], [best["kind"]]
    for r in rows[1:]:
        if len(chosen) >= keep:
            break
        if n:
            both = [
                (a, b) for a, b in zip(best["said"], r["said"]) if a is not None and b is not None
            ]
            if not both and not solo:
                continue
            if both and sum(canon(a) == canon(b) for a, b in both) < 0.75 * len(both):
                continue
        if kinds.count(r["kind"]) >= 2:
            continue
        chosen.append(r)
        kinds.append(r["kind"])
    peak = best["prior"] * best["trust"]
    field = {
        "programs": [
            {"do": r["p"], "kind": r["kind"], "w": round(max(0.05, (r["prior"] * r["trust"] / peak) ** 0.5), 3),
             "miss": 0.5 if r["heard"] is None else round(0.1 + 0.6 * r["heard"], 2)}
            for r in chosen
        ],
        "shape": shape_of([v for _, v, _ in examples] + [o for o in best["said"] if o]),
    }  # fmt: skip
    doubt = None
    if n:  # the page where the answers split most is the one worth asking about
        for u in range(n):
            sums, total = support[u]
            ranked = sorted(sums.items(), key=lambda x: -x[1])
            if len(ranked) > 1:
                split = ranked[1][1] / ranked[0][1]
                if split > 0.35 and (doubt is None or split > doubt["split"]):
                    doubt = {
                        "sibling": u,
                        "options": [k for k, _ in ranked[:4]],
                        "split": round(split, 2),
                    }
    return {
        "field": field,
        "proof": {
            "agree": best["agree"],
            "heard": best["heard"],
            "kinds": sorted(set(kinds)),
            "tried": len(pool),
        },
        "doubt": doubt,
    }


ECHO = 0.5
SOME = 0.6  # credit for giving at least two different answers on the other pages


def pooled(votes):
    by_place = defaultdict(list)
    for (where, _), w in votes.items():
        by_place[where].append(w)
    return sum(max(ws) + ECHO * (sum(ws) - max(ws)) for ws in by_place.values())


def _right(page, got, v):
    return got is not None and (same(got, v) or _same_url(page, got, v))


def canon(text):
    t = text.casefold()
    if len(t) < 24:
        ns = numbers(t)
        if len(ns) == 1 and sum(c.isalpha() for c in t) <= 3:
            return str(ns[0][0])
    return t


def learn(examples, siblings=()):
    """examples: [(page, {"field": value})] -> recipe, report."""
    recipe, report = {"fields": {}}, {}
    for name, value in examples[0][1].items():
        rows = [
            (p, clean(vals[name]), None) for p, vals in examples if vals.get(name) not in (None, "")
        ]
        got = learn_field(rows, [(s, None) for s in siblings]) if rows else None
        if not got:
            report[name] = {
                "failed": "the value is not on the page as text, attribute or embedded data"
            }
            continue
        kind = "number" if isinstance(value, (int, float)) and not isinstance(value, bool) else None
        if isinstance(value, str) and value.startswith(("http://", "https://")):
            kind = "url"
        if kind:
            got["field"]["as"] = kind
        recipe["fields"][name] = got["field"]
        report[name] = {**got["proof"], "doubt": got["doubt"]}
    return recipe, report
