"""Segment budget table (targets, in tokens) and the pack ceiling."""
from __future__ import annotations

from ..util import WINDOW_TOKENS

SEGMENTS = [
    (1, "System instructions", 12_000),         # shared with segment 9
    (2, "Repository snapshot at candidate", 1_200_000),
    (3, "Candidate diff and recent git log -p", 300_000),
    (4, "Runtime, infra and DB config", 100_000),
    (5, "OpenAPI spec and route table", 50_000),
    (6, "Computed Facts", 20_000),
    (7, "Baseline telemetry, full raw", 1_100_000),
    (8, "Candidate telemetry, full raw", 1_318_000),
    (9, "Task and output schema", 0),            # part of the 12,000 above
]
OUTPUT_RESERVE = 94_304                         # output reserve and safety margin
PACK_CEILING = WINDOW_TOKENS - OUTPUT_RESERVE   # 4,100,000 tokens of input content
PREFIX_SEGMENTS = (1, 2, 3, 4, 5)               # identical across diagnosis, challenge and patch calls -> cacheable

PRICE_INPUT = 0.10 / 1_000_000
PRICE_OUTPUT = 0.50 / 1_000_000
PRICE_CACHED = 0.01 / 1_000_000


def cost(prompt_tokens: int, cached_tokens: int, completion_tokens: int) -> float:
    uncached = max(prompt_tokens - cached_tokens, 0)
    return uncached * PRICE_INPUT + cached_tokens * PRICE_CACHED + completion_tokens * PRICE_OUTPUT
