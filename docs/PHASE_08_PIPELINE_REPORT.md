# Phase 08 — durable pipeline orchestration

**Status: executed against a real PostgreSQL server, 8/8 reliability scenarios pass.**
Produced by `worker/dubverse_worker/orchestrator/reliability.py`; the evidence is `docs/phase08/report.json`
and the real media it rendered is `docs/phase08/media/`.

```bash
cd worker
.venv/bin/python -m dubverse_worker.orchestrator.reliability          # ~36 s, writes docs/phase08/
.venv/bin/python -m dubverse_worker.orchestrator.reliability --quick  # skips the real-media scenario
.venv/bin/python -m pytest tests -q                                   # 468 tests
```

The harness boots a real PostgreSQL server (`pgserver`, dev-only dependency), applies **all 12 migrations
verbatim**, and drives the orchestrator through its public surface. Nothing in it is a mock of the queue: leases,
`FOR UPDATE SKIP LOCKED`, unique constraints, backoff timestamps, refunds and the dead-letter shelf are the
database's own behaviour.

## 1. The pipeline

Twelve stages, in the order the brief names them, defined once in `orchestrator/stages.py` and weighted so that
the percentage shown to a customer is **work done**, not time elapsed:

`upload → validate → extract → asr → diarize → translate → synthesize → align → mix → render → verify → export`

| Stage | Pool | Provider limit | Real implementation |
|---|---|---|---|
| upload / validate / extract | cpu | — | `media/` (probe + PCM extraction) |
| asr / diarize / translate / synthesize | cpu | `asr`, `diarize`, `mt`, `tts` | provider adapters; **unavailable → the job waits** |
| align / mix | cpu | — | `audio/align.py`, `audio/master.py` |
| render / verify | **gpu** | — | Phase 07 engine + independent re-verification |
| export | cpu | — | artefact digests handed to the API |

A stage with no configured provider raises `StageUnavailable`; the job returns to the queue **without consuming
an attempt** and the stage is recorded `unavailable`. No placeholder transcript, audio or duration is ever
produced.

## 2. Reliability evidence (8/8)

