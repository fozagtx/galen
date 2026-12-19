"""Append-only, hash-chained JSONL ledger.

entry_hash = sha256(canonical_json(entry without entry_hash)); genesis prev_hash = 64 zeros.
The only write path is Ledger.append; it refuses to extend a chain whose tail no longer matches memory/disk.
"""
from __future__ import annotations

import datetime
import json
import os
import threading
from dataclasses import dataclass

from ..util import canonical_json, sha256_bytes, sha256_text

GENESIS = "0" * 64


class LedgerCorrupt(Exception):
    pass


def entry_hash(entry: dict) -> str:
    e = {k: v for k, v in entry.items() if k != "entry_hash"}
    return sha256_text(canonical_json(e))


@dataclass
class Ledger:
    run_dir: str
    run_id: str

    def __post_init__(self):
        self.path = os.path.join(self.run_dir, "ledger.jsonl")
        self.head_path = os.path.join(self.run_dir, "ledger.head")
        self._lock = threading.Lock()
        os.makedirs(os.path.join(self.run_dir, "artifacts"), exist_ok=True)
        self.seq = 0
        self.head = GENESIS
        if os.path.exists(self.path):
            last = None
            with open(self.path, encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        last = json.loads(line)
            if last:
                self.seq, self.head = last["seq"], last["entry_hash"]

    # ---- artifacts (content-addressed run artifacts referenced by entries)
    def put_artifact(self, name: str, data: bytes | str) -> dict:
        b = data.encode("utf-8") if isinstance(data, str) else data
        rel = os.path.join("artifacts", name)
        full = os.path.join(self.run_dir, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as f:
            f.write(b)
        return {"path": rel, "sha256": sha256_bytes(b)}

    def _tail_ok(self) -> bool:
        if self.seq == 0:
            return not os.path.exists(self.path) or os.path.getsize(self.path) == 0
        with open(self.path, "rb") as f:
            lines = [ln for ln in f.read().splitlines() if ln.strip()]
        if not lines:
            return False
        last = json.loads(lines[-1])
        return last.get("seq") == self.seq and last.get("entry_hash") == self.head and entry_hash(last) == self.head

    def append(self, event: str, actor: str, state_from: str | None, state_to: str | None, payload=None,
               artifact_refs: list[str] | None = None, artifacts: list[dict] | None = None,
               usage: dict | None = None) -> dict:
        with self._lock:
            if not self._tail_ok():  # R9: append-only; refuse to extend a tampered chain
                raise LedgerCorrupt("ledger tail does not match chain head; refusing to append")
            self.seq += 1
            entry = {
                "seq": self.seq,
                "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds"),
                "run_id": self.run_id,
                "state_from": state_from,
                "state_to": state_to,
                "event": event,
                "actor": actor,
                "payload_sha256": sha256_text(canonical_json(payload)) if payload is not None else None,
                "artifact_refs": artifact_refs or [],
                "artifacts": artifacts or [],
                "usage": usage,
                "prev_hash": self.head,
            }
            entry["entry_hash"] = entry_hash(entry)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, sort_keys=True, ensure_ascii=False) + "\n")
            self.head = entry["entry_hash"]
            with open(self.head_path, "w") as f:
                f.write(self.head + "\n")
            return entry

    def read(self) -> list[dict]:
        if not os.path.exists(self.path):
            return []
        with open(self.path, encoding="utf-8") as f:
            return [json.loads(ln) for ln in f if ln.strip()]
