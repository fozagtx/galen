"""galen CLI. Examples:
  galen doctor
  galen build-case P03 --out .galen/cases/P03
  galen run --repo ./shop --baseline HEAD~1 --candidate HEAD
  galen watch --repo ./shop --baseline origin/main
  galen verify --run .galen/runs/run_...
  galen report --run .galen/runs/run_... --out report.html
  galen bench --suite bench/suite.yaml --arms A,B,C,D,E --repeat 3
  galen mcp --transport stdio
"""
from __future__ import annotations

import argparse
import json
import os
import sys

DEFAULT_RUNS = ".galen/runs"
BENCH_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "bench")


def _print(o):
    print(json.dumps(o, indent=1, default=str))


def cmd_doctor(a):
    from .doctor import run_doctor
    d = run_doctor(a.runs_dir, need_savant=a.require_savant)
    for c in d["checks"]:
        print(f"[{c['status']:4}] {c['name']}: {c['detail']}" + ("" if c["required"] else "  (optional)"))
    print("doctor:", "OK" if d["ok"] else "FAILED")
    return 0 if d["ok"] else 1


def cmd_build_case(a):
    from .casebuild import build_case
    r = build_case(BENCH_DIR, a.case, a.out)
    _print({k: r[k] for k in ("repo", "baseline", "candidate")})
    return 0


def cmd_run(a):
    from .pipeline import Run
    scenario = {k: v for k, v in dict(vus=a.vus, duration_s=a.duration, sleep_s=a.sleep, seed=a.seed).items() if v is not None}
    run = Run.create(a.repo, a.baseline, a.candidate, a.runs_dir, scenario, reps=a.reps, target_dir=a.target_dir, reuse_windows=a.reuse_windows,
                     need_savant=a.require_savant, ceiling=a.ceiling, allow_truncate=a.allow_truncate)
    st = run.run_to_end(until=a.until)
    print(f"run: {run.run_dir}")
    _print({k: st[k] for k in ("state", "outcome", "outcome_detail", "detection")})
    return 0 if st["outcome"] in ("FIXED_VERIFIED", "NO_ACTION") else 2


def cmd_verify(a):
    from .ledger.verify import verify_ledger
    v = verify_ledger(os.path.join(a.run, "ledger.jsonl"), a.run, a.expected_head)
    _print(v.as_dict())
    return 0 if v.ok else 1


def cmd_report(a):
    from .report.render import render_report
    print(render_report(a.run, a.out))
    return 0


def cmd_watch(a):
    from .watch import watch
    return watch(a.repo, a.baseline, a.runs_dir, interval=a.interval, once=a.once, target_dir=a.target_dir)


def cmd_bench(a):
    from .bench.run_bench import run_bench
    return run_bench(a.suite, a.arms.split(","), a.repeat, a.out)


def cmd_mcp(a):
    from .mcp_server import serve
    serve(a.transport, a.role, a.runs_dir, a.host, a.port, a.arm)
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="galen")
    p.add_argument("--runs-dir", default=DEFAULT_RUNS)
    sp = p.add_subparsers(dest="cmd", required=True)
    d = sp.add_parser("doctor"); d.add_argument("--require-savant", action="store_true"); d.set_defaults(f=cmd_doctor)
    b = sp.add_parser("build-case"); b.add_argument("case"); b.add_argument("--out", required=True); b.set_defaults(f=cmd_build_case)
    r = sp.add_parser("run")
    r.add_argument("--repo", required=True); r.add_argument("--baseline", default="HEAD~1"); r.add_argument("--candidate", default="HEAD")
    r.add_argument("--vus", type=int); r.add_argument("--duration", type=int); r.add_argument("--sleep", type=float); r.add_argument("--seed", type=int)
    r.add_argument("--reps", type=int, default=5); r.add_argument("--target-dir", default="")
    r.add_argument("--reuse-windows"); r.add_argument("--until"); r.add_argument("--require-savant", action="store_true")
    r.add_argument("--ceiling", type=int, default=4_100_000); r.add_argument("--allow-truncate", action="store_true")
    r.set_defaults(f=cmd_run)
    v = sp.add_parser("verify"); v.add_argument("--run", required=True); v.add_argument("--expected-head"); v.set_defaults(f=cmd_verify)
    rp = sp.add_parser("report"); rp.add_argument("--run", required=True); rp.add_argument("--out", default="report.html"); rp.set_defaults(f=cmd_report)
    w = sp.add_parser("watch"); w.add_argument("--repo", required=True); w.add_argument("--baseline", default="origin/main")
    w.add_argument("--interval", type=float, default=10); w.add_argument("--once", action="store_true"); w.add_argument("--target-dir", default="")
    w.set_defaults(f=cmd_watch)
    be = sp.add_parser("bench"); be.add_argument("--suite", default=os.path.join(BENCH_DIR, "suite.yaml")); be.add_argument("--arms", default="A,B,C,D,E")
    be.add_argument("--repeat", type=int, default=3); be.add_argument("--out", default=os.path.join(BENCH_DIR, "results")); be.set_defaults(f=cmd_bench)
    m = sp.add_parser("mcp"); m.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    m.add_argument("--role", default="driver"); m.add_argument("--host", default="127.0.0.1"); m.add_argument("--port", type=int, default=8765)
    m.add_argument("--arm", default="A"); m.set_defaults(f=cmd_mcp)
    a = p.parse_args(argv)
    return a.f(a)


if __name__ == "__main__":
    sys.exit(main())
