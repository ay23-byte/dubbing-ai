# Troubleshooting

Ordered by where you are when it goes wrong: the browser, the API, the worker, the deployment. Each entry
gives the symptom, the cause and the check — not just "restart it".

## Browser / product

**The page loads but every action says 503 `FEATURE_NOT_CONFIGURED`.**
The API has no database. `GET /api/system/status` shows which capability is off (`tenancy`, `storage`,
`billing`). In development that is expected until `DATABASE_URL` is set.

**Every request returns 500 with `CONFIG_INVALID`.**
`ALLOWED_ORIGINS` is empty or invalid. The API refuses to answer an unknown origin rather than guess. Fix the
environment; the detail in the response lists every configuration problem at once.

**CORS error in the console, but curl works.**
Development expects `ALLOWED_ORIGINS` to contain the exact origin (`http://localhost:5173`, not
`http://127.0.0.1:5173`). Production serves the SPA and the API from the same origin, so a CORS error there
means the edge is routing `/api` somewhere else.

**The language picker offers a language, then the job fails.**
The catalogue is larger than the verified set. `docs/SUPPORTED_LANGUAGES.md` is the truth; the picker marks
languages that need provider configuration. A job is only accepted when every stage has a provider.

**Upload rejected before any progress.**
Plan limit (`max_upload_bytes`) or MIME sniffing. The server checks the file's magic bytes, not its
extension: renaming a `.mkv` to `.mp4` does not pass.

## Jobs

**A job sits at `queued` and nothing happens.**
The queue is durable and a job waits until a worker with the right capabilities claims it.

```sql
select status, pool, attempts, next_attempt_at, heartbeat_at from dubbing_jobs where id = '<id>';
select worker_id, pool, status, heartbeat_at from worker_registry order by heartbeat_at desc;
```

* no worker → start one (`docs/DEPLOYMENT.md` §6);
* worker ready but the job asks for `pool=gpu` → no GPU worker is deployed;
* `next_attempt_at` in the future → backoff after a retryable failure; the error code is on the row.

**A job is `running` forever.**
Check `heartbeat_at` on the job. The worker heartbeats every few seconds; a stale one means the process died
and the reaper will return the job after the lease expires. Do not manually reset `status` while a worker may
still hold the lease — you will get two workers on one job.

**A job failed with `RENDER_GATE_FAILED`.**
One of the seven gates refused the output (loudness, true peak, clipping, duration delta, streams, subtitle
sync, container). The job records which. That is the system working: a file that fails a gate is not
delivered.

**Dead letter after three attempts.**
Read the table, fix the cause, redrive (`docs/OPERATIONS.md#deadlettersopen`). Redriving without a fix burns
another attempt budget.

## Worker

**Worker exits immediately with a configuration error.**
It prints the full list of problems at once (`ConfigError`). Usually `DATABASE_URL` missing, or a provider
name that is not in the registry.

**Worker is alive but `/ready` is 503.**
Read the JSON: each check has `ok`, `required` and `detail`. The failing one names the missing thing — a
model path, a byte count, a key. The worker is *supposed* to refuse work in this state.

**`ffmpeg binary absent; using PyAV (libav*)`.**
Informational, not an error: PyAV is used for probing and extraction. Install FFmpeg for the full filter set.

**`ModuleNotFoundError` for an audio or scientific package.**
`pip install -r worker/requirements-dev.txt` in the worker's venv. On Windows, the MSVC redistributable is
usually the missing piece.

**Tests skip instead of running.**
Twelve worker tests need a model file or a provider. `ASR_PROVIDER= TTS_PROVIDER= python -m pytest -q`
reproduces the CI configuration (which skips the same tests, deliberately).

## API / database

**`/api/ready` is 503 but `/api/health` is 200.**
By design: the process is alive and cannot serve tenancy traffic. The check names the missing capability.

**Migrations refuse to run: "checksum mismatch".**
An already-applied migration file changed. Revert the edit and add a new migration — editing history is how a
schema silently diverges between staging and production. `npm run db:check` shows the drift.

**`too many connections`.**
Use the pooler connection string (port 5432 on the Supabase pooler), not a direct connection per worker
replica. Each worker opens short-lived connections; a hundred replicas without a pooler is a hundred
connections.

**RLS returns zero rows for a user who should see data.**
Check the JWT claim the connection carries: RLS compares `auth.uid()` with the row's workspace. The API also
checks membership, so this is usually a *test* setup problem rather than a product one.

## Deployment

**`docker compose up` starts everything and the web container 502s on `/api`.**
The API is not healthy. `docker compose logs api | head -40` — `ALLOWED_ORIGINS` is the most common cause.

**The deploy pipeline fails at "Require cluster access".**
`KUBE_CONFIG_B64` is not set for that environment. That message is the design: the pipeline refuses to
pretend it deployed. Add the secret (`docs/DEPLOYMENT.md` §4).

**The smoke test fails with "no worker is live".**
The API started, the worker did not (or is not ready). This is exactly the failure a green API hides. Check
`/ready` on the worker, then the model mounts.

**TLS certificate not issued.**
The ACME challenge needs port 80 reachable and the DNS name resolving to the cluster. A wrong
`connect-src` in the CSP is a different symptom: the page loads, auth does not.

## Tests

**Playwright specs fail to launch locally.**
No browser binaries in the sandbox: `npx playwright install --with-deps chromium`. The CI job runs them; the
specs are collected offline with `npx playwright test --list`.

**The browser suite failed once and passed on re-run.**
There is one recorded flake: `studio.spec.ts` waiting a fixed 60 s for a click. It is written up in
`docs/PHASE_11_QA_REPORT.md` §10, and replacing the fixed wait with a condition wait is tracked there.
