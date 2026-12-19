"""Patch application in a scratch worktree: expected_original is checked, edits applied, files parsed, unified diff rendered."""
from __future__ import annotations

import ast
import difflib
import json
import os
import tomllib
from collections import defaultdict


class PatchError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code, self.message = code, message


def _parse_check(path: str, text: str) -> None:
    try:
        if path.endswith(".py"):
            ast.parse(text)
        elif path.endswith(".toml"):
            tomllib.loads(text)
        elif path.endswith(".json"):
            json.loads(text)
    except Exception as e:  # noqa: BLE001
        raise PatchError("SYNTAX_ERROR", f"{path} does not parse after the edit: {e}")


def apply_edits(root: str, edits: list[dict]) -> dict:
    """Apply PatchEdits under root (a scratch copy). Raises PatchError(code) on any problem; nothing is written on failure."""
    by_file = defaultdict(list)
    for e in edits:
        by_file[e["path"]].append(e)
    results, diffs = {}, []
    for path, es in by_file.items():
        full = os.path.join(root, path)
        if not os.path.isfile(full):
            raise PatchError("MISSING_FILE", f"{path} does not exist in the candidate snapshot")
        orig = open(full, encoding="utf-8").read()
        trailing_nl = orig.endswith("\n")
        lines = orig.split("\n")
        if trailing_nl:
            lines.pop()
        es = sorted(es, key=lambda e: e["start_line"], reverse=True)
        prev_start = None
        for e in es:
            s, t = e["start_line"], e["end_line"]
            if s < 1 or t < s or t > len(lines):
                raise PatchError("RANGE", f"{path}: lines {s}-{t} outside 1..{len(lines)}")
            if prev_start is not None and t >= prev_start:
                raise PatchError("RANGE", f"{path}: overlapping edits")
            actual = "\n".join(lines[s - 1:t])
            if actual != e["expected_original"].rstrip("\n"):
                raise PatchError("EXPECTED_ORIGINAL_MISMATCH", f"{path}:{s}-{t} does not match expected_original")
            repl = e["replacement"].rstrip("\n").split("\n") if e["replacement"].strip("\n") != "" else []
            lines[s - 1:t] = repl
            prev_start = s
        new = "\n".join(lines) + ("\n" if trailing_nl else "")
        _parse_check(path, new)
        results[path] = new
        diffs.append("".join(difflib.unified_diff(orig.splitlines(True), new.splitlines(True), f"a/{path}", f"b/{path}")))
    for path, new in results.items():
        open(os.path.join(root, path), "w", encoding="utf-8").write(new)
    diff = "".join(diffs)
    added = sum(1 for l in diff.splitlines() if l.startswith("+") and not l.startswith("+++"))
    removed = sum(1 for l in diff.splitlines() if l.startswith("-") and not l.startswith("---"))
    return {"diff": diff, "files": sorted(results), "lines_added": added, "lines_removed": removed}
