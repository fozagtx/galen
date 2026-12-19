"""Ledger verification: recompute hashes, check seq continuity, re-hash artifacts, replay transitions.

Reports the FIRST bad record. Deleting the very last records cannot be seen from the chain alone; it is caught
when ledger.head (or an externally recorded head, e.g. in a report) is compared via expected_head.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

from ..fsm.transitions import TRANSITIONS
from ..util import sha256_bytes
from .chain import GENESIS, entry_hash


@dataclass
class VerifyResult:
    ok: bool
    checked: int = 0
    first_bad_seq: int | None = None
    reason: str = ""
    head: str = GENESIS
    final_state: str | None = None
    problems: list = field(default_factory=list)

    def as_dict(self) -> dict:
        return self.__dict__.copy()


def verify_ledger(ledger_path: str, run_dir: str | None = None, expected_head: str | None = None,
                  legal: dict | None = None) -> VerifyResult:
    legal = legal or TRANSITIONS
    run_dir = run_dir or os.path.dirname(ledger_path)
    prev, state, n = GENESIS, None, 0

    def bad(seq, reason):
        return VerifyResult(False, n, seq, reason, prev, state)

    if not os.path.exists(ledger_path):
        return VerifyResult(False, 0, None, "ledger file missing")
    with open(ledger_path, encoding="utf-8") as f:
        raw = [ln for ln in f.read().splitlines() if ln.strip()]
    for idx, line in enumerate(raw, start=1):
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            return bad(idx, "unparseable record")
        if e.get("seq") != idx:
            return bad(idx, f"sequence break: expected {idx}, found {e.get('seq')} (deleted or reordered)")
        if e.get("prev_hash") != prev:
            return bad(idx, "prev_hash does not match previous entry (deleted, edited or reordered)")
        if entry_hash(e) != e.get("entry_hash"):
            return bad(idx, "entry_hash mismatch (record edited)")
        for a in e.get("artifacts", []):
            p = os.path.join(run_dir, a["path"])
            if not os.path.exists(p):
                return bad(idx, f"artifact missing: {a['path']}")
            with open(p, "rb") as fh:
                if sha256_bytes(fh.read()) != a["sha256"]:
                    return bad(idx, f"artifact hash mismatch: {a['path']}")
        if e["event"] == "transition":
            if state is None and e["state_from"] != "IDLE":
                return bad(idx, "first transition must leave IDLE")
            if state is not None and e["state_from"] != state:
                return bad(idx, f"transition from {e['state_from']} but machine was in {state}")
            if e["state_to"] not in legal.get(e["state_from"], []):
                return bad(idx, f"illegal transition {e['state_from']} -> {e['state_to']}")
        if e.get("state_to"):
            state = e["state_to"]
        prev = e["entry_hash"]
        n = idx
    if expected_head is not None and prev != expected_head:
        return VerifyResult(False, n, n, "head hash differs from recorded head (tail truncated or replaced)", prev, state)
    head_file = os.path.join(run_dir, "ledger.head")
    if expected_head is None and os.path.exists(head_file):
        with open(head_file) as fh:
            if fh.read().strip() != prev:
                return VerifyResult(False, n, n, "head hash differs from ledger.head (tail truncated)", prev, state)
    return VerifyResult(True, n, None, "ok", prev, state)
