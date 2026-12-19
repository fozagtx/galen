"""Real k6 runs against the real target app. Services are child processes of this runner; k6 is invoked with argv."""
from __future__ import annotations

import datetime
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from dataclasses import dataclass

from .scenario_scaffold import ScenarioParams, render_script, scenario_hash


class LoadError(RuntimeError):
    pass


@dataclass
class WindowResult:
    label: str
    dir: str
    start_ts: float
    end_ts: float
    params: dict
    scenario_sha256: str
    port: int
    n_records: int


def free_port_block(n: int = 3) -> int:
    for _ in range(50):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            base = s.getsockname()[1]
        socks, ok = [], True
        for i in range(n):
            t = socket.socket()
            try:
                t.bind(("127.0.0.1", base + i))
                socks.append(t)
            except OSError:
                ok = False
                break
        for t in socks:
            t.close()
        if ok:
            return base
    raise LoadError("no free port block")


def k6_path() -> str | None:
    return shutil.which("k6")


def _iso_to_ts(s: str) -> float:
    return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def compact_k6_raw(raw_path: str, out_path: str) -> int:
    """Stream k6's --out json file and keep one compact record per HTTP request (duration + status)."""
    n = 0
    with open(raw_path, encoding="utf-8") as f, open(out_path, "w", encoding="utf-8") as o:
        for line in f:
            if '"http_req_duration"' not in line or '"type":"Point"' not in line:
                continue
            d = json.loads(line)
            data = d["data"]
            tags = data.get("tags", {})
            o.write(json.dumps({"t": round(_iso_to_ts(data["time"]), 3), "dur_ms": round(data["value"], 3),
                                "status": int(tags.get("status", 0)), "url": tags.get("name", "")}, sort_keys=True) + "\n")
            n += 1
    return n


def run_window(worktree: str, label: str, params: ScenarioParams, out_dir: str, shop_subdir: str = "") -> WindowResult:
    """Start the target from `worktree`, run the identical k6 scenario, collect real telemetry into out_dir."""
    params.validate()
    k6 = k6_path()
    if not k6:
        raise LoadError("k6 not found on PATH")
    root = os.path.join(worktree, shop_subdir) if shop_subdir else worktree
    launch = os.path.join(root, "launch.py")
    if not os.path.exists(launch):
        raise LoadError(f"target has no launch.py at {launch}")
    os.makedirs(out_dir, exist_ok=True)
    tel = os.path.join(out_dir, "telemetry")
    shutil.rmtree(tel, ignore_errors=True)
    os.makedirs(tel)
    port = free_port_block(3)
    script_path = os.path.join(out_dir, "scenario.k6.js")
    with open(script_path, "w") as f:
        f.write(render_script(params))
    srv = subprocess.Popen([sys.executable, launch, "--telemetry-dir", tel, "--gateway-port", str(port)],
                           stdout=subprocess.PIPE, text=True, cwd=root)
    try:
        ready = srv.stdout.readline().strip()
        if ready != "READY":
            raise LoadError(f"target failed to start ({ready!r})")
        time.sleep(0.5)
        raw = os.path.join(out_dir, "k6_raw.json")
        env = dict(os.environ, BASE_URL=f"http://127.0.0.1:{port}", K6_NO_USAGE_REPORT="true")
        t0 = time.time()
        p = subprocess.run([k6, "run", "--quiet", "--summary-export", os.path.join(out_dir, "k6_summary.json"),
                            "--out", f"json={raw}", script_path], env=env, capture_output=True, text=True)
        t1 = time.time()
        if p.returncode not in (0, 99):
            raise LoadError(f"k6 failed rc={p.returncode}: {p.stderr[-400:]}")
        time.sleep(1.2)  # let samplers flush a final sample
    finally:
        srv.send_signal(signal.SIGTERM)
        try:
            srv.wait(timeout=10)
        except subprocess.TimeoutExpired:
            srv.kill()
    n = compact_k6_raw(raw, os.path.join(out_dir, "k6_records.jsonl"))
    os.remove(raw)
    for f in ("orders.sqlite", "orders.sqlite-journal"):
        try:
            os.remove(os.path.join(tel, f))
        except OSError:
            pass
    for f in ("profile.txt", "pool_metrics.jsonl", "spans.jsonl", "orders.log", "gateway.log", "inventory.log", "db.log"):
        open(os.path.join(tel, f), "a").close()
    meta = {"label": label, "start_ts": t0, "end_ts": t1, "params": params.as_dict(),
            "scenario_sha256": scenario_hash(params), "n_records": n}
    with open(os.path.join(out_dir, "window.json"), "w") as f:
        json.dump(meta, f, indent=1, sort_keys=True)
    return WindowResult(label, out_dir, t0, t1, params.as_dict(), meta["scenario_sha256"], port, n)
