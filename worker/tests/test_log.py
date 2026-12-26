from __future__ import annotations

import io
import json

from dubverse_worker.log import JsonFormatter, configure_logging, log_event


def read(stream: io.StringIO) -> list[dict]:
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


def test_records_are_single_line_json_with_the_worker_identity(logger):
    log_event(logger, "info", "job.claimed", jobId="job-1", correlationId="req-1")

    record = read(logger.stream)[-1]
    assert record["level"] == "info"
    assert record["service"] == "dubbing-ai-worker"
    assert record["event"] == "job.claimed"
    assert record["jobId"] == "job-1"
    assert record["correlationId"] == "req-1"


def test_secret_shaped_fields_are_redacted(logger):
    log_event(logger, "error", "provider.failed", api_key="sk-live-123", nested={"authorization": "Bearer abc.def"})

    serialized = json.dumps(read(logger.stream))
    assert "sk-live-123" not in serialized
    assert "Bearer abc.def" not in serialized


def test_bearer_tokens_inside_messages_are_scrubbed(logger):
    log_event(logger, "warn", "auth.retry", note="retry with Authorization: Bearer eyJhbGciOi.abc.def")

    record = read(logger.stream)[-1]
    assert "eyJhbGciOi" not in record["note"]


def test_exceptions_are_serialised_without_a_traceback_flood():
    stream = io.StringIO()
    logger = configure_logging("debug", stream=stream)
    try:
        raise ValueError("boom")
    except ValueError:
        logger.exception("job.failed", extra={"event": "job.failed", "fields": {"jobId": "j"}})

    record = read(stream)[-1]
    assert record["error"] == {"type": "ValueError", "message": "boom"}


def test_formatter_is_usable_standalone():
    import logging

    record = logging.LogRecord("x", logging.INFO, "f.py", 1, "hello", None, None)
    payload = json.loads(JsonFormatter().format(record))
    assert payload["event"] == "hello"


def test_level_threshold_is_respected():
    stream = io.StringIO()
    logger = configure_logging("warn", stream=stream)
    log_event(logger, "debug", "debug.event")
    log_event(logger, "warn", "warn.event")

    events = [record["event"] for record in read(stream)]
    assert events == ["warn.event"]
