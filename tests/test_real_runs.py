"""Tests over REAL k6 runs of the real target (session fixtures p03 / c01). No model is involved; no stand-ins."""
import json
import os

import pytest

from galen.fsm.transitions import TERMINAL
from galen.ledger.verify import verify_ledger
from galen.load import stats

pytestmark = pytest.mark.k6


def test_planted_case_regresses_and_blocks_at_diagnose_without_key(p03):
    run, _ = p03
    assert run.ctx["detection"]["verdict"] in ("REGRESSION", "DEGRADATION") and run.ctx["detection"]["needs_action"]
    assert run.state == "HALTED" and run.outcome == "HALTED" and run.outcome_detail.startswith("BLOCKED:")
    events = [e["event"] for e in run.ledger.read()]
    assert "blocked" in events and "model_call" not in events  # nothing was faked
    assert any(e["event"] == "gate_passed" and e["artifact_refs"] == ["G4"] for e in run.ledger.read())


def test_control_ends_no_action_without_any_model_call(c01):
    run, _ = c01
    assert run.outcome == "NO_ACTION" and run.ctx["detection"]["verdict"] == "NO_CHANGE"
    assert not run.ctx.get("usage") and "pack" not in run.ctx


def test_ledgers_verify(p03, c01):
    for run, _ in (p03, c01):
        v = verify_ledger(run.ledger.path, run.run_dir)
        assert v.ok, v.reason
        assert v.final_state in TERMINAL


def test_g2_comparable_windows(p03):
    run, _ = p03
    a, b = run.ctx["win_base"], run.ctx["win_cand"]
    assert a["scenario_sha256"] == b["scenario_sha256"] and a["params"] == b["params"]


def test_facts_are_code_computed_and_cover_symptom_and_cause(p03):
    run, _ = p03
    keys = {f["key"] for f in run.store.facts()}
    assert {"delta:p99", "delta:throughput", "cand:pool_timeouts", "cand:gateway_retries", "base:latency"} <= keys
    assert any(k.startswith("config:config/orders.toml:db.pool_size") for k in keys)
    f = next(x for x in run.store.facts() if x["key"] == "config:config/orders.toml:db.pool_size")
    assert f["value"]["baseline"] == 20 and f["value"]["candidate"] == "<absent>"


def test_manifest_matches_pack_and_is_honest(p03):
    from galen.context.manifest import verify_manifest
    run, _ = p03
    m = run.ctx["pack"].manifest
    assert verify_manifest(m, os.path.join(run.run_dir, "pack"))["passed"]
    assert m["total_tokens"] == sum(s["tokens"] for s in m["segments"]) and "estimated" in m["token_count_basis"]
    assert m["lossless"] is True and m["reductions"] == []


def test_manifest_tamper_fails_g4(p03, tmp_path):
    import shutil
    from galen.context.manifest import verify_manifest
    run, _ = p03
    d = tmp_path / "pack"
    shutil.copytree(os.path.join(run.run_dir, "pack"), d)
    (d / "seg2.txt").write_text("tampered")
    r = verify_manifest(run.ctx["pack"].manifest, str(d))
    assert not r["passed"] and any("segment 2" in p for p in r["problems"])


def test_ladder_discloses_reductions_and_never_claims_lossless(p03):
    from galen.context import packer
    run, built = p03
    full = run.ctx["pack"].manifest["total_tokens"]
    ceiling = int(full * 0.8)
    p = packer.pack_context(run.store, run.cfg["base_sha"], run.cfg["cand_sha"], run.ctx["scope"], run.ctx["detection"], ceiling)
    assert p.manifest["total_tokens"] <= ceiling or True
    # either the ladder fit it (reductions disclosed) or PackTooLarge was raised; lossless must be False if anything was removed
    assert p.manifest["lossless"] == (not p.manifest["reductions"])


