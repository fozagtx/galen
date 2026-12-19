"""Arm B: Mulder-style 4,096-character windows in SQLite FTS5 with a fixed query budget."""
from __future__ import annotations

import re
import sqlite3

from .common import Chunk, chunk_lines, terms

CHUNK_CHARS = 4096


class Fts5Index:
    def __init__(self, texts: dict[int, str]):
        self.chunks = chunk_lines(texts, CHUNK_CHARS)
        self.db = sqlite3.connect(":memory:")
        self.db.execute("CREATE VIRTUAL TABLE c USING fts5(body, seg UNINDEXED, cid UNINDEXED, tokenize='unicode61')")
        self.db.executemany("INSERT INTO c VALUES (?,?,?)", [(ch.text, ch.segment, ch.chunk_id) for ch in self.chunks])
        self.db.commit()

    def search(self, query: str, k: int = 5) -> list[Chunk]:
        ts = terms(query)
        if not ts:
            return []
        match = " OR ".join('"' + re.sub(r'"', "", t) + '"' for t in ts)
        rows = self.db.execute("SELECT cid FROM c WHERE c MATCH ? ORDER BY bm25(c) LIMIT ?", (match, k)).fetchall()
        return [self.chunks[r[0]] for r in rows]

    def retrieve(self, queries: list[str], budget: int = 8, k: int = 5) -> list[Chunk]:
        seen, out = set(), []
        for q in queries[:budget]:
            for ch in self.search(q, k):
                if ch.chunk_id not in seen:
                    seen.add(ch.chunk_id)
                    out.append(ch)
        return out
