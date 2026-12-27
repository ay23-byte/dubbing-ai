"""Export the translation capability registry for the server and the UI.

The API has to validate a requested language and tone *before* it queues a job, and it must validate
against the same registry the worker translates with — otherwise the API would accept `klingon` and the
worker would reject the job later, or worse, accept a tone no provider can honour.

Rather than keep a second hand-written list in JavaScript, the registry is exported here and
`tests/test_mt_engine.py` asserts the exported file still matches the live registry. Drift becomes a
failing test instead of a production argument.

Run with::

    cd worker && python -m dubverse_worker.mt.export_capabilities
"""

from __future__ import annotations

import json
from pathlib import Path

from .capabilities import DEFAULT_REGISTRY
from .languages import LANGUAGES, TONES

#: `server/` reads this file; the path is relative to the repository root.
OUTPUT_PATH = Path(__file__).resolve().parents[3] / "server" / "translation-capabilities.json"


def payload() -> dict:
    return {
        "generated_by": "worker/dubverse_worker/mt/export_capabilities.py",
        "note": (
            "Do not edit by hand: this file is generated from the worker's capability registry, and "
            "`tests/test_mt_engine.py` fails if it drifts (`tests/test_mt_evaluate.py`)."
        ),
        "languages": [
            {"code": language.code, "english_name": language.english_name, "script": language.script}
            for language in LANGUAGES
        ],
        "tones": [tone.code for tone in TONES],
        "providers": {
            name: {
                "languages": sorted(DEFAULT_REGISTRY.get(name).languages),
                "tones": sorted(DEFAULT_REGISTRY.get(name).tones),
                "max_segments_per_request": DEFAULT_REGISTRY.get(name).max_segments_per_request,
                "supports_glossary": DEFAULT_REGISTRY.get(name).supports_glossary,
                # Whether the API may promise a style, a budget or a protected term to this provider. A caller
                # that knows the channel is absent can require the glossary check instead of trusting the model.
                "instruction_channel": DEFAULT_REGISTRY.get(name).instruction_channel,
            }
            for name in DEFAULT_REGISTRY.names()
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
