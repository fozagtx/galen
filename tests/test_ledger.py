import json
import os
import shutil

import pytest

from galen.ledger.chain import GENESIS, Ledger, LedgerCorrupt
from galen.ledger.verify import verify_ledger


def build(tmp_path, n=6):
    L = Ledger(str(tmp_path), "run_t")
    L.append("run_opened", "orchestrator", None, "IDLE", {"a": 1})
    L.append("transition", "driver", "IDLE", "PREFLIGHT")
    L.append("transition", "driver", "PREFLIGHT", "INGEST_CHANGE", artifacts=[L.put_artifact("x.json", '{"k": 1}')])
    L.append("gate_passed", "gate", "INGEST_CHANGE", "INGEST_CHANGE", {"g": "G1"})
    L.append("transition", "driver", "INGEST_CHANGE", "SCOPE_ENDPOINTS")
    L.append("transition", "driver", "SCOPE_ENDPOINTS", "BUILD_TARGET")
    return L


def lines(L):
    return open(L.path).read().splitlines()


def write(L, ls):
    open(L.path, "w").write("\n".join(ls) + "\n")


def test_valid_chain(tmp_path):
    L = build(tmp_path)
    v = verify_ledger(L.path, str(tmp_path))
    assert v.ok and v.checked == 6 and v.head == L.head and v.final_state == "BUILD_TARGET"
    assert json.loads(lines(L)[0])["prev_hash"] == GENESIS


def test_tamper_edit_reports_first_bad_record(tmp_path):
    L = build(tmp_path)
    ls = lines(L)
    e = json.loads(ls[2]); e["actor"] = "attacker"; ls[2] = json.dumps(e, sort_keys=True)
    write(L, ls)
    v = verify_ledger(L.path, str(tmp_path))
    assert not v.ok and v.first_bad_seq == 3 and "edited" in v.reason


def test_tamper_delete_middle(tmp_path):
    L = build(tmp_path)
    ls = lines(L); del ls[2]
    write(L, ls)
    v = verify_ledger(L.path, str(tmp_path))
    assert not v.ok and v.first_bad_seq == 3


def test_tamper_reorder(tmp_path):
    L = build(tmp_path)
    ls = lines(L); ls[1], ls[2] = ls[2], ls[1]
    write(L, ls)
    v = verify_ledger(L.path, str(tmp_path))
    assert not v.ok and v.first_bad_seq == 2


def test_tail_truncation_detected_via_head(tmp_path):
    L = build(tmp_path)
    write(L, lines(L)[:-1])
    v = verify_ledger(L.path, str(tmp_path))
    assert not v.ok and "head" in v.reason
    assert not verify_ledger(L.path, str(tmp_path), expected_head=L.head).ok


def test_artifact_tamper(tmp_path):
    L = build(tmp_path)
    open(os.path.join(str(tmp_path), "artifacts", "x.json"), "w").write('{"k": 2}')
    v = verify_ledger(L.path, str(tmp_path))
    assert not v.ok and v.first_bad_seq == 3 and "artifact" in v.reason


def test_illegal_transition_replay(tmp_path):
    L = Ledger(str(tmp_path), "r")
    L.append("run_opened", "o", None, "IDLE")
    L.append("transition", "driver", "IDLE", "DIAGNOSE")  # not in the legal table; the chain itself is intact
    v = verify_ledger(L.path, str(tmp_path))
    assert not v.ok and v.first_bad_seq == 2 and "illegal transition" in v.reason


def test_transition_from_wrong_state(tmp_path):
    L = Ledger(str(tmp_path), "r")
    L.append("run_opened", "o", None, "IDLE")
    L.append("transition", "d", "IDLE", "PREFLIGHT")
    L.append("transition", "d", "IDLE", "PREFLIGHT")
    v = verify_ledger(L.path, str(tmp_path))
    assert not v.ok and v.first_bad_seq == 3


def test_append_refused_on_tampered_chain(tmp_path):
    L = build(tmp_path)
    ls = lines(L); ls[-1] = ls[-1].replace("BUILD_TARGET", "BASELINE_LOAD")
    write(L, ls)
    with pytest.raises(LedgerCorrupt):
        L.append("transition", "driver", "BUILD_TARGET", "BASELINE_LOAD")


def test_reopen_continues_chain(tmp_path):
    L = build(tmp_path)
    L2 = Ledger(str(tmp_path), "run_t")
    L2.append("transition", "driver", "BUILD_TARGET", "BASELINE_LOAD")
    assert verify_ledger(L2.path, str(tmp_path)).ok
