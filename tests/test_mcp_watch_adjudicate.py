import asyncio
import json
import os
import sys

from galen import adjudicate as adj
from galen.change import endpoint_scope
from galen.mcp_server import tools_for_role
from galen.watch import evaluate_head


def test_role_allowlists_come_from_decorator():
    assert set(tools_for_role("driver")) >= {"step", "get_state", "get_ledger", "verify_ledger_tool", "doctor", "get_evidence", "render_report", "run_benchmark"}
    assert "submit_diagnosis" not in tools_for_role("driver") and "submit_patch" not in tools_for_role("driver")
    assert "step" not in tools_for_role("diagnostician") and "submit_diagnosis" in tools_for_role("diagnostician")
    assert "submit_challenge" in tools_for_role("challenger") and "submit_patch" in tools_for_role("patcher")
    assert "search_evidence" not in tools_for_role("baseline", arm="A")
    assert "search_evidence" in tools_for_role("baseline", arm="B") and "search_evidence" not in tools_for_role("driver", arm="B")


def test_stdio_server_end_to_end_driver_surface(tmp_path):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def go():
        params = StdioServerParameters(command=sys.executable, args=["-m", "galen.cli", "--runs-dir", str(tmp_path), "mcp", "--transport", "stdio"],
                                       env={**os.environ, "SUBQ_API_KEY": ""})
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                names = {t.name for t in (await s.list_tools()).tools}
                assert "step" in names and "submit_diagnosis" not in names and "search_evidence" not in names
                st = json.loads((await s.call_tool("get_state", {})).content[0].text)
                assert st["ok"] is False  # no run yet
                ref = json.loads((await s.call_tool("step", {"action": "DIAGNOSE"})).content[0].text)
                assert ref["refused"] == "R1"
                ref2 = json.loads((await s.call_tool("step", {"action": "START", "inputs": {"repo": ".", "cmd": "echo hi"}})).content[0].text)
                assert ref2["refused"] == "R2"
                d = json.loads((await s.call_tool("doctor", {})).content[0].text)
                assert any(c["name"] == "k6" for c in d["checks"])
    asyncio.run(go())


def test_watch_triggers_only_on_relevant_files(tmp_path):
    from conftest import BENCH
    from galen import casebuild
    b = casebuild.build_case(BENCH, "P03", str(tmp_path / "r"))
    head, go, files = evaluate_head(b["repo"], b["baseline"], None)
    assert go and "config/orders.toml" in files
    assert evaluate_head(b["repo"], b["baseline"], head)[1] is False  # already seen
    assert endpoint_scope.touches_trigger(["orders/service.py"]) and endpoint_scope.touches_trigger(["pyproject.toml"])
    assert not endpoint_scope.touches_trigger(["README.md", "docs/guide.md"])


def _h(i, conf=0.9, refs=3, kinds=("log_line", "source_range", "config_key")):
    return {"hypothesis_id": i, "confidence": conf, "evidence_refs": [{"ref_id": f"R{j}", "kind": kinds[j % len(kinds)]} for j in range(refs)]}


def _c(i, verdict="stands", temporal=True, in_base=False, attributed=True, benign=True, alts=()):
    return {"hypothesis_id": i, "verdict": verdict, "counter_case": "cc", "coverage_audit": ["x"], "alternative_chains": list(alts),
            "benign_explanations": [{"explanation": "warm-up", "ruled_out": benign, "evidence_refs": []}],
            "temporal_precedence": {"holds": temporal}, "baseline_contrast": {"cause_present_in_baseline": in_base},
            "diff_attribution": {"changed_by_candidate_or_history": attributed}}


def test_adjudication_table():
    ids = {"H1"}
    d = adj.adjudicate([_h("H1")], [_c("H1")], ids, set(), 2)
    assert d["decision"] == "PLAN_PATCH" and d["accepted"] == "H1"
    # code-side downgrades make the adversarial phase change outcomes
    d = adj.adjudicate([_h("H1", refs=2, kinds=("log_line", "source_range"))], [_c("H1", in_base=True)], ids, set(), 2)
    assert d["rows"][0]["effective_verdict"] == "weakened" and d["decision"] == "DIAGNOSE"  # < 3 refs: revision loop
    d = adj.adjudicate([_h("H1", refs=3)], [_c("H1", in_base=True)], ids, set(), 2)
    assert d["decision"] == "PLAN_PATCH"  # weakened but >= 3 refs, 2 classes, temporal precedence holds
    d = adj.adjudicate([_h("H1", refs=3)], [_c("H1", temporal=False)], ids, set(), 2)
    assert d["decision"] == "DIAGNOSE"  # weakened without temporal precedence
    d = adj.adjudicate([_h("H1")], [_c("H1", verdict="refuted")], ids, set(), 0)
    assert d["decision"] == "INCONCLUSIVE"
    d = adj.adjudicate([_h("H1")], [_c("H1", verdict="refuted")], ids, set(), 1)
    assert d["decision"] == "DIAGNOSE" and d["revision"]
    alt = _h("A1", conf=0.7)
    d = adj.adjudicate([_h("H1")], [_c("H1", verdict="replaced", alts=[alt])], ids, {"A1"}, 2)
    assert d["decision"] == "PLAN_PATCH" and d["accepted"] == "A1"
    d = adj.adjudicate([_h("H1")], [_c("H1", verdict="replaced", alts=[alt])], ids, set(), 0)
    assert d["decision"] == "INCONCLUSIVE"  # alternative not verified
    d = adj.adjudicate([_h("H1")], [], ids, set(), 0)
    assert d["decision"] == "INCONCLUSIVE" and "no challenge" in d["rows"][0]["notes"][0]  # G6
    d = adj.adjudicate([_h("H1")], [{**_c("H1"), "coverage_audit": []}], ids, set(), 0)
    assert d["decision"] == "INCONCLUSIVE"  # G6: missing coverage audit
    d = adj.adjudicate([_h("H1")], [_c("H1")], set(), set(), 0)
    assert d["decision"] == "INCONCLUSIVE"  # an unverified finding can never be accepted
