"""Quality gates G1-G8. Each returns {"gate", "passed", "detail"}; the pipeline records them in the ledger."""
from __future__ import annotations

GATES = {
    "G1": "Runtime: doctor reports all required checks OK",
    "G2": "Comparable load: same scenario hash, seed, VU profile and duration",
    "G3": "Evidence completeness: k6 metrics, traces, app logs, DB logs, resource metrics for both windows",
    "G4": "Context integrity: manifest totals match segments and hashes; size within ceiling",
    "G5": "Grounded diagnosis: each accepted finding has >= 2 verified refs from 2 artifact classes",
    "G6": "Adversarial review: each hypothesis has a counter-case, coverage audit and verdict",
    "G7": "Patch integrity: diff applies, builds, tests pass, scope respected",
    "G8": "Recovery: statistical recovery test passes",
}


def gate(gid: str, passed: bool, detail) -> dict:
    return {"gate": gid, "description": GATES[gid], "passed": bool(passed), "detail": detail}


def g1(doctor_result: dict) -> dict:
    bad = [c for c in doctor_result["checks"] if c["required"] and c["status"] != "OK"]
    return gate("G1", not bad, {"failing": [f"{c['name']}: {c['detail']}" for c in bad]})


def g2(meta_a: dict, meta_b: dict) -> dict:
    keys = ("scenario_sha256",)
    same = all(meta_a[k] == meta_b[k] for k in keys) and all(meta_a["params"][k] == meta_b["params"][k] for k in ("seed", "vus", "duration_s", "sleep_s", "path_template", "id_max"))
    return gate("G2", same, {"a": meta_a["params"], "b": meta_b["params"], "scenario_sha256": [meta_a["scenario_sha256"], meta_b["scenario_sha256"]]})
