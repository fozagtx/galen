"""evidence_refs verifier: every error code, G5 diversity, whole-finding rejection, and integrity against a tampered blob.
Refs are looked up in the REAL evidence store of the real P03 run."""
import os
import shutil

import pytest

from galen.evidence.store import EvidenceStore
from galen.verify import evidence_refs as ER


def find(store, aid, needle):
    for i, l in enumerate(store.lines(aid), start=1):
        if needle in l:
            return i
    raise AssertionError(needle)


@pytest.fixture()
def R(p03):
    run, _ = p03
    s, c8 = run.store, run.cfg["cand_sha"][:8]
    n = find(s, "log:cand:orders", "pool acquire timeout")
    f = find(s, f"src:orders/service.py@{c8}", "stock = fetch_stock(row[1])")
    w = find(s, f"src:orders/service.py@{c8}", "with POOL.acquire() as conn:")
    hunk = s.db.execute("SELECT ref_id FROM hunks WHERE file='config/orders.toml'").fetchone()[0]
    fact = next(x for x in s.facts() if x["key"] == "delta:p99")
    return {"store": s, "run": run,
            "log": {"ref_id": f"LOG-cand-orders-{n:08d}", "kind": "log_line", "quote": "pool acquire timeout"},
            "src": {"ref_id": f"SRC-orders/service.py@{c8}#L{w}-L{f}", "kind": "source_range", "quote": "stock = fetch_stock(row[1])"},
            "diff": {"ref_id": hunk, "kind": "diff_hunk", "quote": "-pool_size = 20"},
            "fact": {"ref_id": "FACT-" + fact["fact_id"], "kind": "metric_fact", "quote": fact["text"].split(" (")[0].split(" ", 1)[1]},
            "nlines_src": len(s.lines(f"src:orders/service.py@{c8}")), "c8": c8}


def codes(store, ref):
    return [e.code for e in ER.check_ref(store, ref)]


def test_valid_refs_pass(R):
    for k in ("log", "src", "diff", "fact"):
        assert codes(R["store"], R[k]) == [], k


def test_REF_NOT_FOUND(R):
    for rid in ("LOG-cand-orders-99999999", "garbage", "SPAN-cand-deadbeef", "COMMIT-0123456789ab", "SRC-nope.py@" + R["c8"] + "#L1-L2", "FACT-F-999"):
        assert codes(R["store"], {**R["log"], "ref_id": rid}) == ["REF_NOT_FOUND"], rid


def test_KIND_MISMATCH(R):
    assert codes(R["store"], {**R["log"], "kind": "span"}) == ["KIND_MISMATCH"]


def test_QUOTE_MISMATCH_and_normalization(R):
    assert codes(R["store"], {**R["log"], "quote": "pool acquire succeeded"}) == ["QUOTE_MISMATCH"]
    assert codes(R["store"], {**R["log"], "quote": "pool   acquire\n timeout"}) == []  # whitespace-normalized exact substring
    assert codes(R["store"], {**R["src"], "quote": "   42| stock = fetch_stock(row[1])"}) == []  # pasted line numbers tolerated


def test_LOCATION_INVALID(R):
    n = R["nlines_src"]
    assert codes(R["store"], {**R["src"], "ref_id": f"SRC-orders/service.py@{R['c8']}#L{n + 50}-L{n + 60}", "quote": ""}) == ["LOCATION_INVALID"]
    assert codes(R["store"], {**R["src"], "ref_id": f"SRC-orders/service.py@{R['c8']}#L0-L3", "quote": ""}) == ["LOCATION_INVALID"]


def test_OUT_OF_WINDOW(R):
    n = R["log"]["ref_id"].rsplit("-", 1)[1]
    assert codes(R["store"], {**R["log"], "ref_id": f"LOG-patched-orders-{n}"}) == ["OUT_OF_WINDOW"]
    s = R["store"]
    w = s.window("cand")
    s.set_window("cand", w[0] + 1e6, w[1] + 1e6)  # record timestamps now fall outside the recorded window
    try:
        assert codes(s, R["log"]) == ["OUT_OF_WINDOW"]
    finally:
        s.set_window("cand", *w)


def test_FACT_MISMATCH(R):
    assert codes(R["store"], {**R["fact"], "quote": "delta p99 candidate/baseline ratio=0.50"}) == ["FACT_MISMATCH"]


def test_HASH_MISMATCH_supplied_and_stored_blob(R, tmp_path):
    assert codes(R["store"], {**R["log"], "sha256": "0" * 64}) == ["HASH_MISMATCH"]
    dst = tmp_path / "evidence"
    shutil.copytree(os.path.join(R["run"].run_dir, "evidence"), dst)  # private copy; the run's store is untouched
    s2 = EvidenceStore(str(dst))
    a = s2.artifact("log:cand:orders")
    with open(s2.blob_path(a["sha256"]), "ab") as f:
        f.write(b"tampered")
    assert "HASH_MISMATCH" in codes(s2, R["log"])


def hyp(R, refs, top=None):
    return {"hypothesis_id": "H", "evidence_refs": top if top is not None else refs,
            "causal_chain": [{"hop": 1, "statement": "s", "evidence_refs": refs}],
            "root_cause": {"location_ref": R["src"], "introduced_by": "x", "explanation": "y"}}


def test_finding_verified_when_all_refs_good_and_two_classes(R):
    r = ER.verify_finding(R["store"], hyp(R, [R["log"], R["src"], R["diff"]]))
    assert r["status"] == "verified" and r["errors"] == []


def test_one_bad_ref_rejects_whole_finding_with_reasons(R):
    bad = {**R["log"], "ref_id": "LOG-cand-orders-99999999"}
    good = hyp(R, [R["log"], R["src"]])
    good["hypothesis_id"] = "GOOD"
    broken = hyp(R, [R["log"], R["src"], bad])
    res = ER.verify_submission(R["store"], [broken, good])
    assert res["rejected"] == ["H"] and res["verified"] == ["GOOD"]
    first = res["results"][0]
    assert first["status"] == "rejected_unverified" and first["errors"][0]["code"] == "REF_NOT_FOUND"
    assert "REF_NOT_FOUND" in ER.format_rejections(res)


def test_G5_needs_two_artifact_classes_and_two_refs(R):
    same_class = ER.verify_finding(R["store"], hyp(R, [R["log"]], top=[R["log"], dict(R["log"])]))
    assert same_class["errors"][0]["code"] == "G5_DIVERSITY"
    one = ER.verify_finding(R["store"], hyp(R, [R["log"]], top=[R["log"]]))
    assert one["errors"][0]["code"] == "G5_DIVERSITY"


def test_all_shared_codes_present():
    shared = {"REF_NOT_FOUND", "HASH_MISMATCH", "KIND_MISMATCH", "QUOTE_MISMATCH", "LOCATION_INVALID", "OUT_OF_WINDOW", "FACT_MISMATCH"}
    assert shared == set(ER.CODES)
