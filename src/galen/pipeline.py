"""The governed run: Burr machine + deterministic handlers. Savant is called only in DIAGNOSE, ALTERNATIVE_NARRATIVE, PLAN_PATCH."""
from __future__ import annotations

import datetime
import json
import os
import shutil
import traceback

from . import adjudicate as adj
from .change import endpoint_scope, git_ingest
from .context import packer
from .context.budget import PACK_CEILING
from .context.manifest import verify_manifest
from .detect import detect, needs_action
from .doctor import run_doctor
from .evidence.collectors import core as collectors
from .evidence.facts import compute_facts
from .evidence.store import EvidenceStore
from .fsm import gates as G
from .fsm.machine import advance, build_app, graph_legal
from .fsm.refusals import Refusal, check_inputs, classify_guard_refusal
from .fsm.transitions import DEFAULT_BUDGETS, TERMINAL, TRANSITIONS
from .ledger.chain import Ledger, LedgerCorrupt
from .ledger.verify import verify_ledger
from .load import stats
from .load.k6_runner import run_window
from .load.scenario_scaffold import ScenarioParams, ScenarioError, scenario_hash
from .patch import apply as papply
from .patch import build_test
from .savant import prompts
from .savant.client import FatalSavantError, MissingApiKey, SavantError, SchemaViolation, make_client
from .savant.schemas import CHALLENGE_SCHEMA, DIAGNOSIS_SCHEMA, PATCH_SCHEMA, validate
from .util import canonical_json, estimate_tokens, sha256_text
from .verify import evidence_refs as ER
from .verify import patch_scope


def new_run_id(runs_dir: str) -> str:
    base = "run_" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S")
    i, rid = 0, base
    while os.path.exists(os.path.join(runs_dir, rid)):
        i += 1
        rid = f"{base}_{i}"
    return rid