| Scenario | What it proves | Measured |
|---|---|---|
| `worker_restart_recovery` | A worker killed mid-stage is resumable | worker process exits **77** mid-`synthesize`; a second worker resumes and **skips 6 checkpointed stages**, job ends `succeeded`, attempts stays 1 |
| `network_interruption_bounded_retries` | Failures retry with growing, bounded waits | 2 failures then success: **3** `translate` calls, **3** attempts, gaps `0.34 s, 0.35 s` against a 0.2 s base / 1 s cap |
| `provider_failure_states` | Permanent failure ends in an accurate state | `dead_letter` at `synthesize` after **2** attempts, `dead_letters` row `{stage: synthesize, code: STAGE_FAILED}` (the double's code), ledger holds **only the reservation** — a failed job is never charged |
| `concurrent_users` | Two customers, two slots, no interference | both jobs `succeeded`, each workspace exactly **1** charge |
| `cancel_active_job` | Cancel stops work, cleans up, refunds once | `cancelled`, the running stage recorded `cancelled`, **5 working files → 0**, **1** refund (a second cancel refunds nothing), work directory gone |
| `pause_and_resume` | Pause preserves checkpoints, resume does not repeat work | `paused` at `translate`; resume **skipped 5 stages** and `asr` was called exactly once in total |
| `duplicate_requests_no_duplicate_charges` | Duplicate requests are idempotent | **6 concurrent submits → 1 job**, 1 reservation; settling three times returns `True, False, False` → 1 consumption row |
| `verified_artifacts_required` | Completion needs verified artefacts | real render (`upload → … → render → verify → export`) produced **5 artefacts** (336 KB MP4 + SRT/VTT/ASS/TXT) with 7 gates green; a second job with its MP4 **truncated before verification** was refused by `decode_clean`, `verify` failed, `export` never ran, job `dead_letter` |

Provider stages in the orchestration scenarios are **stage doubles** (deterministic sleep/fail), because the
subject is orchestration; the report labels them so. The media half (`upload`, `validate`, `extract`, `render`,
`verify`, `export`) runs the repository's real modules in the last scenario, on a real MP4.

## 3. How each guarantee is enforced

* **Durable queue** — `dubbing_jobs` in PostgreSQL; claim is `FOR UPDATE SKIP LOCKED` with lease, attempt bound,
  `next_attempt_at`, pool and capability filters (`store.CLAIM_SQL`, asserted by a unit test).
* **Persistent state and checkpoints** — `job_stages` (one row per stage per job) with a unique
  `(job_id, stage)` and a compare-and-set on `status <> 'succeeded'`: a resumed run cannot re-run or
  double-count a stage.
* **Real progress** — `progress_after()` sums stage weights; each stage reports its own fraction, which is
  mapped into that stage's slice of the bar.
* **Heartbeats and leases** — `worker_registry` (pool, capabilities, concurrency, heartbeat) plus per-job lease
  renewal; the reaper only reclaims a job whose **lease expired and heartbeat went stale**.
* **Retries with backoff** — exponential with half-jitter and a cap, in Python (`backoff.py`) *and* in the
  failing SQL, so a worker that dies mid-retry cannot lose the schedule.
* **Cancellation, pause, resume** — separate SQL transitions; cancel refunds and deletes working files, pause
  keeps both checkpoints and files.
* **Idempotency and money** — `(workspace_id, idempotency_key)` unique index; one `job_reservation`,
  `job_refund`, `job_consumption` per job (`credit_ledger_job_once`, migration 0004).
* **Dead letters** — `dead_letter` status + `dead_letters` row + `redrive()` (idempotent).
* **Pools and resource awareness** — `pool ∈ {cpu, gpu, any}` and `required_capabilities` in the claim;
  a GPU stage is only claimed by a worker that advertises `gpu`.
* **Provider limits** — per-provider semaphore + token bucket, with measured waits (`rate_limit_wait_seconds`).
* **Resource accounting** — per stage: wall time, CPU user/system, peak RSS, bytes read/written from
  `/proc/self/io`, provider calls (`metrics.py`), aggregated onto `dubbing_jobs.metrics`.
* **Temporary files and lifecycle** — the runner removes a job's directory on terminal states; `cleanup.py`
  sweeps leftovers older than the retention window and expires artefacts whose `expires_at` has passed,
  marking the row only after the object is gone.

## 4. Not delivered (and why it matters)

1. **No HTTP surface for the new job states.** `POST /api/workspace/jobs` with an idempotency key, plus
   `pause` / `resume` / `cancel` endpoints, are **not** exposed yet — the store and worker implement them, the
   API does not call them. The reliability evidence drives the worker and the store directly.
2. **No SSE stream.** Requirement asks for "polling, SSE or database subscriptions". The Studio already polls
   **real server state** (Phase 02 removed the timer-based simulation; `src/lib/pipeline.ts` says the UI must
   never invent progress, and no `Math.random` or timer-driven progress exists in `src/`). Stage-level events
   are persisted in `job_events` but no streaming endpoint consumes them yet.
3. **No render job kind in the queue API** — the runner can execute the twelve stages, but nothing in the API
   creates such a job with a render spec.
4. **Single-process pool sizing.** Worker slots are threads in one process; multi-machine pools work (the queue
   is shared) but there is no autoscaler or Kubernetes manifest.
5. **FFmpeg is still dev-only** (Phase 07 limitation): the `render`/`verify` stages need `FFMPEG_BIN` in the
   product image.

## 5. Reproduce

```bash
cd worker
.venv/bin/ruff check .                                     # clean
.venv/bin/python -m pytest tests -q                        # 468 passed
.venv/bin/python -m dubverse_worker.orchestrator.reliability

cd .. && npm run verify                                    # typecheck, lint, 280 JS tests, licences, build
node scripts/db-migrate.mjs --target=pglite --allow-drift  # 12 migrations, core_tables 34
```
