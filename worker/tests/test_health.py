from __future__ import annotations

from dubverse_worker.health import create_app
from dubverse_worker.readiness import Check, ReadinessReport
from fastapi.testclient import TestClient


def ready_app():
    return create_app(lambda: ReadinessReport(checks=(Check("database", True, True, "reachable"),)))


def not_ready_app():
    return create_app(
        lambda: ReadinessReport(checks=(Check("database", True, False, "connection refused"),))
    )


def test_liveness_reports_ok_without_dependencies():
    client = TestClient(ready_app())
    response = client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "dubbing-ai-worker"
    assert body["uptimeSeconds"] >= 0


def test_readiness_is_200_when_every_required_check_passes():
    response = TestClient(ready_app()).get("/ready")

    assert response.status_code == 200
    assert response.json()["status"] == "ready"


def test_readiness_is_503_and_names_the_failure():
    response = TestClient(not_ready_app()).get("/ready")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "not_ready"
    assert body["checks"]["database"]["ok"] is False
    assert body["checks"]["database"]["detail"] == "connection refused"


def test_a_crashing_readiness_probe_never_looks_healthy():
    def explode():
        raise RuntimeError("probe exploded")

    client = TestClient(create_app(explode), raise_server_exceptions=False)
    response = client.get("/ready")

    # 500 is acceptable; 200 is not. The worker must never claim readiness it cannot prove.
    assert response.status_code != 200


def test_version_is_reported():
    from dubverse_worker import __version__

    body = TestClient(ready_app()).get("/version").json()
    # The version is asserted against the package, not a literal, so a release bump does not require
    # editing this test (the release gate checks the version strings agree across the repo).
    assert body == {"service": "dubbing-ai-worker", "version": __version__}


def test_openapi_and_docs_are_disabled():
    # The worker is not a public API: no schema, no docs UI (attack-surface reduction).
    client = TestClient(ready_app())
    assert client.get("/openapi.json").status_code == 404
    assert client.get("/docs").status_code == 404
