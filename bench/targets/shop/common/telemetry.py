"""Real telemetry writers shared by all services (logs, spans, metrics, thread-dump profiles)."""
from __future__ import annotations
import datetime
import json
import os
import sys
import threading
import time
import traceback

_lock = threading.Lock()
_DIR = os.environ.get("SHOP_TELEMETRY_DIR", "")


def _write(name: str, line: str) -> None:
    if not _DIR:
        return
    with _lock:
        with open(os.path.join(_DIR, name), "a", encoding="utf-8") as f:
            f.write(line + "\n")


def now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def log(svc: str, level: str, msg: str, **kv) -> None:
    extra = " ".join(f"{k}={v}" for k, v in kv.items())
    _write(f"{svc}.log", f"{now_iso()} {level} {svc} {msg} {extra}".rstrip())


def db_log(msg: str, **kv) -> None:
    extra = " ".join(f"{k}={v}" for k, v in kv.items())
    _write("db.log", f"{now_iso()} DB orders-db {msg} {extra}".rstrip())


def span(svc, name, trace_id, span_id, parent, start, dur_ms, status) -> None:
    _write("spans.jsonl", json.dumps({"trace": trace_id, "span": span_id, "parent": parent, "svc": svc, "name": name,
                                      "start_unix_ms": int(start * 1000), "dur_ms": round(dur_ms, 3), "status": status},
                                     sort_keys=True))


def metric(obj: dict) -> None:
    _write("pool_metrics.jsonl", json.dumps(dict(obj, ts=now_iso()), sort_keys=True))


def start_samplers(svc: str, pool=None, interval: float = 1.0, profile_every: int = 2) -> None:
    """Background resource sampler: pool state, process CPU/RSS, periodic thread dump (profile)."""
    import resource

    def run():
        n = 0
        while True:
            time.sleep(interval)
            n += 1
            ru = resource.getrusage(resource.RUSAGE_SELF)
            rec = {"svc": svc, "cpu_user_s": round(ru.ru_utime, 3), "cpu_sys_s": round(ru.ru_stime, 3),
                   "rss_kb": ru.ru_maxrss // (1024 if sys.platform == "darwin" else 1), "threads": threading.active_count()}
            if pool is not None:
                rec.update(pool.stats())
            metric(rec)
            if n % profile_every == 0:
                for tid, fr in sys._current_frames().items():
                    if tid == threading.get_ident():
                        continue
                    st = traceback.extract_stack(fr)
                    top = [f"{os.path.basename(s.filename)}:{s.name}:{s.lineno}" for s in st[-3:]]
                    _write("profile.txt", f"{now_iso()} {svc} thread={tid} stack={' > '.join(top)}")

    threading.Thread(target=run, daemon=True).start()
