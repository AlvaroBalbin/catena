"""
The verifier: the pass that makes this a real asset and not just gpt-4o output.

Every candidate answer is independently re-checked against the SAME sources by a second
gpt-4o call whose only job is to distrust the first. It decides, per example:

  answers  - is EVERY claim entailed by (stated in, or a fair paraphrase of) the cited
             sources? Do the bracket citations actually point to sources that support the
             adjacent claim? Any unsupported claim or wrong citation fails the example.
  refusals - was the refusal CORRECT, i.e. do the sources genuinely not answer the
             question? A lazy refusal of an answerable question fails; a correct refusal
             of an out-of-domain question passes.

The verdict is keep / flag / drop, with the offending claims named. build.py keeps only
"keep", so the published set is filtered for faithfulness - the property raw gpt-4o does
not guarantee.
"""

from __future__ import annotations

import json

from corpus import Passage
from llm import VERIFIER_MODEL, chat
from synthesize import render_sources, is_refusal

SYSTEM = (
    "You are a strict faithfulness auditor for grounded question answering. You are given "
    "a QUESTION, the numbered SOURCES that were available, and a candidate ANSWER. Judge "
    "the ANSWER against ONLY the SOURCES. Be adversarial: assume it is wrong until the "
    "sources prove it right.\n\n"
    "If the ANSWER makes claims: check that every substantive claim is directly supported "
    "by the cited source(s), and that each bracket citation points to a source that "
    "actually supports that claim. A claim that draws on outside knowledge, overstates the "
    "source, or cites the wrong source is UNSUPPORTED.\n\n"
    "If the ANSWER is a refusal ('The provided sources do not contain an answer'): decide "
    "whether that refusal is correct - i.e. the sources genuinely do NOT answer the "
    "question. If the sources DO answer it, the refusal is wrong.\n\n"
    "Return ONLY a JSON object:\n"
    "{\n"
    '  "is_refusal": true|false,\n'
    '  "supported": true|false,        // answers: all claims supported; refusals: refusal is correct\n'
    '  "citations_valid": true|false,  // answers only; true for a correct refusal\n'
    '  "unsupported_claims": ["..."],  // the specific offending claims, empty if none\n'
    '  "verdict": "keep"|"flag"|"drop",\n'
    '  "reason": "one sentence"\n'
    "}\n"
    "verdict rules: keep = fully faithful (a supported+cited answer, OR a correct refusal). "
    "drop = an unsupported claim, an invented/incorrect citation, or a wrong refusal. "
    "flag = borderline (technically supported but thin or loosely cited).")


def verify(question: str, passages: list[Passage], answer: str) -> dict:
    user = (f"QUESTION: {question}\n\nSOURCES:\n{render_sources(passages)}\n\n"
            f"ANSWER:\n{answer}")
    raw = chat(SYSTEM, user, model=VERIFIER_MODEL, temperature=0.0, json_mode=True, max_tokens=600)
    try:
        v = json.loads(raw)
    except json.JSONDecodeError:
        return {"verdict": "drop", "supported": False, "reason": "verifier returned non-JSON",
                "is_refusal": is_refusal(answer), "citations_valid": False,
                "unsupported_claims": []}
    if not isinstance(v, dict):
        v = {}
    if v.get("verdict") == "keep" and not (
        v.get("supported") is True and v.get("citations_valid") is True
        and v.get("unsupported_claims") == []
        and v.get("is_refusal") is is_refusal(answer)
    ):
        v["verdict"] = "drop"
        v["reason"] = "Incomplete or inconsistent keep decision"
    v.setdefault("verdict", "drop")
    v.setdefault("supported", False)
    v.setdefault("citations_valid", False)
    v.setdefault("unsupported_claims", [])
    v.setdefault("is_refusal", is_refusal(answer))
    v.setdefault("reason", "")
    return v
