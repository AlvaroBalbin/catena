"""
The one OpenAI client the QA pipeline talks through.

Two jobs: chat completions (the gpt-4o teacher that writes answers and the verifier
that checks them) and embeddings (reused for the unified retrieval index). Concurrency
is here too, because generating thousands of examples one-at-a-time is the slow part;
`map_concurrent` runs a function over a list with a bounded thread pool and retries.

Needs OPENAI_API_KEY. Uses the official openai SDK (already installed).
"""

from __future__ import annotations

import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from openai import OpenAI

# The task is grounded extraction and citation from passages we supply, not open
# reasoning, so the cheap model does it nearly as well as gpt-4o at ~15x less cost.
# Override via env if a run wants the premium model.
TEACHER_MODEL = os.environ.get("QA_TEACHER_MODEL", "gpt-4o-mini")
VERIFIER_MODEL = os.environ.get("QA_VERIFIER_MODEL", "gpt-4o-mini")

_client: OpenAI | None = None


def client() -> OpenAI:
    global _client
    if _client is None:
        if not os.environ.get("OPENAI_API_KEY"):
            raise SystemExit("OPENAI_API_KEY not set")
        _client = OpenAI()
    return _client


def chat(system: str, user: str, model: str = TEACHER_MODEL,
         temperature: float = 0.2, json_mode: bool = False,
         max_tokens: int = 900) -> str:
    """One chat turn. Retries on transient errors; raises on a hard failure so a bad
    example is dropped rather than silently blank."""
    kw = dict(model=model, temperature=temperature, max_tokens=max_tokens,
              messages=[{"role": "system", "content": system},
                        {"role": "user", "content": user}])
    if json_mode:
        kw["response_format"] = {"type": "json_object"}
    last = None
    for attempt in range(5):
        try:
            r = client().chat.completions.create(**kw)
            return r.choices[0].message.content or ""
        except Exception as e:  # noqa: BLE001 - retry the transient ones
            last = e
            msg = str(e).lower()
            if any(s in msg for s in ("rate", "timeout", "429", "500", "502", "503", "overload")):
                time.sleep(2 ** attempt)
                continue
            raise
    raise RuntimeError(f"chat failed after retries: {last}")


def map_concurrent(fn, items, workers: int = 8, label: str = ""):
    """Run fn over items concurrently, preserving input order. A worker that raises
    yields None for that slot (the caller filters), so one bad item never sinks a run."""
    results: list = [None] * len(items)
    done = 0
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(fn, it): i for i, it in enumerate(items)}
        for fut in as_completed(futs):
            i = futs[fut]
            try:
                results[i] = fut.result()
            except Exception as e:  # noqa: BLE001
                results[i] = None
                print(f"  [{label}] item {i} failed: {str(e)[:120]}")
            done += 1
            if label and (done % 10 == 0 or done == len(items)):
                print(f"  [{label}] {done}/{len(items)}", end="\r")
    if label:
        print()
    return results
