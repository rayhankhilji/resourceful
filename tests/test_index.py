"""The self-hosted image index: packing, and searching it over plain HTTP."""

import json
import zlib

import numpy as np
import pytest

from resourceful import index
from resourceful.registry import ResourceError
from resourceful.resources import image_search


def test_words_fold_plurals_accents_and_noise():
    text = "Photos of the Café's churches, stories, buses and a glass"
    assert index.words(text) == ["cafe", "church", "story", "buse", "glass"]
    assert index.words("bus") == ["bus"]


@pytest.mark.parametrize("top", [100, 20_000, 3_000_000, 2**31])
def test_packing_round_trips(top):
    numbers = np.unique(np.random.default_rng(1).integers(0, top, 5000))
    assert (index.unpack(index.pack(numbers)) == numbers).all()


def _publish(site, monkeypatch, rows, public):
    """Serve a real index of these (url, caption) rows from the local site."""
    shards = {}
    for i, (_, caption) in enumerate(rows):
        for word in set(index.words(caption)):
            k = index.key(word)
            shards.setdefault(k % index.SHARDS, {}).setdefault(k, []).append(i)
    for shard, lists in shards.items():
        body = index.pack_shard({k: np.array(v) for k, v in lists.items()})
        site.pages[f"/words/{shard}.bin"] = ("application/octet-stream", body)
    for b in range(0, len(rows), index.BLOCK):
        lines = [f"{u}\t900\t600\t\t{c}" for u, c in rows[b : b + index.BLOCK]]
        body = zlib.compress("\n".join(lines).encode())
        site.pages[f"/images/{b // index.BLOCK}.bin"] = ("application/octet-stream", body)
    meta = json.dumps({"images": len(rows), "public_domain": public}).encode()
    site.pages["/meta.json"] = ("application/json", meta)
    monkeypatch.setenv("RESOURCEFUL_INDEX", site.url)


def test_search_ranks_filters_and_forgives(site, monkeypatch):
    rows = [("a.jpg", "Old red boat on a beach"), ("b.jpg", "A red car")]
    rows += [(f"f{i}.jpg", "Filler") for i in range(index.BLOCK - 2)]
    rows += [("https://w.com/c.jpg", "Red boat"), ("https://w.com/d.jpg", "Blue boat")]
    _publish(site, monkeypatch, rows, public=index.BLOCK)

    found = index.search("red boats", 9)
    assert [r["title"] for r in found] == ["Red boat", "Old red boat on a beach"]
    assert found[1]["image"] == index.PUBLIC_DOMAIN + "a.jpg"
    assert [r["license"] for r in found] == ["unknown", "public domain"]
    assert [r["title"] for r in index.search("red boats", 9, public_domain=True)] == [
        "Old red boat on a beach"
    ]
    assert index.search("red boat zzqx", 9)[0]["title"] == "Red boat"  # one unknown word is fine
    assert index.search("zzqx", 9) == []
    with pytest.raises(ResourceError, match="no words"):
        index.search("the", 9)


def test_pages_about_the_subject_are_opened_and_read(site, monkeypatch):
    body = b"""<img src=/owl.jpg alt="A snowy owl"><img src=/ad.jpg alt="Buy now">
               <img src=/x/snowy-owl-2.jpg>"""
    site.pages["/owls"] = ("text/html", body)
    hits = [
        {"href": f"{site.url}/owls", "title": "Owls"},
        {"href": f"{site.url}/gone", "title": ""},
    ]
    fake = type("Fake", (), {"text": lambda self, q, max_results: hits})
    monkeypatch.setattr(image_search, "DDGS", fake)
    found = image_search._pages("snowy owl", 9)
    assert [r["image"].rsplit("/", 1)[1] for r in found] == ["owl.jpg", "snowy-owl-2.jpg"]
