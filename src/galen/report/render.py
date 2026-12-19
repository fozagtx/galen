"""Static HTML report with inline SVG charts and in-page ledger verification. Only measured values are rendered;
anything not reached in the run is shown as 'not reached' with the reason."""
from __future__ import annotations

import html
import json
import os

from ..evidence.store import EvidenceStore
from ..ledger.verify import verify_ledger
from ..verify.evidence_refs import collect_refs

E = html.escape


def _j(run_dir: str, name: str):
    p = os.path.join(run_dir, "artifacts", name)
    return json.load(open(p)) if os.path.exists(p) else None


def _bars(series: dict[str, dict], keys=("p50_ms", "p95_ms", "p99_ms")) -> str:
    colors = {"baseline": "#4b7bec", "candidate": "#eb3b5a", "patched": "#20bf6b"}
    mx = max([s[k] for s in series.values() for k in keys] + [1])
    w, h, bw = 560, 200, 26
    out = [f'<svg viewBox="0 0 {w} {h + 40}" width="100%" role="img" aria-label="latency chart">']
    x = 20
    for k in keys:
        for name, s in series.items():
            bh = int(h * s[k] / mx)
            out.append(f'<rect x="{x}" y="{h - bh + 10}" width="{bw}" height="{bh}" fill="{colors.get(name, "#888")}"/>'
                       f'<text x="{x + bw / 2}" y="{h - bh + 4}" font-size="9" text-anchor="middle">{s[k]:.0f}</text>')
            x += bw + 4
        out.append(f'<text x="{x - (bw + 4) * len(series) / 2}" y="{h + 28}" font-size="11" text-anchor="middle">{k[:-3]}</text>')
        x += 24
    leg = " ".join(f'<tspan fill="{c}">&#9632; {n}</tspan>' for n, c in colors.items() if n in series)
    out.append(f'<text x="20" y="{h + 40}" font-size="11">{leg}</text></svg>')
    return "".join(out)


def _refs_in(obj) -> list[str]:
    return sorted({r["ref_id"] for r in collect_refs(obj)})


