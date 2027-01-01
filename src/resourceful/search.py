"""Find the right tool from a few plain words, across everything we have.

Two judges score every tool. One counts shared words, where rare words matter most. The other compares
meanings, against sentences written in advance for each tool: the ways people ask for what it does.
"""

import functools
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import NamedTuple

from .lib.lazy import Lazy
from .meaning import model

np = Lazy("numpy")

# Below this, the best match is more likely a guess than an answer. Set with scripts/search/score.py.
SURE = 1.15

_FILLER = (
    "a about all am an and any are as at be been but by can could did do does for from get give go had has "
    "have how i if in into is it its just let like ll m mcp me my need no not of on one or our out please re "
    "s server should show so some t tell than that the their them then there these they this to too tool up us "
    "use using ve want was we were what when where which who whose why will with would you your find"
)
_IGNORED = frozenset(_FILLER.split())
# Said about almost anything, so they only break ties.
_VAGUE = frozenset(
    {
        "make",
        "create",
        "control",
        "manage",
        "work",
        "look",
        "edit",
        "read",
        "write",
        "open",
        "check",
    }
    | {"run", "add", "search", "list", "website", "file", "data", "app", "page"}
)
# People and package authors use different words for the same thing.
_SAME = {
    "picture": "image", "photo": "image", "pic": "image", "docs": "documentation", "doc": "documentation",
    "movie": "video", "clip": "video", "db": "database", "postgres": "postgresql", "spreadsheet": "excel",
    "xlsx": "excel", "docx": "word", "webpage": "page", "k8s": "kubernetes", "repo": "repository",
    "ticket": "issue", "diagrams": "diagram", "mail": "email", "graph": "chart", "plot": "chart",
    "forecast": "weather", "stock": "stocks", "accessible": "accessibility", "a11y": "accessibility", "songs": "music", "song": "music",
}  # fmt: skip


@functools.cache
def _plain(word: str) -> str:
    """One spelling for a word that has many, or nothing if it says nothing."""
    if word in _IGNORED:
        return ""
    word = _SAME.get(word, word)
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    return _SAME.get(word, word)


def words(text: str) -> list[str]:
    return [*filter(None, map(_plain, re.findall(r"[a-z0-9]+", text.lower())))]


@dataclass(frozen=True)
class Entry:
    name: str
    texts: tuple[tuple[float, str], ...]  # What it is, with how much a shared word counts.
    about: str
    asks: tuple[str, ...]
    ours: bool = False


class Match(NamedTuple):
    name: str
    score: float
    shared: bool = True  # Has a word in common with what was asked.
    alike: float = 0  # How close the meaning is, from 0 to 1.

    @property
    def sure(self) -> bool:
        return self.score >= SURE


class Index:
    def __init__(self, entries: Iterable[Entry], known: "np.ndarray | None" = None):
        """`known` holds the vectors of every ask in order, when they were worked out in advance."""
        self.names, self.ours, self.weights = [], [], []
        self.seen_in: dict[str, int] = {}
        owners, asks, abouts = [], [], []
        for at, entry in enumerate(entries):
            self.names.append(entry.name)
            self.ours.append(entry.ours)
            abouts.append(entry.about)
            asks += entry.asks
            owners += [at] * len(entry.asks)
            weights: dict[str, float] = {}
            for weight, text in (*entry.texts, (1.5 if entry.ours else 2, " ".join(entry.asks))):
                for word in set(words(text)):
                    weights[word] = max(weights.get(word, 0), weight * (1.3 if entry.ours else 1))
            for word in weights:
                self.seen_in[word] = self.seen_in.get(word, 0) + 1
            self.weights.append(weights)
        self.owners = np.array(owners, dtype=int)
        ready = known if known is not None else np.zeros((0, model().table.shape[1]))
        # Anything beyond what was worked out in advance was learned here, so do it now.
        rest = [model().vector(a) for a in asks[len(ready) :]]
        self.asks = np.vstack([ready, *rest])
        self.abouts = np.array([model().vector(a) for a in abouts])

    def _by_words(self, query: str) -> "np.ndarray":
        asked = set(words(query))
        rarity = {
            w: math.log(1 + len(self.names) / self.seen_in[w]) * (0.4 if w in _VAGUE else 1)
            for w in asked
            if w in self.seen_in
        }
        scores = np.zeros(len(self.names))
        for at, weights in enumerate(self.weights):
            hits = [weights[w] * r for w, r in rarity.items() if w in weights]
            # Matching more of what was asked beats matching one word very well.
            scores[at] = sum(hits) * len(hits) / len(asked) if hits else 0
        return scores / (scores.max() + 8)

    def _by_meaning(self, query: str) -> tuple["np.ndarray", "np.ndarray"]:
        meant = model().vector(query)
        closest = np.zeros(len(self.names))
        np.maximum.at(closest, self.owners, self.asks @ meant)
        return closest, self.abouts @ meant

    def find(self, query: str, limit: int) -> list[Match]:
        """Best first. Ties go to our own tools."""
        asks, about = self._by_meaning(query)
        shared = self._by_words(query)
        scores = asks + 0.5 * about + 0.8 * shared + 0.05 * np.array(self.ours)
        best = np.argsort(-scores, kind="stable")[:limit]
        # Far behind the best is noise, and every extra result costs the agent context.
        floor = scores[best[0]] * 0.6
        return [
            Match(self.names[i], float(scores[i]), bool(shared[i]), float(about[i]))
            for i in best
            if scores[i] >= floor
        ]
