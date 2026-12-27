"""HTTP surface of the worker: `/health`, `/ready`, `/version`, `/metrics`.

Runs on every worker replica so orchestration (Docker healthcheck, Kubernetes, ECS) can decide
whether to route work here. It deliberately exposes no capability to *start* work: jobs come from
the queue only, which keeps the worker's authority one-directional.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from . import SERVICE_NAME, __version__
from .readiness import ReadinessReport

ReadinessProvider = Callable[[], ReadinessReport]
#: Returns (prometheus text, status code). A provider that cannot read the database returns 503 rather
#: than an empty body, so a scrape failure is visible instead of looking like a healthy zero.
MetricsProvider = Callable[[], tuple[str, int]]


def create_app(
    readiness_provider: ReadinessProvider,
    *,
    started_at: float | None = None,
    metrics_provider: MetricsProvider | None = None,
) -> FastAPI:
    boot = time.monotonic() if started_at is None else started_at
    app = FastAPI(
        title="DubVerse worker",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.get("/health")
    def health() -> dict:
        """Liveness: never touches the database, ffmpeg or a provider."""
        return {
            "status": "ok",
            "service": SERVICE_NAME,
            "version": __version__,
            "uptimeSeconds": round(time.monotonic() - boot, 3),
        }

    @app.get("/version")
    def version() -> dict:
        return {"service": SERVICE_NAME, "version": __version__}

    if metrics_provider is not None:

        @app.get("/metrics")
        def metrics():
            """Prometheus exposition. `plain_text` (0.0.4) is the format every scraper understands."""
            from fastapi.responses import PlainTextResponse

            text, status = metrics_provider()
            return PlainTextResponse(text, status_code=status, media_type="text/plain; version=0.0.4; charset=utf-8")

    @app.get("/ready")
    def ready() -> JSONResponse:
        report = readiness_provider()
        return JSONResponse(status_code=200 if report.ready else 503, content=report.as_dict())

    return app
