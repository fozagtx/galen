"""Orders service: GET /orders/<id> -> order row + stock level from inventory."""
import json
import sqlite3
import time
import tomllib
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from common import telemetry
from orders.db import Pool, PoolTimeout

POOL = None
CFG = {}


def seed_db(path: str) -> None:
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE IF NOT EXISTS orders (id INTEGER PRIMARY KEY, sku TEXT, qty INTEGER)")
    c.executemany("INSERT OR REPLACE INTO orders VALUES (?,?,?)", [(i, f"sku-{i % 50}", 1 + i % 5) for i in range(1, 2001)])
    c.commit()
    c.close()


def fetch_stock(sku: str) -> dict:
    url = CFG["inventory"]["url"] + "/stock/" + sku
    with urllib.request.urlopen(url, timeout=CFG["inventory"]["timeout_s"]) as r:
        return json.loads(r.read())


def get_order(order_id: int) -> dict:
    with POOL.acquire() as conn:
        t0 = time.time()
        row = conn.execute("SELECT id, sku, qty FROM orders WHERE id = ?", (order_id,)).fetchone()
        telemetry.db_log("SELECT orders by id", id=order_id, dur_ms=round((time.time() - t0) * 1000, 3))
        if row is None:
            return {}
        stock = fetch_stock(row[1])
    return {"id": row[0], "sku": row[1], "qty": row[2], "stock": stock["available"]}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/health":
            return self._send(200, {"ok": True})
        t0 = time.time()
        trace = self.headers.get("X-Trace-Id", uuid.uuid4().hex[:12])
        sid = uuid.uuid4().hex[:8]
        status = 200
        try:
            body = get_order(int(self.path.rsplit("/", 1)[1]))
            if not body:
                status = 404
            self._send(status, body or {"error": "not found"})
        except PoolTimeout:
            status = 503
            self._send(503, {"error": "db pool exhausted"})
        except Exception as e:  # noqa: BLE001
            status = 500
            telemetry.log("orders", "ERROR", "unhandled", err=type(e).__name__)
            self._send(500, {"error": "internal"})
        dur = (time.time() - t0) * 1000
        telemetry.log("orders", "INFO", "request", path=self.path, status=status, dur_ms=round(dur, 1), trace=trace)
        telemetry.span("orders", "GET /orders/{id}", trace, sid, self.headers.get("X-Parent-Span"), t0, dur,
                       "ok" if status < 500 else "error")

    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


def main(port: int, inventory_port: int, cfg_path: str, db_path: str):
    global POOL, CFG
    raw = open(cfg_path).read().replace("{inventory_port}", str(inventory_port))
    CFG = tomllib.loads(raw)
    seed_db(db_path)
    POOL = Pool(db_path, CFG["db"].get("pool_size"), CFG["db"]["acquire_timeout_s"])
    telemetry.log("orders", "INFO", "started", pool_size=POOL.size)
    telemetry.start_samplers("orders", POOL)
    ThreadingHTTPServer.request_queue_size = 256
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
