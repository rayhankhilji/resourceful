"""Finds other pages of the same kind, so a program can be proven on pages nobody described."""

import re
from urllib.parse import parse_qsl, urldefrag, urljoin, urlsplit

from .page import label, norm

SKIP = re.compile(
    r"\.(png|jpe?g|gif|svg|css|js|pdf|zip|gz|xml|json|rss|ico|mp3|mp4|webp|txt|epub)$",
    re.IGNORECASE,
)


def kind(segment):
    """What sort of word a piece of a URL is: number, slug, word."""
    if re.fullmatch(r"\d+", segment):
        return "9"
    if script := re.fullmatch(r"(.+)\.(?:php|aspx?|cgi|jsp|dll)", segment):
        return script[0]  # doc.php and act.php do different things
    if coded := re.search(r"[-_]([a-z]{1,3})\d+$", segment):
        return coded[1] + "9"  # shoe-a203330 is a product and shoes-c199449 is not
    if re.search(r"\d", segment):
        return "a9"
    return "a-a" if "-" in segment or "_" in segment else "a"


def alike(a, b):
    """0-1: could b be the same kind of page as a, judging by the address alone?"""
    pa, pb = urlsplit(a), urlsplit(b)
    if pa.netloc != pb.netloc or a == b:
        return 0
    sa, sb = [x for x in pa.path.split("/") if x], [x for x in pb.path.split("/") if x]
    qa, qb = dict(parse_qsl(pa.query)), dict(parse_qsl(pb.query))
    if set(qa) != set(qb) or not sa and not qa:
        return 0
    if len(sa) != len(sb):
        return 0
    differ = [k for k in range(len(sa)) if sa[k] != sb[k]] + [k for k in qa if qa[k] != qb[k]]
    if not differ:
        return 0
    score = 1.0 - 0.25 * (len(differ) - 1)
    for k in differ:
        if isinstance(k, int):
            if k == 0 and len(sa) > 1:
                score -= 0.3
            ka, kb = kind(sa[k]), kind(sb[k])
            if ka != kb:
                plain = {ka, kb} <= {"a", "a-a", "a9"}
                score -= 0.1 if plain else 0.3
    return max(score, 0)


def links(page):
    out = {}
    for i in page.by_tag.get("a", []):
        href = page.els[i].get("href")
        if href and not href.startswith(("#", "javascript:", "mailto:", "tel:")):
            try:
                u = urldefrag(urljoin(page.base, href.strip()))[0]
            except ValueError:
                continue
            if u.startswith("http") and not SKIP.search(urlsplit(u).path):
                out[u] = out.get(u, 0) + 1
    return out


def bones(page):
    """The page's skeleton: which kinds of element sit inside which."""
    out = set()
    for i, el in enumerate(page.els):
        p = page.parent[i]
        cls = (el.get("class") or "").split()[:1]
        out.add((page.tag[p] if p >= 0 else "", page.tag[i], *cls))
    return out


def likeness(a, b):
    x, y = bones(a), bones(b)
    return len(x & y) / max(1, len(x | y))


def peers(page):
    """Links listed next to this page's own name, like a table of all countries on the page about one."""
    out = {}
    name = {page.text(i).casefold() for i in page.by_tag.get("h1", [])} - {""}
    if not name:
        return out
    for i in range(len(page.els)):
        if (
            page.c1[i] - page.c0[i] == 1
            and page.tag[i] not in ("h1", "title")
            and page.text(i).casefold() in name
        ):
            a = i
            for _ in range(4):
                a = page.parent[a]
                if a < 0:
                    break
                group = [
                    k for k in page.within(page.by_tag.get("a", []), a) if page.els[k].get("href")
                ]
                if len(group) >= 5:
                    for k in group[:400]:
                        try:
                            out[urldefrag(urljoin(page.base, page.els[k].get("href")))[0]] = (
                                1 / len(group) ** 0.25
                            )
                        except ValueError:
                            pass
                    break
    return out


def surroundings(page, values):
    """The labels printed around the wanted values. A page of the same kind has them too."""
    out = {}
    for name, v in values.items():
        want, near = norm(str(v)).casefold(), set()
        for k, c in enumerate(page.chunks):
            if want and want in norm(c).casefold() and len(c) < 300:
                for j in range(max(0, k - 3), min(len(page.chunks), k + 3)):
                    t = label(page.chunks[j])
                    if (
                        j != k
                        and 2 < len(t) <= 40
                        and not any(ch.isdigit() for ch in t)
                        and t.isascii()
                    ):
                        near.add(t)
            if len(near) > 30:
                break
        if near:
            out[name] = near
    return out


def same_kind(around, other):
    """0-1: for how many of the wanted values does the other page have any of those labels?"""
    said = other.said()
    return (
        sum(any(t in said for t in near) for near in around.values()) / len(around)
        if around
        else 1.0
    )


def _without_query(u):
    return u.partition("?")[0]


def alike_enough(page, other, around):
    """Is it built like this page, or if not quite, does it at least print all the same labels?"""
    built, labels = likeness(page, other), same_kind(around, other)
    return labels >= 0.6 and built >= 0.65 or labels >= 0.95 and built >= 0.4


def find_siblings(page, load, want=4, exclude=(), budget=9, values=None):
    """load(url) -> Page. Returns up to `want` pages built like this one.

    Tries the links here, then those on pages found so far and on hub pages. A page of another kind
    is worse than none: it teaches that the wrong thing is right.
    """
    around = surroundings(page, values or {})
    listed = peers(page)
    exclude = {page.url, *exclude}
    plain = not urlsplit(page.url).query
    seen, tried, found, spent = {}, set(), [], 0

    def rank(source):
        for u in links(source):
            # ?ref=home and the like say where a link was, so they go if this page has no query
            extra = plain and "?" in u
            u = _without_query(u) if extra else u
            s = alike(page.url, u) - 0.1 * extra
            if s >= 0.5 and u not in exclude:
                bonus = listed.get(u, 0) if source is page else 0
                seen[u] = max(seen.get(u, 0), s + bonus)

    def fetch(u):
        nonlocal spent
        tried.add(u)
        spent += 1
        try:
            return load(u)
        except Exception:  # noqa: BLE001 - a page that can't be read is no help, whatever the reason
            return None

    def test():
        while len(found) < want and spent < budget:
            ranked = sorted((u for u in seen if u not in tried), key=lambda u: -seen[u])
            top = [u for u in ranked if seen[u] >= seen[ranked[0]] - 0.05]
            if not top:
                return
            # spread over the links rather than taking neighbours, which are often near-copies
            for u in top[:: max(1, len(top) // (want + 2))]:
                if len(found) >= want or spent >= budget:
                    return
                other = fetch(u)
                if other and other.url not in exclude and alike_enough(page, other, around):
                    exclude.add(other.url)
                    found.append(other)
                    rank(other)

    rank(page)
    test()
    parts = urlsplit(page.url)
    path = [x for x in parts.path.split("/") if x]
    for k in range(len(path) - 1, max(-1, len(path) - 4), -1):  # the addresses above this one
        hub = f"{parts.scheme}://{parts.netloc}/" + "/".join(path[:k]) + ("/" if k else "")
        if len(found) >= want or spent >= budget:
            break
        if hub not in exclude and (other := fetch(hub)):
            rank(other)
            test()
    return found
