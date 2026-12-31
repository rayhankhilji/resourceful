"""Rebuild words/meaning.bin, which lets `find` compare meanings.

    uv run python scripts/search/build.py MODEL_FOLDER

MODEL_FOLDER holds model.safetensors and tokenizer.json from huggingface.co/minishlab/potion-base-8M.
Run it after changing asks.json, or when tools are added or removed.
"""

import json
import re
import struct
import sys
from pathlib import Path

import numpy as np

from resourceful import meaning, registry

WIDTH = 64


def main() -> None:
    folder = Path(sys.argv[1])
    raw = (folder / "model.safetensors").read_bytes()
    size = struct.unpack("<Q", raw[:8])[0]
    shape = json.loads(raw[8 : 8 + size])["embeddings"]["shape"]
    full = np.frombuffer(raw[8 + size :], np.float32).reshape(shape)
    vocabulary = json.loads((folder / "tokenizer.json").read_text("utf-8"))["model"]["vocab"]
    # Keep the directions that carry the most, then one byte per number.
    _, directions = np.linalg.eigh(np.cov(full.T))
    narrow = full @ directions[:, ::-1][:, :WIDTH]
    kept = [w for w in vocabulary if re.fullmatch(r"(##)?[a-z0-9]+|[!-/:-@\[-`{-~]", w)]
    table = narrow[[vocabulary[w] for w in kept]]
    table = np.round(table / np.abs(table).max() * 127).astype(np.int8)
    made = meaning.Model({w: i for i, w in enumerate(kept)}, table, table[:0])
    asks = [made.vector(ask) for entry in registry.entries() for ask in entry.asks]
    meaning.FILE.write_bytes(meaning.pack(kept, table, np.round(np.array(asks) * 127)))
    print(len(kept), "pieces,", len(asks), "asks,", meaning.FILE.stat().st_size // 1000, "KB")


if __name__ == "__main__":
    main()
