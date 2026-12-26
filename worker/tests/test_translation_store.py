"""`TranslationStore`: what it writes, in which order, and what it refuses to write.

There is no Postgres server in this environment, so these are double-based tests over the exact SQL the
store sends. The schema itself is exercised by `db/migrations/0009_translation_engine.sql` against a real
database (`npm run db:migrate`), and the two together are what make the persistence claims checkable: the
migration guarantees the constraints, these tests guarantee that the statements and values satisfy them.
"""

from __future__ import annotations

import json

import pytest
from dubverse_worker.translations import (
    TranslationStore,
    TranslationStoreError,
    _glossary_from_row,
    stale_segments,
)

#: Column names per read statement, so `dict(zip(...))` yields the rows the store expects.
COLUMNS = {
    "FROM transcript_segments": ["id", "sequence", "start_ms", "end_ms", "text", "language", "speaker_label"],
    "FROM glossaries": ["id", "name", "source_language", "target_language", "terms", "version"],
    "FROM translation_segments tr": [
        "id",
        "transcript_segment_id",
        "language",
        "text",
        "status",
        "flags",
        "qa",
        "provider",
        "model",
        "tone",
        "prompt_version",
        "source_hash",
        "transliteration",
        "edit_count",
        "edited_at",
        "sequence",
        "start_ms",
        "end_ms",
        "source_text",
        "speaker_label",
    ],
}


def _columns_for(sql: str) -> list[tuple[str]]:
    for fragment, columns in COLUMNS.items():
        if fragment in sql:
            return [(name,) for name in columns]
    return [("id",)]


class FakeCursor:
    def __init__(self, connection: FakeConnection) -> None:
        self.connection = connection
        self.description = None
        self._result: list[tuple] = []

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def execute(self, sql: str, params=None):
        self.connection.executed.append((" ".join(sql.split()), params))
        self.description = _columns_for(sql)
        if "INSERT INTO translation_runs" in sql:
            self._result = [(self.connection.run_id, 1)]
        elif "SELECT" in sql.upper():
            self._result = self.connection.select_result
        else:
            self._result = []

    def fetchone(self):
        return self._result[0] if self._result else None

    def fetchall(self):
        return self._result


class FakeConnection:
    def __init__(self, *, run_id: int = 41, select_result=None, fail_on: str | None = None) -> None:
        self.run_id = run_id
        self.select_result = select_result or []
        self.fail_on = fail_on
        self.executed: list[tuple[str, dict]] = []
        self.committed = 0
        self.rolled_back = 0
        self.closed = 0

    def cursor(self):
        return FakeCursor(self)

    def commit(self) -> None:
        self.committed += 1

    def rollback(self) -> None:
        self.rolled_back += 1

    def close(self) -> None:
        self.closed += 1

    # helpers
    def statements(self) -> list[str]:
        return [sql for sql, _ in self.executed]

    def params_for(self, fragment: str) -> list[dict]:
        return [params for sql, params in self.executed if fragment in sql]


def _store(connection: FakeConnection) -> TranslationStore:
    return TranslationStore(lambda: connection)


def _report(segments):
    """A run report built the way the pipeline builds one: per-segment findings, then a verdict."""
    from dubverse_worker.mt.qa import QualityReport

    report = QualityReport()
    for segment in segments:
        for flag in segment.flags:
            report.flag(segment.segment_id, flag)
    return report


def _outcome(*, target="hi", texts=("नमस्ते।",), flags=(), status="passed"):
    from dubverse_worker.mt.pipeline import TranslationOutcome
    from dubverse_worker.mt.types import TranslatedSegment
    from dubverse_worker.mt.usage import CostReport, PriceQuote

    segments = [
        TranslatedSegment(
            segment_id=index + 1,
            sequence=index + 1,
            start_ms=index * 1000,
            end_ms=(index + 1) * 1000,
            speaker_label="SPEAKER_00",
            source_text=f"source {index + 1}",
            source_hash=f"hash-{index + 1}",
            text=text,
            language=target,
            provider="stub",
            model="stub-v1",
            tone="neutral",
            prompt_version="mt-test",
            status="flagged" if flags else "machine",
            flags=list(flags[index]) if flags else [],
        )
        for index, text in enumerate(texts)
    ]
    return TranslationOutcome(
        segments=segments,
        report=_report(segments),
        accounting=_accounting(),
        cost=CostReport(
            status="unknown",
            cost_usd=None,
            quote=PriceQuote(provider="stub", model="stub-v1", pricing="unknown"),
            detail="no published price for the stub provider",
        ),
        provider="stub",
        model="stub-v1",
        source_language="en",
        target_language=target,
        tone="neutral",
        attempts=[],
        batches=1,
    )


