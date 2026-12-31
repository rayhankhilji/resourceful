"""How often does `find` find the right tool? Scored on questions its phrases were written without.

uv run python scripts/search/score.py          the half we tune with
uv run python scripts/search/score.py --final  the half we don't look at while tuning
"""

import json
import sys
from pathlib import Path

from resourceful import registry


def main() -> None:
    questions = json.loads((Path(__file__).parent / "questions.json").read_text("utf-8"))
    half = "test" if "--final" in sys.argv else "dev"
    first = listed = warned = guessed = answerable = 0
    questions = [q for q in questions if q["split"] == half]
    for q in questions:
        found, right = registry.match(q["q"]), {*q["best"], *q["good"]}
        if not right:
            warned += not found[0].sure
            continue
        answerable += 1
        guessed += not found[0].sure
        first += found[0].name in right
        listed += any(m.name in right for m in found)
        if "-v" in sys.argv and found[0].name not in right:
            print(q["q"], "->", [m.name for m in found[:3]], "wanted", q["best"][:2])
    print(f"right tool first: {first / answerable:.0%}, in the list: {listed / answerable:.0%}")
    print(f"warned when nothing fits: {warned} of {len(questions) - answerable}")
    print(f"warned for no reason: {guessed} of {answerable}")


if __name__ == "__main__":
    main()
