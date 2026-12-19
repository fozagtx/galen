"""Build and run the target's existing tests (argv lists only; no shell)."""
from __future__ import annotations

import os
import subprocess
import sys


def build(root: str) -> dict:
    p = subprocess.run([sys.executable, "-m", "compileall", "-q", root], capture_output=True, text=True, cwd=root,
                       env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    return {"passed": p.returncode == 0, "rc": p.returncode, "output": (p.stdout + p.stderr)[-1500:]}


def run_tests(root: str, timeout: int = 300) -> dict:
    tdir = os.path.join(root, "tests")
    if not os.path.isdir(tdir):
        return {"passed": True, "rc": 0, "output": "no tests directory in target (nothing to run)", "ran": False}
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"], capture_output=True, text=True,
                       cwd=root, timeout=timeout, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    return {"passed": p.returncode == 0, "rc": p.returncode, "output": (p.stdout + p.stderr)[-1500:], "ran": True}