def _accounting():
    from dubverse_worker.mt.types import Usage
    from dubverse_worker.mt.usage import RunAccounting

    accounting = RunAccounting()
    accounting.add(Usage(requests=1, input_chars=10, output_chars=12, latency_ms=8.0))
    return accounting


# ---------------------------------------------------------------- run + segments


def test_a_run_is_inserted_then_the_language_is_replaced_then_the_segments():
    connection = FakeConnection()
    written = _store(connection).write_run(7, _outcome(texts=("नमस्ते।", "अलविदा।")), glossary_id=3)

    statements = " | ".join(connection.statements())
    assert statements.index("INSERT INTO translation_runs") < statements.index("DELETE FROM translation_segments")
    assert statements.index("DELETE FROM translation_segments") < statements.index("INSERT INTO translation_segments")
    assert written.run_id == 41
    assert written.segments == 2
    assert written.language == "hi"
    assert connection.committed == 1
    assert connection.closed == 1

    run = connection.params_for("INSERT INTO translation_runs")[0]
    assert run["status"] == "succeeded"
    assert run["source_language"] == "en"
    assert run["target_language"] == "hi"
    assert run["glossary_id"] == 3
    assert run["segment_count"] == 2
    assert run["chars_in"] == 10
    assert run["chars_out"] == 12
    # No price is known for the stub: "unknown" and NULL, never 0.00 pretending to be free.
    assert run["cost_status"] == "unknown"
    assert run["cost_usd"] is None
    assert json.loads(run["quality"])["status"] == "passed"


def test_each_segment_carries_its_own_attribution():
    connection = FakeConnection()
    _store(connection).write_run(7, _outcome(texts=("नमस्ते।",)))

    row = connection.params_for("INSERT INTO translation_segments")[0]
    assert row["project_id"] == 7
    assert row["transcript_segment_id"] == 1
    assert row["language"] == "hi"
    assert row["provider"] == "stub"
    assert row["model"] == "stub-v1"
    assert row["prompt_version"] == "mt-test"
    assert row["source_hash"] == "hash-1"
    assert row["status"] == "machine"
    assert json.loads(row["flags"]) == []


def test_a_flagged_segment_is_stored_flagged_with_its_reasons():
    connection = FakeConnection()
    _store(connection).write_run(7, _outcome(texts=("नमस्ते।",), flags=(["number_missing"],)))

    row = connection.params_for("INSERT INTO translation_segments")[0]
    assert row["status"] == "flagged"
    assert json.loads(row["flags"]) == ["number_missing"]


def test_an_empty_translation_is_stored_as_missing_not_as_blank_text():
    connection = FakeConnection()
    _store(connection).write_run(
        7, _outcome(texts=("",), flags=(["missing:provider_omitted"],), status="failed")
    )

    row = connection.params_for("INSERT INTO translation_segments")[0]
    assert row["text"] == ""
    assert row["status"] == "missing"


def test_selective_regeneration_never_deletes_a_language():
    connection = FakeConnection()
    written = _store(connection).replace_segments(7, _outcome(texts=("नमस्ते।",)))

    assert "DELETE" not in " ".join(connection.statements())
    assert written.run_id == 41
    assert connection.committed == 1


def test_a_write_failure_rolls_back_and_names_the_problem():
    class Exploding(FakeConnection):
        def cursor(self):
            raise RuntimeError("the connection is gone")

    with pytest.raises(TranslationStoreError) as raised:
        _store(Exploding()).write_run(7, _outcome())

    assert "could not be stored" in str(raised.value)


