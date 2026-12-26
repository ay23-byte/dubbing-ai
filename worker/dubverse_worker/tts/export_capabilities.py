"""Export the voice capability registry for the server and the UI.

The API has to reject a language or a voice *before* it queues a job, and it must do so against the same
registry the worker synthesises with. Without this file the JavaScript layer would need its own hand-written
copy of the provider list, and the two would disagree within a month — the API accepting `ta` for a model
that has no Tamil voice, or a tone nothing can express.

`tests/test_tts_engine.py` compares this file with the live registry, so drift is a failing test.

The export deliberately separates three different questions, because conflating them is how a product ends
up claiming a language it cannot speak:

* **configured** — this deployment has the model/key and could try (from `availability(env)`);
* **declared** — the model's published version supports the language, per the registry;
* **verified** — a human measured real audio in `docs/phase05/`. That list lives in `docs/phase05/quality.json`
  and is *not* produced here, because a registry cannot verify itself.

Run with::

    cd worker && python -m dubverse_worker.tts.export_capabilities
"""

from __future__ import annotations

import json
from pathlib import Path

from .capabilities import DEFAULT_REGISTRY, FORBIDDEN_PROVIDERS, NON_PRODUCT_PROVIDERS, availability
from .prosody import EMOTION_PROFILES, TONE_PROFILES
from .text import SUPPORTED_TEXT_LANGUAGES
from .voices import stock_voices

#: `server/` reads this file; the path is relative to the repository root.
OUTPUT_PATH = Path(__file__).resolve().parents[3] / "server" / "tts-capabilities.json"

#: A language the engine can accept as input, with what it means for synthesis.
LANGUAGE_NOTES = {
    "en-US": "English (US); espeak phonemisation, 20 Kokoro US voices",
    "en-GB": "British English; a separate accent with its own voices, not a style flag",
    "hi": "Hindi in Devanagari; espeak phonemisation",
    "hi-Latn": "Hinglish: Latin script, transliterated to Devanagari, spoken by a Hindi voice",
    "ja": "Japanese; misaki-ja phonemisation with a Japanese dictionary (never espeak)",
    "es": "Spanish; espeak phonemisation",
    "fr": "French; espeak phonemisation",
    "it": "Italian; espeak phonemisation",
    "pt": "Portuguese; espeak phonemisation",
}


def _voices_for(provider: str) -> list[dict]:
    return [
        {
            "id": voice.id,
            "provider": voice.provider,
            "name": voice.name,
            "language": voice.language,
            "gender": voice.gender,
            "licence": voice.licence,
            "commercial_use": voice.commercial_use,
        }
        for voice in stock_voices()
        if voice.provider == provider
    ]


def payload(env: dict[str, str] | None = None) -> dict:
    report = availability(env)
    return {
        "generated_by": "worker/dubverse_worker/tts/export_capabilities.py",
        "note": (
            "Do not edit by hand: generated from the worker's voice capability registry. "
            "`tests/test_tts_engine.py` fails if it drifts. 'configured' means this deployment can try; it is "
            "not a claim that the output was measured. Language verification lives in docs/phase05/."
        ),
        "languages": [
            {
                "code": code,
                "note": LANGUAGE_NOTES.get(code, ""),
                "script_adapted": code == "hi-Latn",
                "spoken_language": "hi" if code == "hi-Latn" else code,
            }
            for code in SUPPORTED_TEXT_LANGUAGES
        ],
        "tones": sorted(TONE_PROFILES),
        "emotions": sorted(EMOTION_PROFILES),
        "providers": {
            name: {
                **DEFAULT_REGISTRY[name].to_dict(),
                "configured": report[name].available if name in report else False,
                "configured_detail": report[name].detail if name in report else "not evaluated",
                "voices": _voices_for(name),
            }
            for name in sorted(DEFAULT_REGISTRY)
        },
        "voices": [
            {
                "id": voice.id,
                "provider": voice.provider,
                "name": voice.name,
                "language": voice.language,
                "gender": voice.gender,
                "licence": voice.licence,
                "commercial_use": voice.commercial_use,
            }
            for voice in stock_voices()
        ],
        "forbidden": dict(FORBIDDEN_PROVIDERS),
        "not_product_voices": dict(NON_PRODUCT_PROVIDERS),
        "cloning": {
            "status": "no_provider",
            "detail": (
                "No cloned-voice provider is enabled in this deployment. Consent handling, scope checks and "
                "revocation exist and are tested, but voice cloning itself is refused rather than simulated."
            ),
        },
    }


def write(path: Path | None = None) -> Path:
    target = Path(path or OUTPUT_PATH)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


def main() -> int:
    target = write()
    print(f"wrote {target}")
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    raise SystemExit(main())
