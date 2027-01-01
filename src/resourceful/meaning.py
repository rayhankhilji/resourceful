"""Compare short texts by meaning, in microseconds, with a word list that ships in the package.

Each word piece has 64 small numbers; a text is their average. The numbers come from potion-base-8M
(MIT, by Minish), made four times narrower and four times lighter by scripts/search/build.py.
"""

import functools
import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from .lib.lazy import Lazy

if TYPE_CHECKING:
    import numpy as np
else:
    np = Lazy("numpy")

FILE = Path(__file__).parent / "words/meaning.bin"


@dataclass(frozen=True)
class Model:
    pieces: dict[str, int]
    table: "np.ndarray"
    known: "np.ndarray"  # The vectors of every phrase in asks.json, in order.

    def split(self, text: str) -> list[int]:
        """Longest known piece first, as the model was trained."""
        plain = text.lower()
        if not plain.isascii():
            letters = unicodedata.normalize("NFD", plain)
            plain = "".join(c for c in letters if unicodedata.category(c) != "Mn")
        found = []
        for word in re.findall(r"[^\W_]+|[^\w\s]|_", plain):
            start, parts = 0, []
            while start < len(word):
                for end in range(len(word), start, -1):
                    piece = ("##" if start else "") + word[start:end]
                    if piece in self.pieces:
                        parts.append(self.pieces[piece])
                        start = end
                        break
                else:
                    parts = []
                    break
            found += parts
        return found

    def vector(self, text: str) -> "np.ndarray":
        ids = self.split(text)
        total = self.table[ids].sum(0, dtype=np.float32) if ids else np.zeros(self.table.shape[1])
        return total / (np.linalg.norm(total) or 1)


def pack(pieces: list[str], table: "np.ndarray", known: "np.ndarray") -> bytes:
    head = {"pieces": len(pieces), "known": len(known), "width": table.shape[1]}
    words = "\n".join(pieces).encode()
    lead = json.dumps(head | {"words": len(words)}).encode().ljust(100)
    return lead + words + table.astype(np.int8).tobytes() + known.astype(np.int8).tobytes()


@functools.cache
def model() -> Model:
    raw = FILE.read_bytes()
    head = json.loads(raw[:100])
    start = 100 + head["words"]
    numbers = np.frombuffer(raw, np.int8, offset=start).reshape(-1, head["width"])
    words = raw[100:start].decode().split("\n")
    known = numbers[len(words) :].astype(np.float32)
    known /= np.linalg.norm(known, axis=1, keepdims=True)
    return Model({w: i for i, w in enumerate(words)}, numbers[: len(words)], known)
