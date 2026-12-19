"""Context manifest and gate G4 (context integrity)."""
from __future__ import annotations

import os

from ..util import estimate_tokens, sha256_text
from .budget import PACK_CEILING, PREFIX_SEGMENTS, PRICE_INPUT


def build_manifest(segments: list[dict], reductions: list[dict], ceiling: int, truncated: list[dict] | None = None) -> dict:
    segs = [{"n": s["n"], "name": s["name"], "tokens": s["tokens"], "chars": len(s["text"]), "sha256": sha256_text(s["text"]),
             "items": s.get("items", 0)} for s in segments]
    total = sum(s["tokens"] for s in segs)
    prefix = "".join(s["text"] for s in segments if s["n"] in PREFIX_SEGMENTS)
    return {"token_count_basis": "estimated (chars/4); replaced by API usage after a live call",
            "segments": segs, "total_tokens": total, "ceiling_tokens": ceiling,
            "lossless": not reductions and not truncated, "reductions": reductions, "truncated": truncated or [],
            "prefix_tokens": estimate_tokens(prefix), "prefix_sha256": sha256_text(prefix),
            "est_uncached_input_cost_usd": round(total * PRICE_INPUT, 6)}


def verify_manifest(manifest: dict, pack_dir: str) -> dict:
    """G4: totals match segments, segment hashes match the stored pack files, size within ceiling."""
    problems = []
    tot = 0
    for s in manifest["segments"]:
        p = os.path.join(pack_dir, f"seg{s['n']}.txt")
        if not os.path.exists(p):
            problems.append(f"segment {s['n']} file missing")
            continue
        text = open(p, encoding="utf-8").read()
        if sha256_text(text) != s["sha256"]:
            problems.append(f"segment {s['n']} hash mismatch")
        if estimate_tokens(text) != s["tokens"]:
            problems.append(f"segment {s['n']} token count mismatch")
        tot += s["tokens"]
    if tot != manifest["total_tokens"]:
        problems.append(f"total {manifest['total_tokens']} != sum of segments {tot}")
    if manifest["total_tokens"] > manifest["ceiling_tokens"]:
        problems.append("pack exceeds ceiling")
    if manifest["ceiling_tokens"] > PACK_CEILING:
        problems.append("ceiling exceeds window minus output reserve")
    if manifest["lossless"] and (manifest["reductions"] or manifest["truncated"]):
        problems.append("manifest claims lossless but lists reductions")
    return {"passed": not problems, "problems": problems}
