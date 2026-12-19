"""Deterministic scoring of a diagnosis against ground truth (code only)."""
from __future__ import annotations

import re

from ..evidence.ids import parse_ref
from ..evidence.store import EvidenceStore
from ..verify.evidence_refs import check_ref, collect_refs


def detection_correct(truth_class: str, verdict: str) -> bool:
    if truth_class in ("REGRESSION", "DEGRADATION"):
        return verdict in ("REGRESSION", "DEGRADATION")
    return verdict == truth_class


def gt_line(store: EvidenceStore, cand_sha: str, gt: dict) -> int | None:
    rc = gt.get("root_cause")
    if not rc:
        return None
    a = store.artifact(f"src:{rc['path']}@{cand_sha[:8]}")
    if not a:
        return None
    for i, l in enumerate(store.lines(a["artifact_id"]), start=1):
        if rc["match_text"] in l:
            return i
    return None


def localization(store: EvidenceStore, hyp: dict, gt: dict, cand_sha: str) -> dict:
    """exact: the cited range contains the ground-truth line and spans <= 3 lines; within5: path matches and nearest edge within tolerance."""
    line = gt_line(store, cand_sha, gt)
    out = {"exact": False, "within5": False, "gt_line": line}
    if line is None:
        return out
    cands = [hyp["root_cause"]["location_ref"]] + [r for r in collect_refs(hyp) if r["ref_id"].startswith("SRC-")]
    tol = gt["root_cause"].get("tolerance_lines", 5)
    for r in cands:
        p = parse_ref(r["ref_id"])
        if not p or p.kind != "source_range" or p.parts["path"] != gt["root_cause"]["path"]:
            continue
        a, b = int(p.parts["a"]), int(p.parts["b"] or p.parts["a"])
        if a <= line <= b and (b - a) <= 3:
            out["exact"] = True
        if a - tol <= line <= b + tol:
            out["within5"] = True
    return out


def _anchor_match(store: EvidenceStore, ref: dict, anchor: dict) -> bool:
    p = parse_ref(ref["ref_id"])
    if not p or p.kind != anchor["kind"]:
        return False
    if "path" in anchor and p.parts.get("path") != anchor["path"]:
        return False
    if "svc" in anchor and p.parts.get("svc") != anchor["svc"]:
        return False
    if "contains" in anchor:
        r = store.resolve(ref["ref_id"])
        return bool(r and anchor["contains"] in r.text)
    return True


def chain_recall(store: EvidenceStore, hyp: dict, gt: dict) -> dict:
    """Ground-truth hops named and cited with VERIFIED refs (refs that fail the verifier never count)."""
    hops = gt.get("causal_hops", [])
    if not hops:
        return {"recall": None, "hops_hit": 0, "hops": 0}
    ok_refs = [r for r in collect_refs(hyp) if not check_ref(store, r)]
    hit = [h["hop"] for h in hops if any(_anchor_match(store, r, a) for r in ok_refs for a in h["anchors"])]
    return {"recall": len(hit) / len(hops), "hops_hit": len(hit), "hops": len(hops), "hit": hit}


def evidence_validity(store: EvidenceStore, hyps: list[dict]) -> dict:
    """Before rejection: share of cited refs that resolve and validate. After rejection: share of findings that survive."""
    refs = [r for h in hyps for r in collect_refs(h)]
    bad = [r for r in refs if check_ref(store, r)]
    from ..verify.evidence_refs import verify_submission
    res = verify_submission(store, hyps)
    return {"refs_total": len(refs), "refs_valid": len(refs) - len(bad), "ref_validity_before_rejection": (len(refs) - len(bad)) / len(refs) if refs else None,
            "findings_total": len(hyps), "findings_verified": len(res["verified"]),
            "finding_survival_after_rejection": len(res["verified"]) / len(hyps) if hyps else None}


def score_diagnosis(store: EvidenceStore, diag: dict | None, gt: dict, cand_sha: str, verdict: str) -> dict:
    s = {"detection_correct": detection_correct(gt["verdict_class"], verdict)}
    if not diag or not gt.get("root_cause"):
        return s
    top = sorted(diag["hypotheses"], key=lambda h: -h["confidence"])[0]
    s["fault_class_correct"] = top["fault_class"] == gt["fault_class"]
    s["localization"] = localization(store, top, gt, cand_sha)
    s["chain"] = chain_recall(store, top, gt)
    s["validity"] = evidence_validity(store, diag["hypotheses"])
    return s
