"""
Compact ComplEx knowledge-graph embedding for the Catena citation graph.

Hand-rolled in torch (CPU-fine on this graph). Trains on the 90% split,
reports FILTERED tail-ranking MRR / Hits@1 / Hits@10 over ALL entities,
alongside a fair popularity baseline scored the same way.

The question this answers: does the graph carry learnable structure well
beyond node popularity? If yes -> the full graph-ML build is worth it.
"""
import os, random
from collections import defaultdict, Counter
import numpy as np
import torch

torch.manual_seed(7); random.seed(7); np.random.seed(7)
HERE = os.path.dirname(__file__)
DEV = "cuda" if torch.cuda.is_available() else "cpu"
D = 128            # embedding dim (real+imag each)
EPOCHS = 150
BATCH = 1024
NNEG = 10
LR = 0.01
REG = 1e-6

# ---- load + identical split ---------------------------------------------
triples = []
with open(os.path.join(HERE, "triples.tsv"), encoding="utf-8") as f:
    for line in f:
        h, r, t = line.rstrip("\n").split("\t")
        triples.append((h, r, t))

by_rel = defaultdict(list)
for tr in triples:
    by_rel[tr[1]].append(tr)
train, test = [], []
for r, trs in by_rel.items():
    random.shuffle(trs)
    k = max(1, int(0.1 * len(trs)))
    test.extend(trs[:k]); train.extend(trs[k:])

ents = sorted({h for h, _, _ in triples} | {t for _, _, t in triples})
rels = sorted({r for _, r, _ in triples})
ei = {e: i for i, e in enumerate(ents)}
ri = {r: i for i, r in enumerate(rels)}
nE, nR = len(ents), len(rels)

tr = torch.tensor([[ei[h], ri[r], ei[t]] for h, r, t in train], device=DEV)
te = torch.tensor([[ei[h], ri[r], ei[t]] for h, r, t in test], device=DEV)

# filtered: all true tails per (h,r)
true_tails = defaultdict(set)
for h, r, t in triples:
    true_tails[(ei[h], ri[r])].add(ei[t])

print(f"entities {nE}  relations {nR}  train {len(train)}  test {len(test)}  dev {DEV}")

# ---- ComplEx model -------------------------------------------------------
class ComplEx(torch.nn.Module):
    def __init__(self, nE, nR, d):
        super().__init__()
        self.er = torch.nn.Embedding(nE, d); self.ei = torch.nn.Embedding(nE, d)
        self.rr = torch.nn.Embedding(nR, d); self.ric = torch.nn.Embedding(nR, d)
        for emb in (self.er, self.ei, self.rr, self.ric):
            torch.nn.init.xavier_uniform_(emb.weight)

    def score(self, h, r, t):
        hr, hi = self.er(h), self.ei(h)
        rr, ri = self.rr(r), self.ric(r)
        tr, ti = self.er(t), self.ei(t)
        return (hr*rr*tr + hi*rr*ti + hr*ri*ti - hi*ri*tr).sum(-1)

    def tail_scores(self, h, r):  # score h,r against every entity as tail
        hr, hi = self.er(h), self.ei(h)
        rr, ri = self.rr(r), self.ric(r)
        ar, ai = self.er.weight, self.ei.weight
        a = (hr*rr) @ ar.T + (hi*rr) @ ai.T
        b = (hr*ri) @ ai.T - (hi*ri) @ ar.T
        return a + b

m = ComplEx(nE, nR, D).to(DEV)
opt = torch.optim.Adam(m.parameters(), lr=LR)

# ---- train (1-N scoring: full softmax over all entities as tail) ---------
for ep in range(EPOCHS):
    perm = torch.randperm(len(tr), device=DEV)
    tot = 0.0
    for i in range(0, len(tr), BATCH):
        b = tr[perm[i:i+BATCH]]
        h, r, t = b[:, 0], b[:, 1], b[:, 2]
        logits = m.tail_scores(h, r)            # [B, nE] against every entity
        loss = torch.nn.functional.cross_entropy(logits, t)
        reg = REG * sum((p**2).sum() for p in m.parameters())
        opt.zero_grad(); (loss+reg).backward(); opt.step()
        tot += loss.item()*len(b)
    if ep % 25 == 0 or ep == EPOCHS-1:
        print(f"  epoch {ep:3d}  loss {tot/len(tr):.4f}")

# cold tails = never seen as a tail in train (unrankable by any embedding)
train_tail_set = set(int(x) for x in tr[:, 2].tolist())
irev = {i: e for e, i in ri.items()}

# ---- filtered evaluation (overall, warm-only, and per relation) ----------
@torch.no_grad()
def evaluate():
    per_rel = defaultdict(lambda: [[], []])   # rel -> [warm_rr, warm_h10]
    rr, h10, warm_rr, warm_h10 = [], [], [], []
    for row in te:
        h, r, t = int(row[0]), int(row[1]), int(row[2])
        s = m.tail_scores(torch.tensor([h], device=DEV),
                          torch.tensor([r], device=DEV))[0]
        others = true_tails[(h, r)] - {t}
        if others:
            s[list(others)] = -1e9
        rank = int((s > s[t]).sum().item()) + 1
        rr.append(1.0/rank); h10.append(rank <= 10)
        if t in train_tail_set:               # warm only
            warm_rr.append(1.0/rank); warm_h10.append(rank <= 10)
            per_rel[irev[r]][0].append(1.0/rank)
            per_rel[irev[r]][1].append(rank <= 10)
    return (np.mean(rr), np.mean(h10),
            np.mean(warm_rr), np.mean(warm_h10), per_rel)

# fair popularity baseline: rank true tail among ALL entities by global freq
tail_freq = Counter(int(x) for x in tr[:, 2].tolist())
freq_vec = np.array([tail_freq.get(i, 0) for i in range(nE)], dtype=float)
def pop_eval():
    rr, h10 = [], []
    for row in te:
        h, r, t = int(row[0]), int(row[1]), int(row[2])
        s = freq_vec.copy()
        others = true_tails[(h, r)] - {t}
        if others: s[list(others)] = -1
        rank = int((s > s[t]).sum()) + 1
        rr.append(1.0/rank); h10.append(rank <= 10)
    return np.mean(rr), np.mean(h10)

pm, ph = pop_eval()
mrr, hit10, wmrr, wh10, per_rel = evaluate()
print("\n--- filtered tail ranking over ALL entities ---")
print(f"  popularity          MRR {pm:.3f}   Hits@10 {ph:.3f}")
print(f"  ComplEx  (all test) MRR {mrr:.3f}   Hits@10 {hit10:.3f}")
print(f"  ComplEx  (warm only)MRR {wmrr:.3f}   Hits@10 {wh10:.3f}   <- excludes cold tails")
print("\n  per-relation (warm only):")
for r, (rrs, h10s) in per_rel.items():
    if rrs:
        print(f"    {r:26s} n={len(rrs):4d}  MRR {np.mean(rrs):.3f}  Hits@10 {np.mean(h10s):.3f}")
