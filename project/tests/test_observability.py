"""可观测性小件：请求 ID、慢请求记录、health 里的计数。"""

from __future__ import annotations

import time

from fastapi.testclient import TestClient

from app.core import observability
from app.main import app


def test_request_id_is_echoed() -> None:
    observability.RECORDER.reset()
    client = TestClient(app)
    r = client.get("/api/health", headers={"X-Request-ID": "abc123def456"})
    assert r.status_code == 200
    assert r.headers["X-Request-ID"] == "abc123def456"
    assert observability.RECORDER.requests >= 1


def test_request_id_is_generated_when_missing() -> None:
    client = TestClient(app)
    r = client.get("/api/health")
    rid = r.headers["X-Request-ID"]
    assert rid and len(rid) == 12


def test_health_reports_observability() -> None:
    observability.RECORDER.reset()
    client = TestClient(app)
    client.get("/api/health")
    body = client.get("/api/health").json()
    obs = body["observability"]
    assert obs["requests"] >= 1
    assert 0.0 <= obs["error_rate"] <= 1.0
    assert obs["slow_threshold_ms"] == 1000.0
    assert isinstance(obs["recent_slow"], list)


def test_slow_request_is_recorded() -> None:
    rec = observability.Recorder()
    rec.record(path="/api/query", method="POST", status=200, ms=1500.0, request_id="r1")
    rec.record(path="/api/health", method="GET", status=200, ms=12.0, request_id="r2")
    snap = rec.snapshot()
    assert snap["requests"] == 2
    assert snap["slow"] == 1
    assert snap["slow_rate"] == 0.5
    assert snap["recent_slow"][0]["path"] == "/api/query"
    assert snap["p95_ms"] == 1500.0


def test_error_rate_counts_5xx_only() -> None:
    rec = observability.Recorder()
    rec.record(path="/api/x", method="GET", status=500, ms=10.0, request_id="a")
    rec.record(path="/api/x", method="GET", status=404, ms=10.0, request_id="b")
    rec.record(path="/api/x", method="GET", status=200, ms=10.0, request_id="c")
    snap = rec.snapshot()
    assert snap["errors"] == 1
    assert snap["error_rate"] == round(1 / 3, 4)


def test_reset_clears_counters() -> None:
    rec = observability.Recorder()
    rec.record(path="/api/x", method="GET", status=200, ms=1200.0, request_id="a")
    rec.reset()
    snap = rec.snapshot()
    assert snap["requests"] == 0 and snap["slow"] == 0 and snap["p95_ms"] is None


def test_slow_request_logs(caplog) -> None:
    rec = observability.Recorder()
    with caplog.at_level("WARNING", logger="storedoctor.http"):
        rec.record(path="/api/diagnose", method="GET", status=200, ms=3200.0, request_id="zzz")
    assert any("slow request" in r.message for r in caplog.records)
    assert time.time() > 0
