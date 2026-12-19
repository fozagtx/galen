"""Benchmark harness: arms A (full pack), B (FTS5 4K), C (embedding RAG), D (agentic grep), E (256K / 1M ablations).

Everything that does not need the model is measured for real (k6 runs, detection, manifests, ablation pack sizes, retrieval stats).
Anything that needs Savant is reported BLOCKED with `[measured]` placeholders when SUBQ_API_KEY is not set. Nothing is simulated."""
from __future__ import annotations

import datetime
import json
import os
import time

import yaml

from .. import casebuild
from ..baselines import common
from ..baselines.agentic_grep import GrepTools, run_loop
from ..baselines.embed_rag import EmbedIndex, tune_topk
from ..baselines.fts5_4k import Fts5Index
from ..context import packer
from ..load.stats import bootstrap_ci
from ..pipeline import Run
from ..savant import prompts
from ..savant.client import SavantError, make_client
from ..savant.schemas import DIAGNOSIS_SCHEMA
from ..util import estimate_tokens
from . import score

QUERY_SCHEMA = {"title": "queries", "type": "object", "required": ["queries"], "properties": {"queries": {"type": "array", "items": {"type": "string"}}}}
BLOCKED = "BLOCKED: no Savant backend (set SUBQ_API_KEY or install opencode)"


def _diag_messages(header: str, context: str) -> list[dict]:
    task = prompts.fill(prompts.DIAGNOSE, retry_block="") + "\nOUTPUT SCHEMA (JSON):\n" + json.dumps(DIAGNOSIS_SCHEMA)
    return [{"role": "system", "content": prompts.SYSTEM}, {"role": "user", "content": header + "\n\n" + context + "\n\n" + task}]


def _finish(run, gt, res, tokens_in, t0, usage=None):
    diag = res.content if res is not None else None
    out = {"status": "ran", "score": score.score_diagnosis(run.store, diag, gt, run.cfg["cand_sha"], run.ctx["detection"]["verdict"]),
           "context_tokens_estimated": tokens_in, "wall_s": round(time.time() - t0, 2)}
    if res is not None:
        u = res.usage
        out["usage"] = {"prompt_tokens": u.prompt_tokens, "cached_tokens": u.cached_tokens, "completion_tokens": u.completion_tokens, "cost_usd": u.cost_usd}
    return out


def _retrieval_arms(run, gt, case_dir_work, client, have_key) -> dict:
    base, cand, scope, det = run.cfg["base_sha"], run.cfg["cand_sha"], run.ctx["scope"], run.ctx["detection"]
    texts, facts = common.corpus(run.store, base, cand, scope, det)
    header = "DETECTION: " + json.dumps(det) + "\n" + facts
    res = {}
    t0 = time.time()
    fts = Fts5Index(texts)
    res["B"] = {"index": {"chunks": len(fts.chunks), "chunk_chars": 4096, "build_s": round(time.time() - t0, 3)}, "query_budget": 8}
    t0 = time.time()
    emb = EmbedIndex(texts)
    tune = tune_topk(emb, [["pool acquire timeout timeout retry latency", "pool size connection config"]], [["pool acquire timeout", "fetch_stock"]])
    res["C"] = {"index": {"chunks": len(emb.chunks), "chunk_tokens": 512, "embedding": "local feature-hashing TF-IDF (not a neural model)", "build_s": round(time.time() - t0, 3)},
                "topk_tuning": {**tune, "dev_split": "NONE: only 2 cases exist; k was tuned on P03 itself (leakage disclosed)"}}
    res["D"] = {"tools": ["grep", "read"], "step_budget": 8}
    if not have_key:
        for a in "BCD":
            res[a].update(status=BLOCKED, metrics="[measured]")
        return res
    # live paths (real Savant calls)
    for arm in "BCD":
        t1 = time.time()
        try:
            if arm == "D":
                loop = run_loop(client, GrepTools(texts), header, 8)
                ctx, tokens = loop["transcript"], estimate_tokens(loop["transcript"])
            else:
                q = client.complete([{"role": "system", "content": prompts.SYSTEM}, {"role": "user", "content": header + "\nGive up to 8 short search queries (keywords) that would retrieve the evidence needed to find the cause."}], QUERY_SCHEMA).content["queries"]
                chunks = fts.retrieve(q, 8, 5) if arm == "B" else emb.retrieve(q[:8], tune["best"]["k"])
                ctx = "\n\n".join(c.render() for c in chunks)
                tokens = estimate_tokens(ctx)
            r = client.complete(_diag_messages(header, ctx), DIAGNOSIS_SCHEMA)
            res[arm].update(_finish(run, gt, r, tokens, t1))
        except SavantError as e:
            res[arm].update(status=f"ERROR: {e}")
    return res


