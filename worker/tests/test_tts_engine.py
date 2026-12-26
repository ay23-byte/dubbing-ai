"""Phase 05 — the voice engine, tested against fakes that behave like providers.

What these tests are for, in order of importance:

  * **refusals are real** — a missing key, an unlicensed model, a revoked consent and a silent buffer all
    produce a raised error or a flagged segment, never audio that claims to be fine;
  * **the numbers are measured** — peak, RMS, clipping and WER are computed from buffers, so a test can assert
    on them;
  * **the exported capability file cannot drift** from the registry the worker runs.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from dubverse_worker.errors import ProviderNotConfigured
from dubverse_worker.tts import capabilities as caps
from dubverse_worker.tts import export_capabilities as export
from dubverse_worker.tts.audio import (
    decode_wav,
    encode_wav,
    measure,
    resample,
    trim_silence,
)
from dubverse_worker.tts.audio import (
    silence as make_silence,
)
from dubverse_worker.tts.cache import CacheEntry, MemoryCacheStore, SynthesisCache
from dubverse_worker.tts.consent import (
    CLONED_VOICE_DISCLOSURE,
    ConsentRecord,
    ConsentRegistry,
    ConsentScopeSpec,
    cloning_status,
    disclosure_for,
)
from dubverse_worker.tts.prosody import MAX_FIT_RATE, fit_to_slot
from dubverse_worker.tts.prosody import plan as plan_prosody
from dubverse_worker.tts.qa import (
    check_acoustics,
    check_consistency,
    check_lexical,
    speaker_embedding,
)
from dubverse_worker.tts.regenerate import defects, plan_regeneration, regenerate_defects
from dubverse_worker.tts.registry import ProviderChain
from dubverse_worker.tts.render import render_track
from dubverse_worker.tts.synth import EngineOptions, SynthSegment, VoiceEngine
from dubverse_worker.tts.text import (
    PronunciationDictionary,
    PronunciationEntry,
    TextNormalizer,
    hinglish_to_devanagari,
    number_words,
)
from dubverse_worker.tts.types import RegenerationExhausted, SynthesisOptions, TtsError
from dubverse_worker.tts.voices import assign_voices, resolve_voice, stock_voices

RATE = 24000


# --------------------------------------------------------------------------- fakes


class FakeProvider:
    """A provider that produces a recognisable tone per text and can be told to fail or go silent."""

    name = "kokoro"
    model = "fake-voice-v1"
    metered = False
    capability_entry = caps.KOKORO

    def __init__(self, *, silent: bool = False, fail_times: int = 0, hot: bool = False) -> None:
        self.silent = silent
        self.fail_times = fail_times
        self.hot = hot
        self.calls: list[str] = []

    def available(self) -> tuple[bool, str]:
        return True, "fake provider is always available"

    def synthesize(self, text: str, voice, options: SynthesisOptions, *, phonemes: str | None = None):
        from dubverse_worker.tts.providers.base import SynthesizedAudio

        self.calls.append(text)
        if self.fail_times > 0:
            self.fail_times -= 1
            raise TtsError("the provider refused", details={"code": "TTS_PROVIDER_ERROR"})
        # Roughly a natural speaking rate, so slot checks in the engine see a realistic clip length.
        seconds = max(1.0, min(3.9, len(text) / 8))
        count = int(seconds * RATE)
        tone = np.sin(2 * np.pi * 220 * np.arange(count) / RATE).astype(np.float32) * 0.5
        if self.silent:
            tone = np.zeros(count, dtype=np.float32)
        if self.hot:
            tone = (tone * 2.2).clip(-1.0, 1.0).astype(np.float32)
        return SynthesizedAudio(
            samples=tone,
            sample_rate=RATE,
            provider=self.name,
            model=self.model,
            phonemes="fˈeɪk",
            characters=len(text),
        )


def _engine(**kwargs) -> VoiceEngine:
    provider = FakeProvider(**kwargs)
    return VoiceEngine(ProviderChain(providers=[provider], report={}), cache=None)


def _segments(count: int = 2, *, speaker: str = "SPK_1") -> list[SynthSegment]:
    return [
        SynthSegment(index + 1, f"This is line number {index + 1}.", speaker, index * 4000, index * 4000 + 3600)
        for index in range(count)
    ]


def _options(**overrides) -> EngineOptions:
    base = {"language": "en-US", "workspace_id": "ws-1", "seed": "test"}
    base.update(overrides)
    return EngineOptions(**base)


# --------------------------------------------------------------------------- capabilities


def test_forbidden_models_are_not_in_the_registry():
    registry = caps.DEFAULT_REGISTRY
    for name in caps.FORBIDDEN_PROVIDERS:
        assert name not in registry
    # The licence verdicts are recorded with a reason, not merely a ban.
    assert caps.FORBIDDEN_PROVIDERS
    assert all(reason for reason in caps.FORBIDDEN_PROVIDERS.values())


def test_the_phonemiser_is_not_offered_as_a_voice_provider():
    everything = caps.availability()
    assert "espeak_ng" in everything  # a real dependency, and honest about being one
    assert "espeak_ng" not in caps.synthesis_availability()
    assert all(name in caps.DEFAULT_REGISTRY for name in caps.synthesis_availability())


def test_require_language_refuses_a_language_the_model_does_not_speak():
    spec = caps.require_language(caps.KOKORO, "hi")
    assert "hi" in spec.languages
    with pytest.raises(TtsError) as error:
        caps.require_language(caps.KOKORO, "ta")
    assert error.value.code == "TTS_UNSUPPORTED_LANGUAGE"


def test_hosted_providers_need_a_key_before_they_are_available():
    report = caps.availability({})
    for name in ("google_cloud", "azure", "elevenlabs", "openai"):
        assert report[name].available is False
        assert "PROVIDER_API_KEY_TTS" in report[name].detail
    with_key = caps.availability({"PROVIDER_API_KEY_TTS": "k", "MONTHLY_SPEND_CAP_USD": "25"})
    assert with_key["openai"].configured is True
    # Configured is not the same claim as reachable: this deployment may be behind a firewall, and the
    # registry says which of the two facts it is reporting.
    assert with_key["openai"].available or "not reachable" in with_key["openai"].detail


def test_kokoro_needs_both_model_and_voices():
    assert caps.availability({})["kokoro"].available is False
    half = caps.availability({"TTS_KOKORO_MODEL": "/tmp/model.onnx"})
    assert half["kokoro"].available is False
    assert "TTS_KOKORO_VOICES" in half["kokoro"].detail


def test_the_exported_capability_file_matches_the_registry():
    path = export.OUTPUT_PATH
    assert path.exists(), "run `python -m dubverse_worker.tts.export_capabilities`"
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk == json.loads(json.dumps(export.payload(), default=str))


def test_the_export_distinguishes_configured_from_verified():
    payload = export.payload()
    assert payload["cloning"]["status"] == "no_provider"
    # Nothing in this generated file claims a language is verified: that is a measurement, not a declaration.
    assert "verified_languages" not in payload
    kokoro = payload["providers"]["kokoro"]
    assert kokoro["configured"] is False
    assert "TTS_KOKORO_MODEL" in kokoro["configured_detail"]


# --------------------------------------------------------------------------- voices


def test_stock_voices_are_licensed_and_exclude_the_non_commercial_pair():
    voices = stock_voices()
    assert len(voices) == 45
    assert not any(voice.id.endswith(("zf_x", "zm_x")) for voice in voices)
    assert all(voice.commercial_use == "allowed" for voice in voices)
    assert all(voice.kind == "stock" for voice in voices)


def test_voice_assignment_is_stable_per_speaker_and_matches_the_language():
    first = assign_voices(["SPK_1", "SPK_2", "SPK_1"], "hi", seed="project-7")
    second = assign_voices(["SPK_1", "SPK_2", "SPK_1"], "hi", seed="project-7")
    assert {key: value.voice_id for key, value in first.items()} == {
        key: value.voice_id for key, value in second.items()
    }
    for assignment in first.values():
        assert assignment.language == "hi"
        assert resolve_voice(assignment.voice_id).language == "hi"


def test_a_preference_for_a_voice_that_cannot_speak_the_language_is_refused():
    with pytest.raises(TtsError):
        assign_voices(["SPK_1"], "hi", preference={"SPK_1": "kokoro:af_heart"})


# --------------------------------------------------------------------------- text


def test_numbers_are_spoken_per_language_including_indian_grouping():
    assert number_words(48213, "en") == "forty-eight thousand, two hundred and thirteen"
    assert "लाख" in number_words(250000, "hi")  # lakh, not "two hundred fifty thousand"
    assert "दो" in number_words(2, "hi")


def test_normalisation_expands_units_currency_and_abbreviations():
    normalizer = TextNormalizer()
    result = normalizer.normalize("The CEO paid ₹1,299 on 12 March at 10:30 am.", "en-US")
    spoken = result.spoken.lower()
    assert "c e o" in spoken
    assert "rupees" in spoken or "rupee" in spoken
    assert "march" in spoken
    assert result.rules  # what was applied is reported, not just the output


def test_markup_becomes_spans_with_measured_pauses():
    result = TextNormalizer().normalize("Wait [pause:400] then speak [rate:0.9]slowly[/rate].", "en-US")
    assert any(span.pause_after_ms == 400 for span in result.spans)
    assert any(span.rate < 1.0 for span in result.spans)


def test_a_pronunciation_dictionary_is_applied_by_term():
    dictionary = PronunciationDictionary([PronunciationEntry(term="Aurora", say_as="ah-ROAR-ah")])
    spoken, applied = dictionary.apply("Welcome to Aurora Support.", "en-US")
    assert "ah-ROAR-ah" in spoken
    assert applied


def test_hinglish_is_transliterated_before_it_reaches_a_hindi_voice():
    devanagari = hinglish_to_devanagari("aap kaise ho")
    assert any("\u0900" <= character <= "\u097f" for character in devanagari)


# --------------------------------------------------------------------------- audio


def test_measure_reports_silence_and_clipping_from_the_samples():
    quiet = measure(np.zeros(RATE, dtype=np.float32), RATE)
    assert quiet.silent is True
    hot = measure(np.ones(RATE, dtype=np.float32), RATE)
    assert hot.clipping_ratio == pytest.approx(1.0)
    assert hot.peak == pytest.approx(1.0)


def test_wav_roundtrip_preserves_the_samples_and_the_rate():
    tone = (np.sin(2 * np.pi * 220 * np.arange(RATE) / RATE) * 0.4).astype(np.float32)
    data = encode_wav(tone, RATE)
    decoded, rate = decode_wav(data)
    assert rate == RATE
    assert len(decoded) == len(tone)
    assert np.max(np.abs(decoded - tone)) < 1e-3


def test_trim_silence_shortens_but_never_empties_a_clip():
    padded = np.concatenate([make_silence(500, RATE), np.full(RATE // 2, 0.3, dtype=np.float32)])
    trimmed = trim_silence(padded, RATE)
    assert 0 < len(trimmed) < len(padded)
    # A buffer with no speech in it trims to nothing, so a silent clip cannot pass as a short one.
    assert len(trim_silence(np.zeros(100, dtype=np.float32), RATE)) == 0


def test_resample_preserves_duration():
    tone = np.zeros(RATE, dtype=np.float32)
    out = resample(tone, RATE, 16000)
    assert abs(len(out) - 16000) <= 2


# --------------------------------------------------------------------------- prosody


def test_prosody_plan_stays_inside_the_rate_bounds():
    plan = plan_prosody(rate=1.0, emotion="urgent", tone="documentary")
    assert 0.8 <= plan.rate <= 1.2
    assert plan.sentence_pause_ms > 0
    assert plan.reason


def test_fitting_a_slot_re_renders_faster_but_never_beyond_the_cap():
    decision = fit_to_slot(duration_ms=4400, slot_ms=4000, current_rate=1.0)
    assert decision.target_rate is not None
    assert decision.target_rate <= MAX_FIT_RATE
    assert decision.to_dict()["action"]
    # A slot that needs a 2x speed-up is not "fitted": it is overflow, and the decision says so.
    impossible = fit_to_slot(duration_ms=8000, slot_ms=4000, current_rate=1.0)
    assert impossible.target_rate is None
    assert impossible.overflow is True
    # A clip that already fits is left alone.
    fits = fit_to_slot(duration_ms=4000, slot_ms=4000, current_rate=1.0)
    assert fits.target_rate is None


# --------------------------------------------------------------------------- cache


def _entry(key: str, path: Path, *, workspace: str = "ws-1") -> CacheEntry:
    return CacheEntry(
        key=key,
        workspace_id=workspace,
        provider="kokoro",
        model="fake-voice-v1",
        voice_id="kokoro:af_heart",
        language="en-US",
        digest="0" * 64,
        path=str(path),
        sample_rate=RATE,
        duration_ms=1000,
        bytes=10,
        created_at=datetime.now(UTC).timestamp(),
    )


def test_the_cache_hits_within_a_workspace_and_misses_across_workspaces(tmp_path):
    cache = SynthesisCache(MemoryCacheStore(), root=str(tmp_path))
    key = SynthesisCache.key("kokoro", "fake-voice-v1", "kokoro:af_heart", "hello", SynthesisOptions(language="en-US"))
    cache.store_clip(
        workspace_id="ws-1",
        key=key,
        provider="kokoro",
        model="fake-voice-v1",
        voice_id="kokoro:af_heart",
        language="en-US",
        samples=np.full(RATE // 2, 0.1, dtype=np.float32),
        sample_rate=RATE,
    )
    assert cache.lookup(key, "ws-1") is not None
    assert cache.lookup(key, "ws-2") is None


def test_a_file_that_no_longer_matches_its_digest_is_a_miss_not_audio(tmp_path):
    cache = SynthesisCache(MemoryCacheStore(), root=str(tmp_path))
    key = "k" * 8
    entry = cache.store_clip(
        workspace_id="ws-1",
        key=key,
        provider="kokoro",
        model="m",
        voice_id="kokoro:af_heart",
        language="en-US",
        samples=np.full(1000, 0.2, dtype=np.float32),
        sample_rate=RATE,
    )
    Path(entry.path).write_bytes(encode_wav(np.zeros(1000, dtype=np.float32), RATE))
    assert cache.lookup(key, "ws-1") is None


def test_purging_a_voice_deletes_its_cached_audio(tmp_path):
    cache = SynthesisCache(MemoryCacheStore(), root=str(tmp_path))
    for index in range(2):
        cache.store_clip(
            workspace_id="ws-1",
            key=f"key{index}",
            provider="kokoro",
            model="m",
            voice_id="kokoro:af_heart",
            language="en-US",
            samples=np.full(500, 0.2, dtype=np.float32),
            sample_rate=RATE,
        )
    removed = cache.purge_voice("ws-1", "kokoro:af_heart")
    assert removed == 2
    assert cache.lookup("key0", "ws-1") is None


# --------------------------------------------------------------------------- consent


def _consent(**overrides) -> ConsentRecord:
    now = datetime.now(UTC)
    base = {
        "id": "consent-1",
        "workspace_id": "ws-1",
        "voice_id": "ana",
        "owner_name": "Ana Ruiz",
        "owner_email": "ana@example.com",
        "evidence_kind": "signed_form_with_id",
        "evidence_ref": "artefacts/consent/ana.pdf",
        "scope": ConsentScopeSpec(languages=("es",), project_ids=(), purposes=("dubbing",)),
        "granted_at": now - timedelta(days=1),
        "expires_at": now + timedelta(days=30),
        "attested_by": "Ana Ruiz",
        "verified_by": "legal@dubverse.example",
        "verification_note": "passport checked against the signed form",
        "revoked_at": None,
        "revocation_reason": "",
    }
    base.update(overrides)
    return ConsentRecord(**base)


def test_a_consent_is_scoped_and_a_language_outside_the_scope_is_refused():
    registry = ConsentRegistry()
    registry.add(_consent())
    record = registry.require(workspace_id="ws-1", voice_id="ana", language="es", project_id=4)
    assert record.id == "consent-1"
    with pytest.raises(TtsError) as error:
        registry.require(workspace_id="ws-1", voice_id="ana", language="ja", project_id=4)
    assert error.value.code == "TTS_CONSENT_SCOPE"


def test_a_revoked_or_expired_consent_authorises_nothing():
    # A record that is already expired when it is registered is refused at the door.
    with pytest.raises(TtsError):
        ConsentRegistry().add(_consent(expires_at=datetime.now(UTC) - timedelta(days=1)))

    # ... and one that expires later stops authorising at the moment it lapses.
    expiring = ConsentRegistry()
    expiring.add(_consent())
    with pytest.raises(TtsError):
        expiring.require(
            workspace_id="ws-1",
            voice_id="ana",
            language="es",
            project_id=4,
            now=datetime.now(UTC) + timedelta(days=60),
        )

    revoked = ConsentRegistry()
    revoked.add(_consent())
    revoked.revoke("consent-1", reason="the subject withdrew permission", now=datetime.now(UTC))
    with pytest.raises(TtsError):
        revoked.require(workspace_id="ws-1", voice_id="ana", language="es", project_id=4)


def test_cloning_is_refused_because_no_provider_can_do_it_here():
    status = cloning_status([])
    assert status.status == "no_provider"
    assert status.detail
    assert disclosure_for(cloned=True) == CLONED_VOICE_DISCLOSURE
    assert disclosure_for(cloned=False)


# --------------------------------------------------------------------------- QA


def test_a_silent_buffer_fails_the_acoustic_check():
    verdict = check_acoustics(np.zeros(RATE, dtype=np.float32), RATE, spoken_characters=20)
    assert verdict.failed is True
    assert "silent" in verdict.flags


def test_clipping_is_measured_not_guessed():
    hot = np.ones(RATE, dtype=np.float32)
    verdict = check_acoustics(hot, RATE, spoken_characters=10)
    assert "clipped_hard" in verdict.flags


def test_lexical_qc_compares_against_the_intended_words():
    tone = np.full(RATE, 0.2, dtype=np.float32)

    def perfect(samples, rate, language):
        return ("this is line number one", "fake-asr")

    def wrong(samples, rate, language):
        return ("this is a line of something else entirely", "fake-asr")

    good = check_lexical(tone, RATE, spoken_text="This is line number one.", raw_text="This is line number one.",
                         language="en-US", transcribe=perfect)
    assert good.executed is True
    assert good.wer == pytest.approx(0.0)

    bad = check_lexical(tone, RATE, spoken_text="This is line number one.", raw_text="x", language="en-US",
                        transcribe=wrong)
    assert bad.wer > 0.3


def test_lexical_qc_without_a_recogniser_is_reported_not_passed():
    verdict = check_lexical(
        np.full(RATE, 0.2, dtype=np.float32),
        RATE,
        spoken_text="hello",
        raw_text="hello",
        language="ja",
        transcribe=lambda *_: None,
    )
    assert verdict.executed is False
    assert "asr_unavailable" in verdict.flags


def test_consistency_is_calibrated_from_this_run_and_flags_a_single_pair():
    first = np.sin(2 * np.pi * 180 * np.arange(RATE) / RATE).astype(np.float32) * 0.4
    second = np.sin(2 * np.pi * 190 * np.arange(RATE) / RATE).astype(np.float32) * 0.4
    other = np.sin(2 * np.pi * 900 * np.arange(RATE) / RATE).astype(np.float32) * 0.4
    assert speaker_embedding(first, RATE) is not None
    verdict = check_consistency(
        [(1, "SPK_1", "kokoro:af_heart", first, RATE), (2, "SPK_1", "kokoro:af_heart", second, RATE),
         (3, "SPK_2", "kokoro:am_eric", other, RATE)],
        minimum_pairs=1,
    )
    assert verdict.executed is True
    assert verdict.detail["pairs_same"] == 1
    assert verdict.detail["calibration"]
    assert "consistency_single_pair" in verdict.flags


# --------------------------------------------------------------------------- the engine


def test_a_run_produces_measured_clips_and_usage():
    report = _engine().run(_segments(3), _options())
    assert report.status in {"ok", "flagged"}
    assert len(report.segments) == 3
    for result in report.segments:
        assert result.clip is not None
        assert result.clip.wav_bytes and len(result.clip.wav_bytes) > 44
        assert result.clip.peak > 0
        assert result.detail["acoustic"]["flags"] is not None
    assert report.usage.requests == 3
    assert report.usage.audio_ms > 0
    assert any(check["check"] == "acoustics" for check in report.checks)


def test_a_hot_clip_is_scaled_down_instead_of_shipped_clipped():
    report = _engine(hot=True).run(_segments(1), _options())
    clip = report.segments[0].clip
    assert clip.peak <= 0.99
    assert "level_reduced" in report.segments[0].flags


def test_a_silent_provider_fails_the_segment_rather_than_shipping_silence():
    report = _engine(silent=True).run(_segments(1), _options(max_attempts=1))
    assert report.status == "failed"
    assert report.unresolved == [1]
    assert "silent" in report.segments[0].flags


def test_a_provider_that_fails_once_is_retried_and_then_succeeds():
    report = _engine(fail_times=1).run(_segments(1), _options(max_attempts=2))
    assert report.segments[0].status != "failed"
    assert report.usage.retries == 1


def test_a_second_identical_run_is_answered_from_the_cache(tmp_path):
    cache = SynthesisCache(MemoryCacheStore(), root=str(tmp_path))
    provider = FakeProvider()
    engine = VoiceEngine(ProviderChain(providers=[provider], report={}), cache=cache)
    first = engine.run(_segments(2), _options())
    calls = len(provider.calls)
    second = engine.run(_segments(2), _options())
    assert first.usage.cache_hits == 0
    assert second.usage.cache_hits == 2
    assert len(provider.calls) == calls  # nothing was re-rendered


def test_a_provider_that_cannot_render_a_voice_raises_rather_than_substituting():
    engine = VoiceEngine(ProviderChain(providers=[], report={}))
    with pytest.raises(ProviderNotConfigured):
        engine.run(_segments(1), _options())


def test_unresolved_segments_are_named_in_the_report():
    report = _engine(silent=True).run(_segments(2), _options(max_attempts=1))
    assert report.unresolved == [1, 2]
    assert any("unresolved" in note for note in report.notes)


# --------------------------------------------------------------------------- regeneration


def test_defects_and_the_plan_name_what_to_re_render():
    report = _engine(silent=True).run(_segments(2), _options(max_attempts=1))
    found = defects(report)
    assert {defect.segment_id for defect in found} == {1, 2}
    assert all(defect.action == "regenerate" for defect in found)
    assert plan_regeneration(report) == [1, 2]


def test_regeneration_of_a_defective_segment_can_resolve_it():
    provider = FakeProvider(silent=True)
    engine = VoiceEngine(ProviderChain(providers=[provider], report={}))
    report = engine.run(_segments(1), _options(max_attempts=1))
    assert report.unresolved == [1]
    provider.silent = False  # the defect is now fixable, e.g. a repaired pronunciation entry
    report, log = regenerate_defects(engine, report, _segments(1), _options(max_attempts=1), rounds=1)
    assert log.resolved == [1]
    assert report.unresolved == []
    assert report.status in {"ok", "flagged"}


def test_regeneration_gives_up_and_reports_instead_of_looping():
    engine = VoiceEngine(ProviderChain(providers=[FakeProvider(silent=True)], report={}))
    report = engine.run(_segments(1), _options(max_attempts=1))
    report, log = regenerate_defects(engine, report, _segments(1), _options(max_attempts=1), rounds=2)
    assert log.unresolved == [1]
    assert report.status == "failed"
    assert any("regeneration rounds exhausted" in note for note in report.notes)


def test_regeneration_requires_a_target():
    report = _engine().run(_segments(1), _options())
    with pytest.raises(RegenerationExhausted):
        _engine().regenerate(report, _segments(1), _options())


# --------------------------------------------------------------------------- render


def test_render_places_clips_and_shifts_an_overlap_instead_of_cutting_speech():
    report = _engine().run(_segments(2), _options())
    overlapping = [
        SynthSegment(1, "First line.", "SPK_1", 0, 3000),
        SynthSegment(2, "Second line.", "SPK_1", 500, 3500),
    ]
    track = render_track(report, overlapping, include_flagged=True)
    assert len(track.placements) == 2
    second = track.placements[1]
    assert second.planned_start_ms == 500
    assert second.start_ms >= track.placements[0].end_ms
    assert "shifted_for_overlap" in second.flags
    assert track.duration_ms > 0
    assert track.wav_bytes[:4] == b"RIFF"


def test_render_omits_failed_segments_and_says_so():
    report = _engine(silent=True).run(_segments(1), _options(max_attempts=1))
    track = render_track(report, _segments(1))
    assert track.omitted == [1]
    assert any("left out of the track" in note for note in track.notes)


# --------------------------------------------------------------------------- models


def test_the_model_checker_fails_a_file_it_has_no_digest_for(tmp_path):
    from dubverse_worker.tts import fetch_models

    (tmp_path / "kokoro-v1.0-q8.onnx").write_bytes(b"not really a model")
    results = fetch_models.check(tmp_path)
    assert all(result.ok is False for result in results)
    assert any("no digest was ever recorded" in result.detail for result in results)


def test_the_model_checker_records_then_verifies(tmp_path):
    from dubverse_worker.tts import fetch_models

    (tmp_path / "kokoro-v1.0-q8.onnx").write_bytes(b"weights")
    (tmp_path / "voices-v1.0.npz").write_bytes(b"voices")
    fetch_models.record(tmp_path)
    assert all(result.ok for result in fetch_models.check(tmp_path))
    (tmp_path / "kokoro-v1.0-q8.onnx").write_bytes(b"tampered")
    tampered = {result.name: result for result in fetch_models.check(tmp_path)}
    assert tampered["kokoro-v1.0-q8.onnx"].ok is False


def test_the_fetch_plan_names_the_blocked_host_route(tmp_path):
    from dubverse_worker.tts import fetch_models

    plan = "\n".join(fetch_models.plan())
    assert "npm pack kokoro-q8-shards@1.0.0" in plan
    assert "espeakng-loader" in plan
