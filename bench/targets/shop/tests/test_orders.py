import os
import sys
import threading
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pytest  # noqa: E402
from inventory import service as inv  # noqa: E402
from orders import db, service  # noqa: E402


def test_pool_default_applies(tmp_path):
    assert db.Pool(str(tmp_path / "a.sqlite"), None, 0.1).size == db.DEFAULT_POOL_SIZE


def test_pool_times_out_when_exhausted(tmp_path):
    p = db.Pool(str(tmp_path / "a.sqlite"), 1, 0.05)
    with p.acquire():
        with pytest.raises(db.PoolTimeout):
            with p.acquire():
                pass


def test_get_order_against_real_inventory(tmp_path):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), inv.H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    path = str(tmp_path / "o.sqlite")
    service.seed_db(path)
    service.POOL = db.Pool(path, 2, 1.0)
    service.CFG = {"inventory": {"url": f"http://127.0.0.1:{srv.server_address[1]}", "timeout_s": 2.0}}
    try:
        assert service.get_order(3)["stock"] == 100
    finally:
        srv.shutdown()
