"""Adjudication by rules (code). Also applies code-side downgrades that make the adversarial phase change outcomes."""
from __future__ import annotations

from .verify.evidence_refs import collect_refs

REQUIRED_CHALLENGE_FIELDS = ("counter_case", "benign_explanations", "coverage_audit", "verdict")


def audit_challenge(c: dict) -> list[str]:
    """Gate G6: each hypothesis has a counter-case, coverage audit and verdict."""
    miss = []
    for f in REQUIRED_CHALLENGE_FIELDS:
        v = c.get(f)
        if v in (None, "", []):
            miss.append(f)
    return miss


def effective_verdict(c: dict) -> tuple[str, list[str]]:
    """Code-side downgrades: a 'stands' is capped at 'weakened' when the checks the challenger itself recorded undermine it."""
    v, notes = c["verdict"], []
    if v == "stands":
        if c["temporal_precedence"]["holds"] is False:
            v, notes = "weakened", notes + ["temporal precedence does not hold"]
        if c["baseline_contrast"]["cause_present_in_baseline"] is True:
            v, notes = "weakened", notes + ["cause also present in baseline without the symptom"]
        if c["diff_attribution"]["changed_by_candidate_or_history"] is False:
            v, notes = "weakened", notes + ["cause not changed by candidate or recent history"]
        if any(not b.get("ruled_out", True) for b in c.get("benign_explanations", [])):
            v, notes = "weakened", notes + ["a benign explanation was not ruled out"]
    return v, notes


def adjudicate(hypotheses: list[dict], challenges: list[dict], verified_ids: set[str], verified_alt_ids: set[str],
               revision_loops_left: int) -> dict:
    """hypotheses: schema-valid and verified. challenges: schema-valid with refs verified. Returns the decision."""
    by_c = {c["hypothesis_id"]: c for c in challenges}
    rows, accepted = [], []
    for h in sorted(hypotheses, key=lambda x: -x["confidence"]):
        hid = h["hypothesis_id"]
        c = by_c.get(hid)
        row = {"hypothesis_id": hid, "challenge_verdict": None, "effective_verdict": None, "outcome": None, "notes": []}
        if hid not in verified_ids:
            row.update(outcome="rejected", notes=["finding not verified"]); rows.append(row); continue
        if c is None:
            row.update(outcome="rejected", notes=["no challenge returned for this hypothesis (G6)"]); rows.append(row); continue
        miss = audit_challenge(c)
        if miss:
            row.update(outcome="rejected", notes=[f"G6 incomplete challenge: missing {miss}"]); rows.append(row); continue
        ev, notes = effective_verdict(c)
        row.update(challenge_verdict=c["verdict"], effective_verdict=ev, notes=notes)
        refs = collect_refs(h.get("evidence_refs", []))
        kinds = {r["kind"] for r in refs}
        if ev == "stands":
            row["outcome"] = "accepted"; accepted.append(h)
        elif ev == "weakened":
            if len(refs) >= 3 and len(kinds) >= 2 and c["temporal_precedence"]["holds"] is True:
                row["outcome"] = "accepted"; accepted.append(h)
            else:
                row["outcome"] = "revise"; row["notes"].append("weakened: needs >= 3 verified refs from 2 classes and temporal precedence")
        elif ev == "refuted":
            row["outcome"] = "rejected"
        elif ev == "replaced":
            alts = [a for a in c.get("alternative_chains", []) if a["hypothesis_id"] in verified_alt_ids]
            if alts:
                best = sorted(alts, key=lambda a: -a["confidence"])[0]
                row["outcome"] = "replaced"; row["replacement"] = best["hypothesis_id"]; accepted.append(best)
            else:
                row["outcome"] = "rejected"; row["notes"].append("replaced but no verified alternative")
        rows.append(row)
    if accepted:
        best = sorted(accepted, key=lambda x: -x["confidence"])[0]
        return {"decision": "PLAN_PATCH", "accepted": best["hypothesis_id"], "accepted_hypothesis": best, "rows": rows}
    if revision_loops_left > 0 and any(r["outcome"] in ("revise", "rejected") for r in rows):
        return {"decision": "DIAGNOSE", "accepted": None, "rows": rows, "revision": True}
    return {"decision": "INCONCLUSIVE", "accepted": None, "rows": rows}