class Run:
    def __init__(self, run_dir: str, cfg: dict, client=None):
        self.run_dir, self.cfg = run_dir, cfg
        self.external = set(cfg.get("external", []))  # roles whose JSON is supplied through submit_* (e.g. an MCP agent), not Savant
        self.run_id = cfg["run_id"]
        self.ledger = Ledger(run_dir, self.run_id)
        self.store = EvidenceStore(os.path.join(run_dir, "evidence"))
        self.client = client or make_client()
        self.state = "IDLE"
        self.outcome: str | None = None
        self.outcome_detail = ""
        self.ctx: dict = {"allowed": ["PREFLIGHT"], "budgets": dict(DEFAULT_BUDGETS), "diag_calls": 0, "an_calls": 0,
                          "patch_attempts": 0, "revisions": 0, "recovery_passed": False}
        self.app = build_app(self._work)
        self.app.step()  # IDLE work: opens the ledger
        self.step_log: list[dict] = []

    # ---------------------------------------------------------------- construction
    @classmethod
    def create(cls, repo: str, baseline: str, candidate: str, runs_dir: str, scenario: dict | None = None, reps: int = 5,
               target_dir: str = "", history: int = 5, ceiling: int = PACK_CEILING, reuse_windows: str | None = None,
               need_savant: bool = False, client=None, allow_truncate: bool = False, external: tuple = ()) -> "Run":
        runs_dir = os.path.abspath(runs_dir)
        os.makedirs(runs_dir, exist_ok=True)
        rid = new_run_id(runs_dir)
        run_dir = os.path.join(runs_dir, rid)
        os.makedirs(run_dir)
        params = ScenarioParams(**(scenario or {})).validate()
        cfg = {"run_id": rid, "repo": os.path.abspath(repo), "baseline_ref": baseline, "candidate_ref": candidate,
               "scenario": params.as_dict(), "reps": reps, "target_dir": target_dir, "history": history, "ceiling": ceiling,
               "reuse_windows": reuse_windows, "runs_dir": os.path.abspath(runs_dir), "need_savant": need_savant,
               "allow_truncate": allow_truncate, "external": list(external)}
        return cls(run_dir, cfg, client)

    # ---------------------------------------------------------------- helpers
    def ev(self, event: str, payload=None, actor: str = "machine", artifacts: list | None = None, refs: list | None = None,
           usage: dict | None = None, state_to: str | None = None) -> dict:
        return self.ledger.append(event, actor, self.state, state_to or self.state, payload, refs, artifacts, usage)

    def art(self, name: str, obj) -> dict:
        data = obj if isinstance(obj, (str, bytes)) else json.dumps(obj, indent=1, sort_keys=True, default=str)
        return self.ledger.put_artifact(name, data)

    def gate(self, g: dict, art_name: str | None = None) -> dict:
        arts = [self.art(art_name, g)] if art_name else None
        self.ev("gate_passed" if g["passed"] else "gate_failed", g, actor="gate", artifacts=arts, refs=[g["gate"]])
        return g

    def worktree(self, name: str) -> str:
        return os.path.join(self.run_dir, "worktrees", name)

    def target_root(self, wt: str) -> str:
        return os.path.join(wt, self.cfg["target_dir"]) if self.cfg["target_dir"] else wt

    # ---------------------------------------------------------------- driver surface
    def legal_actions(self) -> list[str]:
        return list(self.ctx["allowed"]) if self.state not in TERMINAL else []

    def get_state(self) -> dict:
        return {"run_id": self.run_id, "state": self.state, "outcome": self.outcome, "outcome_detail": self.outcome_detail,
                "legal_next_actions": self.legal_actions(), "graph_successors": TRANSITIONS.get(self.state, []),
                "budgets": {**self.ctx["budgets"], "used": {k: self.ctx[k] for k in ("diag_calls", "an_calls", "patch_attempts", "revisions")}},
                "external_roles": sorted(self.external), "awaiting_submission": self.ctx.get("awaiting"),
                "detection": self.ctx.get("detection"), "recovery_passed": self.ctx["recovery_passed"]}

    def _refuse(self, r: Refusal, action: str) -> dict:
        body = {"action": action, **r.as_dict(), "state": self.state, "legal_next_actions": self.legal_actions()}
        try:
            self.ev("refusal", body, refs=[r.rule])
        except LedgerCorrupt:
            pass
        return {"ok": False, "refused": r.rule, "reason": r.reason, "legal_next_actions": self.legal_actions(), "state": self.state}

    def step(self, action: str, inputs: dict | None = None) -> dict:
        v = verify_ledger(self.ledger.path, self.run_dir)
        if not v.ok:
            return {"ok": False, "refused": "R9", "reason": f"ledger failed verification at record {v.first_bad_seq}: {v.reason} (append-only violated)",
                    "legal_next_actions": [], "state": self.state}
        if self.state in TERMINAL:
            return self._refuse(Refusal("R1", f"run is terminal ({self.state}); no further actions"), action)
        r = check_inputs(action, inputs)
        if r:
            return self._refuse(r, action)
        if not graph_legal(self.app, action):
            self.app.update_state(self.app.state.update(requested=None))
            return self._refuse(Refusal("R1", f"{action} is not a legal move from {self.state}"), action)
        self.app.update_state(self.app.state.update(requested=None))
        if action not in self.ctx["allowed"]:
            return self._refuse(classify_guard_refusal(action, {**self.ctx, "allowed": self.ctx["allowed"]}), action)
        if action in ("BASELINE_LOAD", "CANDIDATE_LOAD") and inputs and "scenario" in inputs:
            try:
                self.cfg["scenario"] = ScenarioParams(**{**self.cfg["scenario"], **inputs["scenario"]}).validate().as_dict()
            except (ScenarioError, TypeError) as e:
                return self._refuse(Refusal("R2", str(e)), action)
        return self._enter(action)

    def _enter(self, target: str, actor: str = "driver") -> dict:
        frm = self.state
        if target not in TRANSITIONS[frm]:
            raise RuntimeError(f"illegal transition {frm} -> {target}")
        self.ledger.append("transition", actor, frm, target)
        self.state = target
        advance(self.app, target)  # runs the state's work via Burr (graph already checked)
        res = {"ok": True, "state": self.state, "legal_next_actions": self.legal_actions(), "outcome": self.outcome}
        if (self.state not in TERMINAL and self.ctx["allowed"] and self.ctx["allowed"][0] in TERMINAL
                and self.ctx["allowed"][0] != "NO_ACTION"):  # NO_ACTION is a driver-visible step so that forcing diagnosis can be refused (R8)
            res = self._enter(self.ctx["allowed"][0], actor="machine")
        return res

    def run_to_end(self, until: str | None = None) -> dict:
        """Auto-driver: always takes the single action the machine allows."""
        while self.state not in TERMINAL:
            if until and self.state == until:
                break
            acts = self.legal_actions()
            if not acts:
                break
            inputs = None
            r = self.step(acts[0], inputs)
            if not r["ok"]:
                self.outcome, self.outcome_detail = "HALTED", f"driver refused: {r['reason']}"
                break
        return self.get_state()

    # ---------------------------------------------------------------- state work (invoked by Burr)
    def _work(self, name: str) -> None:
        fn = getattr(self, f"w_{name}", None)
        try:
            if fn:
                fn()
        except Exception as e:  # noqa: BLE001 - any handler failure becomes an explicit non-success path
            tb = traceback.format_exc()
            self.ev("error", {"state": name, "error": f"{type(e).__name__}: {e}", "trace_tail": tb[-1200:]})
            self.ctx["error"] = f"{type(e).__name__}: {e}"
            self.outcome_detail = f"error in {name}: {type(e).__name__}: {e}"
            self.ctx["allowed"] = [self._fail_target(name)]

    def _fail_target(self, state: str) -> str:
        for t in ("HALTED", "INCONCLUSIVE", "PATCH_REJECTED"):
            if t in TRANSITIONS.get(state, []):
                return t
        raise RuntimeError(f"no failure exit from {state}")

    def _halt(self, why: str, blocked: bool = False) -> None:
        self.outcome_detail = ("BLOCKED: " if blocked else "") + why
        self.ctx["allowed"] = [self._fail_target(self.state)]

    def w_IDLE(self):
        self.ledger.append("run_opened", "orchestrator", None, "IDLE", self.cfg, artifacts=[self.art("run.json", self.cfg)])

    def w_PREFLIGHT(self):
        d = run_doctor(self.cfg["runs_dir"], need_savant=self.cfg["need_savant"])
        g = self.gate(G.g1(d), "preflight.json")
        self.art("doctor.json", d)
        self.ctx["doctor"] = d
        self.ctx["allowed"] = ["INGEST_CHANGE"] if g["passed"] else ["HALTED"]
        if not g["passed"]:
            self.outcome_detail = "G1 failed: " + "; ".join(g["detail"]["failing"])
        elif not os.environ.get("SUBQ_API_KEY") and not shutil.which("opencode"):
            self.ev("warning", {"warning": "no Savant backend available (SUBQ_API_KEY unset and opencode not on PATH): DIAGNOSE will be BLOCKED"})

    def w_INGEST_CHANGE(self):
        repo = self.cfg["repo"]
        base = git_ingest.resolve_sha(repo, self.cfg["baseline_ref"])
        cand = git_ingest.resolve_sha(repo, self.cfg["candidate_ref"])
        if base == cand:
            return self._halt("baseline and candidate resolve to the same commit")
        self.cfg["base_sha"], self.cfg["cand_sha"] = base, cand
        summary = git_ingest.ingest_change(self.store, repo, base, cand, self.cfg["history"], self.ledger.seq)
        self.ctx["change"] = summary
        self.ev("change_ingested", {k: v for k, v in summary.items() if k != "commits"}, artifacts=[self.art("change.json", summary)])
        self.ctx["allowed"] = ["SCOPE_ENDPOINTS"]

    def w_SCOPE_ENDPOINTS(self):
        wt = self.worktree("candidate")
        shutil.rmtree(wt, ignore_errors=True)
        git_ingest.snapshot(self.cfg["repo"], self.cfg["cand_sha"], wt)
        scope = endpoint_scope.scope_endpoints(self.target_root(wt), self.ctx["change"]["changed_files"])
        self.ctx["scope"] = scope
        self.store.set_meta("scope", scope)
        self.ev("endpoints_scoped", {"affected": scope["affected"], "protected_paths": scope["protected_paths"]}, artifacts=[self.art("scope.json", scope)])
        self.ctx["allowed"] = ["BUILD_TARGET"]

    def w_BUILD_TARGET(self):
        wt = self.worktree("baseline")
        shutil.rmtree(wt, ignore_errors=True)
        git_ingest.snapshot(self.cfg["repo"], self.cfg["base_sha"], wt)
        res = {n: build_test.build(self.target_root(self.worktree(n))) for n in ("baseline", "candidate")}
        self.ev("built", {k: v["passed"] for k, v in res.items()}, artifacts=[self.art("build.json", res)])
        self.ctx["allowed"] = ["BASELINE_LOAD"] if all(v["passed"] for v in res.values()) else ["HALTED"]
        if self.ctx["allowed"] == ["HALTED"]:
            self.outcome_detail = "target failed to build: " + json.dumps({k: v["output"][-200:] for k, v in res.items() if not v["passed"]})

    def _window(self, label: str, wt_name: str, win_dir: str, params: ScenarioParams):
        reuse = self.cfg.get("reuse_windows")
        dst = os.path.join(self.run_dir, "windows", label)
        if reuse and os.path.exists(os.path.join(reuse, "windows", label, "window.json")):
            old_change = json.load(open(os.path.join(reuse, "artifacts", "change.json")))
            old_meta = json.load(open(os.path.join(reuse, "windows", label, "window.json")))
            if old_change["base"] != self.cfg["base_sha"] or old_change["candidate"] != self.cfg["cand_sha"] or old_meta["params"] != params.as_dict():
                raise RuntimeError("--reuse-windows: commits or scenario differ from the source run; refusing to reuse")
            shutil.copytree(os.path.join(reuse, "windows", label), dst)
            self.ev("window_reused", {"label": label, "from": os.path.basename(reuse)},
                    artifacts=[{"path": os.path.relpath(os.path.join(dst, "window.json"), self.run_dir), "sha256": _sha_file(os.path.join(dst, "window.json"))}])
            return dst
        res = run_window(self.target_root(self.worktree(wt_name)), label, params, dst)
        return dst

    def _load(self, label: str, wt: str):
        params = ScenarioParams(**self.cfg["scenario"]).validate()
        dst = self._window(label, wt, "", params)
        meta = json.load(open(os.path.join(dst, "window.json")))
        self.ctx[f"win_{label}"] = meta
        rel = lambda f: os.path.relpath(os.path.join(dst, f), self.run_dir)
        arts = [{"path": rel(f), "sha256": _sha_file(os.path.join(dst, f))} for f in ("window.json", "k6_summary.json", "k6_records.jsonl")]
        self.ev("load_completed", {"label": label, "n_records": meta["n_records"], "scenario_sha256": meta["scenario_sha256"]}, artifacts=arts)

    def w_BASELINE_LOAD(self):
        self._load("base", "baseline")
        self.ctx["allowed"] = ["CANDIDATE_LOAD"]

    def w_CANDIDATE_LOAD(self):
        self._load("cand", "candidate")
        g = self.gate(G.g2(self.ctx["win_base"], self.ctx["win_cand"]))
        self.ctx["allowed"] = ["COLLECT_EVIDENCE"] if g["passed"] else ["HALTED"]
        if not g["passed"]:
            self.outcome_detail = "G2 failed: baseline and candidate windows are not comparable"

    def w_COLLECT_EVIDENCE(self):
        counts = {w: collectors.ingest_window(self.store, os.path.join(self.run_dir, "windows", w), w, self.ledger.seq) for w in ("base", "cand")}
        g3 = collectors.completeness(counts)
        self.gate(G.gate("G3", g3["passed"], {"counts": counts, "missing": g3["missing"]}), "evidence_manifest.json")
        if not g3["passed"]:
            return self._halt("G3 failed: " + "; ".join(g3["missing"]))
        reps = {w: stats.load_rep(os.path.join(self.run_dir, "windows", w)) for w in ("base", "cand")}
        facts = compute_facts(self.store, reps["base"], reps["cand"], self.cfg["base_sha"], self.cfg["cand_sha"])
        self.ctx["facts"], self.ctx["reps0"] = facts, reps
        self.ctx["evidence_complete"] = True
        self.ev("facts_computed", {"n_facts": len(facts["facts"])}, artifacts=[self.art("facts.json", facts)])
        self.ctx["allowed"] = ["DETECT"]

    def w_DETECT(self):
        f = self.ctx["facts"]
        d = detect(f, f["base"], f["cand"], f["config_diffs"])
        d["needs_action"] = needs_action(d["verdict"])
        self.ctx["detection"], self.ctx["regression"] = d, d["needs_action"]
        self.ev("detected", d, actor="detector", artifacts=[self.art("detection.json", d)])
        self.ctx["allowed"] = ["PACK_CONTEXT"] if d["needs_action"] else ["NO_ACTION"]

    def w_PACK_CONTEXT(self):
        try:
            pack = packer.pack_context(self.store, self.cfg["base_sha"], self.cfg["cand_sha"], self.ctx["scope"], self.ctx["detection"],
                                       self.cfg["ceiling"], self.cfg["allow_truncate"])
        except packer.PackTooLarge as e:
            self.gate(G.gate("G4", False, str(e)))
            return self._halt(f"G4 failed: {e}")
        pdir = os.path.join(self.run_dir, "pack")
        packer.write_pack(pack, pdir)
        v = verify_manifest(pack.manifest, pdir)
        self.ctx["pack"] = pack
        arts = [self.art("manifest.json", pack.manifest)]
        self.gate(G.gate("G4", v["passed"], v), None)
        self.ev("context_packed", {"total_tokens": pack.manifest["total_tokens"], "lossless": pack.manifest["lossless"],
                                   "token_count_basis": "estimated"}, artifacts=arts, actor="packer")
        self.ctx["allowed"] = ["DIAGNOSE"] if v["passed"] else ["HALTED"]

    # ------------------------------------------------ model-facing phases
    def _call(self, role: str, task: str, schema: dict):
        """One Savant call over the full pack. Returns response or None (run is then blocked/halted)."""
        pack = self.ctx["pack"]
        schema_txt = "OUTPUT SCHEMA (JSON):\n" + json.dumps(schema, indent=1)
        messages = [{"role": "system", "content": prompts.SYSTEM},
                    {"role": "user", "content": packer.user_message(pack, task + "\n\n" + schema_txt)}]
        try:
            r = self.client.complete(messages, schema)
        except MissingApiKey as e:
            self.ev("blocked", {"role": role, "reason": str(e)})
            self._halt(str(e), blocked=True)
            return None
        except FatalSavantError as e:
            self.ev("model_error", {"role": role, "fatal": True, "reason": str(e)})
            self._halt(f"fatal Savant error: {e}")
            return None
        except SchemaViolation as e:
            self.ev("model_call", {"role": role, "schema_violation": e.errors[:8]}, actor="savant")
            return {"violation": e.errors, "raw": e.raw}
        except SavantError as e:
            self.ev("model_error", {"role": role, "fatal": False, "reason": str(e)})
            self._halt(f"Savant unavailable: {e}")
            return None
        u = r.usage
        self.ev("model_call", {"role": role, "model": r.model, "request_sha256": sha256_text(messages[1]["content"])}, actor="savant",
                usage={"prompt_tokens": u.prompt_tokens, "cached_tokens": u.cached_tokens, "completion_tokens": u.completion_tokens,
                       "cost_usd": u.cost_usd, "basis": u.token_count_basis, "backend": r.meta.get("backend", "api")},
                artifacts=[self.art(f"model_{role}_{self.ledger.seq}.json", r.raw)])
        self.ctx.setdefault("usage", []).append({"role": role, **u.__dict__})
        return r

    def w_DIAGNOSE(self):
        self.ctx["diag_calls"] += 1
        if "diagnostician" in self.external:
            self.ctx["diag"], self.ctx["allowed"], self.ctx["awaiting"] = None, [], "diagnostician"
            return
        task = prompts.fill(prompts.DIAGNOSE, retry_block=self.ctx.pop("diag_retry_block", "")) + "\nDETECTION: " + json.dumps(self.ctx["detection"])
        r = self._call("diagnostician", task, DIAGNOSIS_SCHEMA)
        if r is None:
            return
        if isinstance(r, dict):
            self.ctx["diag"] = None
            self.ctx["diag_retry_block"] = "Your previous output violated the schema: " + "; ".join(r["violation"][:6])
        else:
            self.submit_diagnosis(r.content)
        self.ctx["allowed"] = ["VERIFY_EVIDENCE"]

    def submit_diagnosis(self, content: dict) -> dict:
        errs = validate(content, DIAGNOSIS_SCHEMA)
        if errs:
            self.ctx["diag"] = None
            return {"ok": False, "errors": errs}
        self.ctx["diag"] = content
        if "diagnostician" in self.external:
            self.ctx["allowed"], self.ctx["awaiting"] = ["VERIFY_EVIDENCE"], None
        self.ev("diagnosis_submitted", {"n": len(content["hypotheses"])}, actor=("external:" if "diagnostician" in self.external else "") + "diagnostician", artifacts=[self.art(f"diagnosis_{self.ctx['diag_calls']}.json", content)])
        return {"ok": True}

    def w_VERIFY_EVIDENCE(self):
        diag = self.ctx.get("diag")
        res = ER.verify_submission(self.store, diag["hypotheses"]) if diag else {"results": [], "verified": [], "rejected": []}
        self.ev("evidence_verified", res, actor="verifier", artifacts=[self.art(f"verification_{self.ledger.seq}.json", res)])
        if res["rejected"]:
            self.ev("findings_rejected", {"rejected_unverified": [r for r in res["results"] if r["status"] != "verified"]}, actor="verifier", refs=["R4"])
        self.gate(G.gate("G5", bool(res["verified"]), {"verified": res["verified"], "rejected": res["rejected"]}))
        hyps = {h["hypothesis_id"]: h for h in (diag or {}).get("hypotheses", [])}
        self.ctx["verified_hyps"] = [hyps[i] for i in res["verified"]]
        if res["verified"]:
            self.ctx["allowed"] = ["ALTERNATIVE_NARRATIVE"]
        elif self.ctx["diag_calls"] <= self.ctx["budgets"]["diagnosis_retries"]:
            self.ctx["diag_retry_block"] = ("Your previous diagnosis was REJECTED by the evidence verifier:\n" + ER.format_rejections(res)
                                            + "\nCorrect these refs (use exact ref IDs and exact quotes from the context) and resubmit.") if res["results"] else self.ctx.get("diag_retry_block", "")
            self.ctx["allowed"] = ["DIAGNOSE"]
        else:
            self.outcome_detail = "no finding survived evidence verification within the retry budget"
            self.ctx["allowed"] = ["INCONCLUSIVE"]

    def w_ALTERNATIVE_NARRATIVE(self):
        self.ctx["an_calls"] += 1
        hyp_txt = json.dumps(self.ctx["verified_hyps"], indent=1)
        if "challenger" in self.external:
            self.ctx["allowed"], self.ctx["awaiting"] = [], "challenger"
            return
        task = prompts.fill(prompts.CHALLENGE, retry_block=self.ctx.pop("an_retry_block", ""), hypotheses=hyp_txt)
        r = self._call("challenger", task, CHALLENGE_SCHEMA)
        if r is None:
            return
        problems = []
        if isinstance(r, dict):
            problems = r["violation"]
        else:
            problems = self.submit_challenge(r.content)["problems"]
        self._after_challenge(problems)

    def _after_challenge(self, problems: list) -> None:
        if not problems:
            self.ctx["allowed"] = ["ADJUDICATE"]
        elif self.ctx["an_calls"] <= self.ctx["budgets"]["alt_narrative_retries"]:
            self.ctx["an_retry_block"] = "Your previous challenge was rejected:\n" + "\n".join(f"- {p}" for p in problems[:12]) + "\nCorrect and resubmit."
            self.ctx["allowed"] = ["ALTERNATIVE_NARRATIVE"]
        else:
            self.outcome_detail = "adversarial review could not produce a verifiable challenge within the retry budget"
            self.ctx["allowed"] = ["INCONCLUSIVE"]

    def submit_challenge(self, content: dict) -> dict:
        problems = [f"schema: {e}" for e in validate(content, CHALLENGE_SCHEMA)]
        verified_alt: set[str] = set()
        if not problems:
            for c in content["challenges"]:
                alts = c.get("alternative_chains", [])
                base = {k: v for k, v in c.items() if k != "alternative_chains"}
                r = ER.verify_finding(self.store, base, require_diversity=False)
                problems += [f"challenge {c['hypothesis_id']}: {e['code']} {e['ref_id']}: {e['message']}" for e in r["errors"]]
                for a in alts:
                    ra = ER.verify_finding(self.store, a)
                    if ra["status"] == "verified":
                        verified_alt.add(a["hypothesis_id"])
                miss = adj.audit_challenge(c)
                if miss:
                    problems.append(f"challenge {c['hypothesis_id']}: G6 missing {miss}")
            have = {c["hypothesis_id"] for c in content["challenges"]}
            problems += [f"no challenge for hypothesis {h['hypothesis_id']}" for h in self.ctx["verified_hyps"] if h["hypothesis_id"] not in have]
        self.gate(G.gate("G6", not problems, {"problems": problems}))
        if not problems:
            self.ctx["challenges"], self.ctx["verified_alt"] = content["challenges"], verified_alt
            self.ev("challenge_submitted", {"n": len(content["challenges"])}, actor=("external:" if "challenger" in self.external else "") + "challenger", artifacts=[self.art(f"challenge_{self.ctx['an_calls']}.json", content)])
        else:
            self.ev("challenge_rejected", {"problems": problems}, actor="verifier", refs=["R4"])
        if "challenger" in self.external:
            self.ctx["awaiting"] = None
            self._after_challenge(problems)
        return {"ok": not problems, "problems": problems}

    def w_ADJUDICATE(self):
        left = self.ctx["budgets"]["revision_loops"] - self.ctx["revisions"]
        d = adj.adjudicate(self.ctx["verified_hyps"], self.ctx["challenges"], {h["hypothesis_id"] for h in self.ctx["verified_hyps"]},
                           self.ctx.get("verified_alt", set()), left)
        self.ctx["adjudication"] = d
        self.ev("adjudicated", {k: v for k, v in d.items() if k != "accepted_hypothesis"}, actor="adjudicator", artifacts=[self.art(f"adjudication_{self.ledger.seq}.json", d)])
        if d["decision"] == "PLAN_PATCH":
            self.ctx["accepted_cause"] = d["accepted_hypothesis"]
            self.ctx["allowed"] = ["PLAN_PATCH"]
        elif d["decision"] == "DIAGNOSE":
            self.ctx["revisions"] += 1
            self.ctx["diag_calls"] = 0
            counter = [f"hypothesis {c['hypothesis_id']}: {c['counter_case']}" for c in self.ctx["challenges"]]
            self.ctx["diag_retry_block"] = ("REVISION LOOP. The adversarial review challenged your earlier hypotheses:\n" + "\n".join(counter)
                                            + "\nProduce revised hypotheses that address this counter-evidence.")
            self.ctx["allowed"] = ["DIAGNOSE"]
        else:
            self.outcome_detail = "no hypothesis survived adjudication"
            self.ctx["allowed"] = ["INCONCLUSIVE"]

    def w_PLAN_PATCH(self):
        self.ctx["patch_attempts"] += 1
        self.ctx["patch"], self.ctx["plan_error"] = None, None
        if self.ctx["patch_attempts"] > self.ctx["budgets"]["patch_attempts"]:
            self.outcome_detail = "patch attempts exhausted"
            self.ctx["allowed"] = ["PATCH_REJECTED"]
            return
        if "patcher" in self.external:
            self.ctx["allowed"], self.ctx["awaiting"] = [], "patcher"
            return
        task = prompts.fill(prompts.PATCH, retry_block=self.ctx.pop("patch_retry_block", ""), cause=json.dumps(self.ctx["accepted_cause"], indent=1))
        r = self._call("patcher", task, PATCH_SCHEMA)
        if r is None:
            return
        if isinstance(r, dict):
            self.ctx["plan_error"] = "schema: " + "; ".join(r["violation"][:6])
        else:
            self.submit_patch(r.content)
        self.ctx["allowed"] = ["APPLY_PATCH"]

    def submit_patch(self, content: dict) -> dict:
        errs = validate(content, PATCH_SCHEMA)
        if not errs:
            r = ER.verify_finding(self.store, {"hypothesis_id": "patch", "evidence_refs": content["evidence_refs"]}, require_diversity=False)
            errs = [f"{e['code']} {e['ref_id']}: {e['message']}" for e in r["errors"]]
        if not errs and content["cause_hypothesis_id"] != self.ctx["accepted_cause"]["hypothesis_id"]:
            errs = ["patch is not tied to the adjudicated cause"]
        if "patcher" in self.external:
            self.ctx["awaiting"], self.ctx["allowed"] = None, ["APPLY_PATCH"]
        if errs:
            self.ctx["plan_error"] = "; ".join(errs[:6])
            return {"ok": False, "errors": errs}
        self.ctx["patch"] = content
        self.ev("patch_submitted", {"n_edits": len(content["edits"])}, actor="patcher", artifacts=[self.art(f"patch_plan_{self.ctx['patch_attempts']}.json", content)])
        return {"ok": True}

    def _patch_fail(self, reason: str) -> None:
        self.ctx["patch_retry_block"] = f"Your previous patch failed: {reason}\nPropose a corrected minimal patch."
        self.ev("patch_failed", {"reason": reason, "attempt": self.ctx["patch_attempts"]})
        if self.ctx["patch_attempts"] < self.ctx["budgets"]["patch_attempts"]:
            self.ctx["allowed"] = ["PLAN_PATCH"]
        else:
            self.outcome_detail = f"patch attempts exhausted; last failure: {reason}"
            self.ctx["allowed"] = ["PATCH_REJECTED"]

    def w_APPLY_PATCH(self):
        if self.ctx.get("plan_error") or not self.ctx.get("patch"):
            return self._patch_fail(self.ctx.get("plan_error") or "no patch")
        edits = self.ctx["patch"]["edits"]
        existing = {f for f in git_ingest.list_files(self.cfg["repo"], self.cfg["cand_sha"])}
        prefix = self.cfg["target_dir"].rstrip("/") + "/" if self.cfg["target_dir"] else ""
        viol = patch_scope.check_scope([{**e, "path": prefix + e["path"] if prefix and not e["path"].startswith(prefix) else e["path"]} for e in edits], existing)
        if viol:
            self.ev("refusal", {"rule": "R7", "violations": viol}, actor="scope", refs=["R7"])
            return self._patch_fail("scope refused: " + "; ".join(v["reason"] for v in viol))
        dst = self.worktree(f"patched_{self.ctx['patch_attempts']}")
        shutil.rmtree(dst, ignore_errors=True)
        shutil.copytree(self.worktree("candidate"), dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        try:
            res = papply.apply_edits(self.target_root(dst), edits)
        except papply.PatchError as e:
            return self._patch_fail(f"{e.code}: {e.message}")
        self.ctx["patched_dir"], self.ctx["patch_result"] = dst, res
        self.ev("patch_applied", {k: v for k, v in res.items() if k != "diff"}, artifacts=[self.art(f"patch_{self.ctx['patch_attempts']}.diff", res["diff"])])
        self.ctx["allowed"] = ["VERIFY_BUILD"]

    def w_VERIFY_BUILD(self):
        root = self.target_root(self.ctx["patched_dir"])
        b, t = build_test.build(root), build_test.run_tests(root)
        ok = b["passed"] and t["passed"]
        self.gate(G.gate("G7", ok, {"build": b["passed"], "tests": t["passed"], "tests_ran": t.get("ran"), "scope": "respected",
                                    "diff_applied": True, "test_output_tail": t["output"][-400:]}), f"build_test_{self.ctx['patch_attempts']}.json")
        if ok:
            self.ctx["allowed"] = ["RELOAD_TEST"]
        else:
            self._patch_fail("build/tests failed: " + (b["output"] if not b["passed"] else t["output"])[-300:])

    def w_RELOAD_TEST(self):
        params = ScenarioParams(**self.cfg["scenario"]).validate()
        order = ["base", "patched", "cand"]
        wts = {"base": self.worktree("baseline"), "cand": self.worktree("candidate"), "patched": self.ctx["patched_dir"]}
        reps = {"base": [], "cand": [], "patched": []}
        for i in range(self.cfg["reps"]):
            rot = order[i % 3:] + order[:i % 3]  # interleave and rotate order each repetition (run-order bias)
            for lab in rot:
                d = os.path.join(self.run_dir, "windows", f"rl{i}_{lab}")
                run_window(self.target_root(wts[lab]), f"rl{i}_{lab}", params, d)
                reps[lab].append(stats.load_rep(d))
                self.ev("reload_rep", {"rep": i, "label": lab, **{k: v for k, v in stats.summarize(reps[lab][-1]).items() if k != "status_counts"}},
                        artifacts=[{"path": os.path.relpath(os.path.join(d, "window.json"), self.run_dir), "sha256": _sha_file(os.path.join(d, "window.json"))}])
        self.ctx["reps"] = reps
        self.ctx["allowed"] = ["VERIFY_RECOVERY"]

    def w_VERIFY_RECOVERY(self):
        fc = self.ctx["accepted_cause"]["fault_class"]
        rt = stats.recovery_test(self.ctx["reps"]["base"], self.ctx["reps"]["cand"], self.ctx["reps"]["patched"], fc)
        chain_paths = {r["ref_id"].split("@")[0][4:] for r in ER.collect_refs(self.ctx["accepted_cause"]) if r["ref_id"].startswith("SRC-")}
        cause_ref = self.ctx["accepted_cause"]["root_cause"]["location_ref"]["ref_id"]
        cause_path = cause_ref.split("@")[0][4:] if "@" in cause_ref else None
        mini = stats.minimality(self.ctx["patch"]["edits"], cause_path, chain_paths)
        rt["minimality"] = mini
        self.ctx["recovery"] = rt
        self.gate(G.gate("G8", rt["passed"], {"checks": [{k: v for k, v in c.items() if k != "stat"} for c in rt["checks"]]}), "recovery.json")
        self.art("recovery_full.json", rt)
        if rt["passed"]:
            self.ctx["recovery_passed"] = True
            self.ctx["allowed"] = ["SEAL"]
        else:
            self._patch_fail("recovery test failed: " + "; ".join(c["detail"] for c in rt["checks"] if not c["passed"]))

    def w_SEAL(self):
        if not self.ctx["recovery_passed"]:
            raise RuntimeError("R6 violated: SEAL without recovery")
        v = verify_ledger(self.ledger.path, self.run_dir)
        self.ev("sealed", {"head_hash": self.ledger.head, "verify": v.as_dict()}, artifacts=[self.art("seal.json", {"head_hash": self.ledger.head, "verify": v.as_dict()})])
        self.ctx["allowed"] = ["REPORT"]

    def w_REPORT(self):
        self._render()
        self.ctx["allowed"] = ["FIXED_VERIFIED"]

    def _render(self):
        from .report.render import render_report
        out = os.path.join(self.run_dir, "report.html")
        render_report(self.run_dir, out, live=self)
        self.ev("report_rendered", {"path": "report.html", "sha256": _sha_file(out)})

    def _terminal(self, name: str):
        if name == "FIXED_VERIFIED" and not self.ctx["recovery_passed"]:
            raise RuntimeError("R6 violated")
        self.outcome = name
        if not self.outcome_detail and name == "NO_ACTION":
            self.outcome_detail = "; ".join(self.ctx["detection"]["reasons"]) if self.ctx.get("detection") else ""
        self.ev("terminal", {"outcome": name, "detail": self.outcome_detail}, artifacts=[self.art("outcome.json", {"outcome": name, "detail": self.outcome_detail, "head_hash": self.ledger.head})])
        if name != "FIXED_VERIFIED":
            try:
                self._render()
            except Exception as e:  # noqa: BLE001
                self.ev("error", {"state": "report", "error": str(e)})
        self.ctx["allowed"] = []

    def w_NO_ACTION(self): self._terminal("NO_ACTION")
    def w_INCONCLUSIVE(self): self._terminal("INCONCLUSIVE")
    def w_PATCH_REJECTED(self): self._terminal("PATCH_REJECTED")
    def w_HALTED(self): self._terminal("HALTED")
    def w_FIXED_VERIFIED(self): self._terminal("FIXED_VERIFIED")


def _sha_file(p: str) -> str:
    from .util import sha256_bytes
    return sha256_bytes(open(p, "rb").read())