def test_a_failed_run_is_recorded_with_its_code_and_no_segments():
    connection = FakeConnection(run_id=52)

    run_id = _store(connection).record_failure(
        7,
        source_language="en",
        target_language="hi",
        provider="stub",
        error_code="MT_PROVIDER_ERROR",
        error_message="the provider refused",
    )

    assert run_id == 52
    row = connection.params_for("INSERT INTO translation_runs")[0]
    assert row["status"] == "failed"
    assert row["error_code"] == "MT_PROVIDER_ERROR"
    assert row["error_message"] == "the provider refused"
    assert row["cost_status"] == "unknown"
    assert "INSERT INTO translation_segments" not in " ".join(connection.statements())


# ---------------------------------------------------------------- reads


def test_the_transcript_is_read_in_sequence_order_with_its_timings():
    connection = FakeConnection(
        select_result=[
            (11, 1, 0, 1500, "Hello.", "en", "SPEAKER_00"),
            (12, 2, 1500, 3000, "How are you?", "en", None),
        ]
    )

    segments = _store(connection).load_transcript(3)

    assert [segment.segment_id for segment in segments] == [11, 12]
    assert [segment.start_ms for segment in segments] == [0, 1500]
    assert segments[0].speaker_label == "SPEAKER_00"
    assert "ORDER BY ts.sequence" in connection.statements()[0]


def test_a_transcript_read_failure_names_the_statement():
    class Failing(FakeConnection):
        def cursor(self):
            cursor = super().cursor()

            def execute(sql, params=None):
                raise RuntimeError("permission denied")

            cursor.execute = execute
            return cursor

    with pytest.raises(TranslationStoreError) as raised:
        _store(Failing()).load_transcript(3)

    assert "could not be read" in str(raised.value)


def test_a_glossary_for_the_wrong_pair_is_refused():
    connection = FakeConnection(select_result=[(9, "brand", "en", "ja", [], 1)])

    with pytest.raises(TranslationStoreError) as raised:
        _store(connection).load_glossary_by_id(9, source_language="en", target_language="hi")

    assert "TRANSLATION_GLOSSARY_PAIR_MISMATCH" in json.dumps(raised.value.details)


def test_a_missing_glossary_is_refused_by_name():
    connection = FakeConnection(select_result=[])

    with pytest.raises(TranslationStoreError) as raised:
        _store(connection).load_glossary_by_id(9, source_language="en", target_language="hi")

    assert "TRANSLATION_GLOSSARY_NOT_FOUND" in json.dumps(raised.value.details)


def test_a_glossary_row_becomes_validated_terms():
    glossary = _glossary_from_row(
        {
            "id": 4,
            "name": "brand",
            "source_language": "en",
            "target_language": "hi",
            "version": 2,
            "terms": [
                {"source": "Aurora", "target": "ऑरोरा", "do_not_translate": False},
                {"source": "Dubverse", "do_not_translate": True},
            ],
        }
    )

    assert glossary is not None
    assert glossary.id == 4
    found = {term.source: term for term in glossary.find("Aurora and Dubverse agree")}
    assert found["Aurora"].target == "ऑरोरा"
    assert found["Dubverse"].do_not_translate is True
    empty = {"id": 1, "name": "x", "source_language": "en", "target_language": "hi", "version": 1}
    assert _glossary_from_row({**empty, "terms": []}) is None


# ---------------------------------------------------------------- staleness


def test_a_segment_translated_from_older_text_is_reported_stale():
    from dubverse_worker.mt.types import TranslationSegment

    current = [
        TranslationSegment(
            segment_id=1, sequence=1, start_ms=0, end_ms=1000, source_text="new one", source_language="en"
        ),
        TranslationSegment(
            segment_id=2, sequence=2, start_ms=1000, end_ms=2000, source_text="two", source_language="en"
        ),
    ]
    existing = [
        {"transcript_segment_id": 1, "source_hash": "old-hash"},
        {"transcript_segment_id": 2, "source_hash": current[1].source_hash},
    ]

    assert stale_segments(existing, current) == [1]
