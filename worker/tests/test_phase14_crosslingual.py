"""Phase 14.18-14.21: the cross-language evaluation set, the runner wiring, and the shortcut ban.

The real runs happen inside the production container (`.github/workflows/phase14-crosslingual.yml`), because that
is the only place with a recogniser, a voice engine and pinned translation checkpoints. What is tested here is
everything that can be checked without them: that the dataset is complete and correctly scripted, that source
media is built from the repository's own recordings, that a pair with no providers is BLOCKED rather than faked,
and that the Hinglish direction is a translation plus an exact script conversion instead of an invented model.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from dubverse_worker.mt.language_id import EXPECTED_SCRIPT, script_profile
from dubverse_worker.orchestrator.stages import StageContext
from dubverse_worker.qa import crosslingual
from dubverse_worker.qa.crosslingual import (
    SPEAKER_VOICES,
    TRANSLITERATED_TARGETS,
    build_source_media,
    load_dataset,
    transliterate_output,
)

WORKER = Path(__file__).resolve().parents[1]
RUNNER_SOURCE = (WORKER / "dubverse_worker" / "qa" / "runner.py").read_text(encoding="utf-8")


# --------------------------------------------------------------------------- dataset


def test_dataset_covers_the_seven_required_directions() -> None:
    dataset = load_dataset()
    assert {pair.id for pair in dataset.pairs} == {
        "en-hi",
        "hi-en",
        "en-hi-Latn",
        "en-es",
        "es-en",
        "en-ja",
        "ja-en",
    }
    assert dataset.sources.keys() >= {"en", "hi", "es", "ja"}


def test_every_reference_is_in_the_script_of_its_target_language() -> None:
    dataset = load_dataset()
    for pair in dataset.pairs:
        for line in pair.reference_lines:
            profile = script_profile(line)
            expected = EXPECTED_SCRIPT[pair.target]
            if pair.target == "ja":
                assert profile.counts.get("han", 0) + profile.counts.get("kana", 0) > 0, line
            else:
                assert profile.dominant == expected, f"{pair.id}: {line!r} looks like {profile.dominant}"
            assert len(line.split()) >= 3 or pair.target in {"ja"}, line


def test_dataset_states_that_no_human_review_was_performed() -> None:
    dataset = load_dataset()
    assert dataset.provenance["bilingual_review"] == "NOT_PERFORMED"
    assert "independent bilingual reviewer" in dataset.provenance["bilingual_review_reason"]


def test_every_source_line_carries_an_entity_and_every_pair_glosses_the_names() -> None:
    dataset = load_dataset()
    for code, source in dataset.sources.items():
        assert any(character.isdigit() for character in source.text), f"{code} has no number to preserve"
    for pair in dataset.pairs:
        assert pair.glossary.get("terms"), f"{pair.id} has no glossary"
        # The name the glossary pins is one the source actually says; a glossary about a name nobody speaks
        # measures nothing.
        source_text = dataset.sources[pair.source].text
        assert any(term["source"] in source_text for term in pair.glossary["terms"]), pair.id


def test_a_pair_with_a_missing_reference_line_is_refused(tmp_path: Path) -> None:
    payload = json.loads((crosslingual.DATASET).read_text(encoding="utf-8"))
    payload["pairs"][0]["reference_lines"] = payload["pairs"][0]["reference_lines"][:1]
    broken = tmp_path / "dataset.json"
    broken.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="reference lines"):
        load_dataset(broken)


def test_every_pair_target_has_a_speaker_voice_map() -> None:
    dataset = load_dataset()
    for pair in dataset.pairs:
        assert pair.target in SPEAKER_VOICES, pair.target
        assert SPEAKER_VOICES[pair.target]["SPK_1"] != SPEAKER_VOICES[pair.target]["SPK_2"]


# --------------------------------------------------------------------------- source media


def test_source_media_is_built_from_the_repository_recordings(tmp_path: Path) -> None:
    dataset = load_dataset()
    media = build_source_media(dataset.sources["hi"], tmp_path)
    assert media["duration_seconds"] > 3.0
    assert [span["speaker"] for span in media["spans"]] == ["SPK_1", "SPK_1", "SPK_2"]
    assert Path(media["video_path"]).exists() and Path(media["video_path"]).stat().st_size > 0
    assert media["reference_transcript"].startswith("सुप्रभात")
    # The recording is quoted by digest, so the evidence can be tied to the exact bytes it used.
    assert all(len(entry["sha256"]) == 64 for entry in media["inputs"])
    assert media["licence"].startswith("Kokoro-82M")


# --------------------------------------------------------------------------- no fakes


def test_the_qa_harness_has_no_scripted_transcript_fallback() -> None:
    """14.22: the fallback that fed the fixture's own script forward as a transcript must stay deleted."""
    assert "_segments_from_spans" not in RUNNER_SOURCE
    # The word may appear in prose explaining what was removed; what must not appear is the assignment that
    # produced it.
    assert '"scripted_reference"' not in RUNNER_SOURCE
    # Prose may name the removed mechanism; no statement may read from it.
    assert '["spoken_spans"]' not in RUNNER_SOURCE
    assert "audio_meta[\"spoken_spans\"]" not in RUNNER_SOURCE


