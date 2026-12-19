"""JSON schemas for Savant outputs and a small validator (no extra dependency)."""
from __future__ import annotations

FAULT_CLASSES = ["lock_contention", "deadlock", "pool_starvation", "n_plus_one", "memory_leak", "gc_pressure", "unbounded_work",
                 "timeout_cascade", "retry_amplification", "thread_starvation", "cache_stampede", "serialization_overhead", "other"]
KINDS = ["log_line", "span", "metric_fact", "source_range", "diff_hunk", "config_key", "profile_frame", "k6_record", "commit"]

EVIDENCE_REF = {"type": "object", "required": ["ref_id", "kind"], "properties": {
    "ref_id": {"type": "string"}, "kind": {"type": "string", "enum": KINDS}, "quote": {"type": "string"}, "sha256": {"type": "string"}}}
REFS = {"type": "array", "items": EVIDENCE_REF}

HYPOTHESIS = {"type": "object", "required": ["hypothesis_id", "fault_class", "root_cause", "causal_chain", "evidence_refs", "confidence"],
              "properties": {
                  "hypothesis_id": {"type": "string"}, "fault_class": {"type": "string", "enum": FAULT_CLASSES},
                  "root_cause": {"type": "object", "required": ["location_ref", "introduced_by", "explanation"], "properties": {
                      "location_ref": EVIDENCE_REF, "introduced_by": {"type": "string"}, "explanation": {"type": "string"}}},
                  "causal_chain": {"type": "array", "minItems": 1, "items": {"type": "object", "required": ["hop", "statement", "evidence_refs"], "properties": {
                      "hop": {"type": "integer"}, "statement": {"type": "string"}, "evidence_refs": REFS}}},
                  "evidence_refs": {**REFS, "minItems": 2}, "confidence": {"type": "number"}}}

DIAGNOSIS_SCHEMA = {"title": "diagnosis", "type": "object", "required": ["hypotheses"],
                    "properties": {"hypotheses": {"type": "array", "minItems": 1, "items": HYPOTHESIS}}}

CHALLENGE_ITEM = {"type": "object", "required": ["hypothesis_id", "verdict", "counter_case", "benign_explanations", "temporal_precedence",
                                                  "baseline_contrast", "diff_attribution", "coverage_audit"],
                  "properties": {
                      "hypothesis_id": {"type": "string"},
                      "verdict": {"type": "string", "enum": ["stands", "weakened", "refuted", "replaced"]},
                      "counter_case": {"type": "string"},
                      "benign_explanations": {"type": "array", "items": {"type": "object", "required": ["explanation", "ruled_out", "evidence_refs"], "properties": {
                          "explanation": {"type": "string"}, "ruled_out": {"type": "boolean"}, "evidence_refs": REFS}}},
                      "temporal_precedence": {"type": "object", "required": ["holds", "evidence_refs"], "properties": {"holds": {"type": "boolean"}, "note": {"type": "string"}, "evidence_refs": REFS}},
                      "baseline_contrast": {"type": "object", "required": ["cause_present_in_baseline", "evidence_refs"], "properties": {"cause_present_in_baseline": {"type": "boolean"}, "evidence_refs": REFS}},
                      "diff_attribution": {"type": "object", "required": ["changed_by_candidate_or_history", "evidence_refs"], "properties": {"changed_by_candidate_or_history": {"type": "boolean"}, "evidence_refs": REFS}},
                      "coverage_audit": {"type": "array", "items": {"type": "string"}},
                      "alternative_chains": {"type": "array", "items": HYPOTHESIS}}}
CHALLENGE_SCHEMA = {"title": "challenge", "type": "object", "required": ["challenges"],
                    "properties": {"challenges": {"type": "array", "minItems": 1, "items": CHALLENGE_ITEM}}}

PATCH_EDIT = {"type": "object", "required": ["path", "start_line", "end_line", "expected_original", "replacement"], "properties": {
    "path": {"type": "string"}, "start_line": {"type": "integer"}, "end_line": {"type": "integer"},
    "expected_original": {"type": "string"}, "replacement": {"type": "string"}}}
PATCH_SCHEMA = {"title": "patch", "type": "object", "required": ["cause_hypothesis_id", "edits", "rationale", "evidence_refs"],
                "properties": {"cause_hypothesis_id": {"type": "string"}, "edits": {"type": "array", "minItems": 1, "items": PATCH_EDIT},
                               "rationale": {"type": "string"}, "evidence_refs": REFS}}

_TYPES = {"object": dict, "array": list, "string": str, "integer": int, "number": (int, float), "boolean": bool}


def validate(obj, schema, path="$") -> list[str]:
    """Returns a list of schema violations (empty = valid)."""
    errs = []
    t = schema.get("type")
    if t:
        ok = isinstance(obj, _TYPES[t]) and not (t in ("integer", "number") and isinstance(obj, bool))
        if not ok:
            return [f"{path}: expected {t}"]
    if "enum" in schema and obj not in schema["enum"]:
        errs.append(f"{path}: {obj!r} not in enum")
    if isinstance(obj, dict):
        for k in schema.get("required", []):
            if k not in obj:
                errs.append(f"{path}: missing required '{k}'")
        for k, sub in schema.get("properties", {}).items():
            if k in obj:
                errs += validate(obj[k], sub, f"{path}.{k}")
    if isinstance(obj, list):
        if len(obj) < schema.get("minItems", 0):
            errs.append(f"{path}: needs at least {schema['minItems']} items")
        if "items" in schema:
            for i, x in enumerate(obj):
                errs += validate(x, schema["items"], f"{path}[{i}]")
    return errs
