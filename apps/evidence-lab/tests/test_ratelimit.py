"""Request limiter behavior, both in isolation and at the HTTP boundary."""

from __future__ import annotations

import pytest
from pydantic import SecretStr, ValidationError

from evidence_lab.config import load_config
from evidence_lab.ratelimit import RateLimiter, client_key, retry_after_header
from test_api import make_client


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_bucket_allows_burst_then_blocks_and_refills():
    clock = Clock()
    limiter = RateLimiter(3, clock=clock)
    assert [limiter.acquire("a") for _ in range(3)] == [0, 0, 0]
    wait = limiter.acquire("a")
    assert wait == pytest.approx(20.0)  # one token every 20 s at 3/minute
    assert limiter.acquire("b") == 0  # clients are independent
    clock.now += 20
    assert limiter.acquire("a") == 0
    assert limiter.acquire("a") > 0


def test_rejected_requests_do_not_extend_the_wait():
    clock = Clock()
    limiter = RateLimiter(1, clock=clock)
    limiter.acquire("a")
    first = limiter.acquire("a")
    for _ in range(50):
        limiter.acquire("a")
    assert limiter.acquire("a") == pytest.approx(first)


def test_client_table_is_bounded():
    limiter = RateLimiter(1, max_clients=2)
    for key in ("a", "b", "c"):
        limiter.acquire(key)
    assert list(limiter._buckets) == ["b", "c"]


def test_client_key_never_contains_the_credential():
    key = client_key("Bearer secret-value", "10.0.0.1", authenticated=True)
    assert "secret-value" not in key and key.startswith("token:")
    assert client_key("Bearer guess", "10.0.0.1", authenticated=False) == "addr:10.0.0.1"
    assert client_key(None, "10.0.0.1", authenticated=False) == "addr:10.0.0.1"
    assert client_key(None, None, authenticated=False) == "addr:unknown"


def test_retry_after_is_a_positive_whole_second():
    assert retry_after_header(0.01) == "1"
    assert retry_after_header(19.2) == "20"


def test_invalid_limits_are_rejected():
    with pytest.raises(ValueError):
        RateLimiter(0)
    config = load_config("configs/mock.yaml")
    with pytest.raises(ValidationError):
        config.runtime.model_validate({**config.runtime.model_dump(), "api_rate_limit_per_minute": 0})


def limited_client(limit, token=None):
    config = load_config("configs/mock.yaml")
    config.runtime.api_rate_limit_per_minute = limit
    if token:
        config.runtime.operator_token = SecretStr(token)
    client, _ = make_client(config=config)
    return client


def test_api_returns_429_with_retry_after_and_keeps_health_open():
    client = limited_client(2)
    with client:
        assert [client.get("/api/runs").status_code for _ in range(2)] == [200, 200]
        limited = client.get("/api/runs")
        assert limited.status_code == 429
        assert limited.json()["code"] == "rate_limited"
        assert int(limited.headers["retry-after"]) >= 1
        assert limited.headers["cache-control"] == "no-store"
        assert client.get("/health/live").status_code == 200


def test_rotating_guessed_tokens_does_not_reset_the_limit():
    client = limited_client(2, token="operator-secret")
    with client:
        statuses = [client.get("/api/runs", headers={"Authorization": f"Bearer guess-{i}"}).status_code
                    for i in range(4)]
        assert statuses == [401, 401, 429, 429]
        # A valid operator has its own bucket, unaffected by the guesses above.
        valid = client.get("/api/runs", headers={"Authorization": "Bearer operator-secret"})
        assert valid.status_code == 200


def test_limiter_can_be_disabled():
    client = limited_client(None)
    with client:
        assert {client.get("/api/runs").status_code for _ in range(20)} == {200}
