"""Runs a recipe on a page. A recipe is data; this file is everything it is able to do."""

from bisect import bisect_right
from urllib.parse import urljoin

from .page import clean, norm, number, numbers


def locate(page, steps, scope=None):
    """Follow the steps to one element. Returns its index, or None."""
    cur = scope
    for s in steps:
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
            end = page.last[cur]
            hits = page.by_tag.get(s["follow"], ())
            hits = [i for i in hits if i > end] if len(hits) < 40 else hits[_after(hits, end) :]
            if scope is not None:
                hits = [i for i in hits if i <= page.last[scope]]
            cur = _nth(hits, s.get("n", 0))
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
    if not c:
        return text
    if "number" in c:
        found = numbers(text)
        k = c["number"]
        return text[found[k][1] : found[k][2]] if -len(found) <= k < len(found) else None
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
        text, hit, _ = text.partition(c["before"])
        if not hit:
            return None
    return norm(text)


def run(page, p, scope=None):
    """One program on one page -> text or None. Never raises on a strange page."""
    if "json" in p:
        data = page.json().get(p["json"]) if scope is None else scope
        value = dig(data, p["at"]) if data is not None else None
        if value is None or isinstance(value, (dict, list)):
            return None
        out = cut(clean(value), p.get("cut"))
        return out or None
    if "said" in p:  # the piece of text k places after the piece that says exactly this
        hits = page.said().get(p["said"], ())
        if scope is not None:
            hits = [k for k in hits if page.c0[scope] <= k < page.c1[scope]]
        k = _nth(hits, p.get("n", 0))
        k = None if k is None else k + p.get("skip", 1)
        lo, hi = (0, len(page.chunks)) if scope is None else (page.c0[scope], page.c1[scope])
        if k is None or not lo <= k < hi:
            return None
        return cut(norm(page.chunks[k]), p.get("cut")) or None
    i = locate(page, p["at"], scope)
    if i is None:
        return None
    take = p.get("take", "text")
    if take == "text":
        out = page.text(i)
        if len(out) > 20_000:
            return None
    elif take[0] == "@":
        out = page.els[i].get(take[1:])
        if out is None:
            return None
        out = norm(out)
    else:  # "own2": the element's third direct piece of text
        own = page.own(i)
        k = int(take[3:])
        out = own[k] if -len(own) <= k < len(own) else None
    return (cut(out, p.get("cut")) if out else None) or None


def fits(shape, text):
    """Does a value look like the ones this field had before? Cheap, and catches most wrong turns."""
    if text is None:
        return False
    if not shape:
        return True
    if len(text) > shape["max"]:
        return False
    if shape["digits"] and not any(c.isdigit() for c in text):
        return False
    if shape["letters"] is False and any(c.isalpha() for c in text):
        return False
    if shape["letters"] is True and not any(c.isalpha() for c in text):
        return False
    if shape.get("url") and not (text.startswith(("http", "/")) or "/" in text or "." in text):
        return False
    return True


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


def read(page, field, scope=None):
    """Every program votes. Returns (value, how sure: 0-1)."""
    votes, total, odd = [], 0.0, []
    for p in field["programs"]:
        w = p.get("w", 1.0)
        out = run(page, p["do"], scope)
        if out is None or not fits(field.get("shape"), out):
            total += w * p.get("miss", 0.5)  # weight of silence: high if it was never silent before
            if out is not None:
                odd.append((out, p["kind"]))
            continue
        total += w
        for v in votes:
            if same(v[0], out):
                v[1] += w
                break
        else:
            votes.append([out, w])
    if not votes:  # e.g. "N/A" where a number was: report it, but never as something to rely on
        for out, kind in odd:
            if len(out) <= 60 and any(same(out, o) and k != kind for o, k in odd):
                return out, 0.1
        return None, 0.0
    best = max(votes, key=lambda v: v[1])
    return best[0], round(best[1] / total, 3)


def convert(value, kind, base):
    if value is None:
        return None
    if kind == "number":
        return number(value)
    if kind == "url":
        return urljoin(base, value)
    return value


def use(page, recipe):
    """The whole recipe on a page -> {"field": value}, {"field": sureness}."""
    out, sure = {}, {}
    for name, field in recipe["fields"].items():
        value, s = read(page, field)
        out[name], sure[name] = convert(value, field.get("as"), page.base), s
    return out, sure


def rows_of(page, spec):
    """The records of a list, as scopes: elements, or runs of siblings when "run" is set."""
    if "json" in spec:
        data = (
            dig(page.json().get(spec["json"]), spec["at"]) if spec["json"] in page.json() else None
        )
        return (
            [x for x in data if isinstance(x, (dict, str, int, float))][:5000]
            if isinstance(data, list)
            else []
        )
    where = None
    if spec.get("in"):
        where = locate(page, spec["in"])
        if where is None:
            return []
    hits = find(page, spec["each"], where)
    if spec.get("direct"):
        hits = [i for i in hits if page.parent[i] == where]
    if spec.get("run"):
        out = []
        for a, b in zip(hits, [*hits[1:], None]):
            mates = [k for k in page.children(page.parent[a]) if k >= a and (b is None or k < b)]
            out.append(page.span(a, mates[-1]))
        return out
    return hits[:5000]


def use_rows(page, recipe):
    """A list recipe on a page -> [{"field": value}], sureness per field averaged over rows."""
    out, sure, need = [], {}, recipe["rows"].get("need")
    for scope in rows_of(page, recipe["rows"]):
        row, marks = {}, {}
        for name, field in recipe["fields"].items():
            value, marks[name] = read(page, field, scope)
            row[name] = convert(value, field.get("as"), page.base)
        if all(v is None for v in row.values()) or (need and row.get(need) is None):
            continue
        out.append(row)
        for name, m in marks.items():
            if row[name] is not None:
                sure.setdefault(name, []).append(m)
    return out, {k: round(sum(v) / len(v), 3) for k, v in sure.items()}
