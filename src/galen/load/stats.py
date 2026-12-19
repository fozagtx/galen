"""Window summaries and the statistical recovery test (hierarchical bootstrap over repetitions; numpy/scipy)."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

import numpy as np
from scipy import stats as sps


@dataclass
class Rep:
    """One k6 repetition: per-request latencies/statuses plus fault-specific resource signals."""
    lat_ms: np.ndarray
    status: np.ndarray
    duration_s: float
    signals: dict = field(default_factory=dict)

    @property
    def n(self) -> int:
        return int(self.lat_ms.size)


def percentile(a, q: float) -> float:
    return float(np.percentile(a, q)) if len(a) else float("nan")


def summarize(rep: Rep) -> dict:
    ok = rep.status < 400
    return {"requests": rep.n, "ok": int(ok.sum()), "errors": int((~ok).sum()),
            "error_rate": float((~ok).mean()) if rep.n else 0.0,
            "p50_ms": percentile(rep.lat_ms, 50), "p95_ms": percentile(rep.lat_ms, 95), "p99_ms": percentile(rep.lat_ms, 99),
            "throughput_ok_rps": float(ok.sum() / rep.duration_s) if rep.duration_s else 0.0,
            "status_counts": {str(int(s)): int((rep.status == s).sum()) for s in np.unique(rep.status)}}


def load_rep(window_dir: str, signals: dict | None = None) -> Rep:
    recs = [json.loads(l) for l in open(os.path.join(window_dir, "k6_records.jsonl")) if l.strip()]
    meta = json.load(open(os.path.join(window_dir, "window.json")))
    return Rep(np.array([r["dur_ms"] for r in recs]), np.array([r["status"] for r in recs]),
               float(meta["params"]["duration_s"]), signals if signals is not None else resource_signals(window_dir))


def resource_signals(window_dir: str) -> dict:
    """Fault-specific signals from real telemetry: pool state samples, pool timeouts, gateway retries."""
    tel = os.path.join(window_dir, "telemetry")
    sig = {"pool_timeouts": 0, "pool_waiting_p95": 0.0, "pool_in_use_max": 0, "gateway_retries": 0}
    mp = os.path.join(tel, "pool_metrics.jsonl")
    waiting = []
    if os.path.exists(mp):
        for l in open(mp):
            if l.strip():
                d = json.loads(l)
                if "pool_waiting" in d:
                    waiting.append(d["pool_waiting"])
                    sig["pool_timeouts"] = max(sig["pool_timeouts"], d.get("pool_timeouts", 0))
                    sig["pool_in_use_max"] = max(sig["pool_in_use_max"], d.get("pool_in_use", 0))
    if waiting:
        sig["pool_waiting_p95"] = percentile(waiting, 95)
    gp = os.path.join(tel, "gateway.log")
    if os.path.exists(gp):
        sig["gateway_retries"] = sum(1 for l in open(gp) if "upstream failed, retrying" in l)
    return sig


def _boot_stat(reps: list[Rep], rng, fn, pooled=True):
    """Resample repetitions, then requests within each repetition; return fn(list of (lat, status, dur))."""
    idx = rng.integers(0, len(reps), len(reps))
    lat, st, dur = [], [], 0.0
    for i in idx:
        r = reps[i]
        j = rng.integers(0, r.n, r.n)
        lat.append(r.lat_ms[j]); st.append(r.status[j]); dur += r.duration_s
    lat, st = np.concatenate(lat), np.concatenate(st)
    return fn(lat, st, dur)


def _p99(lat, st, dur):
    return float(np.percentile(lat, 99))


def _thr(lat, st, dur):
    return float((st < 400).sum() / dur)


def _err(lat, st, dur):
    return float((st >= 400).mean())


def boot_ratio(num: list[Rep], den: list[Rep], fn, n_boot: int, seed: int) -> dict:
    rng = np.random.default_rng(seed)
    vals = np.array([_boot_stat(num, rng, fn) / max(_boot_stat(den, rng, fn), 1e-9) for _ in range(n_boot)])
    return {"lo": float(np.percentile(vals, 2.5)), "hi": float(np.percentile(vals, 97.5)), "median": float(np.median(vals))}


def boot_diff(a: list[Rep], b: list[Rep], fn, n_boot: int, seed: int) -> dict:
    rng = np.random.default_rng(seed)
    vals = np.array([_boot_stat(a, rng, fn) - _boot_stat(b, rng, fn) for _ in range(n_boot)])
    return {"lo": float(np.percentile(vals, 2.5)), "hi": float(np.percentile(vals, 97.5)), "median": float(np.median(vals))}


def bootstrap_ci(values, n_boot: int = 5000, seed: int = 0, alpha: float = 0.05) -> tuple[float, float]:
    v = np.asarray(values, dtype=float)
    rng = np.random.default_rng(seed)
    m = np.array([rng.choice(v, v.size).mean() for _ in range(n_boot)])
    return float(np.percentile(m, 100 * alpha / 2)), float(np.percentile(m, 100 * (1 - alpha / 2)))


CI_SLACK = 0.15  # documented: median must meet the tolerance; the bootstrap CI bound may exceed it by at most this

FAULT_SIGNAL = {
    "pool_starvation": ("pool_timeouts", "pool timeouts"),
    "timeout_cascade": ("gateway_retries", "gateway retries"),
    "retry_amplification": ("gateway_retries", "gateway retries"),
}


def recovery_test(baseline: list[Rep], candidate: list[Rep], patched: list[Rep], fault_class: str,
                  tol_p99: float = 1.10, tol_thr: float = 0.10, err_margin: float = 0.005, n_boot: int = 1000,
                  seed: int = 7) -> dict:
    """All checks computed by code. passed == every check passed."""
    checks = []
    r = boot_ratio(patched, baseline, _p99, n_boot, seed)
    checks.append({"name": "latency", "passed": r["median"] <= tol_p99 and r["hi"] <= tol_p99 + CI_SLACK,
                   "detail": f"patched/baseline p99 ratio median={r['median']:.3f} 95%CI=[{r['lo']:.3f},{r['hi']:.3f}] tol={tol_p99}",
                   "stat": r})
    t = boot_ratio(patched, baseline, _thr, n_boot, seed + 1)
    checks.append({"name": "throughput", "passed": t["median"] >= 1 - tol_thr and t["lo"] >= 1 - tol_thr - CI_SLACK,
                   "detail": f"patched/baseline ok-rps ratio median={t['median']:.3f} 95%CI=[{t['lo']:.3f},{t['hi']:.3f}] min={1 - tol_thr:.2f}",
                   "stat": t})
    e = boot_diff(patched, baseline, _err, n_boot, seed + 2)
    checks.append({"name": "errors", "passed": e["hi"] <= err_margin,
                   "detail": f"patched-baseline error rate diff median={e['median']:.4f} 95%CI=[{e['lo']:.4f},{e['hi']:.4f}] margin={err_margin}",
                   "stat": e})
    imp = boot_ratio(patched, candidate, _p99, n_boot, seed + 3)
    u = sps.mannwhitneyu([percentile(r.lat_ms, 99) for r in patched], [percentile(r.lat_ms, 99) for r in candidate],
                         alternative="less") if len(patched) >= 2 and len(candidate) >= 2 else None
    checks.append({"name": "improvement", "passed": imp["hi"] < 1.0 and (u is None or u.pvalue < 0.05),
                   "detail": f"patched/candidate p99 ratio median={imp['median']:.3f} 95%CI=[{imp['lo']:.3f},{imp['hi']:.3f}]"
                             + (f"; Mann-Whitney U (per-rep p99) one-sided p={u.pvalue:.4f}" if u is not None else ""),
                   "stat": imp})
    sig = FAULT_SIGNAL.get(fault_class)
    if sig:
        key, label = sig
        b = np.mean([r.signals.get(key, 0) for r in baseline]); c = np.mean([r.signals.get(key, 0) for r in candidate])
        p = np.mean([r.signals.get(key, 0) for r in patched])
        n_req = np.mean([r.n for r in patched])
        checks.append({"name": "resource_signal", "passed": bool(p <= b + 0.001 * n_req and (c > b or p <= b)),
                       "detail": f"{label}: baseline={b:.1f} candidate={c:.1f} patched={p:.1f}", "stat": {"baseline": b, "candidate": c, "patched": p}})
    else:
        checks.append({"name": "resource_signal", "passed": True, "detail": f"no fault-specific signal defined for {fault_class}; skipped (disclosed)", "stat": {}})
    return {"passed": all(c["passed"] for c in checks), "checks": checks, "n_reps": {"baseline": len(baseline), "candidate": len(candidate), "patched": len(patched)},
            "tolerances": {"p99": tol_p99, "throughput": tol_thr, "error_margin": err_margin}}


def minimality(edits: list[dict], cause_path: str | None, chain_paths: set[str]) -> dict:
    lines = sum(max(1, e["end_line"] - e["start_line"] + 1) for e in edits)
    files = sorted({e["path"] for e in edits})
    return {"lines_changed": lines, "files_touched": len(files), "files": files,
            "on_causal_chain": all(f in chain_paths or f == cause_path for f in files)}