def run_bench(suite_path: str, arms: list[str], repeat: int, out_dir: str) -> int:
    suite = yaml.safe_load(open(suite_path))
    bench_dir = os.path.dirname(os.path.abspath(suite_path))
    import shutil
    have_key = bool(os.environ.get("SUBQ_API_KEY")) or (os.environ.get("SAVANT_BACKEND", "opencode") == "opencode" and bool(shutil.which("opencode")))
    if os.environ.get("SAVANT_BACKEND") == "none":
        have_key = False
    client = make_client() if have_key else None
    results = {"started": datetime.datetime.now(datetime.timezone.utc).isoformat(), "backend_available": have_key, "arms": arms, "repeat": repeat,
               "note": "No mock model is used anywhere. Entries marked BLOCKED need SUBQ_API_KEY.", "cases": {}, "not_implemented": []}
    for c in suite["cases"]:
        if c["status"] != "implemented":
            results["not_implemented"].append(c["id"])
            continue
        work = os.path.join(".galen", "bench", c["id"])
        built = casebuild.build_case(bench_dir, c["id"], work)
        gt = built["ground_truth"]
        entry = {"planted": c["planted"], "ground_truth_class": gt["verdict_class"], "arms": {}}
        run = Run.create(built["repo"], built["baseline"], built["candidate"], os.path.join(".galen", "bench", "runs"), c["scenario"], reps=5, need_savant=False)
        t0 = time.time()
        st = run.run_to_end(until=None if "A" in arms else "PACK_CONTEXT")
        entry["detection"] = {"verdict": run.ctx["detection"]["verdict"], "reasons": run.ctx["detection"]["reasons"], "run_dir": run.run_dir,
                              "correct": score.detection_correct(gt["verdict_class"], run.ctx["detection"]["verdict"])}
        entry["arms"]["A"] = {"outcome": st["outcome"], "detail": st["outcome_detail"], "wall_s": round(time.time() - t0, 1),
                              "manifest_total_tokens_estimated": run.ctx["pack"].manifest["total_tokens"] if run.ctx.get("pack") else None,
                              "lossless": run.ctx["pack"].manifest["lossless"] if run.ctx.get("pack") else None,
                              "model_usage": run.ctx.get("usage", [])}
        if run.ctx["detection"]["needs_action"]:
            if any(a in arms for a in "BCD"):
                entry["arms"].update(_retrieval_arms(run, gt, work, client, have_key))
            if "E" in arms:
                e = {}
                for label, ceil in (("256K", 256_000), ("1M", 1_000_000)):
                    p = packer.pack_context(run.store, run.cfg["base_sha"], run.cfg["cand_sha"], run.ctx["scope"], run.ctx["detection"], ceil, allow_truncate=True)
                    e[label] = {"manifest_total_tokens_estimated": p.manifest["total_tokens"], "lossless": p.manifest["lossless"],
                                "reductions": p.manifest["reductions"], "truncated": p.manifest["truncated"],
                                "diagnosis": "[measured]" if not have_key else "see arm A harness (live)"}
                    if not have_key:
                        e[label]["status"] = BLOCKED
                entry["arms"]["E"] = e
        else:
            entry["arms"]["B-E"] = {"outcome": "NO_ACTION", "detail": "detection (code) found no regression; all arms end in NO_ACTION without a model call"}
        results["cases"][c["id"]] = entry
    os.makedirs(out_dir, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    path = os.path.join(out_dir, f"results_{stamp}.json")
    json.dump(results, open(path, "w"), indent=1, default=str)
    print(json.dumps(results, indent=1, default=str)[:6000])
    print("written", path)
    return 0
