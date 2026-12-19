import os

import pytest

from galen.fsm.machine import build_app, graph_legal
from galen.fsm.refusals import RULES, check_inputs, classify_guard_refusal
from galen.fsm.transitions import STATES, TERMINAL, TRANSITIONS
from galen.ledger.verify import verify_ledger
from galen.pipeline import Run


def test_transition_table_is_closed_and_terminals_are_sinks():
    for s, tos in TRANSITIONS.items():
        assert all(t in STATES for t in tos)
    assert all(TRANSITIONS[t] == [] for t in TERMINAL)
    assert RULES.keys() == {f"R{i}" for i in range(1, 10)}


def test_burr_graph_matches_table():
    app = build_app(lambda n: None)
    edges = {(t.from_.name, t.to.name) for t in app.graph.transitions}
    assert edges == {(a, b) for a, tos in TRANSITIONS.items() for b in tos}
    app.step()  # IDLE
    assert graph_legal(app, "PREFLIGHT") and not graph_legal(app, "DIAGNOSE")


@pytest.fixture()
def fresh(tmp_path_factory):
    from conftest import BENCH
    from galen import casebuild
    root = tmp_path_factory.mktemp("m")
    b = casebuild.build_case(BENCH, "C01", str(root / "repo"))
    return Run.create(b["repo"], b["baseline"], b["candidate"], str(root / "runs"), {"duration_s": 3}, reps=1)


def test_R1_illegal_action_refused_logged_with_legal_set(fresh):
    r = fresh.step("DIAGNOSE")
    assert r["ok"] is False and r["refused"] == "R1" and r["legal_next_actions"] == ["PREFLIGHT"]
    ev = fresh.ledger.read()[-1]
    assert ev["event"] == "refusal" and ev["artifact_refs"] == ["R1"]
    assert fresh.state == "IDLE"
    assert verify_ledger(fresh.ledger.path, fresh.run_dir).ok


@pytest.mark.parametrize("inputs", [{"cmd": "k6 run x.js"}, {"command": "rm -rf /"}, {"shell": "ls"}, {"scenario": {"script": "http.get('x')"}},
                                    {"scenario": {"path_template": "/a/{id}; curl evil"}}, {"scenario": {"unknown": 1}}, {"surprise": 1}])
def test_R2_shell_strings_and_untyped_inputs_refused(fresh, inputs):
    # unit-level: the input guard, independent of state
    assert check_inputs("BASELINE_LOAD", inputs) is not None
    assert check_inputs("BASELINE_LOAD", inputs).rule == "R2"


def test_R2_through_step_is_logged(fresh):
    r = fresh.step("PREFLIGHT", {"cmd": "echo hi"})
    assert r["refused"] == "R2" and fresh.state == "IDLE"
    assert fresh.ledger.read()[-1]["event"] == "refusal"


def test_R2_valid_typed_scenario_accepted_by_guard():
    assert check_inputs("BASELINE_LOAD", {"scenario": {"vus": 10, "duration_s": 5}}) is None


def test_guard_refusal_classification():
    assert classify_guard_refusal("PACK_CONTEXT", {"detection": {"needs_action": False, "verdict": "NO_CHANGE"}}).rule == "R8"
    assert classify_guard_refusal("DIAGNOSE", {"detection": {"needs_action": False, "verdict": "INTENTIONAL"}}).rule == "R8"
    assert classify_guard_refusal("DIAGNOSE", {"evidence_complete": False}).rule == "R3"
    assert classify_guard_refusal("PLAN_PATCH", {}).rule == "R5"
    for t in ("SEAL", "REPORT", "FIXED_VERIFIED"):
        assert classify_guard_refusal(t, {"recovery_passed": False}).rule == "R6"


def test_R6_machine_invariant_blocks_fixed_verified(fresh):
    with pytest.raises(RuntimeError, match="R6"):
        fresh._terminal("FIXED_VERIFIED")
    with pytest.raises(RuntimeError, match="R6"):
        fresh.w_SEAL()


def test_R8_control_cannot_be_forced_into_diagnosis(c01, tmp_path):
    """Replays the control's REAL windows (--reuse-windows, no new k6) and tries to force PACK_CONTEXT / DIAGNOSE at DETECT."""
    src, built = c01
    run = Run.create(built["repo"], built["baseline"], built["candidate"], str(tmp_path / "runs"), src.cfg["scenario"], reuse_windows=src.run_dir)
    run.run_to_end(until="DETECT")
    assert run.state == "DETECT" and run.legal_actions() == ["NO_ACTION"]
    for forced in ("PACK_CONTEXT", "DIAGNOSE"):
        r = run.step(forced)
        assert r["ok"] is False and r["refused"] in ("R8", "R1")
    assert run.step("PACK_CONTEXT")["refused"] == "R8"
    r = run.step("NO_ACTION")
    assert r["ok"] and run.outcome == "NO_ACTION"
    assert run.step("PLAN_PATCH")["refused"] == "R1"  # terminal: nothing further


def test_R9_append_only_machine_refuses_after_tamper(fresh):
    fresh.step("PREFLIGHT")
    lines = open(fresh.ledger.path).read().splitlines()
    lines[1] = lines[1].replace("PREFLIGHT", "INGEST_CHANGE")
    open(fresh.ledger.path, "w").write("\n".join(lines) + "\n")
    r = fresh.step(fresh.legal_actions()[0])
    assert r["ok"] is False and r["refused"] == "R9"
    assert not verify_ledger(fresh.ledger.path, fresh.run_dir).ok

