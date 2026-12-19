"""Shared by baseline arms B-D: they see exactly the same rendered evidence (same ref IDs, computed facts, output schema) as arm A;
only the context strategy differs. Chunks are line-aligned so that ref IDs are never cut in half (generous to the baselines)."""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..context import packer
from ..evidence.store import EvidenceStore
from ..util import estimate_tokens

CORPUS_SEGMENTS = (2, 3, 4, 5, 7, 8)  # facts (6) and detection go to every arm directly


@dataclass
class Chunk:
    chunk_id: int
    segment: int
    first_line: int
    text: str

    def render(self) -> str:
        return f"[chunk {self.chunk_id} segment {self.segment} line {self.first_line}]\n{self.text}"


def corpus(store: EvidenceStore, base: str, cand: str, scope: dict, detection: dict) -> tuple[dict[int, str], str]:
    """Full unreduced rendering of the evidence; returns ({segment: text}, facts_text)."""
    segs, _ = packer.render(store, base, cand, scope, detection, packer.PackParams())
    by = {s["n"]: s["text"] for s in segs}
    return {n: by[n] for n in CORPUS_SEGMENTS}, by[6]


def chunk_lines(texts: dict[int, str], max_chars: int) -> list[Chunk]:
    out: list[Chunk] = []
    for seg, text in sorted(texts.items()):
        buf, size, first = [], 0, 1
        for i, line in enumerate(text.split("\n"), start=1):
            if buf and size + len(line) + 1 > max_chars:
                out.append(Chunk(len(out), seg, first, "\n".join(buf)))
                buf, size, first = [], 0, i
            buf.append(line)
            size += len(line) + 1
        if buf:
            out.append(Chunk(len(out), seg, first, "\n".join(buf)))
    return out


_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")


def terms(q: str) -> list[str]:
    return list(dict.fromkeys(w.lower() for w in _WORD.findall(q)))


def context_tokens(chunks: list[Chunk]) -> int:
    return sum(estimate_tokens(c.render()) for c in chunks)
