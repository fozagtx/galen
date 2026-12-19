"""Collectors: ingest the real telemetry files of one load window into the evidence store."""
from __future__ import annotations

import json
import os

from ..store import EvidenceStore

LOG_SVCS = ("orders", "gateway", "inventory", "db")
REQUIRED = {"k6": "k6 metrics", "span": "traces", "log:orders": "app logs", "log:db": "DB logs", "met": "resource metrics"}


def _read(path: str) -> str:
    return open(path, encoding="utf-8", errors="replace").read() if os.path.exists(path) else ""


def k6_text(window_dir: str) -> str:
    """Summary lines (from k6 --summary-export) followed by one compact JSON record per request."""
    lines = []
    sp = os.path.join(window_dir, "k6_summary.json")
    if os.path.exists(sp):
        m = json.load(open(sp)).get("metrics", {})
        for name in sorted(m):
            vals = " ".join(f"{k}={v}" for k, v in sorted(m[name].items()) if isinstance(v, (int, float)))
            lines.append(f"summary {name} {vals}")
    rp = os.path.join(window_dir, "k6_records.jsonl")
    lines += [l.rstrip("\n") for l in open(rp) if l.strip()] if os.path.exists(rp) else []
    return "\n".join(lines) + "\n"


def ingest_window(store: EvidenceStore, window_dir: str, win: str, ledger_seq: int | None = None) -> dict:
    meta = json.load(open(os.path.join(window_dir, "window.json")))
    tel = os.path.join(window_dir, "telemetry")
    store.set_window(win, meta["start_ts"], meta["end_ts"], {"scenario_sha256": meta["scenario_sha256"], "params": meta["params"]})
    counts = {}
    for svc in LOG_SVCS:
        txt = _read(os.path.join(tel, f"{svc}.log"))
        counts[f"log:{svc}"] = store.add_artifact(f"log:{win}:{svc}", "log_line", txt, window=win, svc=svc, ledger_seq=ledger_seq)["nlines"]
    txt = _read(os.path.join(tel, "spans.jsonl"))
    counts["span"] = store.add_artifact(f"span:{win}", "span", txt, window=win, ledger_seq=ledger_seq)["nlines"]
    for i, l in enumerate(txt.splitlines(), start=1):
        try:
            store.index_span(win, json.loads(l)["span"], i)
        except Exception:
            continue
    store.commit_db()
    counts["met"] = store.add_artifact(f"met:{win}", "metric_fact", _read(os.path.join(tel, "pool_metrics.jsonl")), window=win, ledger_seq=ledger_seq)["nlines"]
    counts["prof"] = store.add_artifact(f"prof:{win}", "profile_frame", _read(os.path.join(tel, "profile.txt")), window=win, ledger_seq=ledger_seq)["nlines"]
    counts["k6"] = store.add_artifact(f"k6:{win}", "k6_record", k6_text(window_dir), window=win, ledger_seq=ledger_seq)["nlines"]
    return counts


def completeness(counts_by_win: dict[str, dict]) -> dict:
    """Gate G3: k6 metrics, traces, app logs, DB logs, resource metrics present for both windows."""
    missing = []
    for win in ("base", "cand"):
        c = counts_by_win.get(win, {})
        for key, label in REQUIRED.items():
            if not c.get(key):
                missing.append(f"{win}: {label} empty or absent")
    return {"passed": not missing, "missing": missing}
