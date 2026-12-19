"""Arm D: agentic grep. Typed search/read tools in a loop with a fixed step budget (the model chooses each action)."""
from __future__ import annotations

import json
import re

from .common import estimate_tokens

ACTION_SCHEMA = {"title": "grep_step", "type": "object", "required": ["action"], "properties": {
    "action": {"type": "string", "enum": ["grep", "read", "final"]},
    "pattern": {"type": "string"}, "segment": {"type": "integer"}, "start_line": {"type": "integer"}, "end_line": {"type": "integer"}}}

MAX_HITS = 40
MAX_READ = 120


class GrepTools:
    """grep(pattern, segment?) and read(segment, start_line, end_line) over the same rendered corpus every arm sees."""

    def __init__(self, texts: dict[int, str]):
        self.lines = {s: t.split("\n") for s, t in texts.items()}

    def grep(self, pattern: str, segment: int | None = None) -> str:
        try:
            rx = re.compile(pattern, re.I)
        except re.error as e:
            return f"invalid regex: {e}"
        out = []
        for s, ls in sorted(self.lines.items()):
            if segment is not None and s != segment:
                continue
            for i, l in enumerate(ls, start=1):
                if rx.search(l):
                    out.append(f"seg{s}:{i}: {l[:240]}")
                    if len(out) >= MAX_HITS:
                        return "\n".join(out) + f"\n[truncated at {MAX_HITS} hits]"
        return "\n".join(out) or "(no matches)"

    def read(self, segment: int, start_line: int, end_line: int) -> str:
        ls = self.lines.get(segment)
        if ls is None:
            return f"unknown segment {segment}"
        s, e = max(1, start_line), min(len(ls), end_line, start_line + MAX_READ - 1)
        return "\n".join(f"seg{segment}:{i}: {ls[i-1]}" for i in range(s, e + 1))

    def execute(self, act: dict) -> str:
        if act["action"] == "grep":
            return self.grep(act.get("pattern", ""), act.get("segment"))
        if act["action"] == "read":
            return self.read(act.get("segment", 0), act.get("start_line", 1), act.get("end_line", 1))
        return ""


def run_loop(client, tools: GrepTools, header: str, steps: int = 8) -> dict:
    """Drive the loop with the live client. Returns {observations, tokens_seen, steps_used}."""
    obs, seen_tokens = [], 0
    transcript = header
    for i in range(steps):
        msgs = [{"role": "system", "content": "You search an evidence corpus with typed tools. Reply with ONE JSON action: "
                 "grep{pattern,segment?} | read{segment,start_line,end_line} | final. Segments: 2 source, 3 diffs, 4 config, 5 api/routes, 7 baseline telemetry, 8 candidate telemetry."},
                {"role": "user", "content": transcript + f"\n\nSteps left: {steps - i}."}]
        r = client.complete(msgs, ACTION_SCHEMA)
        act = r.content
        if act["action"] == "final":
            break
        res = tools.execute(act)
        seen_tokens += estimate_tokens(res)
        obs.append({"action": act, "result": res})
        transcript += f"\n\nACTION {json.dumps(act)}\nRESULT:\n{res}"
    return {"observations": obs, "tokens_seen": seen_tokens, "steps_used": len(obs), "transcript": transcript}
