"""Find the right tool from a few plain words, across everything we have."""

import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, field

_IGNORED = frozenset(
    {"a", "an", "and", "any", "for", "from", "get", "i", "in", "is", "it", "me", "my", "need"}
    | {"of", "on", "or", "the", "to", "want", "with", "find", "show", "please", "can", "you"}
    | {"use", "using", "tool", "mcp", "server", "all", "what", "how", "this", "that", "do"}
)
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


def words(text: str) -> list[str]:
    found = []
    for word in re.findall(r"[a-z0-9]+", text.lower()):
        if word in _IGNORED:
            continue
        word = _SAME.get(word, word)
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        found.append(_SAME.get(word, word))
    return found


@dataclass
class Index:
    """Weighted word counts per entry, scored so that rare words matter most."""

    entries: dict[str, dict[str, float]] = field(default_factory=dict)
    seen_in: dict[str, int] = field(default_factory=dict)

    def add(self, key: str, *parts: tuple[float, str], boost: float = 1) -> None:
        weights: dict[str, float] = {}
        for weight, text in parts:
            for word in set(words(text)):
                weights[word] = max(weights.get(word, 0), weight * boost)
        for word in weights:
            self.seen_in[word] = self.seen_in.get(word, 0) + 1
        self.entries[key] = weights

    def find(self, query: str, limit: int) -> list[str]:
        asked = set(words(query))
        rarity = {
            w: math.log(1 + len(self.entries) / self.seen_in[w]) * (0.4 if w in _VAGUE else 1)
            for w in asked
            if w in self.seen_in
        }
        scored = []
        for key, weights in self.entries.items():
            hits = [(w, weights[w] * r) for w, r in rarity.items() if w in weights]
            if hits:
                # Matching more of what was asked beats matching one word very well.
                covered = len(hits) / len(asked)
                scored.append((-sum(s for _, s in hits) * covered, key))
        if not scored:
            return []
        best = min(scored)[0]
        return [key for score, key in sorted(scored)[:limit] if score <= best * 0.25]


def build(rows: Iterable[tuple[str, list[tuple[float, str]], float]]) -> Index:
    index = Index()
    for key, parts, boost in rows:
        index.add(key, *parts, boost=boost)
    return index
