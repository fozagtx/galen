"""Connection pool for the orders database (real sqlite3 connections)."""
import queue
import sqlite3
import threading
import time
from contextlib import contextmanager

from common import telemetry

DEFAULT_POOL_SIZE = 5


class PoolTimeout(Exception):
    pass


class Pool:
    def __init__(self, path: str, size: int | None, acquire_timeout_s: float):
        self.size = size or DEFAULT_POOL_SIZE
        self.timeout = acquire_timeout_s
        self._q: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self.in_use = 0
        self.waiting = 0
        self.timeouts = 0
        for _ in range(self.size):
            self._q.put(sqlite3.connect(path, check_same_thread=False))

    def stats(self) -> dict:
        return {"pool_size": self.size, "pool_in_use": self.in_use, "pool_waiting": self.waiting,
                "pool_timeouts": self.timeouts}

    @contextmanager
    def acquire(self):
        t0 = time.time()
        with self._lock:
            self.waiting += 1
        try:
            conn = self._q.get(timeout=self.timeout)
        except queue.Empty:
            with self._lock:
                self.waiting -= 1
                self.timeouts += 1
            telemetry.log("orders", "ERROR", "pool acquire timeout",
                          waited_ms=round((time.time() - t0) * 1000, 1), pool_size=self.size)
            raise PoolTimeout("pool exhausted")
        waited = (time.time() - t0) * 1000
        with self._lock:
            self.waiting -= 1
            self.in_use += 1
        if waited > 50:
            telemetry.log("orders", "WARN", "slow pool acquire", waited_ms=round(waited, 1), in_use=self.in_use)
        try:
            yield conn
        finally:
            with self._lock:
                self.in_use -= 1
            self._q.put(conn)
