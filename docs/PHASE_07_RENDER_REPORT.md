# Phase 07 — video rendering and export

**Status: executed on real media, end to end, with every number measured on the delivered files.**
Produced by `worker/dubverse_worker/render/evaluate.py`; the raw evidence (rendered MP4s, subtitle sidecars,
audio exports and every gate) is `docs/phase07/report.json`, `docs/phase07/video/`, `docs/phase07/subtitles/`
and `docs/phase07/audio/`.

```bash
cd worker
.venv/bin/python -m dubverse_worker.render.evaluate            # ~40 s, writes docs/phase07/
.venv/bin/python -m dubverse_worker.render.evaluate --quick    # skips the two 4K cases (~25 s)
```

`docs/phase07/work/` (generated sources and intermediates) is deleted at the end of every run, because it is
reproducible fixture, not evidence. The renders themselves are kept: they are the evidence.

## 1. What ran

| Case | Source | Decision | Output | Wall | Size | Gates |
|---|---|---|---|---|---|---|
| `horizontal_720p_soft` | 720p25, 9 s | **stream copy** | 1280×720 16:9 | 0.7 s | 2.1 MB | 7/7 |
| `horizontal_1080p_burn` | 720p25, 9 s | encode (burn) | 1280×720 16:9 | 3.8 s | 2.0 MB | 8/8 |
| `hd_source_to_720p` | 1080p25, 9 s | encode (scale) | 1280×720 16:9 | 3.0 s | 0.8 MB | 7/7 |
| `vertical_9x16` | 1280×720, 9 s | encode (reframe) | 720×1280 9:16 | 3.4 s | 2.8 MB | 8/8 |
| `square_1x1` | 1080×1080, 9 s | **stream copy** | 1080×1080 1:1 | 0.5 s | 1.3 MB | 7/7 |
| `multi_audio_tracks` | 720p25, 9 s | **stream copy** | 2 audio tracks + 2 subtitle tracks | 0.6 s | 1.6 MB | 7/7 |
| `burned_in_scripts` | 720p25, 9 s | encode (burn, 3 scripts) | 720×1280 9:16 | 3.2 s | 2.3 MB | 8/8 |
| `uhd_4k_copy` | 4K24, 2 s | **stream copy** | 3840×2160 16:9 | 0.8 s | 2.9 MB | 7/7 |
| `uhd_4k_encode` | 4K24, 2 s | encode (burn) | 3840×2160 16:9 | 5.1 s | 1.4 MB | 8/8 |

Every case also produced the requested sidecars — SRT, VTT, ASS and TXT — and the audio exports a case asked
for (WAV `pcm_s16le`, MP3 `libmp3lame`). The eighth gate (`burned_in_visible`) only runs when a burn was
requested, which is why the copy cases report 7/7.

Two 4K cases exist on purpose. `uhd_4k_copy` shows the no-re-encode path at 4K (0.8 s for 2 s of video).
`uhd_4k_encode` burns captions and therefore re-encodes 8.3 Mpx frames — 5.1 s for 2 s on **2 cores**, which
is the number that says whether this box can do 4K rather than merely store it. It can, barely; the report
does not turn that into a claim about production throughput.

The horizontal-to-vertical case is letterboxed, never cropped: `scale=…:force_original_aspect_ratio=decrease`
followed by a `pad`. A vertical export of horizontal footage gets bars, not a cut-off presenter.

## 2. Stream copy versus encode

`decide_video()` returns `copy` only when *nothing* about the picture changes: same (even) frame size, same
frame rate, a codec the target container accepts, and no burned-in captions. Anything else produces an explicit
reason:

```json
{"mode": "encode", "reasons": ["burning subtitles changes pixels", "frame rate 25 → 30"]}
```

Burned-in captions and stream copy are mutually exclusive and `mux_command()` raises rather than silently
re-encoding when a caller asks for both. Audio is always re-encoded to AAC 48 kHz because the dub arrives as
WAV; that is stated in every report rather than hidden.

## 3. Subtitles

Four formats from one cue list, plus burned-in captions from a fifth (`ass`). Three problems were found and
fixed by the gates, not by inspection:

1. **ASS timestamps were 100× late.** ASS writes `H:MM:SS.cc` — hundredths. An early build wrote thousandths
   into the centisecond field, so every caption appeared at `0:00:24.0` instead of `0:00:02.40`. The
   `subtitle_validity` gate caught it ("last cue ends after the media"); `_ass_time` now divides by 10 before
   splitting, and a regression test asserts `0:00:01.80` for 1.8 s.
2. **FFmpeg silently drops two-letter `language=` tags on MP4 mux.** No error, no stderr: the track simply has
   no `[lang]`. Tags are now written in ISO 639-2/B (`hi` → `hin`) and the verifier accepts either form, so a
   correctly tagged track is not read as untagged.
3. **Clamping a cue to the media used to push it past the end.** A short shot at the tail was extended to the
   minimum duration *after* clamping, producing a caption that outlives the video, and the correction then
   overlapped the previous cue. Cues now grow backwards only as far as the previous caption allows, and a shot
   entirely past the end of the media produces no cue at all.

Text handling that the tests pin down: Devanagari wraps at whitespace and never inside a grapheme cluster;
Japanese wraps by character count; a cue whose first strong character is Arabic or Hebrew is isolated with
U+2068/U+2069 in SRT/VTT so a left-to-right player cannot reorder a trailing number, while ASS is left alone
because libass applies bidi itself; bilingual cues put the source line second and in the secondary style; text
that cannot fit the reading-speed budget is split inside its own time span and, if that is still too fast, the
validator says so instead of shortening the text.

