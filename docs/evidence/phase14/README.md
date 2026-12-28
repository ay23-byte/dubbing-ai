# Phase 14 evidence — real cross-language dubbing

This directory holds the output of `.github/workflows/phase14-crosslingual.yml`. Nothing in it is written by hand:
it is produced by `python -m dubverse_worker.qa.crosslingual --out <dir> --require <pairs>` running inside the
production image, with the pinned OPUS-MT checkpoints mounted at `MT_NMT_MODEL_DIR`.

## Files

| File | What it is |
|---|---|
| `summary.json` | One row per direction: status, and the metrics a reviewer should look at first |
| `<pair>.json` | Everything measured for that direction, plus the environment it ran in and the digests of every artefact |
| `work/<pair>/source.mp4` | The source video built from this repository's own Phase 05 recordings |
| `work/<pair>/render/*.mp4` | The dubbed video, with the translated subtitle track muxed in |
| `work/<pair>/subtitles/<source>-original.{srt,vtt}` | The transcript, in the language that was spoken |
| `work/<pair>/subtitles/<target>-translated.{srt,vtt}` | The translation, in the language that was dubbed |
| `mt-check.txt` | `fetch_nmt --check --require …` run **inside the image**: the mounted checkpoints match their pins |
| `mt-provider.txt` | The provider the image actually builds from that environment, and the directions it reports |
| `crosslingual.log` | The full run log |

## How to read a pair

```json
{
  "status": "COMPLETE",
  "stages": { "asr": {"status": "OK"}, "translate": {"status": "OK"}, "speaker_attribution": {...}, "render": {...} },
  "metrics": {
    "asr":         {"wer": 0.0, "cer": 0.0},
    "translation": {"chrf": 0.0, "ter": 0.0, "bleu": 0.0, "entities": {...}},
    "language":    {"expected": "hi", "detected": "hi", "matches": true},
    "preservation":{"number_recall": 1.0, "name_recall": 1.0},
    "glossary":    {"terms": 3, "missing": [], "unexpected": []},
    "speakers":    {"attribution": {"speakers": 2, "method": "pitch-autocorrelation-2means"}, "distinct_voices": [...]},
    "timeline":    {"placements": 3, "drift": {...}},
    "render":      {"gates": {...}, "soft_tracks": 1}
  },
  "files": {"source": {...}, "dubbed": {"sha256": "…"}, "subtitles": {"source": {...}, "target": {...}}}
}
```

Statuses mean exactly what they say:

* `COMPLETE` — every stage executed. This is the only status that counts as evidence.
* `BLOCKED` — a stage needed something the environment did not have (a recogniser, a provider, a checkpoint). The
  `reason` names the stage and what it needs. Nothing downstream ran.
* `FAILED` — a stage ran and refused the input (an empty translation, an unverified render). The `reason` carries
  the stage's own code.

## What this evidence does **not** claim

* **No independent bilingual review.** The reference translations were written by the maintainer; every file says
  `provenance.bilingual_review: "NOT_PERFORMED"` with the reason. The automated metrics are a regression floor.
* **Small sample.** Three utterances per direction, one topic, two speakers.
* **`en-hi-Latn` is `en→hi` plus the in-repo transliterator.** The transliteration is exact by construction; the
  translation quality is the `en→hi` row's.
* **Speaker attribution is pitch-based and two-speaker.** A `speakers.speakers == 1` record on a two-voice clip
  means the attributor declined to separate them, which is the designed behaviour (it does not guess).

## Reproducing

```bash
# 1. convert and pin the checkpoints (needs torch + a hub mirror; run once)
python -m dubverse_worker.mt.fetch_nmt --convert --root /models/mt
python -m dubverse_worker.mt.fetch_nmt --check  --root /models/mt --require en-hi,hi-en,en-es,es-en,en-ja,ja-en

# 2. run the matrix inside the image
docker run --rm \
  -e ASR_PROVIDER=faster_whisper -e TTS_PROVIDER=kokoro \
  -e MT_PROVIDER=nmt -e MT_NMT_MODEL_DIR=/models/mt \
  -v /models/mt:/models/mt:ro -v "$PWD/evidence:/work/evidence" \
  dubverse-worker:cpu \
  python -m dubverse_worker.qa.crosslingual --out /work/evidence --require en-hi,hi-en,en-hi-Latn,en-es,es-en,en-ja,ja-en
```
