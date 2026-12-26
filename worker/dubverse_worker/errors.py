"""Typed errors. Every failure the worker can produce has a code that reaches the job row and the
logs, so an operator can tell an unconfigured deployment from a broken media file."""

from __future__ import annotations


class WorkerError(Exception):
    """Base class: a failure with a stable, greppable code.

    The *specific* code travels in `details["code"]` (e.g. `MEDIA_TOO_LONG` inside a `MediaError`), and
    the instance exposes it as `.code` so a job row records "this file was 61 minutes long" rather than
    a generic "media invalid".
    """

    code = "WORKER_ERROR"

    def __init__(self, message: str, *, details: dict | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}
        specific = self.details.get("code")
        if specific:
            self.code = str(specific)


class ConfigError(WorkerError):
    """Invalid environment. Always fatal: the worker refuses to start."""

    code = "CONFIG_INVALID"

    def __init__(self, problems: list[str]) -> None:
        super().__init__(
            "Invalid worker configuration:\n  - " + "\n  - ".join(problems),
            details={"problems": problems},
        )
        self.problems = problems


class ProviderNotConfigured(WorkerError):
    """A pipeline stage has no usable provider adapter.

    Fail closed (rule R3): the job stays queued rather than producing placeholder audio.
    """

    code = "PROVIDER_NOT_CONFIGURED"

    def __init__(self, stage: str, detail: str) -> None:
        super().__init__(f"{stage} cannot run: {detail}", details={"stage": stage})
        self.stage = stage


class MediaError(WorkerError):
    """The source media could not be probed or decoded."""

    code = "MEDIA_INVALID"


class QueueError(WorkerError):
    """The durable queue is unreachable or its schema is missing."""

    code = "QUEUE_UNAVAILABLE"


class MigrationError(WorkerError):
    """A migration failed, or an already-applied migration was modified."""

    code = "MIGRATION_FAILED"