## 4. Verification

Eight gates run on the delivered file, not on the plan:

| Gate | What it refuses |
|---|---|
| `file_integrity` | missing/empty file, container FFmpeg cannot open |
| `streams_present` | missing video/audio stream, expected subtitle tracks, wrong track count |
| `codec_and_resolution` | wrong codec, frame size, frame rate, channel count, language tag |
| `duration_consistency` | output length differs from the source beyond tolerance |
| `audio_synchronisation` | dub onset moved more than **120 ms** from where the plan put it |
| `subtitle_validity` | sidecars that do not re-parse, out-of-range/overlapping cues, cues past the end |
| `burned_in_visible` | burned captions that are not actually in the pixels |
| `decode_clean` | any decode error, checked by decoding the whole file |

The gates have demonstrably failed: `subtitle_validity` on the ASS bug, `streams_present` on the language tag,
`burned_in_visible` on the mistimed captions, `audio_synchronisation` in the unit suite with a dub shifted by
650 ms, and `codec_and_resolution` on a deliberately wrong expectation. A gate that has never failed is not a
gate.

`burned_in_visible` measures bright pixels in the caption band and subtracts the same band of the **unburned
source frame**, so a bright scene cannot pass. Measured: 0.7–3.0 % over baseline for the burned cases, and
0.0 for a render with no captions.

## 5. Lip-sync: not enabled, and why

`render/lipsync.py` audits five models (`wav2lip`, `sadtalker`, `latentsync`, `musetalk`, `liveportrait`) against
four checks — licence, consent, hardware, measured output quality. `status()` returns `enabled: False` with all
four reasons, and `claim: "audio_synchronisation_only"`:

> This pipeline synchronises dialogue to the picture. It does not move lips. Nothing here is visual lip
> synchronisation, and no export is labelled as such.

Every model's *weights* licence is recorded as `unverified_here`: model cards were unreachable from this
environment, and a code licence does not cover a checkpoint. There is no GPU here either, so the hardware
check fails independently. Enabling the feature requires all four checks; the test suite asserts that passing
three of them is not enough, and that a caller claiming `licence_verified=True` cannot override the audit.

## 6. Batch, cancellation, retry

| Behaviour | Evidence |
|---|---|
| Batch over languages | 2/2 rendered in one call (`hi`, `ja`), each with its own gates and files |
| Cancellation | a cancelled token stops before the first language: `rendered: 0`, `MEDIA_RENDER_CANCELLED` |
| Retry | one injected FFmpeg failure: 2 attempts, second succeeded, `passed: true` |

## 7. Storage, downloads and completion (API)

- `db/migrations/0011_render_exports.sql` extends `exports` with language, profile, frame size, duration,
  sha256, batch id, `status`, the gate results and `verified_at`, and widens `kind` to include `ass`, `txt`,
  `mp3` and `wav`. Two constraints do the important work: a row cannot be `verified` without a timestamp and
  its gate results, and cannot be `failed` without an error code.
- `POST /api/workspace/exports` records a rendered artefact (editor only). The schema refuses `status:
  "verified"` unless the gates are present, passed, and named in the known set.
- `POST /api/workspace/project-complete` completes a project **only** when it has at least one verified video
  and nothing unverified, failed or still pending; on refusal it returns the counts. It is idempotent.
- Downloads keep using the existing private-bucket signed-URL endpoint (`POST /api/media/signed-url`, 30–900 s
  TTL, `Cache-Control: no-store`), which covers exports via `export_id`.

Tests: `tests/render-export-api.test.ts` (12 cases, real migrations in PGlite) and grading of the worker side in
`worker/tests/test_render_engine.py` (37 cases).

## 8. What this phase does **not** deliver

Stated plainly, because each of these is a thing a reader might assume from the title:

1. **FFmpeg is not in the product image.** `worker/dubverse_worker/render/bin.py` resolves `FFMPEG_BIN`, then
   `PATH`, then the `imageio-ffmpeg` wheel used for development. That wheel is GPL-licensed and installed only
   in the dev virtualenv (`imageio-ffmpeg==0.8.2`, not in `requirements-dev.txt`), and there is **no `ffprobe`
   binary** here, so `verify.probe()` fell back to PyAV on every case (`reader: "pyav"` in the report). Shipping
   this needs FFmpeg in the worker image plus a licence review; `Dockerfile` does not install it yet.
2. **No render job in the pipeline.** Nothing calls `engine.render()` from a queue yet; the API can record an
   artefact and complete a project, but a `render` job kind and its worker loop do not exist.
3. **No `0011_*` migration for job kinds** beyond the export columns above, and no HTTP route that *starts* a
   render — only the record/complete endpoints.
4. **The UI still plays the original video only** (`src/components/VideoPlayer.tsx`). The dubbed-media preview
   in the product is not wired to these exports.
5. **No visual lip-sync**, by design (§5), and no claim of one.

## 9. Reproduce

```bash
cd worker
.venv/bin/ruff check .
.venv/bin/python -m pytest tests -q                       # 445 tests
.venv/bin/python -m dubverse_worker.render.evaluate        # writes docs/phase07/

cd ..
npm run typecheck && npm run lint && npm test             # 280 JS tests, 19 files
node scripts/db-migrate.mjs --target=pglite --allow-drift # 11 migrations
```
