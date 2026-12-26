"""HTTP surface of the worker: `/health`, `/ready`, `/version`.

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


def create_app(readiness_provider: ReadinessProvider, *, started_at: float | None = None) -> FastAPI:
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

    @app.get("/ready")
    def ready() -> JSONResponse:
        report = readiness_provider()
        return JSONResponse(status_code=200 if report.ready else 503, content=report.as_dict())

    return app
