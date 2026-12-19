"""Computed Facts: every count, percentile, rate, delta and onset is computed by code and given a FACT id.
Savant is never asked to count; it cites these."""
from __future__ import annotations

import json
import tomllib
from collections import Counter

import numpy as np

from ..load import stats
from .ids import line_ref
from .store import EvidenceStore, line_ts


class FactBuilder:
    def __init__(self, store: EvidenceStore):
        self.store, self.n, self.by_key = store, 0, {}

    def add(self, key: str, text: str, value, refs: list[str]):
        self.n += 1
        fid = f"F-{self.n:03d}"
        self.store.add_fact(fid, key, f"{fid} {text}", value, refs)
        self.by_key[key] = {"fact_id": fid, "value": value}


def _flatten(d: dict, prefix="") -> dict:
    out = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flatten(v, key + "."))
        else:
            out[key] = v
    return out


def _find_line(text: str, key: str) -> int:
    leaf = key.split(".")[-1]
    for i, l in enumerate(text.splitlines(), start=1):
        if l.strip().startswith(leaf):
            return i
    return 1


def config_facts(fb: FactBuilder, store: EvidenceStore, base: str, cand: str) -> list[dict]:
    """Diff flattened TOML config keys between commits (catches ABSENT keys: removed settings fall back to defaults)."""
    diffs = []
    for a in store.artifacts(kind="config_key"):
        if not a["path"].endswith(".toml") or not a["commit"].startswith(cand[:8]):
            continue
        b = store.artifact(f"cfg:{a['path']}@{base[:8]}")
        if not b:
            continue
        old = _flatten(tomllib.loads(store.read_blob(b["sha256"]).decode().replace("{inventory_port}", "0")))
        new = _flatten(tomllib.loads(store.read_blob(a["sha256"]).decode().replace("{inventory_port}", "0")))
        for k in sorted(set(old) | set(new)):
            if old.get(k, "<absent>") != new.get(k, "<absent>"):
                ln = _find_line(store.read_blob(b["sha256"]).decode(), k)
                ref = f"CFG-{a['path']}@{base[:8]}#L{ln}"
                diffs.append({"path": a["path"], "key": k, "baseline": old.get(k, "<absent>"), "candidate": new.get(k, "<absent>"), "ref": ref})
                fb.add(f"config:{a['path']}:{k}", f"config key {a['path']} {k}: baseline={old.get(k, '<absent>')} candidate={new.get(k, '<absent>')}"
                       + ("; key absent at candidate, runtime default applies" if k not in new else ""), diffs[-1], [ref])
    return diffs


def _k6_records(store: EvidenceStore, win: str) -> list[tuple[int, dict]]:
    out = []
    for i, l in enumerate(store.lines(f"k6:{win}"), start=1):
        if l.startswith("{"):
            out.append((i, json.loads(l)))
    return out


