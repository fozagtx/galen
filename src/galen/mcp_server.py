"""Galen MCP server: the integrity boundary. Official MCP Python SDK (FastMCP); stdio and streamable HTTP.

Role allowlists are built from a decorator (@tool_access), so the exposed tool surface cannot drift from the code.
The driver sees `step` and read-only tools. Internal Savant roles (diagnostician, challenger, patcher) return structured JSON
that the server validates (schema + evidence_refs verifier) before it touches the run. `search_evidence` exists only for the
baseline arms B-D and is disabled for arm A.
"""
from __future__ import annotations

import json
import os

from mcp.server.fastmcp import FastMCP

from .evidence.store import EvidenceStore
from .ledger.verify import verify_ledger
from .pipeline import Run
from .doctor import run_doctor
from .fsm.refusals import Refusal, check_inputs

TOOLS: dict[str, tuple] = {}
READ_ROLES = {"driver", "readonly", "diagnostician", "challenger", "patcher", "baseline"}


def tool_access(*roles: str):
    def deco(fn):
        TOOLS[fn.__name__] = (fn, set(roles))
        return fn
    return deco


class Session:
    runs_dir = ".galen/runs"
    arm = "A"
    run: Run | None = None


def _need_run():
    if Session.run is None:
        return {"ok": False, "error": "no run yet: call step(action='START', inputs={repo, baseline, candidate})"}
    return None


@tool_access("driver")
def step(action: str, inputs: dict | None = None) -> dict:
    """Advance the governed machine by one legal action. Illegal actions are refused, logged, and answered with the legal next actions."""
    if Session.run is None:
        if action != "START":
            return {"ok": False, "refused": "R1", "reason": "no run open; the only legal action is START", "legal_next_actions": ["START"]}
        r = check_inputs("START", inputs)
        if r:
            return {"ok": False, "refused": r.rule, "reason": r.reason, "legal_next_actions": ["START"]}
        try:
            Session.run = Run.create(inputs["repo"], inputs.get("baseline", "HEAD~1"), inputs.get("candidate", "HEAD"), Session.runs_dir,
                                     inputs.get("scenario"), reps=int(inputs.get("reps", 5)), target_dir=inputs.get("target_dir", ""))
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}
        return {"ok": True, **Session.run.get_state()}
    return {**Session.run.step(action, inputs), **{k: v for k, v in Session.run.get_state().items() if k in ("outcome", "outcome_detail")}}


@tool_access(*READ_ROLES)
def get_state() -> dict:
    """State, legal next actions and budgets."""
    return _need_run() or Session.run.get_state()


@tool_access(*READ_ROLES)
def get_ledger(start_seq: int = 1, limit: int = 100) -> dict:
    """Read ledger records."""
    return _need_run() or {"entries": [e for e in Session.run.ledger.read() if e["seq"] >= start_seq][:limit]}


@tool_access(*READ_ROLES)
def verify_ledger_tool(run_dir: str | None = None) -> dict:
    """Recompute the hash chain, re-hash artifacts and replay transitions; reports the first bad record."""
    d = run_dir or (Session.run.run_dir if Session.run else None)
    if not d:
        return {"ok": False, "error": "no run"}
    return verify_ledger(os.path.join(d, "ledger.jsonl"), d).as_dict()


@tool_access(*READ_ROLES)
def doctor() -> dict:
    """Runtime checks (k6, git, docker, disk, ledger integrity of all runs, API key presence)."""
    return run_doctor(Session.runs_dir)


@tool_access(*READ_ROLES)
def get_evidence(ref_id: str) -> dict:
    """Fetch one evidence item by ref."""
    if (n := _need_run()):
        return n
    r = Session.run.store.resolve(ref_id)
    return {"found": False, "ref_id": ref_id} if not r else {"found": True, "ref_id": ref_id, "kind": r.kind, "text": r.text[:8000], "sha256": r.sha256}


@tool_access("baseline")
def search_evidence(query: str, k: int = 5) -> dict:
    """Retrieval for baseline arms B-D only (FTS5 4K chunks). Disabled for arm A."""
    if Session.arm == "A":
        return {"ok": False, "refused": "R1", "reason": "search_evidence is disabled for arm A (full-context)"}
    if (n := _need_run()):
        return n
    from .baselines import common
    from .baselines.fts5_4k import Fts5Index
    r = Session.run
    texts, _ = common.corpus(r.store, r.cfg["base_sha"], r.cfg["cand_sha"], r.ctx.get("scope", {}), r.ctx.get("detection", {}))
    return {"chunks": [c.render() for c in Fts5Index(texts).search(query, k)]}


def _submit(kind: str, state: str, payload: dict) -> dict:
    if (n := _need_run()):
        return n
    r = Session.run
    if r.state != state:
        return {"ok": False, "refused": "R1", "reason": f"submit_{kind} is only accepted in {state}; current state is {r.state}"}
    return getattr(r, f"submit_{kind}")(payload)


@tool_access("diagnostician")
def submit_diagnosis(payload: dict) -> dict:
    """Hypotheses with causal chains and refs. Validated by schema and the evidence_refs verifier."""
    return _submit("diagnosis", "DIAGNOSE", payload)


@tool_access("challenger")
def submit_challenge(payload: dict) -> dict:
    """Counter-evidence per hypothesis."""
    return _submit("challenge", "ALTERNATIVE_NARRATIVE", payload)


@tool_access("patcher")
def submit_patch(payload: dict) -> dict:
    """Structured edits tied to the accepted cause."""
    return _submit("patch", "PLAN_PATCH", payload)


@tool_access("driver")
def render_report(out: str | None = None) -> dict:
    """Render the static HTML report for the current run."""
    if (n := _need_run()):
        return n
    from .report.render import render_report as rr
    out = out or os.path.join(Session.run.run_dir, "report.html")
    return {"ok": True, "path": rr(Session.run.run_dir, out)}


@tool_access("driver")
def run_benchmark(suite: str = "bench/suite.yaml", arms: str = "A,B,C,D,E", repeat: int = 3) -> dict:
    """Run the benchmark arms (long; real k6 runs; model-dependent parts are BLOCKED without SUBQ_API_KEY)."""
    from .bench.run_bench import run_bench
    return {"exit_code": run_bench(suite, arms.split(","), repeat, "bench/results")}


def tools_for_role(role: str, arm: str = "A") -> list[str]:
    names = [n for n, (_, roles) in TOOLS.items() if role in roles]
    if arm == "A":
        names = [n for n in names if n != "search_evidence"]
    return sorted(names)


def build_server(role: str = "driver", runs_dir: str = ".galen/runs", arm: str = "A", host: str = "127.0.0.1", port: int = 8765) -> FastMCP:
    Session.runs_dir, Session.arm = runs_dir, arm
    mcp = FastMCP("galen-mcp", host=host, port=port)
    for name in tools_for_role(role, arm):
        fn = TOOLS[name][0]
        mcp.tool(name="verify_ledger" if name == "verify_ledger_tool" else name)(fn)
    return mcp


def serve(transport: str, role: str, runs_dir: str, host: str, port: int, arm: str = "A") -> None:
    build_server(role, runs_dir, arm, host, port).run(transport=transport)
