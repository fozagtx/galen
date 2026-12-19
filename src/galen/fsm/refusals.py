"""Hard refusal rules R1-R9. A refusal is logged to the ledger and answered with the legal next actions."""
from __future__ import annotations

import re
from dataclasses import dataclass

RULES = {
    "R1": "An action outside the legal set for the current state is refused and logged.",
    "R2": "No tool accepts a shell string; k6 scenarios come from a deterministic scaffold with typed parameters.",
    "R3": "Diagnosis cannot start before detection records a regression and the evidence manifest is complete.",
    "R4": "Findings with invalid evidence_refs are stored as rejected_unverified with reasons.",
    "R5": "No patch without an adjudicated root cause.",
    "R6": "FIXED_VERIFIED requires a passed recovery test on the k6 re-run.",
    "R7": "Patches touch only target source, never tests, the k6 scenario, thresholds or ground-truth files.",
    "R8": "Controls and intentional behaviour end in NO_ACTION; the driver cannot force diagnosis.",
    "R9": "The ledger is append-only; verify detects edits, deletions and reordering.",
}

FORBIDDEN_KEYS = {"cmd", "command", "shell", "script", "argv", "args", "exec", "bash", "sh", "k6_script", "k6_command"}
_SHELL_META = re.compile(r"[;&|`$<>\\\n]|\$\(|\.\./")
SCENARIO_FIELDS = {"path_template", "vus", "duration_s", "sleep_s", "seed", "id_max"}
ALLOWED_INPUTS = {
    "START": {"repo", "baseline", "candidate", "scenario", "reps", "target_dir"},
    "BASELINE_LOAD": {"scenario"}, "CANDIDATE_LOAD": {"scenario"},
}


@dataclass
class Refusal:
    rule: str
    reason: str

    def as_dict(self) -> dict:
        return {"rule": self.rule, "rule_text": RULES[self.rule], "reason": self.reason}


def check_inputs(action: str, inputs: dict | None) -> Refusal | None:
    """R2: inputs must be typed values from the action's allowlist; shell-like keys or strings are refused."""
    inputs = inputs or {}
    allowed = ALLOWED_INPUTS.get(action, set())
    for k, v in inputs.items():
        if k.lower() in FORBIDDEN_KEYS:
            return Refusal("R2", f"input '{k}' looks like a shell/command string; tools accept typed parameters only")
        if k not in allowed:
            return Refusal("R2", f"input '{k}' is not an allowed parameter of {action} (allowed: {sorted(allowed)})")
        if isinstance(v, dict):
            for kk, vv in v.items():
                if kk.lower() in FORBIDDEN_KEYS or (k == "scenario" and kk not in SCENARIO_FIELDS):
                    return Refusal("R2", f"scenario parameter '{kk}' is not part of the typed scaffold")
                if isinstance(vv, str) and _SHELL_META.search(vv):
                    return Refusal("R2", f"scenario parameter '{kk}' contains shell metacharacters")
        elif isinstance(v, str) and k not in ("repo", "baseline", "candidate", "target_dir") and _SHELL_META.search(v):
            return Refusal("R2", f"input '{k}' contains shell metacharacters")
        elif isinstance(v, str) and _SHELL_META.search(v.replace("..", "")) and k in ("baseline", "candidate"):
            return Refusal("R2", f"git ref '{k}' contains shell metacharacters")
    return None


def classify_guard_refusal(target: str, ctx: dict) -> Refusal:
    """The target is graph-legal but the machine's guards do not allow it right now: pick the precise rule."""
    if target in ("PACK_CONTEXT", "DIAGNOSE") and ctx.get("detection") and not ctx["detection"].get("needs_action"):
        return Refusal("R8", f"detection verdict is {ctx['detection']['verdict']}: controls and intentional behaviour end in NO_ACTION; diagnosis cannot be forced")
    if target in ("PACK_CONTEXT", "DIAGNOSE") and not ctx.get("evidence_complete"):
        return Refusal("R3", "diagnosis cannot start before detection records a regression and the evidence manifest is complete")
    if target == "DIAGNOSE" and not ctx.get("regression"):
        return Refusal("R3", "no regression recorded by detection")
    if target == "PLAN_PATCH" and not ctx.get("accepted_cause"):
        return Refusal("R5", "no patch without an adjudicated root cause")
    if target in ("SEAL", "REPORT", "FIXED_VERIFIED") and not ctx.get("recovery_passed"):
        return Refusal("R6", "FIXED_VERIFIED requires a passed recovery test on the k6 re-run")
    return Refusal("R1", f"{target} is reachable in the graph but the machine decides this branch from gate results ({ctx.get('allowed')} is allowed now)")
