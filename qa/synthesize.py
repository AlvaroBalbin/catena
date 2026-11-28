"""
The teacher: write a grounded, cited answer from the retrieved passages - or refuse.

This is the target-generation step. gpt-4o sees ONLY the numbered passages (never its
own memory is trusted) and is told to answer strictly from them, cite each claim by its
bracket marker, and refuse with a fixed sentence when the passages do not contain the
answer. The grounding is enforced structurally: the model literally is not given
anything but the retrieved text.

The output here is a candidate. It is not trusted until verify.py confirms every claim
is supported and every refusal is genuine.
"""

from __future__ import annotations

from corpus import Passage
from llm import chat

REFUSAL = "The provided sources do not contain an answer to this question."

SYSTEM = (
    "You are a careful assistant grounded in the Catholic theological tradition. You are "
    "given a QUESTION and a numbered list of SOURCES (verbatim passages from the Summa "
    "Theologica, the Roman Catechism, and the Church Fathers). Follow these rules exactly:\n"
    "1. Answer ONLY from the SOURCES. Never use any knowledge that is not in them.\n"
    "2. After every claim, cite the source it comes from by its bracket marker, e.g. [1] "
    "or [2][3]. Every substantive sentence must carry a citation.\n"
    "3. If the SOURCES do not contain enough to answer the question, reply with EXACTLY "
    f"this sentence and nothing else: \"{REFUSAL}\"\n"
    "4. Do not add citations to a refusal. Do not hedge with outside facts. Be concise "
    "and faithful; quote or closely paraphrase the sources.")


def render_sources(passages: list[Passage]) -> str:
    if not passages:
        return "(no sources retrieved)"
    return "\n\n".join(p.render(f"[{i+1}]") for i, p in enumerate(passages))


def compose(question: str, passages: list[Passage]) -> str:
    user = f"QUESTION: {question}\n\nSOURCES:\n{render_sources(passages)}"
    ans = chat(SYSTEM, user, temperature=0.2, max_tokens=800).strip()
    return ans


def is_refusal(answer: str) -> bool:
    a = answer.strip().lower().rstrip(".")
    return a.startswith("the provided sources do not contain")
