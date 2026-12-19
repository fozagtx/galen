"""Detection by code: REGRESSION, DEGRADATION, NO_CHANGE or INTENTIONAL. Savant has no say here (refusal R8)."""
from __future__ import annotations

THRESH = {"p99_ratio_degradation": 1.5, "p99_ratio_regression": 3.0, "min_abs_p99_delta_ms": 50.0,
          "error_delta_regression": 0.01, "throughput_drop": 0.15}


def detect(facts: dict, base_summary: dict, cand_summary: dict, config_diffs: list[dict]) -> dict:
    r, thr, ed = facts["p99_ratio"], facts["throughput_ratio"], facts["error_delta"]
    abs_delta = cand_summary["p99_ms"] - base_summary["p99_ms"]
    reasons = []
    new_status = {k: v for k, v in cand_summary["status_counts"].items() if int(k) >= 400 and k not in base_summary["status_counts"]}
    if ed >= THRESH["error_delta_regression"] and new_status and set(new_status) == {"429"} and any("rate_limit" in d["key"] for d in config_diffs):
        return {"verdict": "INTENTIONAL", "reasons": ["new errors are all HTTP 429 and the diff changes rate_limit config"], "thresholds": THRESH}
    lat_bad = r >= THRESH["p99_ratio_degradation"] and abs_delta >= THRESH["min_abs_p99_delta_ms"]
    if lat_bad:
        reasons.append(f"p99 ratio {r:.2f} >= {THRESH['p99_ratio_degradation']} and +{abs_delta:.0f} ms")
    if ed >= THRESH["error_delta_regression"]:
        reasons.append(f"error rate +{ed:.4f}")
    if thr <= 1 - THRESH["throughput_drop"]:
        reasons.append(f"successful throughput ratio {thr:.2f}")
    if not reasons:
        return {"verdict": "NO_CHANGE", "reasons": [f"p99 ratio {r:.2f}, throughput ratio {thr:.2f}, error delta {ed:+.4f} within noise thresholds"], "thresholds": THRESH}
    severe = r >= THRESH["p99_ratio_regression"] or ed >= THRESH["error_delta_regression"]
    return {"verdict": "REGRESSION" if severe else "DEGRADATION", "reasons": reasons, "thresholds": THRESH}


def needs_action(verdict: str) -> bool:
    return verdict in ("REGRESSION", "DEGRADATION")
