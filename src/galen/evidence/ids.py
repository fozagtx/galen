"""Ref ID grammar. Every rendered line/record in the pack carries (or derives) one of these IDs.

LOG-{win}-{svc}-{line}      log_line       (win: base|cand ; svc: orders|gateway|inventory|db)
SPAN-{win}-{span_id}        span
MET-{win}-{line}            metric_fact    (resource / pool metric sample)
PROF-{win}-{line}           profile_frame  (thread dump sample)
K6-{win}-{line}             k6_record      (summary lines and per-request records)
SRC-{path}@{sha}#L{a}[-L{b}]  source_range
DIFF-{sha8}#hunk{n}         diff_hunk
CFG-{path}@{sha}#L{a}[-L{b}]  config_key
COMMIT-{sha8}               commit
FACT-F-{nnn}                metric_fact    (Computed Fact)
"""
from __future__ import annotations

import re
from dataclasses import dataclass

TELEMETRY_KINDS = {"log_line", "span", "metric_fact", "profile_frame", "k6_record"}

_PATTERNS = [
    ("log_line", re.compile(r"^LOG-(?P<win>[a-z]+)-(?P<svc>[a-z0-9_]+)-(?P<line>\d+)$")),
    ("span", re.compile(r"^SPAN-(?P<win>[a-z]+)-(?P<span>[0-9a-f]+)$")),
    ("metric_fact", re.compile(r"^MET-(?P<win>[a-z]+)-(?P<line>\d+)$")),
    ("profile_frame", re.compile(r"^PROF-(?P<win>[a-z]+)-(?P<line>\d+)$")),
    ("k6_record", re.compile(r"^K6-(?P<win>[a-z]+)-(?P<line>\d+)$")),
    ("source_range", re.compile(r"^SRC-(?P<path>.+)@(?P<sha>[0-9a-f]{7,40})#L(?P<a>\d+)(?:-L?(?P<b>\d+))?$")),
    ("config_key", re.compile(r"^CFG-(?P<path>.+)@(?P<sha>[0-9a-f]{7,40})#L(?P<a>\d+)(?:-L?(?P<b>\d+))?$")),
    ("diff_hunk", re.compile(r"^DIFF-(?P<sha>[0-9a-f]{7,40})#hunk(?P<n>\d+)$")),
    ("commit", re.compile(r"^COMMIT-(?P<sha>[0-9a-f]{7,40})$")),
    ("metric_fact", re.compile(r"^FACT-F-(?P<n>\d+)$")),
]


@dataclass
class ParsedRef:
    ref_id: str
    kind: str
    parts: dict


def parse_ref(ref_id: str) -> ParsedRef | None:
    for kind, rx in _PATTERNS:
        m = rx.match(ref_id or "")
        if m:
            return ParsedRef(ref_id, kind, m.groupdict())
    return None


def log_ref(win: str, svc: str, line: int) -> str:
    return f"LOG-{win}-{svc}-{line:08d}"


def line_ref(prefix: str, win: str, line: int) -> str:
    return f"{prefix}-{win}-{line:08d}"
