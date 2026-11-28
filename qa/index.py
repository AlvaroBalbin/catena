"""
A unified semantic index over the whole prose corpus, for QA retrieval.

The demo's semantic index covers only the Summa. Grounded-QA needs to retrieve across
all three prose works at once (a moral question might be answered by the Summa, a
doctrinal one by the Catechism, a scriptural one by the Fathers), so this builds one
embedding index over every prose passage and ranks by cosine similarity.

Built once and cached to data/embeddings/qa_prose.* (skipped if present), so a full
generation run does no re-embedding. Reuses the demo's embedder (text-embedding-3-small,
512d, L2-normalized) so vectors are identical in kind to the shipped Summa index.

Usage:
  OPENAI_API_KEY=... python qa/index.py          # build (or report) the index
"""

from __future__ import annotations

import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "demo"))

from embed import embed_batch, normalize, MODEL, DIMS, BATCH, MAX_CHARS  # noqa: E402
from corpus import load_passages, Passage  # noqa: E402

EMB = os.path.join(ROOT, "data", "embeddings")
BIN = os.path.join(EMB, "qa_prose.f16.bin")
META = os.path.join(EMB, "qa_prose.meta.json")


def _embed_text(p: Passage) -> str:
    # Embed the label (the question/verse) plus the body, capped at the model ceiling.
    return ((p.label + "\n" + p.text)[:MAX_CHARS]) if p.label else p.text[:MAX_CHARS]


def build(passages: dict[str, Passage]) -> None:
    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        raise SystemExit("OPENAI_API_KEY not set")
    items = list(passages.values())
    print(f"embedding {len(items)} prose passages with {MODEL} ({DIMS}d)...")
    os.makedirs(EMB, exist_ok=True)
    ids: list[str] = []
    with open(BIN, "wb") as vf:
        for i in range(0, len(items), BATCH):
            batch = items[i:i + BATCH]
            vecs = embed_batch([_embed_text(p) for p in batch], key)
            for p, v in zip(batch, vecs):
                vf.write(struct.pack(f"<{DIMS}e", *normalize(v)))
                ids.append(p.id)
            print(f"  {min(i + BATCH, len(items))}/{len(items)}", end="\r")
    print()
    with open(META, "w", encoding="utf-8") as f:
        json.dump({"model": MODEL, "dims": DIMS, "count": len(ids),
                   "dtype": "float16", "normalized": True, "ids": ids}, f)
    print(f"wrote {BIN} ({os.path.getsize(BIN)/1e6:.2f} MB) + meta ({len(ids)} vectors)")


def available() -> bool:
    return os.path.exists(BIN) and os.path.exists(META)


class Index:
    """Cosine retrieval over the prose corpus. `search` returns (Passage, score) sorted
    by similarity - no hard refusal floor here (the QA teacher decides from content
    whether the passages answer the question), but the top score is exposed so callers
    can label how well-supported a question is."""

    def __init__(self, passages: dict[str, Passage]):
        meta = json.load(open(META, encoding="utf-8"))
        self.dims = meta["dims"]
        self.ids = meta["ids"]
        raw = open(BIN, "rb").read()
        row = self.dims * 2
        self.vectors = [list(struct.unpack(f"<{self.dims}e", raw[i * row:(i + 1) * row]))
                        for i in range(len(self.ids))]
        self.passages = passages

    def search(self, query: str, k: int = 4, exclude: set[str] | None = None):
        key = os.environ.get("OPENAI_API_KEY")
        q = normalize(embed_batch([query], key)[0])
        exclude = exclude or set()
        scored = []
        for i, v in enumerate(self.vectors):
            pid = self.ids[i]
            if pid in exclude:
                continue
            s = 0.0
            for a, b in zip(q, v):
                s += a * b
            scored.append((pid, s))
        scored.sort(key=lambda t: t[1], reverse=True)
        return [(self.passages[pid], s) for pid, s in scored[:k] if pid in self.passages]


def load(passages: dict[str, Passage] | None = None) -> Index:
    if not available():
        raise SystemExit("qa_prose index not built; run: python qa/index.py")
    return Index(passages if passages is not None else load_passages())


if __name__ == "__main__":
    ps = load_passages()
    if available():
        print(f"index present: {META}")
        idx = load(ps)
        for q in ["is it lawful to kill in self defense", "what is the Eucharist",
                  "how do I reset my wifi router"]:
            hits = idx.search(q, k=3)
            print(f"\nQ: {q}")
            for p, s in hits:
                print(f"  {s:.3f}  [{p.citation}] {p.label[:60]}")
    else:
        build(ps)
