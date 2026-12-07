"""Metrics exposition: format, redaction, failure handling and authorization."""

from __future__ import annotations

import re

from pydantic import SecretStr

from evidence_lab.config import load_config
from evidence_lab.metrics import RequestCounters, render
from evidence_lab.storage import StorageError
from test_api import APIStore, make_client

SNAPSHOT = {
    "runs": [{"status": "answered", "count": 3}, {"status": "abstained", "count": 1}],
    "jobs": [{"kind": "query", "status": "queued", "count": 2}, {"kind": "ingest", "status": "queued", "count": 1},
             {"kind": "query", "status": "completed", "count": 5}],
    "oldest_queued_job_seconds": 12.5,
    "calls": [{"mock": False, "phase": "generate", "status": "completed", "count": 4, "charged_cost": 0.25},
              {"mock": False, "phase": "generate", "status": "failed", "count": 1, "charged_cost": 0.05},
              {"mock": True, "phase": "verify", "status": "completed", "count": 2, "charged_cost": 0}],
}
SAMPLE = re.compile(r'^[a-z_]+(\{[a-z_]+="(?:[^"\\\n]|\\.)*"(,[a-z_]+="(?:[^"\\\n]|\\.)*")*\})? -?[0-9.e+-]+$')


def assert_valid_exposition(text):
    assert text.endswith("\n")
    for line in text.splitlines():
        assert line.startswith("# HELP ") or line.startswith("# TYPE ") or SAMPLE.match(line), line


def test_render_reports_queue_runs_and_cost():
    counters = RequestCounters()
    counters.record("get", 200)
    counters.record("GET", 204)
    counters.record("POST", 503)
    text = render(SNAPSHOT, counters.snapshot(), rate_limited=7)
    assert_valid_exposition(text)
    assert "evidence_lab_database_up 1" in text
    assert "evidence_lab_job_queue_depth 3" in text
    assert "evidence_lab_oldest_queued_job_seconds 12.5" in text
    assert 'evidence_lab_runs{status="answered"} 3' in text
    assert 'evidence_lab_http_requests_total{code="2xx",method="GET"} 2' in text
    assert 'evidence_lab_http_requests_total{code="5xx",method="POST"} 1' in text
    assert "evidence_lab_rate_limited_total 7" in text
    assert 'evidence_lab_charged_cost_usd{mock="false",phase="generate"} 0.3' in text
    assert 'evidence_lab_provider_calls{mock="true",phase="verify",status="completed"} 2' in text


def test_render_escapes_label_values():
    snapshot = {**SNAPSHOT, "runs": [{"status": 'odd"\\\nvalue', "count": 1}]}
    text = render(snapshot, {}, 0)
    assert_valid_exposition(text)
    assert 'status="odd\\"\\\\\\nvalue"' in text


def test_render_without_database_keeps_process_metrics():
    text = render(None, {("GET", "2xx"): 1}, 0)
    assert_valid_exposition(text)
    assert "evidence_lab_database_up 0" in text
    assert "evidence_lab_runs" not in text and "evidence_lab_job_queue_depth" not in text


class MetricsStore(APIStore):
    fail = False

    def metrics_snapshot(self):
        if self.fail:
            raise StorageError("storage_unavailable", "The database operation could not be completed.", retryable=True)
        return SNAPSHOT


def test_metrics_endpoint_counts_requests_and_survives_database_outage():
    store = MetricsStore()
    client, _ = make_client(store=store)
    with client:
        client.get("/api/runs")
        response = client.get("/api/metrics")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/plain; version=0.0.4")
        assert "evidence_lab_database_up 1" in response.text
        assert 'evidence_lab_http_requests_total{code="2xx",method="GET"}' in response.text
        store.fail = True
        down = client.get("/api/metrics")
        assert down.status_code == 200
        assert "evidence_lab_database_up 0" in down.text
        assert "could not be completed" not in down.text


def test_metrics_require_the_operator_token_when_configured():
    config = load_config("configs/mock.yaml")
    config.runtime.operator_token = SecretStr("operator-secret")
    client, _ = make_client(config=config, store=MetricsStore())
    with client:
        assert client.get("/api/metrics").status_code == 401
        allowed = client.get("/api/metrics", headers={"Authorization": "Bearer operator-secret"})
        assert allowed.status_code == 200
        assert "operator-secret" not in allowed.text
