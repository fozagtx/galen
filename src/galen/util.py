"""Small shared helpers: hashing, canonical JSON, token estimation (one function, always labelled estimated)."""
from __future__ import annotations

import hashlib
import json
import math
import re

TOKEN_LABEL = "estimated"  # chars/4 heuristic; replaced by API usage when a live call reports it
WINDOW_TOKENS = 4_194_304


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_text(s: str) -> str:
    return sha256_bytes(s.encode("utf-8"))


def canonical_json(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def estimate_tokens(text: str) -> int:
    """The single token-count function. ~4 chars per token. Result is an ESTIMATE."""
    return math.ceil(len(text) / 4)


_WS = re.compile(r"\s+")


def normalize(s: str) -> str:
    return _WS.sub(" ", s).strip()