def test_run_pair_blocks_instead_of_faking_when_no_provider_is_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for variable in ("ASR_PROVIDER", "TTS_PROVIDER", "MT_PROVIDER"):
        monkeypatch.delenv(variable, raising=False)
    dataset = load_dataset()
    pair = dataset.pair("en-hi")
    run = crosslingual.run_pair(pair, dataset.sources, tmp_path / "work")
    assert run.status == "BLOCKED"
    assert run.stages["asr"]["status"] == "BLOCKED"
    assert "no asr adapter" in run.reason
    # Nothing downstream ran, and in particular nothing claimed a translation.
    assert "translate" not in run.stages
    assert run.metrics == {}


# --------------------------------------------------------------------------- Hinglish


def test_hinglish_is_translation_plus_exact_script_conversion() -> None:
    assert TRANSLITERATED_TARGETS == {"hi-Latn": "hi"}


def test_transliterate_output_converts_devanagari_to_latin(tmp_path: Path) -> None:
    context = StageContext(
        job_id="test",
        project_id=1,
        workspace_id="00000000-0000-0000-0000-000000000000",
        payload={"source_language": "en", "target_language": "hi"},
        work_dir=tmp_path,
    )
    context.outputs["translate"] = {
        "segments": [
            {"index": 0, "source_text": "Good morning", "translated_text": "सुप्रभात"},
            {"index": 1, "source_text": "Thank you", "translated_text": "धन्यवाद"},
        ]
    }
    record = transliterate_output(context, "hi", "hi-Latn")
    assert record["status"] == "EXECUTED"
    assert record["segments_converted"] == 2
    texts = [row["translated_text"] for row in context.output("translate")["segments"]]
    assert all(text.isascii() for text in texts), texts
    assert texts[0].lower().startswith("suprabhaat")
    assert context.output("translate")["segments"][0]["spoken_text"] == "सुप्रभात"


def test_transliterate_output_refuses_a_pair_it_cannot_do_exactly(tmp_path: Path) -> None:
    context = StageContext(
        job_id="test",
        project_id=1,
        workspace_id="00000000-0000-0000-0000-000000000000",
        payload={},
        work_dir=tmp_path,
    )
    context.outputs["translate"] = {"segments": []}
    with pytest.raises(ValueError, match="no exact transliteration"):
        transliterate_output(context, "ja", "en")


# --------------------------------------------------------------------------- running outside the checkout


def _mounted_dataset(tmp_path: Path) -> Path:
    """A dataset whose audio paths are repository-relative, laid out the way a mounted evidence root looks."""
    audio = tmp_path / "docs" / "phase05" / "audio"
    audio.mkdir(parents=True)
    (audio / "demo.wav").write_bytes(b"RIFF")
    payload = {
        "version": 1,
        "provenance": {"bilingual_review": "NOT_PERFORMED"},
        "sources": {
            "en": {
                "language": "en",
                "audio_dir": "docs/phase05/audio",
                "licence": "CC-BY-4.0",
                "lines": [{"speaker": "SPK_1", "text": "Aurora Support."}],
            }
        },
        "pairs": [{"id": "en-hi", "source": "en", "target": "hi", "reference_lines": ["ऑरोरा सपोर्ट।"]}],
    }
    path = tmp_path / "dataset.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_dataset_resolves_audio_against_an_explicit_root(tmp_path: Path) -> None:
    """The evidence runs inside the image, where the fixtures are mounted instead of checked out.

    Without this the runner would resolve `docs/phase05/audio` against `/` and fail on a missing directory after
    the container had already spent minutes loading three models.
    """
    path = _mounted_dataset(tmp_path)
    dataset = load_dataset(path, root=tmp_path)
    assert dataset.sources["en"].audio_dir == tmp_path / "docs" / "phase05" / "audio"
    reference = dataset.pair("en-hi").reference
    assert reference.startswith("ऑरोरा")


def test_dataset_refuses_a_root_that_does_not_hold_the_recordings(tmp_path: Path) -> None:
    path = _mounted_dataset(tmp_path)
    with pytest.raises(ValueError, match="missing audio directory"):
        load_dataset(path, root=tmp_path / "elsewhere")


def test_the_fixture_video_can_be_built_without_an_ffmpeg_binary(tmp_path: Path) -> None:
    """CI has no ffmpeg CLI, and the fallback has to produce a real video, not an empty file.

    This is the path that runs there, so it is exercised here even when the sandbox that runs the suite *does* have
    the binary: the last defect on this path (a band value of 256 written into a uint8 frame) only appeared in CI.
    """
    import numpy as np
    from dubverse_worker.media.extract import write_wav
    from dubverse_worker.media.probe import probe_media
    from dubverse_worker.qa.fixtures import _pyav_source_video

    audio = tmp_path / "source.wav"
    samples = (np.zeros(16_000 * 2, dtype=np.float32) + 0.1)
    write_wav(audio, samples, 16_000)
    destination = tmp_path / "fixture.mp4"
    built = _pyav_source_video(audio, destination, 2.0)

    probe = probe_media(destination)
    assert destination.exists() and destination.stat().st_size > 1000
    assert probe.video_streams == 1 and probe.audio_streams == 1
    assert abs(probe.duration_seconds - 2.0) < 0.25
    assert built["sha256"]
