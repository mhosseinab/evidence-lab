"""Per-client token-bucket request limiter for the HTTP API.

State is per process. It bounds request bursts from one client; spending is
bounded separately by provider budgets. Behind a reverse proxy every client
shares the proxy address unless it sends an operator token, so deployments
that need per-user limits should also limit at the proxy.
"""
from __future__ import annotations

import hashlib
import math
import threading
import time
from collections import OrderedDict
from collections.abc import Callable


class RateLimiter:
    def __init__(self, per_minute: int, *, max_clients: int = 10_000, clock: Callable[[], float] = time.monotonic):
        if per_minute < 1:
            raise ValueError("per_minute must be positive")
        self.capacity = float(per_minute)
        self.refill_per_second = per_minute / 60.0
        self.max_clients = max_clients
        self._clock = clock
        self._buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()
        self._lock = threading.Lock()

    def acquire(self, key: str) -> float:
        """Consume one request; return 0 when allowed, else seconds to wait."""
        now = self._clock()
        with self._lock:
            tokens, updated = self._buckets.pop(key, (self.capacity, now))
            tokens = min(self.capacity, tokens + (now - updated) * self.refill_per_second)
            if tokens >= 1:
                tokens -= 1
                wait = 0.0
            else:
                wait = (1 - tokens) / self.refill_per_second
            self._buckets[key] = (tokens, now)
            while len(self._buckets) > self.max_clients:
                self._buckets.popitem(last=False)
            return wait


def client_key(authorization: str | None, host: str | None, *, authenticated: bool) -> str:
    """Key by a digest of a verified credential, else by address.

    Unverified headers never select a bucket, so rotating guessed tokens does
    not reset the limit. Only a digest is stored, never a token value.
    """
    if authorization and authenticated:
        return "token:" + hashlib.sha256(authorization.encode()).hexdigest()
    return "addr:" + (host or "unknown")


def retry_after_header(wait: float) -> str:
    return str(max(1, math.ceil(wait)))
