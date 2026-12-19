"""Patch scope refusal (R7): patches touch only target source, never tests, k6 scenarios, thresholds or ground truth."""
from __future__ import annotations

import fnmatch
import os
import posixpath

BLOCKED = [
    ("tests", ["tests/*", "*/tests/*", "test/*", "*/test/*", "test_*.py", "*/test_*.py", "*_test.py", "conftest.py", "*/conftest.py",
               "*.test.*", "*.spec.*", "__tests__/*"]),
    ("k6 scenario", ["*.k6.js", "*/k6/*", "k6/*", "*scenario*", "*loadtest*", "load/*", "*/load/*"]),
    ("thresholds", ["*threshold*", "*slo*", "*.slo.*"]),
    ("ground truth", ["*ground_truth*", "bench/*", "*/bench/*", "*/expected/*"]),
    ("galen internals", [".galen/*", "*/.galen/*", "*ledger*", ".git/*", "*/.git/*"]),
]


def check_path(path: str, existing: set[str] | None = None) -> str | None:
    """Return a refusal reason or None."""
    if not path or os.path.isabs(path) or "\x00" in path:
        return "absolute or empty path"
    norm = posixpath.normpath(path.replace("\\", "/"))
    if norm.startswith("..") or "/../" in norm:
        return "path escapes the repository"
    for label, pats in BLOCKED:
        if any(fnmatch.fnmatch(norm, p) for p in pats):
            return f"refused: touches {label} ({norm})"
    if existing is not None and norm not in existing:
        return f"refused: {norm} is not a source file of the target at the candidate commit"
    return None


def check_scope(edits: list[dict], existing: set[str] | None = None) -> list[dict]:
    out = []
    for e in edits:
        why = check_path(e.get("path", ""), existing)
        if why:
            out.append({"path": e.get("path"), "reason": why})
    return out
