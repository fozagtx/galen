"""Gateway: /api/orders/<id> -> orders service, with upstream timeout and retries."""
import time
import tomllib
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from common import telemetry

CFG = {}
ORDERS = ""


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/health":
            return self._send(200, b'{"ok": true}')
        t0 = time.time()
        trace = uuid.uuid4().hex[:12]
        sid = uuid.uuid4().hex[:8]
        up = ORDERS + self.path.replace("/api", "", 1)
        attempts, code, body = 0, 502, b'{"error": "bad gateway"}'
        for attempt in range(1 + CFG["upstream"]["retries"]):
            attempts += 1
            try:
                req = urllib.request.Request(up, headers={"X-Trace-Id": trace, "X-Parent-Span": sid})
                with urllib.request.urlopen(req, timeout=CFG["upstream"]["timeout_s"]) as r:
                    code, body = r.status, r.read()
                break
            except urllib.error.HTTPError as e:
                code, body = e.code, e.read()
                if code < 500:
                    break
            except Exception:  # timeout / connection
                code, body = 504, b'{"error": "upstream timeout"}'
            telemetry.log("gateway", "WARN", "upstream failed, retrying", path=self.path, status=code,
                          attempt=attempt + 1, trace=trace)
        dur = (time.time() - t0) * 1000
        telemetry.log("gateway", "INFO", "request", path=self.path, status=code, attempts=attempts,
                      dur_ms=round(dur, 1), trace=trace, upstream=up)
        telemetry.span("gateway", "GET /api/orders/{id}", trace, sid, None, t0, dur, "ok" if code < 500 else "error")
        self._send(code, body)

    def _send(self, code, b):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


def main(port: int, orders_port: int, cfg_path: str):
    global CFG, ORDERS
    CFG = tomllib.loads(open(cfg_path).read())
    ORDERS = f"http://127.0.0.1:{orders_port}"
    telemetry.log("gateway", "INFO", "started", timeout_s=CFG["upstream"]["timeout_s"], retries=CFG["upstream"]["retries"])
    ThreadingHTTPServer.request_queue_size = 256
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
