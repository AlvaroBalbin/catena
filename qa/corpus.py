"""
Unified access to the prose corpus for grounded-QA generation.

The dataset builder needs one flat view over the three prose works that carry an
answer - the Summa articles, the Roman Catechism sections, and the Catena Aurea
patristic pericopes - each as a citable passage with clean verbatim text. Bible
verses are excluded here (too short and numerous to be a standalone "answer" passage;
they are reached through the works that quote them).

A passage is the thing a grounded answer cites: an id, a canonical citation, a short
human label, and the full verbatim text. Everything downstream (retrieval, synthesis,
verification) speaks in Passages, so nothing re-parses the raw nodes.

Stdlib only.
"""

from __future__ import annotations

import glob
import json
import os
from dataclasses import dataclass, field

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")

# The prose works, in the order we load them. Each is a directory of jsonl nodes.
PROSE_DIRS = ["summa", "catechism", "catena"]


@dataclass
class Passage:
    id: str
    citation: str
    label: str          # a short human handle: the article/section question, or the verse
    text: str
    work: str
    category: str       # summa | catechism | catena  (the seed category)
    meta: dict = field(default_factory=dict)

    def render(self, marker: str) -> str:
        """How a passage appears to the model: a bracketed marker, its citation and
        label, then the verbatim text. The marker is what the answer cites."""
        head = f"{marker} ({self.citation})"
        if self.label:
            head += f" - {self.label}"
        return f"{head}\n{self.text.strip()}"


def _node_to_passage(n: dict) -> Passage:
    t = n.get("type", "")
    work = n.get("work", "")
    if t == "article":
        cat, label = "summa", n.get("title", "")
    elif t == "catechism":
        cat, label = "catechism", n.get("title", "")
    elif t == "father-comment":
        cat, label = "catena", n.get("lemma", "")
    else:
        cat, label = work or "other", n.get("title", "")
    return Passage(
        id=n["id"],
        citation=n["citation"],
        label=label,
        text=n["text"],
        work=work,
        category=cat,
        meta={"path": n.get("path", []),
              "commented_verse_keys": n.get("commented_verse_keys", [])},
    )


def load_passages() -> dict[str, Passage]:
    """id -> Passage over the three prose works. Reads the same jsonl the demo does."""
    out: dict[str, Passage] = {}
    for sub in PROSE_DIRS:
        for f in sorted(glob.glob(os.path.join(DATA, sub, "*.jsonl"))):
            for line in open(f, encoding="utf-8"):
                line = line.strip()
                if not line:
                    continue
                n = json.loads(line)
                if n.get("type") == "verse":
                    continue
                p = _node_to_passage(n)
                out[p.id] = p
    return out


def by_category(passages: dict[str, Passage]) -> dict[str, list[Passage]]:
    groups: dict[str, list[Passage]] = {}
    for p in passages.values():
        groups.setdefault(p.category, []).append(p)
    for g in groups.values():
        g.sort(key=lambda p: p.id)
    return groups


if __name__ == "__main__":
    ps = load_passages()
    groups = by_category(ps)
    print(f"loaded {len(ps)} prose passages")
    for k, v in sorted(groups.items()):
        sample = v[0]
        print(f"  {k}: {len(v)}  e.g. [{sample.citation}] {sample.label[:60]!r}")
