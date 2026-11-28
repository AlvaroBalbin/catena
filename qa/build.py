"""
Build the grounded cite-or-refuse QA dataset end to end.

Pipeline per question: retrieve the cited passages -> the gpt-4o teacher writes a
grounded answer or a refusal (synthesize.py) -> a second gpt-4o pass audits it against
the same passages (verify.py). Only faithful examples ("keep") are published; flagged
and dropped ones are written alongside for transparency, never into the training splits.

Each kept example is emitted in instruction format: a stable cite-or-refuse system
prompt, a user turn (question + numbered sources), and the target answer - plus the raw
sources, the verification verdict, and provenance.

Usage:
  OPENAI_API_KEY=... python qa/build.py --pilot
  OPENAI_API_KEY=... python qa/build.py --summa 800 --catechism 500 --catena 400 \
                                        --variety 500 --ood 300 --out qa/out
"""

from __future__ import annotations

import argparse
import json
import os

from corpus import load_passages, Passage
import index as qa_index
from questions import build_questions
from synthesize import SYSTEM, compose, render_sources, is_refusal
from verify import verify
from llm import TEACHER_MODEL, VERIFIER_MODEL, map_concurrent

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_OUT = os.path.join(HERE, "out")

PILOT = {"summa": 10, "catechism": 8, "catena": 8, "variety": 8, "ood": 8}


def retrieve(rec: dict, idx: qa_index.Index, k: int) -> list[Passage]:
    if rec["anchor_id"]:
        anchor = idx.passages[rec["anchor_id"]]
        neigh = idx.search(rec["question"], k=k, exclude={anchor.id})[:k - 1]
        return [anchor] + [p for p, _ in neigh]
    return [p for p, _ in idx.search(rec["question"], k=k)]


def _max_score(rec: dict, idx: qa_index.Index) -> float:
    hits = idx.search(rec["question"], k=1)
    return round(hits[0][1], 4) if hits else 0.0


def make_example(rec: dict, idx: qa_index.Index, k: int) -> dict | None:
    passages = retrieve(rec, idx, k)
    answer = compose(rec["question"], passages)
    v = verify(rec["question"], passages, answer)
    refusal = is_refusal(answer)
    sources = [{"marker": f"[{i+1}]", "id": p.id, "citation": p.citation,
                "label": p.label, "work": p.work, "text": p.text}
               for i, p in enumerate(passages)]
    user_turn = f"QUESTION: {rec['question']}\n\nSOURCES:\n{render_sources(passages)}"
    return {
        "id": rec["qid"],
        "category": rec["category"],
        "expected": rec["expect"],
        "is_refusal": refusal,
        "question": rec["question"],
        "sources": sources,
        "answer": answer,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": user_turn},
            {"role": "assistant", "content": answer},
        ],
        "verification": v,
        "meta": {
            "anchor_id": rec["anchor_id"],
            "max_retrieval_score": _max_score(rec, idx) if not rec["anchor_id"] else None,
            "n_sources": len(passages),
            "teacher": TEACHER_MODEL,
            "verifier": VERIFIER_MODEL,
        },
    }


def summarize(examples: list[dict]) -> None:
    from collections import Counter
    total = len(examples)
    if not total:
        print("No examples generated.")
        return
    kept = [e for e in examples if e["verification"]["verdict"] == "keep"]
    print(f"\n=== {total} generated, {len(kept)} kept ({len(kept)/total:.0%}) ===")
    for cat in ["summa", "catechism", "catena", "variety", "ood"]:
        ce = [e for e in examples if e["category"] == cat]
        if not ce:
            continue
        ck = [e for e in ce if e["verification"]["verdict"] == "keep"]
        ref = sum(1 for e in ce if e["is_refusal"])
        print(f"  {cat:9} {len(ce):4} gen | {len(ck):4} keep ({len(ck)/len(ce):3.0%}) "
              f"| {ref} refusals")
    vc = Counter(e["verification"]["verdict"] for e in examples)
    print("  verdicts:", dict(vc))
    # refusal calibration: OOD should refuse; answerable should not
    ood = [e for e in examples if e["category"] == "ood"]
    ood_ref = sum(1 for e in ood if e["is_refusal"])
    ans = [e for e in examples if e["expected"] == "answer"]
    ans_ref = sum(1 for e in ans if e["is_refusal"])
    if ood:
        print(f"  OOD refused: {ood_ref}/{len(ood)} | answerable that refused: {ans_ref}/{len(ans)}")


def write_splits(kept: list[dict], out: str, test_every: int = 6) -> None:
    """Stratified deterministic split: every Nth kept example (within its category) goes
    to the held-out test set - the fidelity benchmark. The rest is train."""
    train, test = [], []
    per_cat: dict[str, int] = {}
    for e in kept:
        c = e["category"]
        i = per_cat.get(c, 0)
        per_cat[c] = i + 1
        (test if i % test_every == test_every - 1 else train).append(e)
    for name, rows in [("train", train), ("test", test)]:
        path = os.path.join(out, f"{name}.jsonl")
        with open(path, "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        print(f"  wrote {path} ({len(rows)})")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pilot", action="store_true")
    for c in ["summa", "catechism", "catena", "variety", "ood"]:
        ap.add_argument(f"--{c}", type=int, default=None)
    ap.add_argument("--k", type=int, default=4, help="passages retrieved per question")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--out", default=DEFAULT_OUT)
    args = ap.parse_args()

    counts = dict(PILOT) if args.pilot else {c: 0 for c in PILOT}
    for c in PILOT:
        if getattr(args, c) is not None:
            counts[c] = getattr(args, c)
    if sum(counts.values()) == 0:
        raise SystemExit("nothing to build; pass --pilot or per-category counts")

    os.makedirs(args.out, exist_ok=True)
    passages = load_passages()
    idx = qa_index.load(passages)
    print(f"counts: {counts}")

    recs = build_questions(passages, counts)
    print(f"built {len(recs)} questions; generating + verifying...")

    examples = map_concurrent(lambda r: make_example(r, idx, args.k), recs,
                              workers=args.workers, label="build")
    examples = [e for e in examples if e]

    raw_path = os.path.join(args.out, "all_generated.jsonl")
    with open(raw_path, "w", encoding="utf-8") as f:
        for e in examples:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")

    summarize(examples)
    kept = [e for e in examples if e["verification"]["verdict"] == "keep"]
    write_splits(kept, args.out)
    print(f"\nraw (all verdicts): {raw_path}")


if __name__ == "__main__":
    main()
