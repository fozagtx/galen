"""evidence_refs verifier. Pure code; Savant is never asked to verify a citation.

Per ref (in order): REF_NOT_FOUND, HASH_MISMATCH, KIND_MISMATCH, QUOTE_MISMATCH / FACT_MISMATCH, LOCATION_INVALID, OUT_OF_WINDOW.
Per finding: any failure rejects the whole finding (status rejected_unverified) and the reasons are returned for the retry.
Gate G5: an accepted finding needs >= 2 verified refs from >= 2 artifact classes (kinds).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..evidence.ids import TELEMETRY_KINDS, parse_ref
from ..evidence.store import EvidenceStore
from ..util import normalize

CODES = ["REF_NOT_FOUND", "HASH_MISMATCH", "KIND_MISMATCH", "QUOTE_MISMATCH", "LOCATION_INVALID", "OUT_OF_WINDOW", "FACT_MISMATCH"]
WINDOW_SLACK_S = 5.0
_LINENO = re.compile(r"^\s*\d+\| ?", re.M)


@dataclass
class RefError:
    code: str
    ref_id: str
    message: str

    def as_dict(self):
        return {"code": self.code, "ref_id": self.ref_id, "message": self.message}


def check_ref(store: EvidenceStore, ref: dict) -> list[RefError]:
    rid = ref.get("ref_id", "")
    p = parse_ref(rid)
    if not p:
        return [RefError("REF_NOT_FOUND", rid, "ref_id does not match any ref grammar")]
    if p.kind in TELEMETRY_KINDS and "win" in p.parts and store.window(p.parts["win"]) is None:
        return [RefError("OUT_OF_WINDOW", rid, f"window '{p.parts['win']}' is neither baseline (base) nor candidate (cand)")]
    r = store.resolve(rid)
    if r is None:
        return [RefError("REF_NOT_FOUND", rid, "ref_id does not resolve in this run's evidence store")]
    errs: list[RefError] = []
    # 2 integrity
    if r.artifact_id:
        a = store.artifact(r.artifact_id)
        if a and not store.blob_intact(a["sha256"]):
            errs.append(RefError("HASH_MISMATCH", rid, "stored blob no longer matches its ingestion hash"))
        supplied = ref.get("sha256")
        if supplied and supplied not in (r.sha256, a["sha256"] if a else None):
            errs.append(RefError("HASH_MISMATCH", rid, "supplied sha256 does not match the stored item"))
    elif ref.get("sha256") and ref["sha256"] != r.sha256:
        errs.append(RefError("HASH_MISMATCH", rid, "supplied sha256 does not match the stored item"))
    if errs:
        return errs
    # 3 kind
    if ref.get("kind") != r.kind:
        return [RefError("KIND_MISMATCH", rid, f"declared kind '{ref.get('kind')}' but stored kind is '{r.kind}'")]
    # 5 location (before quote so out-of-range quotes report the real problem)
    if r.kind in ("source_range", "config_key") and (r.line_start is None or r.line_start < 1 or not r.text):
        return [RefError("LOCATION_INVALID", rid, "line range is outside the file at the recorded commit")]
    # 4/7 quote and facts
    q = ref.get("quote")
    if q:
        nq = normalize(_LINENO.sub("", q))
        if nq not in normalize(r.text):
            code = "FACT_MISMATCH" if rid.startswith("FACT-") else "QUOTE_MISMATCH"
            errs.append(RefError(code, rid, "quote is not an exact (whitespace-normalized) substring of the stored item"))
    # 6 window
    if r.kind in TELEMETRY_KINDS and r.window:
        w = store.window(r.window)
        if w and r.ts is not None and not (w[0] - WINDOW_SLACK_S <= r.ts <= w[1] + WINDOW_SLACK_S):
            errs.append(RefError("OUT_OF_WINDOW", rid, "record timestamp falls outside the recorded load window"))
    return errs


def collect_refs(obj) -> list[dict]:
    """All EvidenceRef dicts anywhere inside a finding (location_ref, evidence_refs, hop refs, ...)."""
    out = []
    if isinstance(obj, dict):
        if "ref_id" in obj:
            out.append(obj)
        for v in obj.values():
            out += collect_refs(v)
    elif isinstance(obj, list):
        for v in obj:
            out += collect_refs(v)
    return out


def verify_finding(store: EvidenceStore, finding: dict, require_diversity: bool = True, min_refs: int = 2) -> dict:
    refs = collect_refs(finding)
    errors: list[RefError] = []
    for r in refs:
        errors += check_ref(store, r)
    kinds = sorted({r.get("kind") for r in refs if r.get("kind")})
    top = collect_refs(finding.get("evidence_refs", []))
    if not errors and require_diversity:
        tk = {r["kind"] for r in top}
        if len(top) < min_refs or len(tk) < 2:
            errors.append(RefError("G5_DIVERSITY", finding.get("hypothesis_id", ""), f"needs >= {min_refs} verified refs from >= 2 artifact classes; got {len(top)} refs, classes {sorted(tk)}"))
    return {"id": finding.get("hypothesis_id"), "status": "verified" if not errors else "rejected_unverified",
            "errors": [e.as_dict() for e in errors], "n_refs": len(refs), "kinds": kinds}


def verify_submission(store: EvidenceStore, findings: list[dict], **kw) -> dict:
    res = [verify_finding(store, f, **kw) for f in findings]
    return {"results": res, "verified": [r["id"] for r in res if r["status"] == "verified"],
            "rejected": [r["id"] for r in res if r["status"] != "verified"]}


def format_rejections(result: dict) -> str:
    """Text appended to the retry prompt so the next attempt can correct itself."""
    lines = []
    for r in result["results"]:
        for e in r["errors"]:
            lines.append(f"- finding {r['id']}: {e['code']} on {e['ref_id']}: {e['message']}")
    return "\n".join(lines)
