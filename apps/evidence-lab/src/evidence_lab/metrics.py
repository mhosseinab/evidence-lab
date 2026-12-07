"""Prometheus text exposition for operational metrics.

Database-derived values are read at scrape time, so they stay correct across
separate API and worker processes. HTTP counters are per API process. Label
values are only internal status, kind and phase names; no content, IDs, model
output or credentials are exported.
"""
from __future__ import annotations

import threading
from collections import Counter

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


class RequestCounters:
    def __init__(self):
        self._counts: Counter[tuple[str, str]] = Counter()
        self._lock = threading.Lock()

    def record(self, method: str, status: int):
        with self._lock:
            self._counts[(method.upper(), f"{status // 100}xx")] += 1

    def snapshot(self) -> dict[tuple[str, str], int]:
        with self._lock:
            return dict(self._counts)


def _escape(value: object) -> str:
    return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _labels(**labels: object) -> str:
    if not labels:
        return ""
    return "{" + ",".join(f'{key}="{_escape(value)}"' for key, value in sorted(labels.items())) + "}"


class _Writer:
    def __init__(self):
        self.lines: list[str] = []

    def family(self, name: str, kind: str, help_text: str, samples: list[tuple[dict, float]]):
        self.lines.append(f"# HELP {name} {help_text}")
        self.lines.append(f"# TYPE {name} {kind}")
        for labels, value in samples:
            self.lines.append(f"{name}{_labels(**labels)} {float(value):.12g}")


def render(snapshot: dict | None, requests: dict[tuple[str, str], int], rate_limited: int) -> str:
    """Render metrics. `snapshot` is None when the database could not be read."""
    out = _Writer()
    out.family("evidence_lab_database_up", "gauge", "1 when the metrics query reached PostgreSQL.",
               [({}, 0 if snapshot is None else 1)])
    out.family("evidence_lab_http_requests_total", "counter", "API requests that passed authentication and rate limiting in this process.",
               [({"method": method, "code": code}, count) for (method, code), count in sorted(requests.items())])
    out.family("evidence_lab_rate_limited_total", "counter", "API requests rejected with 429 by this process.",
               [({}, rate_limited)])
    if snapshot is not None:
        out.family("evidence_lab_runs", "gauge", "Query runs by status.",
                   [({"status": row["status"]}, row["count"]) for row in snapshot["runs"]])
        out.family("evidence_lab_jobs", "gauge", "Background jobs by kind and status.",
                   [({"kind": row["kind"], "status": row["status"]}, row["count"]) for row in snapshot["jobs"]])
        queued = sum(row["count"] for row in snapshot["jobs"] if row["status"] == "queued")
        out.family("evidence_lab_job_queue_depth", "gauge", "Jobs waiting for a worker.", [({}, queued)])
        out.family("evidence_lab_oldest_queued_job_seconds", "gauge", "Age of the oldest queued job.",
                   [({}, snapshot["oldest_queued_job_seconds"])])
        out.family("evidence_lab_provider_calls", "gauge", "Ledger provider calls by phase, status and mock flag.",
                   [({"phase": row["phase"], "status": row["status"], "mock": str(bool(row["mock"])).lower()},
                     row["count"]) for row in snapshot["calls"]])
        charged: dict[tuple[str, bool], float] = {}
        for row in snapshot["calls"]:
            key = (row["phase"], bool(row["mock"]))
            charged[key] = charged.get(key, 0.0) + float(row["charged_cost"])
        out.family("evidence_lab_charged_cost_usd", "gauge", "Estimated charged provider cost by phase.",
                   [({"phase": phase, "mock": str(mock).lower()}, value)
                    for (phase, mock), value in sorted(charged.items())])
    return "\n".join(out.lines) + "\n"