def window_facts(fb: FactBuilder, store: EvidenceStore, win: str, rep: stats.Rep) -> dict:
    name = {"base": "baseline", "cand": "candidate"}[win]
    s = stats.summarize(rep)
    recs = _k6_records(store, win)
    slow_i = max(recs, key=lambda x: x[1]["dur_ms"])[0] if recs else 1
    k6refs = [line_ref("K6", win, slow_i)]
    fb.add(f"{win}:requests", f"{name} k6 requests={s['requests']} ok={s['ok']} errors={s['errors']} error_rate={s['error_rate']:.4f} status_counts={json.dumps(s['status_counts'], sort_keys=True)}", s, k6refs)
    fb.add(f"{win}:latency", f"{name} latency_ms p50={s['p50_ms']:.1f} p95={s['p95_ms']:.1f} p99={s['p99_ms']:.1f} slowest_record={k6refs[0]}", s, k6refs)
    fb.add(f"{win}:throughput", f"{name} successful throughput={s['throughput_ok_rps']:.2f} req/s over {rep.duration_s:.0f}s", s, k6refs)
    w0, w1 = store.window(win)
    # gateway retries, pool timeouts, onset
    gl = store.lines(f"log:{win}:gateway")
    retries = [i for i, l in enumerate(gl, start=1) if "upstream failed, retrying" in l]
    fb.add(f"{win}:gateway_retries", f"{name} gateway retry log lines={len(retries)}", len(retries),
           [f"LOG-{win}-gateway-{retries[0]:08d}"] if retries else [])
    ol = store.lines(f"log:{win}:orders")
    tmo = [i for i, l in enumerate(ol, start=1) if "pool acquire timeout" in l]
    slow = [i for i, l in enumerate(ol, start=1) if "slow pool acquire" in l]
    first = tmo[0] if tmo else (slow[0] if slow else None)
    onset = None
    if first:
        onset = line_ts(ol[first - 1])
    fb.add(f"{win}:pool_timeouts", f"{name} orders 'pool acquire timeout' log lines={len(tmo)}; 'slow pool acquire' (>50ms) lines={len(slow)}"
           + (f"; first saturation event at +{onset - w0:.1f}s into window ({'LOG-%s-orders-%08d' % (win, first)})" if onset else "; no saturation event"),
           {"timeouts": len(tmo), "slow": len(slow), "onset_s": (onset - w0) if onset else None},
           [f"LOG-{win}-orders-{first:08d}"] if first else [])
    ml = [(i, json.loads(l)) for i, l in enumerate(store.lines(f"met:{win}"), start=1) if l.startswith("{")]
    pm = [(i, d) for i, d in ml if "pool_in_use" in d]
    if pm:
        mx = max(pm, key=lambda x: (x[1]["pool_waiting"], x[1]["pool_in_use"]))
        fb.add(f"{win}:pool_metrics", f"{name} pool_size={pm[0][1]['pool_size']} max_in_use={max(d['pool_in_use'] for _, d in pm)} "
               f"max_waiting={max(d['pool_waiting'] for _, d in pm)} final_pool_timeouts={pm[-1][1]['pool_timeouts']} samples={len(pm)}",
               {"pool_size": pm[0][1]["pool_size"], "max_waiting": mx[1]["pool_waiting"]}, [line_ref("MET", win, mx[0])])
    pl = store.lines(f"prof:{win}")
    if pl:
        tops = Counter(l.split("stack=", 1)[-1].split(" > ")[-1] for l in pl)
        (top, cnt), = tops.most_common(1)
        idx = next(i for i, l in enumerate(pl, start=1) if l.endswith(top))
        fb.add(f"{win}:profile_top", f"{name} most frequent top-of-stack in thread dumps: {top} ({cnt} of {len(pl)} samples)", {"top": top, "n": cnt, "of": len(pl)}, [line_ref("PROF", win, idx)])
    sl = store.lines(f"span:{win}")
    errs = Counter()
    for l in sl:
        d = json.loads(l)
        if d["status"] == "error":
            errs[d["svc"]] += 1
    fb.add(f"{win}:error_spans", f"{name} error spans by service={json.dumps(dict(errs), sort_keys=True)} of {len(sl)} spans", dict(errs), [])
    return s


def compute_facts(store: EvidenceStore, base_rep: stats.Rep, cand_rep: stats.Rep, base_sha: str, cand_sha: str) -> dict:
    fb = FactBuilder(store)
    sb = window_facts(fb, store, "base", base_rep)
    sc = window_facts(fb, store, "cand", cand_rep)
    ratio = sc["p99_ms"] / sb["p99_ms"] if sb["p99_ms"] else float("inf")
    thr = sc["throughput_ok_rps"] / sb["throughput_ok_rps"] if sb["throughput_ok_rps"] else 0.0
    fb.add("delta:p99", f"delta p99 candidate/baseline ratio={ratio:.2f} (baseline {sb['p99_ms']:.1f} ms, candidate {sc['p99_ms']:.1f} ms)", ratio, [])
    fb.add("delta:throughput", f"delta successful throughput candidate/baseline ratio={thr:.2f}", thr, [])
    fb.add("delta:error_rate", f"delta error_rate candidate-baseline={sc['error_rate'] - sb['error_rate']:+.4f}", sc["error_rate"] - sb["error_rate"], [])
    diffs = config_facts(fb, store, base_sha, cand_sha)
    return {"base": sb, "cand": sc, "p99_ratio": ratio, "throughput_ratio": thr, "error_delta": sc["error_rate"] - sb["error_rate"],
            "config_diffs": diffs, "facts": store.facts()}
