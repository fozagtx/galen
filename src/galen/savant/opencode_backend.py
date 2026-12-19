"""Keyless Savant backend through the OpenCode CLI (free model `opencode/subq-savant-1.4-free`). Real calls only.

The packed context is written to a file and attached with -f; the prompt asks for ONE JSON object. Responses go through the same
schema validation and evidence_refs verification as the direct API backend. Usage is read from OpenCode's step_finish events."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile

MODEL = "opencode/subq-savant-1.4-free"


def parse_events(stdout: str) -> dict:
    """Parse `opencode run --format json` JSONL: concatenated text parts, summed token usage, error events."""
    text, errors = [], []
    usage = {"input": 0, "output": 0, "reasoning": 0, "cache_read": 0, "cost": 0.0}
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        t = e.get("type")
        if t == "text":
            text.append(e["part"].get("text", ""))
        elif t == "step_finish":
            tk = e["part"].get("tokens", {})
            usage["input"] += tk.get("input", 0)
            usage["output"] += tk.get("output", 0)
            usage["reasoning"] += tk.get("reasoning", 0)
            usage["cache_read"] += tk.get("cache", {}).get("read", 0)
            usage["cost"] += e["part"].get("cost", 0) or 0
        elif t == "error" or "error" in e:
            errors.append(json.dumps(e.get("error", e))[:300])
    return {"text": "".join(text), "usage": usage, "errors": errors}


def extract_json(text: str):
    s = text.strip()
    if s.startswith("```"):
        s = s.split("\n", 1)[1].rsplit("```", 1)[0]
    a, b = s.find("{"), s.rfind("}")
    return json.loads(s[a:b + 1])


MAX_ATTACH_BYTES = 9 * 1024 * 1024   # opencode refuses attachments larger than 10 MiB (measured), so large packs are split on line boundaries


def split_chunks(text: str, max_bytes: int = MAX_ATTACH_BYTES) -> list[str]:
    out, cur, size = [], [], 0
    for line in text.splitlines(keepends=True):
        b = len(line.encode("utf-8"))
        if cur and size + b > max_bytes:
            out.append("".join(cur)); cur, size = [], 0
        cur.append(line); size += b
    if cur:
        out.append("".join(cur))
    return out or [""]


def call_opencode(system: str, user: str, model: str = MODEL, timeout: int = 3600, cwd: str | None = None) -> dict:
    """One real `opencode run` call. The long user content is attached as a file; the system text rides in the prompt."""
    with tempfile.TemporaryDirectory() as d:
        files = []
        for i, part in enumerate(split_chunks(user), start=1):
            p = os.path.join(d, f"galen_context_part{i:02d}.txt")
            with open(p, "w", encoding="utf-8") as f:
                f.write(part)
            files += ["-f", p]
        prompt = (system + "\n\nThe full packed context (repository, diffs, config, computed facts, raw telemetry) and the task are in the attached "
                  "galen_context_partNN.txt files, in order; the task and output schema are at the END of the last file. Read all of it and reply "
                  "with ONLY the JSON object requested.")
        r = subprocess.run(["opencode", "run", "-m", model, "--format", "json", *files, prompt], capture_output=True, text=True,
                           timeout=timeout, cwd=cwd)
    ev = parse_events(r.stdout)
    ev["rc"], ev["stderr"] = r.returncode, r.stderr[-400:]
    return ev
