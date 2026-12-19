"""Lossless-first context packer with a logged, disclosed reduction ladder.

Ladder (each step only if the pack is still over the ceiling, applied in this order):
  1. drop vendored / generated / lockfile content by listed path
  2. collapse identical repeated NORMAL log lines (WARN/ERROR are never collapsed)
  3. collapse identical normal trace shapes into templates (error or slow spans stay raw)
  4. trim the oldest history commits
Source reachable from affected endpoints and raw anomalous telemetry are never dropped. If it still does not fit,
packing fails (G4) unless an ablation explicitly allows hard truncation, which is recorded as truncation, never as lossless.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field

from ..evidence.store import EvidenceStore
from ..savant.prompts import SYSTEM
from ..util import estimate_tokens
from .budget import PACK_CEILING, SEGMENTS
from .manifest import build_manifest


class PackTooLarge(Exception):
    pass


@dataclass
class PackParams:
    drop_droppable: bool = False
    collapse_logs: bool = False
    collapse_spans: bool = False
    history_keep: int | None = None   # None = keep all history commits


@dataclass
class Pack:
    segments: list[dict]
    manifest: dict
    messages_prefix: str = ""


_TS = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z ")


def _numbered(text: str) -> str:
    return "\n".join(f"{i:>5}| {l}" for i, l in enumerate(text.split("\n"), start=1) if not (i == text.count("\n") + 1 and l == ""))


def _seg2_source(store, cand: str, params, protected: set[str], dropped: list):
    parts, n = [], 0
    for a in sorted(store.artifacts(kind="source_range"), key=lambda a: a["path"]):
        if not a["commit"].startswith(cand[:8]):
            continue
        if params.drop_droppable and a["meta"].get("droppable") and a["path"] not in protected:
            dropped.append(a["path"])
            continue
        parts.append(f"### SRC-{a['path']}@{a['commit'][:8]}\n{_numbered(store.read_blob(a['sha256']).decode())}")
        n += 1
    return "\n\n".join(parts), n


def _seg3_diff(store, params, base: str, cand: str, trimmed: list):
    rows = store.db.execute("SELECT sha,subject,author,date,body FROM commits").fetchall()
    commits = [dict(sha=r[0], subject=r[1], author=r[2], date=r[3], body=r[4]) for r in rows]
    order = store_meta(store, "commit_order") or [c["sha"] for c in commits]
    by = {c["sha"]: c for c in commits}
    ordered = [by[s] for s in order if s in by]
    in_range = set(store_meta(store, "in_range") or [])
    keep = ordered
    if params.history_keep is not None:
        hist = [c for c in ordered if c["sha"] not in in_range]
        drop = hist[params.history_keep:]
        trimmed.extend(c["sha"][:8] for c in drop)
        keep = [c for c in ordered if c not in drop]
    parts = []
    for c in keep:
        head = f"## COMMIT-{c['sha'][:8]} {'[IN CANDIDATE RANGE] ' if c['sha'] in in_range else '[history] '}{c['subject']}\n{c['author']} {c['date']}\n{c['body']}".rstrip()
        hunks = [r for r in store.db.execute("SELECT ref_id, artifact_id FROM hunks WHERE sha=? ORDER BY ref_id", (c["sha"],))]
        hunks.sort(key=lambda r: int(r[0].split("#hunk")[1]))
        body = "\n".join(f"### {rid}\n" + "\n".join(store.lines(aid)) for rid, aid in hunks)
        parts.append(head + "\n" + body)
    return "\n\n".join(parts), len(keep)


def store_meta(store: EvidenceStore, key: str):
    return store.get_meta(key)


def _seg4_config(store, params, dropped):
    parts, n = [], 0
    for a in sorted(store.artifacts(kind="config_key"), key=lambda a: (a["path"], a["commit"])):
        if a["meta"].get("file_kind") == "openapi":
            continue
        if params.drop_droppable and a["meta"].get("droppable"):
            dropped.append(a["path"]); continue
        parts.append(f"### CFG-{a['path']}@{a['commit'][:8]}\n{_numbered(store.read_blob(a['sha256']).decode())}")
        n += 1
    return "\n\n".join(parts), n


def _seg5_api(store, scope):
    parts, n = [], 0
    for a in sorted(store.artifacts(kind="config_key"), key=lambda a: (a["path"], a["commit"])):
        if a["meta"].get("file_kind") == "openapi":
            parts.append(f"### CFG-{a['path']}@{a['commit'][:8]}\n{_numbered(store.read_blob(a['sha256']).decode())}")
            n += 1
    rt = ["### ROUTE TABLE (derived by code from routes.py and the import graph)"]
    for e in (scope or {}).get("endpoints", []):
        rt.append(f"{e['route']} -> {e['handler']} reaches {', '.join(e['reachable'])}"
                  + (f" ; CHANGED-IN-DIFF: {', '.join(e['changed_hits'])}" if e["changed_hits"] else ""))
    return "\n\n".join(parts + ["\n".join(rt)]), n + 1


def _seg6_facts(store, detection):
    lines = ["### DETECTION (by code): " + json.dumps(detection, sort_keys=True)]
    lines += [f"FACT-{f['text']}" for f in store.facts()]
    return "\n".join(lines), len(lines)


def _window_text(store: EvidenceStore, win: str, params: PackParams, collapsed: list):
    out, items = [f"## TELEMETRY WINDOW {win} ({'baseline' if win == 'base' else 'candidate'})"], 0
    for a in store.artifacts(window=win):
        aid, kind = a["artifact_id"], a["kind"]
        lines = store.lines(aid)
        prefix = {"log_line": lambda i: f"LOG-{win}-{a['svc']}-{i:08d}", "metric_fact": lambda i: f"MET-{win}-{i:08d}",
                  "profile_frame": lambda i: f"PROF-{win}-{i:08d}", "k6_record": lambda i: f"K6-{win}-{i:08d}"}.get(kind)
        out.append(f"### {aid} ({len(lines)} records)")
        if kind == "span":
            recs = [(i, l, json.loads(l)) for i, l in enumerate(lines, start=1)]
            if params.collapse_spans and recs:
                durs = sorted(r[2]["dur_ms"] for r in recs)
                med = durs[len(durs) // 2]
                groups: dict = {}
                for i, l, d in recs:
                    if d["status"] == "ok" and d["dur_ms"] <= max(3 * med, 1):
                        groups.setdefault((d["svc"], d["name"]), []).append((i, d))
                        continue
                    out.append(f"SPAN-{win}-{d['span']} {l}"); items += 1
                for (svc, name), g in groups.items():
                    ds = sorted(x[1]["dur_ms"] for x in g)
                    out.append(f"SPAN-TEMPLATE {win} svc={svc} name={name} status=ok normal_count={len(g)} dur_ms[min={ds[0]},p50={ds[len(ds)//2]},max={ds[-1]}]"
                               f" first={g[0][1]['span']} last={g[-1][1]['span']} (normal spans collapsed; anomalous spans above are raw)")
                    collapsed.append({"artifact": aid, "kind": "span_template", "collapsed": len(g)})
                    items += 1
            else:
                for i, l, d in recs:
                    out.append(f"SPAN-{win}-{d['span']} {l}"); items += 1
            continue
        if prefix is None:
            continue
        if params.collapse_logs and kind == "log_line":
            runs: dict[str, list[int]] = {}
            order = []
            for i, l in enumerate(lines, start=1):
                body = _TS.sub("", l)
                if " WARN " in l or " ERROR " in l:
                    order.append(("raw", i, l)); continue
                if body not in runs:
                    runs[body] = []; order.append(("first", i, body))
                runs[body].append(i)
            for tag, i, l in order:
                if tag == "first" and len(runs[l]) > 1:
                    r = runs[l]
                    out.append(f"{prefix(i)} {lines[i-1]} [identical (ignoring timestamp) x{len(r)}; first={prefix(r[0])} last={prefix(r[-1])}]")
                    collapsed.append({"artifact": aid, "kind": "log_collapse", "collapsed": len(r) - 1}); items += 1
                elif tag == "first":
                    out.append(f"{prefix(i)} {lines[i-1]}"); items += 1
                elif tag == "raw":
                    out.append(f"{prefix(i)} {l}"); items += 1
            continue
        for i, l in enumerate(lines, start=1):
            out.append(f"{prefix(i)} {l}")
        items += len(lines)
    return "\n".join(out), items


def render(store: EvidenceStore, base: str, cand: str, scope: dict, detection: dict, params: PackParams, task_placeholder: str = "") -> tuple[list[dict], dict]:
    info = {"dropped": [], "trimmed": [], "collapsed": []}
    protected = set((scope or {}).get("protected_paths", []))
    texts = {1: (SYSTEM, 1)}
    texts[2] = _seg2_source(store, cand, params, protected, info["dropped"])
    texts[3] = _seg3_diff(store, params, base, cand, info["trimmed"])
    texts[4] = _seg4_config(store, params, info["dropped"])
    texts[5] = _seg5_api(store, scope)
    texts[6] = _seg6_facts(store, detection)
    texts[7] = _window_text(store, "base", params, info["collapsed"])
    texts[8] = _window_text(store, "cand", params, info["collapsed"])
    texts[9] = (task_placeholder, 1)
    segs = []
    for n, name, _ in SEGMENTS:
        t, items = texts[n]
        segs.append({"n": n, "name": name, "text": t, "tokens": estimate_tokens(t), "items": items})
    return segs, info


def pack_context(store: EvidenceStore, base: str, cand: str, scope: dict, detection: dict, ceiling: int = PACK_CEILING,
                 allow_truncate: bool = False, task_reserve: str = "") -> Pack:
    """Return a Pack whose manifest discloses every reduction. Raises PackTooLarge when it cannot fit (G4)."""
    ladder = [("full (lossless)", PackParams()),
              ("drop vendored/generated/lockfile paths", PackParams(drop_droppable=True)),
              ("collapse identical repeated normal log lines", PackParams(True, True)),
              ("collapse identical normal trace shapes into templates", PackParams(True, True, True))]
    n_hist = len([r for r in store.db.execute("SELECT 1 FROM commits")]) - len(store_meta(store, "in_range") or [])
    for keep in range(n_hist - 1, -1, -1):
        ladder.append((f"trim oldest history commits (keep {keep})", PackParams(True, True, True, keep)))
    segs = info = final = None
    for step, params in ladder:
        segs, info = render(store, base, cand, scope, detection, params, task_reserve)
        final = params
        if sum(s["tokens"] for s in segs) <= ceiling:
            break
    total = sum(s["tokens"] for s in segs)
    real = []   # only reductions that actually removed content are disclosed (and then lossless is False)
    if info["dropped"]:
        real.append({"step": "dropped vendored/generated/lockfile paths", "paths": sorted(set(info["dropped"]))})
    if info["collapsed"] and final.collapse_logs:
        n = sum(c["collapsed"] for c in info["collapsed"] if c["kind"] == "log_collapse")
        if n:
            real.append({"step": "collapsed identical repeated normal log lines", "records_collapsed": n})
    if info["collapsed"] and final.collapse_spans:
        n = sum(c["collapsed"] for c in info["collapsed"] if c["kind"] == "span_template")
        if n:
            real.append({"step": "collapsed identical normal trace shapes into templates", "spans_collapsed": n})
    if info["trimmed"]:
        real.append({"step": "trimmed oldest history commits", "commits": info["trimmed"]})
    truncated = []
    if total > ceiling:
        if not allow_truncate:
            raise PackTooLarge(f"pack is {total} estimated tokens after the full reduction ladder; ceiling {ceiling}. "
                               "Source reachable from affected endpoints and anomalous telemetry are never dropped.")
        order = sorted((s for s in segs if s["n"] in (2, 7, 8, 3)), key=lambda s: -s["tokens"])
        for s in order:
            over = sum(x["tokens"] for x in segs) - ceiling
            if over <= 0:
                break
            cut = min(s["tokens"] - 1000, over)
            if cut <= 0:
                continue
            keep_chars = (s["tokens"] - cut) * 4
            before = s["tokens"]
            s["text"] = s["text"][:keep_chars].rsplit("\n", 1)[0] + "\n[TRUNCATED BY ABLATION CEILING]"
            s["tokens"] = estimate_tokens(s["text"])
            truncated.append({"segment": s["n"], "tokens_before": before, "tokens_after": s["tokens"]})
    manifest = build_manifest(segs, real, ceiling, truncated)
    return Pack(segs, manifest)


def user_message(pack: Pack, task: str) -> str:
    heads = {s["n"]: s["name"] for s in pack.segments}
    body = "\n\n".join(f"=== SEGMENT {s['n']}: {heads[s['n']]} ===\n{s['text']}" for s in pack.segments if s["n"] in (2, 3, 4, 5, 6, 7, 8))
    return body + f"\n\n=== SEGMENT 9: Task and output schema ===\n{task}"


def write_pack(pack: Pack, pack_dir: str) -> None:
    os.makedirs(pack_dir, exist_ok=True)
    for s in pack.segments:
        with open(os.path.join(pack_dir, f"seg{s['n']}.txt"), "w", encoding="utf-8") as f:
            f.write(s["text"])
