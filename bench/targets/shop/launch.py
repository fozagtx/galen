"""Start the three shop services as child processes.
Usage: python launch.py --telemetry-dir D --gateway-port P   (orders = P+1, inventory = P+2)"""
import argparse
import os
import signal
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))


def wait(port, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1).read()
            return True
        except Exception:
            time.sleep(0.1)
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--telemetry-dir", required=True)
    ap.add_argument("--gateway-port", type=int, required=True)
    a = ap.parse_args()
    gp, op, ip = a.gateway_port, a.gateway_port + 1, a.gateway_port + 2
    os.makedirs(a.telemetry_dir, exist_ok=True)
    env = dict(os.environ, SHOP_TELEMETRY_DIR=a.telemetry_dir, PYTHONPATH=ROOT, PYTHONDONTWRITEBYTECODE="1")
    db = os.path.join(a.telemetry_dir, "orders.sqlite")
    ocfg = os.path.join(ROOT, "config", "orders.toml")
    gcfg = os.path.join(ROOT, "config", "gateway.toml")
    code = [f"from inventory.service import main; main({ip})",
            f"from orders.service import main; main({op}, {ip}, {ocfg!r}, {db!r})",
            f"from gateway.service import main; main({gp}, {op}, {gcfg!r})"]
    procs = [subprocess.Popen([sys.executable, "-c", c], cwd=ROOT, env=env) for c in code]
    ok = all(wait(p) for p in (ip, op, gp))
    print("READY" if ok else "FAILED", flush=True)

    def stop(*_):
        for p in procs:
            p.terminate()
        for p in procs:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
        sys.exit(0 if ok else 1)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    if not ok:
        stop()
    while True:
        time.sleep(1)


if __name__ == "__main__":
    main()
