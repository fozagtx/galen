"""Inventory service: GET /stock/<sku>. Real downstream with fixed processing latency."""
import json
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from common import telemetry

LATENCY_S = 0.06


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/health":
            b = b'{"ok": true}'
        else:
            t0 = time.time()
            time.sleep(LATENCY_S)
            b = json.dumps({"sku": self.path.rsplit("/", 1)[1], "available": 100}).encode()
            dur = (time.time() - t0) * 1000
            telemetry.log("inventory", "INFO", "request", path=self.path, status=200, dur_ms=round(dur, 1))
            telemetry.span("inventory", "GET /stock/{sku}", uuid.uuid4().hex[:12], uuid.uuid4().hex[:8], None, t0, dur, "ok")
        self.send_response(200)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


def main(port: int):
    ThreadingHTTPServer.request_queue_size = 256
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
