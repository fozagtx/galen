"""Arm C: 512-token chunks, dense retrieval, top-k tuned on a dev split.

No embedding API is available (and none may be faked), so the 'embedding' is a LOCAL feature-hashing TF-IDF vector
(numpy, 4096 dims, cosine similarity). It is a real retriever but NOT a neural embedding model; results say so.
"""
from __future__ import annotations

import math
from collections import Counter

import numpy as np

from .common import Chunk, chunk_lines, terms

CHUNK_CHARS = 512 * 4   # 512 tokens at ~4 chars/token (estimated)
DIM = 4096


def _vec(tokens: list[str], idf: dict[str, float] | None = None) -> np.ndarray:
    v = np.zeros(DIM, dtype=np.float32)
    for t, c in Counter(tokens).items():
        h = hash_term(t)
        v[h % DIM] += (1 + math.log(c)) * (idf.get(t, 1.0) if idf else 1.0)
    n = np.linalg.norm(v)
    return v / n if n else v


def hash_term(t: str) -> int:
    import zlib
    return zlib.crc32(t.encode())


class EmbedIndex:
    def __init__(self, texts: dict[int, str]):
        self.chunks = chunk_lines(texts, CHUNK_CHARS)
        toks = [terms(c.text) for c in self.chunks]
        df = Counter(t for ts in toks for t in set(ts))
        n = len(self.chunks)
        self.idf = {t: math.log((1 + n) / (1 + d)) + 1 for t, d in df.items()}
        self.mat = np.stack([_vec(ts, self.idf) for ts in toks]) if toks else np.zeros((0, DIM), dtype=np.float32)

    def search(self, query: str, k: int) -> list[Chunk]:
        q = _vec(terms(query), self.idf)
        if not len(self.chunks):
            return []
        sims = self.mat @ q
        return [self.chunks[i] for i in np.argsort(-sims)[:k]]

    def retrieve(self, queries: list[str], k: int) -> list[Chunk]:
        seen, out = set(), []
        for q in queries:
            for ch in self.search(q, k):
                if ch.chunk_id not in seen:
                    seen.add(ch.chunk_id)
                    out.append(ch)
        return out


def tune_topk(index: EmbedIndex, dev_queries: list[list[str]], dev_needles: list[list[str]], grid=(2, 4, 6, 8, 12)) -> dict:
    """Choose k on a DEV split by evidence recall (fraction of needle strings present in retrieved chunks), tie -> smaller k."""
    best, rows = None, []
    for k in grid:
        rec = []
        for qs, needles in zip(dev_queries, dev_needles):
            text = "\n".join(c.text for c in index.retrieve(qs, k))
            rec.append(sum(1 for n in needles if n in text) / max(len(needles), 1))
        r = float(np.mean(rec)) if rec else 0.0
        rows.append({"k": k, "dev_recall": r})
        if best is None or r > best["dev_recall"] + 1e-9:
            best = {"k": k, "dev_recall": r}
    return {"best": best, "grid": rows}
