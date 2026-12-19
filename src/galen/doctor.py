"""galen doctor: runtime checks. Never prints the API key; only whether it is set."""
from __future__ import annotations

import importlib
import os
import shutil
import sqlite3
import subprocess
import sys

from .ledger.verify import verify_ledger


def _run(argv: list[str], timeout: int = 8) -> tuple[int, str]:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, str(e)


def check(name: str, ok: bool, detail: str, required: bool = True, warn: bool = False) -> dict:
    return {"name": name, "status": "OK" if ok else ("WARN" if warn or not required else "FAIL"), "required": required, "detail": detail}


def run_doctor(runs_dir: str | None = None, need_savant: bool = False) -> dict:
    checks = []
    checks.append(check("python>=3.12", sys.version_info >= (3, 12), sys.version.split()[0]))
    for mod in ("burr", "mcp", "openai", "numpy", "scipy", "yaml"):
        try:
            importlib.import_module(mod)
            checks.append(check(f"import {mod}", True, "ok"))
        except Exception as e:  # noqa: BLE001
            checks.append(check(f"import {mod}", False, str(e)))
    rc, out = _run(["git", "--version"])
    checks.append(check("git", rc == 0, out))
    k6 = shutil.which("k6")
    rc, out = _run([k6, "version"]) if k6 else (127, "k6 not on PATH")
    checks.append(check("k6", rc == 0, out.splitlines()[0] if out else ""))
    rc, out = _run(["docker", "version", "--format", "{{.Server.Version}}"])
    checks.append(check("docker", rc == 0, out.splitlines()[0] if out else "", required=False))
    free_gb = shutil.disk_usage(runs_dir if runs_dir and os.path.isdir(runs_dir) else ".").free / 1e9
    checks.append(check("disk>=2GB", free_gb >= 2, f"{free_gb:.1f} GB free"))
    try:
        c = sqlite3.connect(":memory:")
        c.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
        checks.append(check("sqlite fts5 (baseline arm B)", True, sqlite3.sqlite_version, required=False))
    except sqlite3.Error as e:
        checks.append(check("sqlite fts5 (baseline arm B)", False, str(e), required=False))
    has_key = bool(os.environ.get("SUBQ_API_KEY"))
    oc = shutil.which("opencode")
    rc, out = _run([oc, "--version"]) if oc else (127, "opencode not on PATH")
    checks.append(check("opencode (keyless Savant backend)", rc == 0, out.splitlines()[0] if out else "", required=False))
    backend = os.environ.get("SAVANT_BACKEND") or ("api" if has_key else "opencode")
    checks.append(check("savant backend", (has_key if backend == "api" else rc == 0),
                        f"{backend} (SUBQ_API_KEY {'set' if has_key else 'not set'}; the key value is never shown)", required=need_savant, warn=True))
    bad = []
    if runs_dir and os.path.isdir(runs_dir):
        for r in sorted(os.listdir(runs_dir)):
            lp = os.path.join(runs_dir, r, "ledger.jsonl")
            if os.path.exists(lp):
                v = verify_ledger(lp)
                if not v.ok:
                    bad.append(f"{r}: seq {v.first_bad_seq}: {v.reason}")
    checks.append(check("ledger integrity (all runs)", not bad, "; ".join(bad) or "all chains verify"))
    return {"ok": all(c["status"] == "OK" for c in checks if c["required"]), "checks": checks}
