# User guide

What the product does, what it will not do, and how to get a dub out of it without surprises. Written for
the person dubbing a video, not for the person deploying the service.

## What it does

Upload a video or audio file **in English**, pick a target language and a voice, review the transcript and
translation if you want to, and render a dubbed video with burned-in or separate subtitles. The output keeps
the original timing: the dub is placed on the source timeline, mastered to broadcast loudness (−14 LUFS
integrated, −1 dBTP true peak) and muxed back into an MP4.

## What it does not do (read this first)

| Not supported | What happens instead | Why |
|---|---|---|
| A non-English source | the upload is rejected with a clear reason | the recognition chain is English-only; a bad transcript produces a confident, wrong dub |
| Lip-sync / face re-animation | audio-only dub on the original video | not implemented; the product does not claim it |
| Self-service voice cloning | you pick a licensed stock voice | cloning exists at the engine level but only behind an operator-created consent record; there is no "upload a sample" flow (see `docs/VOICE_CONSENT_AND_AUP.md`) |
| Japanese as a release language | it is offered, with a caveat, and is slower than real time | RTF 1.85–1.89 measured, over the 1.6 threshold |
| Multi-speaker diarisation quality | voices may not follow speaker changes | number recall 0.50 measured on multi-speaker audio — a known limitation |
| Music separation | jobs that require it stay queued with a reason | no separation provider is configured by default |
| Real-time / streaming dubs | renders are asynchronous jobs | a 300 s video takes ~6.5 minutes of worker time |

## 1. Sign in

Email magic link or password (whatever the deployment's Supabase project is configured for). A new account
lands in a personal workspace; teammates can be invited with a role.

| Role | Can do |
|---|---|
| owner | everything, including billing and workspace deletion |
| admin | manage members, projects, settings (not billing) |
| editor | upload, edit transcripts/translations, render, export |
| viewer | read and download; cannot change anything |

## 2. Create a project

**Studio → New project**: upload a file, name the project, choose the target language and voice.

Upload limits come from your plan, and the client checks them before sending a byte (the server checks them
again — a client-side check is a courtesy, not a control):

| Plan | Minutes/month | Concurrent renders | Max upload | Rendering |
|---|---|---|---|---|
| Free | 30 | 1 | 512 MB | 720p |
| Creator | 300 | 2 | 2 GB | 1080p |
| Professional | 1,200 | 4 | 5 GB | 4K |
| Business | 4,000 | 8 | 20 GB | 4K, 10 seats |

## 3. The pipeline, stage by stage

1. **Ingest** — the file is probed (container, codecs, duration, sample rate). An unreadable file fails here,
   before any compute is spent.
2. **Extract** — audio is extracted to 16 kHz mono PCM for recognition.
3. **Transcribe** — timed transcript, one segment per utterance.
4. **Translate** — sentence-level translation with a glossary, so names, numbers and brand terms survive.
5. **Synthesise** — one take per segment, at the configured voice, cached by text+voice+settings.
6. **Assemble and master** — takes are placed on the source timeline, loudness-normalised, true-peak limited,
   and muxed with the original video.
7. **Verify** — seven gates (loudness, true peak, clipping, duration delta, stream presence, subtitle sync,
   container integrity). A failed gate fails the job; it never "succeeds with a warning".

You can watch the stage advance in the project view. The progress bar is a measured estimate from your own
past runs of the same stages, not a fake animation.

## 4. Reviewing the transcript and translation

Both are editable, and edits are attributed: the project records who changed what, when, and whether an
edit happened after a render (in which case the render is marked stale). Use this for:

* fixing a name the recogniser got wrong;
* replacing a literal translation with the phrase a native speaker would use;
* adding glossary entries so the same term is consistent across a series.

Editing is the highest-leverage quality tool the product has. On noisy audio the transcript is the weakest
link, and five minutes of review beats any automatic setting.

## 5. Rendering and exporting

* **Render** produces the dubbed video. You can keep the original audio as a bed (music and effects) or
  replace it.
* **Subtitles** are exported as SRT, timed to the *dubbed* audio.
* **Exports** are stored in a private bucket and served through short-lived signed links. A link that has
  expired is not a bug — ask for a new one.
* Downloads are attributed in the audit log.

## 6. Billing

Plans and top-up packs are in **Pricing**. Minutes are a ledger, not a counter: every charge and every
refund is a row with a reason, and a cancelled or failed render is refunded automatically and idempotently.

* A render consumes minutes when it **succeeds**; a failed job releases them.
* Concurrency is per plan; a queue position is normal on the Free plan.
* In sandbox billing mode no money moves. The UI says `sandbox` when that is the case — believe it.

## 7. Your data

* **Export**: **Settings → Account → Download my data** fetches a single JSON document covering your profile, your
  workspaces and roles, projects, media listing, transcripts, translations, subtitles, owned voices, invoices,
  credit history and your own audit trail. It downloads as `dubverse-account-YYYY-MM-DD.json`. Two details worth
  knowing: media **files** are listed by storage key (download them individually with signed links), and other
  members' names/e-mail addresses are deliberately excluded. Three exports per hour; if a collection hit its cap,
  the response header and `manifest.truncated` say so rather than the document quietly ending early.
* **Delete**: `DELETE /api/account` requests deletion. Workspaces are removed, memberships revoked, media
  flagged, and the retention worker purges objects after the 30-day window described in
  `docs/DATA_RETENTION.md`. Deletion stops your sessions immediately.
* **Retention**: sources and renders live until you delete the project, or until the retention window in your
  plan's configuration expires. Details: `docs/DATA_RETENTION.md`.

## 8. Getting help

* `docs/TROUBLESHOOTING.md` — the failures that actually happen (upload rejected, job stays queued, render
  fails a gate).
* `docs/SUPPORT_AND_FEEDBACK.md` — how to report a bug or ask for a feature, and what to include.
* The project view shows the job's error code. Quote it verbatim; it is the fastest path to an answer.
