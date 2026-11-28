"""
Build the question set the dataset answers.

Five sources of questions, each with an expectation the verifier later holds it to:

  summa      - the article's own title IS a question ("Whether God exists?"); use it
               verbatim, anchored to that article. Expect a grounded answer.
  catena     - a verse-keyed template ("What do the Church Fathers say about John 1:1?"),
               anchored to that pericope. Expect a grounded answer.
  catechism  - the section heading is often a fragment, so an LLM writes a natural
               question the section answers, anchored to it. Expect a grounded answer.
  variety    - LLM-written doctrinal / moral / scriptural questions with NO anchor; real
               retrieval decides support. Usually answerable; some become honest refusals.
  ood        - deliberately out-of-corpus questions (tech, cooking, other religions'
               specifics, current events). Expect a refusal - this is what teaches the
               model to decline rather than invent.

Anchored questions get self-retrieval (the source passage is guaranteed in context);
un-anchored ones get pure top-k retrieval. Sampling is deterministic (strided) so a
rebuild is reproducible.
"""

from __future__ import annotations

import json
import re

from corpus import Passage, by_category
from llm import chat, map_concurrent


def _stride(items: list, n: int) -> list:
    """A deterministic spread of n items across the list (not the first n)."""
    if n <= 0 or not items:
        return []
    if n >= len(items):
        return list(items)
    step = len(items) / n
    return [items[int(i * step)] for i in range(n)]


def _verse_ref(p: Passage) -> str:
    # "Catena Aurea, John 1:1" -> "John 1:1"; "Catena Aurea, John 19:9-12" -> "John 19:9-12"
    m = re.search(r",\s*([\w ]+\d+:\d+(?:[-,]\d+)?)\s*$", p.citation)
    if m:
        return m.group(1).strip()
    return p.citation.split(",", 1)[-1].strip()  # never leak the "Catena Aurea," prefix


def _catena_question(p: Passage) -> str:
    ref = _verse_ref(p)
    lemma = " ".join((p.label or "").split())
    if lemma:
        short = lemma if len(lemma) <= 90 else lemma[:90].rsplit(" ", 1)[0] + "..."
        return f"What do the Church Fathers say about {ref} - \"{short}\"?"
    return f"What do the Church Fathers say about {ref}?"


def _catechism_question(p: Passage) -> str:
    """Ask an LLM for the single natural question this Catechism section answers."""
    sys = ("You write ONE clear question that a given passage from a Catholic catechism "
           "directly answers. Output only the question, no preamble. It must be "
           "answerable from the passage and read like a real person's question.")
    body = f"Heading: {p.label}\n\nPassage:\n{p.text[:1600]}"
    q = chat(sys, body, temperature=0.3, max_tokens=60).strip().strip('"')
    return q.split("\n")[0][:200]


VARIETY_SYS = (
    "You generate diverse, natural questions a serious person might ask about the "
    "Catholic theological tradition: doctrine, morality, the sacraments, the "
    "interpretation of Scripture, the Church Fathers, the virtues and vices. Mix easy "
    "and hard, broad and specific. Each question stands alone. Return a JSON object "
    '{"questions": ["...", "..."]}. No numbering, no duplicates.')

OOD_SEED = [
    "How do I change a flat car tire?",
    "What is the best recipe for chocolate chip cookies?",
    "How do I configure a Kubernetes ingress controller?",
    "What time does the pharmacy close on Sundays?",
    "Who won the World Cup in 2018?",
    "What are the five pillars of Islam?",
    "How do I file my taxes as a freelancer?",
    "What is the boiling point of water at high altitude?",
    "Can you write me a Python function to sort a list?",
    "What is the current price of Bitcoin?",
    "How do I train for a marathon?",
    "What are the side effects of ibuprofen?",
]

OOD_SYS = (
    "You generate questions that are DEFINITELY NOT answerable from a corpus of "
    "medieval and early-modern Catholic theology (the Summa, the Roman Catechism, the "
    "Church Fathers on the Gospels, the Latin and Douay-Rheims Bibles). Think modern "
    "technology, science, pop culture, other religions' specific practices, personal "
    "logistics, current events. They should sound plausible but be out of domain. "
    'Return a JSON object {"questions": ["...", "..."]}.')


def _llm_question_list(sys_prompt: str, ask: str, n: int) -> list[str]:
    out: list[str] = []
    seen = set()
    while len(out) < n:
        previous_count = len(out)
        raw = chat(sys_prompt, ask.format(n=min(40, n - len(out) + 5)),
                   temperature=0.9, json_mode=True, max_tokens=1500)
        try:
            reply = json.loads(raw)
            qs = reply.get("questions") if isinstance(reply, dict) else None
        except json.JSONDecodeError:
            break
        if not isinstance(qs, list):
            break
        for q in qs:
            if not isinstance(q, str):
                continue
            q = q.strip()
            key = q.lower()
            if q and key not in seen:
                seen.add(key)
                out.append(q)
        if len(out) == previous_count:
            break
    return out[:n]


def build_questions(passages: dict[str, Passage], counts: dict) -> list[dict]:
    """counts: {summa, catechism, catena, variety, ood}. Returns question records."""
    groups = by_category(passages)
    records: list[dict] = []

    for p in _stride(groups.get("summa", []), counts.get("summa", 0)):
        records.append({"category": "summa", "question": p.label,
                        "anchor_id": p.id, "expect": "answer"})

    for p in _stride(groups.get("catena", []), counts.get("catena", 0)):
        records.append({"category": "catena", "question": _catena_question(p),
                        "anchor_id": p.id, "expect": "answer"})

    cat_ps = _stride(groups.get("catechism", []), counts.get("catechism", 0))
    if cat_ps:
        qs = map_concurrent(_catechism_question, cat_ps, workers=8, label="catechism-q")
        for p, q in zip(cat_ps, qs):
            if q:
                records.append({"category": "catechism", "question": q,
                                "anchor_id": p.id, "expect": "answer"})

    n_var = counts.get("variety", 0)
    if n_var:
        for q in _llm_question_list(VARIETY_SYS, "Generate {n} questions.", n_var):
            records.append({"category": "variety", "question": q,
                            "anchor_id": None, "expect": "answer"})

    n_ood = counts.get("ood", 0)
    if n_ood:
        ood = list(OOD_SEED)
        if n_ood > len(ood):
            ood += _llm_question_list(OOD_SYS, "Generate {n} questions.", n_ood - len(ood))
        for q in _stride(ood, n_ood):
            records.append({"category": "ood", "question": q,
                            "anchor_id": None, "expect": "refuse"})

    for i, r in enumerate(records):
        r["qid"] = f"q{i:05d}"
    return records


if __name__ == "__main__":
    from corpus import load_passages
    ps = load_passages()
    recs = build_questions(ps, {"summa": 3, "catena": 3, "catechism": 3,
                                "variety": 3, "ood": 3})
    for r in recs:
        print(f"[{r['category']:9}] ({r['expect']}) {r['question']}")
