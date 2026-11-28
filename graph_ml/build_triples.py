"""
Catena graph -> typed triples + honest baselines.

Reads the citation-graph JSON files and emits (head, relation, tail) triples
with node-type prefixes. Then splits edges and reports how far a pure
popularity ranking gets, so we know the headroom a learned KGE must beat.

Pure stdlib + numpy. No training here.
"""
import json, os, re, random
from collections import defaultdict, Counter
import numpy as np

GRAPH = os.path.join(os.path.dirname(__file__), "..", "data", "graph")
OUT = os.path.dirname(__file__)
random.seed(7)


def load(name):
    with open(os.path.join(GRAPH, name), encoding="utf-8") as f:
        return json.load(f)


# ---- scripture reference -> canonical verse node -------------------------
def norm_scripture(ref):
    """'1 Chronicles 29:14' -> 'scr:1-chronicles/29/14'. Best-effort."""
    ref = ref.strip()
    m = re.match(r"^(.*?)\s+(\d+)(?::(\d+))?", ref)
    if not m:
        return None
    book = re.sub(r"\s+", "-", m.group(1).strip().lower())
    ch = m.group(2)
    vs = m.group(3)
    key = f"{book}/{ch}" + (f"/{vs}" if vs else "")
    return "scr:" + key


def norm_verse_key(k):
    """fathers_index key 'john/1/1' -> 'scr:john/1/1'."""
    return "scr:" + k.strip().lower()


# ---- build triples -------------------------------------------------------
triples = []  # (h, r, t)


def add(h, r, t):
    if h and t and h != t:
        triples.append((h, r, t))


# article -> scripture
for art, refs in load("article_refs.json").items():
    for ref in refs:
        add("art:" + art, "cites_scripture", norm_scripture(ref))

# article -> article
for art, targets in load("internal_refs.json").items():
    for tg in targets:
        add("art:" + art, "cites_article", "art:" + tg["id"])

# pericope -> scripture (the golden-chain cross references)
for per, refs in load("catena_scripture_edges.json").items():
    for ref in refs:
        add("per:" + per, "pericope_cites_scripture", norm_scripture(ref))

# pericope -> verse it comments on (fathers_index: verse -> [pericope])
for vkey, pers in load("fathers_index.json").items():
    for p in pers:
        add("per:" + p["id"], "comments_on", norm_verse_key(vkey))

# ---- stats ---------------------------------------------------------------
triples = list(dict.fromkeys(triples))  # dedup, keep order
nodes = set()
by_rel = Counter()
ntype = Counter()
for h, r, t in triples:
    nodes.add(h); nodes.add(t); by_rel[r] += 1
for n in nodes:
    ntype[n.split(":", 1)[0]] += 1

print(f"nodes: {len(nodes)}   edges: {len(triples)}")
print("node types:", dict(ntype))
print("relations:")
for r, c in by_rel.most_common():
    print(f"  {r:26s} {c}")

with open(os.path.join(OUT, "triples.tsv"), "w", encoding="utf-8") as f:
    for h, r, t in triples:
        f.write(f"{h}\t{r}\t{t}\n")
print(f"\nwrote triples.tsv")

# ---- train / test split (per relation, 90/10) ----------------------------
by_rel_triples = defaultdict(list)
for tr in triples:
    by_rel_triples[tr[1]].append(tr)

train, test = [], []
for r, trs in by_rel_triples.items():
    random.shuffle(trs)
    k = max(1, int(0.1 * len(trs)))
    test.extend(trs[:k]); train.extend(trs[k:])
print(f"\nsplit: train {len(train)}   test {len(test)}")

# ---- popularity + random baselines (filtered tail ranking) ---------------
# candidate tails per relation = all tails ever seen with that relation
rel_tail_counts = defaultdict(Counter)
for h, r, t in train:
    rel_tail_counts[r][t] += 1
# known-true tails per (h,r) across ALL data, for filtered ranking
true_tails = defaultdict(set)
for h, r, t in triples:
    true_tails[(h, r)].add(t)


def eval_ranking(scorer_name):
    rr, hits10 = [], []
    for h, r, t in test:
        cands = rel_tail_counts[r]
        if t not in cands:      # unseen tail: model/baseline can't rank it
            rr.append(0.0); hits10.append(0.0); continue
        if scorer_name == "pop":
            scored = [(c, cnt) for c, cnt in cands.items()]
            scored.sort(key=lambda x: -x[1])
        else:  # random
            scored = list(cands.items()); random.shuffle(scored)
        # filtered: drop other true tails for this (h,r)
        others = true_tails[(h, r)] - {t}
        rank = 1
        for c, _ in scored:
            if c == t:
                break
            if c in others:
                continue
            rank += 1
        rr.append(1.0 / rank)
        hits10.append(1.0 if rank <= 10 else 0.0)
    return np.mean(rr), np.mean(hits10)


print("\n--- baselines (filtered tail ranking on test) ---")
for name in ("random", "pop"):
    mrr, h10 = eval_ranking(name)
    print(f"  {name:8s}  MRR {mrr:.3f}   Hits@10 {h10:.3f}")
print("\n(a learned KGE has to beat 'pop' to prove the graph carries real signal)")
