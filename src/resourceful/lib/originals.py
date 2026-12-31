"""Find the full-size original behind a resized image link.

Most sites serve shrunken copies whose links say how they were shrunk. Undoing that gives the
original. Every guess is tried for real, and the link we started with is always kept as a backup.
"""

import re
from urllib.parse import parse_qs, parse_qsl, unquote, urlencode, urljoin, urlsplit, urlunsplit

IMAGE = r"(?=\.(?:jpe?g|png|webp|gif|avif)$)"
SIZING = {
    "w",
    "h",
    "width",
    "height",
    "resize",
    "fit",
    "crop",
    "size",
    "sz",
    "q",
    "quality",
    "auto",
    "fm",
    "format",
    "dpr",
    "strip",
    "rect",
    "sharp",
    "ixlib",
    "im",
    "imwidth",
    "imheight",
    "wid",
    "hei",
    "maxwidth",
    "maxheight",
    "max-w",
    "max-h",
}
# A link signed as a whole stops working if any part of it changes.
SIGNED = re.compile(
    r"^(s|sig|sign|signature|token|expires?|hmac|hash|key|x-amz-.*|policy|oh|oe)$", re.IGNORECASE
)


def _guess(url: str) -> str:
    parts = urlsplit(url)
    host, path, query = parts.hostname or "", parts.path, parts.query

    if path.endswith("/_next/image"):
        inner = parse_qs(query).get("url", [""])[0]
        return urljoin(url, inner) if inner else url
    if host.endswith(("googleusercontent.com", "ggpht.com")):
        return re.sub(r"=[a-z]+\d[\w-]*$", "=s0", url)
    if host == "pbs.twimg.com":
        return urlunsplit(
            parts._replace(query=urlencode(dict(parse_qsl(query)) | {"name": "orig"}))
        )
    if any(SIGNED.match(name) for name, _ in parse_qsl(query, keep_blank_values=True)):
        return url

    if host.endswith("pinimg.com"):
        path = re.sub(r"^/\d+x\d*(_RS)?/", "/originals/", path)
    elif host == "i.ytimg.com":
        path = re.sub(r"/[^/]+\.jpg$", "/maxresdefault.jpg", path)
    elif host in ("upload.wikimedia.org", "thumb.wikimedia.org") and "/thumb/" in path:
        path = re.sub(r"/thumb(/.+)/[^/]+$", r"\1", path)
        return f"https://upload.wikimedia.org{path}"
    elif host.endswith("wixstatic.com"):
        path = re.sub(r"/v1/.*$", "", path)
    elif host.endswith(("media-amazon.com", "ssl-images-amazon.com")):
        path = re.sub(r"\._[^/]+_(?=\.\w+$)", "", path)
    elif host == "miro.medium.com":
        path = re.sub(r"/(v2/)?(resize|fit|max|c|focal)[:/][^/]*(/\d+)*/", "/", path)
    elif "/upload/" in path and "cloudinary" in host:
        path = re.sub(r"/upload/((?:[a-z]{1,3}_[^/]+)/)+", "/upload/", path)
    elif host.endswith("squarespace-cdn.com"):
        return urlunsplit(parts._replace(query="format=original"))
    elif "cdn.shopify" in host or "/cdn/shop/" in path:
        path = re.sub(rf"_(\d+x\d*|x\d+|pico|icon|thumb|small|compact|medium|large|grande)"
                      rf"(_crop_\w+)?(@\dx)?{IMAGE}", "", path, flags=re.IGNORECASE)  # fmt: skip
    else:
        path = re.sub(rf"-\d{{2,4}}x\d{{2,4}}{IMAGE}", "", path, flags=re.IGNORECASE)  # WordPress

    kept = [(k, v) for k, v in parse_qsl(query, keep_blank_values=True) if k.lower() not in SIZING]
    return urlunsplit(parts._replace(path=path, query=urlencode(kept)))


def originals(url: str) -> list[str]:
    """Links to try, largest first."""
    found = [url]
    for _ in range(3):  # a resizer can wrap a resized link
        better = _guess(found[0])
        if better == found[0] or unquote(better) == unquote(found[0]):
            break
        found.insert(0, better)
    return found