def render_report(run_dir: str, out_path: str, live=None) -> str:
    cfg = _j(run_dir, "run.json") or {}
    change = _j(run_dir, "change.json")
    det = _j(run_dir, "detection.json")
    facts = _j(run_dir, "facts.json")
    manifest = _j(run_dir, "manifest.json")
    outcome = _j(run_dir, "outcome.json") or {"outcome": "(run not terminal)", "detail": ""}
    rec = _j(run_dir, "recovery_full.json")
    ledger_path = os.path.join(run_dir, "ledger.jsonl")
    entries = [json.loads(l) for l in open(ledger_path)] if os.path.exists(ledger_path) else []
    v = verify_ledger(ledger_path, run_dir) if entries else None
    store = EvidenceStore(os.path.join(run_dir, "evidence")) if os.path.exists(os.path.join(run_dir, "evidence", "index.db")) else None
    diag = None
    for n in range(5, 0, -1):
        diag = _j(run_dir, f"diagnosis_{n}.json") or diag
        if diag:
            break
    challenge = next((x for x in (_j(run_dir, f"challenge_{n}.json") for n in range(3, 0, -1)) if x), None)
    adjud = None
    for e in reversed(entries):
        if e["event"] == "adjudicated":
            adjud = _j(run_dir, os.path.basename(e["artifacts"][0]["path"])) if e["artifacts"] else None
            break
    diff = ""
    for e in reversed(entries):
        if e["event"] == "patch_applied":
            diff = open(os.path.join(run_dir, e["artifacts"][0]["path"])).read()
            break
    drawer = {}
    if store:
        for rid in _refs_in(diag) + _refs_in(challenge):
            r = store.resolve(rid)
            drawer[rid] = r.text[:4000] if r else "(does not resolve)"
    series = {}
    if facts:
        series = {"baseline": facts["base"], "candidate": facts["cand"]}
    if rec:
        pass
    o = []
    a = o.append
    a("<!doctype html><meta charset=utf-8><title>Galen report</title><style>body{font:14px/1.5 system-ui;max-width:1050px;margin:2em auto;padding:0 1em;color:#222}"
      "h1{margin:.2em 0}h2{border-bottom:1px solid #ddd;padding-bottom:.2em;margin-top:1.8em}table{border-collapse:collapse}td,th{border:1px solid #ddd;padding:3px 8px;text-align:left;font-size:13px}"
      "pre{background:#f6f8fa;padding:8px;overflow:auto;font-size:12px}.chip{display:inline-block;border:1px solid #999;border-radius:10px;padding:0 7px;margin:1px;font-size:11px;cursor:pointer;background:#fafafa}"
      ".ok{color:#0a7d3b}.bad{color:#c0262d}.muted{color:#777}#drawer{position:fixed;right:0;top:0;width:42%;height:100%;background:#fff;border-left:2px solid #333;padding:1em;overflow:auto;display:none}"
      "</style>")
    status_cls = "ok" if outcome["outcome"] == "FIXED_VERIFIED" else "bad" if outcome["outcome"] in ("HALTED", "PATCH_REJECTED", "INCONCLUSIVE") else ""
    a(f"<h1>Galen verdict: <span class={status_cls}>{E(outcome['outcome'])}</span></h1><p>{E(outcome.get('detail', ''))}</p>")
    a(f"<p>run <code>{E(cfg.get('run_id', ''))}</code> | baseline <code>{E((change or {}).get('base', '?')[:12])}</code> candidate <code>{E((change or {}).get('candidate', '?')[:12])}</code>"
      f" | ledger head <code>{E(v.head if v else '')}</code> | verify: <b class={'ok' if v and v.ok else 'bad'}>{'OK (%d records)' % v.checked if v and v.ok else E(v.reason) if v else 'no ledger'}</b></p>")
    a("<h2>Before and after</h2>")
    if facts:
        a(_bars(series))
        a("<table><tr><th>window</th><th>requests</th><th>p50 ms</th><th>p95 ms</th><th>p99 ms</th><th>ok req/s</th><th>error rate</th></tr>")
        for n, s in series.items():
            a(f"<tr><td>{n}</td><td>{s['requests']}</td><td>{s['p50_ms']:.1f}</td><td>{s['p95_ms']:.1f}</td><td>{s['p99_ms']:.1f}</td><td>{s['throughput_ok_rps']:.1f}</td><td>{s['error_rate']:.4f}</td></tr>")
        a("</table>")
        a(f"<p>detection: <b>{E(det['verdict'])}</b> ({E('; '.join(det['reasons']))}). Real k6 runs against the real target app; numbers come from this run's k6 records.</p>")
        a("<p class=muted>The patched column appears only after RELOAD_TEST. " + ("" if rec else "Not reached in this run.") + "</p>")
    else:
        a("<p class=muted>not reached (load phase did not complete)</p>")
    if rec:
        a("<h2>Recovery proof</h2><table><tr><th>check</th><th>passed</th><th>detail</th></tr>")
        for c in rec["checks"]:
            a(f"<tr><td>{c['name']}</td><td class={'ok' if c['passed'] else 'bad'}>{c['passed']}</td><td>{E(c['detail'])}</td></tr>")
        a(f"</table><p>repetitions: {rec['n_reps']}; minimality: {E(json.dumps(rec.get('minimality')))}</p>")
    a("<h2>Context manifest</h2>")
    if manifest:
        a(f"<p>token counts are <b>{E(manifest['token_count_basis'])}</b>. total {manifest['total_tokens']:,} of ceiling {manifest['ceiling_tokens']:,}; "
          f"lossless: <b>{manifest['lossless']}</b>; est. uncached input cost ${manifest['est_uncached_input_cost_usd']}</p><table><tr><th>#</th><th>segment</th><th>tokens (est.)</th><th>items</th><th>sha256</th></tr>")
        for s in manifest["segments"]:
            a(f"<tr><td>{s['n']}</td><td>{E(s['name'])}</td><td>{s['tokens']:,}</td><td>{s['items']}</td><td><code>{s['sha256'][:12]}</code></td></tr>")
        a("</table>")
        a(f"<p>reductions: {E(json.dumps(manifest['reductions'])) if manifest['reductions'] else 'none (nothing was dropped)'}; truncation: {E(json.dumps(manifest['truncated'])) if manifest['truncated'] else 'none'}</p>")
        usage = [e["usage"] for e in entries if e.get("usage")]
        a("<p>model calls: " + (E(json.dumps(usage)) if usage else "none (no live Savant call was made in this run)") + "</p>")
    else:
        a("<p class=muted>not reached (no regression detected, or run halted before packing)</p>")
    a("<h2>State-machine walk</h2><table><tr><th>seq</th><th>from</th><th>to</th><th>event</th><th>actor</th><th>detail</th></tr>")
    for e in entries:
        if e["event"] in ("transition", "gate_passed", "gate_failed", "refusal", "findings_rejected", "blocked", "terminal", "detected", "error", "warning"):
            cls = "bad" if e["event"] in ("gate_failed", "refusal", "findings_rejected", "blocked", "error") else ""
            a(f"<tr class={cls}><td id=seq{e['seq']}>{e['seq']}</td><td>{E(str(e['state_from']))}</td><td>{E(str(e['state_to']))}</td><td>{e['event']}</td><td>{E(e['actor'])}</td><td>{E(','.join(e['artifact_refs']))}</td></tr>")
    a("</table>")
    a("<h2>Causal chain</h2>")
    if diag:
        for h in diag["hypotheses"]:
            a(f"<h3>{E(h['hypothesis_id'])}: {E(h['fault_class'])} (confidence {h['confidence']})</h3><p>{E(h['root_cause']['explanation'])}</p><ol>")
            for hop in h["causal_chain"]:
                chips = "".join(f"<span class=chip onclick=\"show('{E(r['ref_id'])}')\">{E(r['ref_id'])}</span>" for r in hop["evidence_refs"])
                a(f"<li>{E(hop['statement'])}<br>{chips}</li>")
            a("</ol>")
    else:
        a("<p class=muted>not reached: no diagnosis was produced" + (f" ({E(outcome['detail'])})" if outcome.get("detail") else "") + "</p>")
    a("<h2>Alternative Narrative</h2>")
    if challenge:
        for c in challenge["challenges"]:
            a(f"<p><b>{E(c['hypothesis_id'])}</b>: verdict {E(c['verdict'])}. {E(c['counter_case'])}</p>")
    else:
        a("<p class=muted>not reached</p>")
    if adjud:
        a("<pre>" + E(json.dumps(adjud["rows"], indent=1)) + "</pre>")
    a("<h2>Patch</h2>" + (f"<pre>{E(diff)}</pre>" if diff else "<p class=muted>not reached</p>"))
    a("<h2>Baseline comparison (arms B-D)</h2>")
    bp = os.path.join(run_dir, "baselines.json")
    a("<pre>" + E(open(bp).read()) + "</pre>" if os.path.exists(bp) else "<p class=muted>[measured] not run for this case (needs live Savant: <code>galen bench</code>)</p>")
    a("<h2>Ledger</h2><button onclick=verifyLedger()>verify in page</button> <span id=vres></span><pre id=ledger>" + E("\n".join(json.dumps(e, sort_keys=True) for e in entries)) + "</pre>")
    a(f"<div id=drawer><a href=# onclick=\"document.getElementById('drawer').style.display='none';return false\">close</a><h3 id=dt></h3><pre id=db></pre></div>")
    a("<script>const D=" + json.dumps(drawer).replace("</", "<\\/") + ";function show(r){dt.textContent=r;db.textContent=D[r]||'(not resolved)';drawer.style.display='block'}"
      "function canon(o){if(Array.isArray(o))return '['+o.map(canon).join(',')+']';if(o&&typeof o=='object')return '{'+Object.keys(o).sort().map(k=>JSON.stringify(k)+':'+canon(o[k])).join(',')+'}';return JSON.stringify(o)}"
      "async function sha(s){const b=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(s));return [...new Uint8Array(b)].map(x=>x.toString(16).padStart(2,'0')).join('')}"
      "async function verifyLedger(){let prev='0'.repeat(64),n=0;for(const l of ledger.textContent.trim().split('\\n')){const e=JSON.parse(l);n++;if(e.seq!==n||e.prev_hash!==prev){vres.textContent='BAD at seq '+e.seq;return}"
      "const h=e.entry_hash;delete e.entry_hash;if(await sha(canon(e))!==h){vres.textContent='BAD hash at seq '+n+' (note: float formatting can differ from Python)';return}prev=h}vres.textContent='chain OK ('+n+' records)'}</script>")
    html_text = "\n".join(o)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html_text)
    return out_path
