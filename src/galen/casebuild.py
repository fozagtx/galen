"""Build a real git repository for a benchmark case: shop tree -> history commits -> candidate commits (planted fault overlays)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess

from .util import sha256_text

GIT_ENV = {"GIT_AUTHOR_NAME": "galen-bench", "GIT_AUTHOR_EMAIL": "bench@example.invalid", "GIT_COMMITTER_NAME": "galen-bench",
           "GIT_COMMITTER_EMAIL": "bench@example.invalid"}


def _git(repo: str, *args: str, date: str | None = None) -> str:
    env = dict(os.environ, **GIT_ENV)
    if date:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = date
    p = subprocess.run(["git", "-C", repo, "-c", "commit.gpgsign=false", *args], capture_output=True, text=True, env=env)
    if p.returncode != 0:
        raise RuntimeError(f"git {args}: {p.stderr}")
    return p.stdout.strip()


def build_case(bench_dir: str, case_id: str, dest: str) -> dict:
    case_dir = os.path.join(bench_dir, "cases", case_id)
    case = json.load(open(os.path.join(case_dir, "case.json")))
    shop = os.path.join(bench_dir, "targets", "shop")
    shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(shop, dest, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc"))
    _git(dest, "init", "-q", "-b", "main")
    _git(dest, "add", "-A")
    _git(dest, "commit", "-q", "-m", "shop: initial import", date="2026-12-01T09:00:00Z")
    day = 2

    def overlay(d: str, msg: str):
        nonlocal day
        src = os.path.join(case_dir, d)
        for dp, _, fs in os.walk(src):
            for f in fs:
                rel = os.path.relpath(os.path.join(dp, f), src)
                os.makedirs(os.path.dirname(os.path.join(dest, rel)) or dest, exist_ok=True)
                shutil.copy2(os.path.join(dp, f), os.path.join(dest, rel))
        _git(dest, "add", "-A")
        _git(dest, "commit", "-q", "-m", msg, date=f"2026-12-{day:02d}T09:00:00Z")
        day += 1

    for h in case["history"]:
        overlay(h["dir"], h["message"])
    baseline = _git(dest, "rev-parse", "HEAD")
    for c in case["candidate"]:
        overlay(c["dir"], c["message"])
    return {"repo": dest, "baseline": baseline, "candidate": _git(dest, "rev-parse", "HEAD"), "case": case,
            "ground_truth": json.load(open(os.path.join(os.path.dirname(os.path.abspath(bench_dir)), case["ground_truth"])))}
