"""The legal-transition table. Single source of truth for the Burr graph, refusals and ledger replay."""
from __future__ import annotations

TERMINAL = {"NO_ACTION", "INCONCLUSIVE", "PATCH_REJECTED", "HALTED", "FIXED_VERIFIED"}

TRANSITIONS: dict[str, list[str]] = {
    "IDLE": ["PREFLIGHT"],
    "PREFLIGHT": ["INGEST_CHANGE", "HALTED"],
    "INGEST_CHANGE": ["SCOPE_ENDPOINTS", "HALTED"],
    "SCOPE_ENDPOINTS": ["BUILD_TARGET", "HALTED"],
    "BUILD_TARGET": ["BASELINE_LOAD", "HALTED"],
    "BASELINE_LOAD": ["CANDIDATE_LOAD", "HALTED"],
    "CANDIDATE_LOAD": ["COLLECT_EVIDENCE", "HALTED"],
    "COLLECT_EVIDENCE": ["DETECT", "HALTED"],
    "DETECT": ["PACK_CONTEXT", "NO_ACTION"],
    "PACK_CONTEXT": ["DIAGNOSE", "HALTED"],
    "DIAGNOSE": ["VERIFY_EVIDENCE", "HALTED"],
    "VERIFY_EVIDENCE": ["ALTERNATIVE_NARRATIVE", "DIAGNOSE", "INCONCLUSIVE"],
    "ALTERNATIVE_NARRATIVE": ["ADJUDICATE", "ALTERNATIVE_NARRATIVE", "INCONCLUSIVE", "HALTED"],
    "ADJUDICATE": ["PLAN_PATCH", "INCONCLUSIVE", "DIAGNOSE"],
    "PLAN_PATCH": ["APPLY_PATCH", "PATCH_REJECTED", "HALTED"],
    "APPLY_PATCH": ["VERIFY_BUILD", "PLAN_PATCH", "PATCH_REJECTED"],
    "VERIFY_BUILD": ["RELOAD_TEST", "PLAN_PATCH", "PATCH_REJECTED"],
    "RELOAD_TEST": ["VERIFY_RECOVERY", "HALTED"],
    "VERIFY_RECOVERY": ["SEAL", "PLAN_PATCH", "PATCH_REJECTED"],
    "SEAL": ["REPORT"],
    "REPORT": ["FIXED_VERIFIED"],
}
for t in TERMINAL:
    TRANSITIONS.setdefault(t, [])

STATES = list(TRANSITIONS)

DEFAULT_BUDGETS = {"diagnosis_retries": 2, "alt_narrative_retries": 2, "patch_attempts": 3, "revision_loops": 2}


def is_legal(frm: str, to: str) -> bool:
    return to in TRANSITIONS.get(frm, [])