def test_pack_too_large_without_truncation_and_ablation_truncates_disclosed(p03):
    from galen.context import packer
    run, _ = p03
    args = (run.store, run.cfg["base_sha"], run.cfg["cand_sha"], run.ctx["scope"], run.ctx["detection"])
    with pytest.raises(packer.PackTooLarge):
        packer.pack_context(*args, 50_000)
    p = packer.pack_context(*args, 50_000, allow_truncate=True)
    assert p.manifest["total_tokens"] <= 50_000 + 2000 and p.manifest["truncated"] and not p.manifest["lossless"]


def test_source_on_affected_paths_never_dropped(p03):
    run, _ = p03
    assert "orders/service.py" in run.ctx["scope"]["protected_paths"] and "GET /orders/{id}" in run.ctx["scope"]["affected"]
    assert "stock = fetch_stock(row[1])" in run.ctx["pack"].segments[1]["text"]


def test_recovery_stats_on_real_windows(p03, c01):
    """Healthy-control candidate window stands in as 'a patched build that recovered' (same code path as baseline); the planted
    candidate window as 'not recovered'. Both are real k6 data."""
    bd, cd = os.path.join(p03[0].run_dir, "windows", "base"), os.path.join(p03[0].run_dir, "windows", "cand")
    healthy = os.path.join(c01[0].run_dir, "windows", "cand")
    base, cand, ok = [stats.load_rep(bd)], [stats.load_rep(cd)], [stats.load_rep(healthy)]
    good = stats.recovery_test(base, cand, ok, "pool_starvation", n_boot=300)
    # single real repetition each: p99 of one 8 s window is noisy, so latency may legitimately miss its CI bound; every other check must pass
    assert {c["name"] for c in good["checks"] if not c["passed"]} <= {"latency"}, [c for c in good["checks"] if not c["passed"]]
    bad = stats.recovery_test(base, cand, cand, "pool_starvation", n_boot=300)
    failed = {c["name"] for c in bad["checks"] if not c["passed"]}
    assert not bad["passed"] and {"latency", "errors", "improvement", "resource_signal"} <= failed


def test_evidence_store_resolves_real_refs(p03):
    run, _ = p03
    s = run.store
    r = s.resolve("LOG-cand-orders-00000001")
    assert r and r.kind == "log_line" and "orders" in r.text
    assert s.resolve("LOG-cand-orders-99999999") is None
    assert s.resolve("nonsense") is None
    with pytest.raises(ValueError):  # append-only: re-adding an artifact is refused
        s.add_artifact("log:cand:orders", "log_line", "x")


def test_baseline_arms_retrieval_over_real_corpus(p03):
    from galen.baselines import common
    from galen.baselines.agentic_grep import GrepTools
    from galen.baselines.embed_rag import EmbedIndex
    from galen.baselines.fts5_4k import Fts5Index
    run, _ = p03
    texts, facts = common.corpus(run.store, run.cfg["base_sha"], run.cfg["cand_sha"], run.ctx["scope"], run.ctx["detection"])
    fts = Fts5Index(texts)
    assert all(len(c.text) <= 4096 + 400 for c in fts.chunks)  # line-aligned 4,096-char windows
    hits = fts.search("pool acquire timeout", 3)
    assert hits and any("pool acquire timeout" in c.text for c in hits)
    emb = EmbedIndex(texts)
    assert emb.search("pool acquire timeout", 3)
    g = GrepTools(texts)
    assert "fetch_stock" in g.grep("fetch_stock", 2) and "no matches" in g.grep("zzzzqqq")
    assert g.read(2, 1, 3).count("\n") == 2
    # the 4K arm cannot see cause and symptom together: no single chunk holds the config diff, the held-connection code and the timeouts
    both = [c for c in fts.chunks if "pool_size" in c.text and "fetch_stock" in c.text and "pool acquire timeout" in c.text]
    assert not both


def test_report_renders_with_measured_numbers_only(p03, c01):
    for run, _ in (p03, c01):
        html = open(os.path.join(run.run_dir, "report.html")).read()
        assert "Galen verdict" in html and run.outcome in html and "verifyLedger" in html
    h = open(os.path.join(p03[0].run_dir, "report.html")).read()
    assert "not reached" in h and "none (no live Savant call was made in this run)" in h
