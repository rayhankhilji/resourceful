"""Mends a recipe after a redesign, from what it used to answer. No model, and nothing trusted without proof."""

import math

from .page import clean, norm, numbers
from .program import read, run, same
from .teach import learn_field, programs


def check(recipe, memory):
    """memory: [(page as it is now, {"field": what we answered back then})] -> {"field": (still right, asked)}"""
    out = {}
    for name, field in recipe["fields"].items():
        asked = [(p, clean(v[name])) for p, v in memory if v.get(name) not in (None, "")]
        out[name] = (sum(same(read(p, field)[0], v) for p, v in asked), len(asked))
    return out


def mend(field, facts):
    """facts: [(new page, old value)] -> {"field", "how", "proof"} or {"failed": why}."""
    facts = [(p, clean(v)) for p, v in facts]
    still = [(p, v) for p, v in facts if programs(p, v)]
    best = None
    # old facts found again on the new pages; start from whichever page explains the others best
    for k, (p, v) in enumerate(still[:4]):
        others = [(q, w, None) for j, (q, w) in enumerate(still) if j != k]
        gone = [(q, None) for q, w in facts if not any(q is s for s, _ in still)]
        got = learn_field([(p, v, None), *others], gone) or (
            learn_field([(p, v, None)], gone) if not others else None
        )
        if not got:
            continue
        read_back = [(read(q, got["field"])[0], w) for q, w in facts]
        hit = [w for r, w in read_back if same(r, w)]
        proof = {
            "found_again": len(hit),
            "distinct": len({w.casefold() for w in hit}),
            "of": len(facts),
        }
        rank = (
            proof["distinct"],
            proof["found_again"],
            sum(p["w"] for p in got["field"]["programs"]),
        )
        if best is None or rank > best[0]:
            best = (rank, got["field"], proof)
    if best and best[2]["distinct"] >= 2 and best[2]["found_again"] >= 0.5 * len(facts):
        return {
            "field": best[1] | ({"as": field["as"]} if "as" in field else {}),
            "how": "old facts found again",
            "proof": best[2],
        }
    moved = _moving(facts)
    if moved:
        return {
            "field": moved[0] | {"as": "number"},
            "how": "a number that moved together with the old ones",
            "proof": moved[1],
        }
    if best:
        return {
            "failed": "found, but too few different facts to be sure",
            "proof": best[2],
            "guess": best[1],
        }
    return {"failed": "none of the old facts are on the new pages"}


def _moving(facts):
    """Stars, prices and downloads change. But if old was 900, 40k, 3k and one spot now reads 1k, 52k, 4k, that's it."""
    old = []
    for p, v in facts:
        n = _big(v)
        if n:
            old.append((p, n))
    if len(old) < 3 or max(n for _, n in old) < 3 * min(n for _, n in old):
        return None
    base, was = max(old, key=lambda x: x[1])
    seen, tried, best = set(), 0, None
    for c in base.chunks:
        text = norm(c)
        if len(text) > 60:
            continue
        now = _big(text)
        if not now or text in seen or not 0.5 <= now / was <= 12:
            continue
        seen.add(text)
        tried += 1
        if tried > 40:
            break
        for where, p, kind, cost in programs(base, text)[:60]:
            drift = []
            for q, n in old:
                m = _big(run(q, p) or "")
                if m:
                    drift.append(math.log(m / n))
            if len(drift) < max(3, 0.75 * len(old)):
                continue
            mid = sorted(drift)[len(drift) // 2]
            spread = sum(abs(d - mid) for d in drift) / len(drift)
            scale = max(math.log(n) for _, n in old) - min(math.log(n) for _, n in old)
            if spread < 0.3 * scale and spread < 0.8:
                rank = spread + 0.12 * cost - 0.2 * len(drift)
                if best is None or rank < best[0]:
                    best = (
                        rank,
                        p,
                        kind,
                        {
                            "spread": round(spread, 2),
                            "pages": len(drift),
                            "typical_change": round(math.exp(mid), 2),
                        },
                    )
    if not best:
        return None
    return {
        "programs": [{"do": best[1], "kind": best[2], "w": 1.0, "miss": 0.5}],
        "shape": {"max": 60, "digits": True, "letters": None},
    }, best[3]


def _big(text):
    """'12.3k' -> 12300"""
    ns = numbers(text)
    if len(ns) != 1 or not ns[0][0] or ns[0][0] < 0:
        return None
    n, _, end = ns[0]
    tail = text[end : end + 2].strip().casefold()[:1]
    return (
        n * {"k": 1e3, "m": 1e6, "b": 1e9}.get(tail, 1)
        if not text[end + 1 : end + 3].strip().isalpha() or tail in "kmb"
        else n
    )
