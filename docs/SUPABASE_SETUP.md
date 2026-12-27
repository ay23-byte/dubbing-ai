# Supabase setup

Supabase provides three things here and nothing more: **Postgres** (the queue and the data), **Auth** (JWT
issuance and identity), and **Storage** (private buckets). The dubbing pipeline never runs in Supabase;
workers run where the CPU and models are.

The code works without Supabase — a bare Postgres plus your own auth is a supported configuration — but the
paths that are tested most are the Supabase ones.

## 1. Project

1. Create a project (choose the region closest to your workers; every queue claim is a round trip).
2. Note from *Project settings → API*: `Project URL`, `anon` key, `service_role` key.
3. From *Project settings → Database*: the connection string (session pooler, port 5432). Use the pooler for
   the API and the workers: direct connections exhaust the connection limit under load.
4. From *Project settings → API → JWT settings*: the JWT secret (`SUPABASE_JWT_SECRET`).

```bash
SUPABASE_URL=https://<project>.supabase.co
SUPABASE_ANON_KEY=<anon>
SUPABASE_SERVICE_ROLE_KEY=<service_role>      # server only; never in the browser bundle
SUPABASE_JWT_SECRET=<jwt secret>
DATABASE_URL=postgresql://postgres.<project>:<password>@aws-0-<region>.pooler.supabase.com:5432/postgres
```

The SPA gets only `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY`. The service-role key must never be
prefixed with `VITE_`: a `VITE_` variable is compiled into the browser bundle.

## 2. Migrations

```bash
DATABASE_URL=... npm run db:migrate:postgres
```

The runner applies `db/migrations/*.sql` in order inside a transaction per file, records a checksum for each
in `schema_migrations`, and refuses to re-apply a changed file. Expect 13 files for this release.

What they create that matters here:

* `auth.users` already exists on Supabase; the migrations sync `profiles` to it with a trigger, so a new
  signup has a profile row before the first request.
* **RLS is on for every tenant table.** Policies compare against `auth.uid()`; the API additionally runs its
  own tenancy checks, so a policy bug does not become a data leak.
* `storage.objects` policies are created only for member-visible reads; uploads go through the API with the
  service role after the entitlement check.

## 3. Auth

* Enable **Email** (magic link or password) and any OAuth provider you want.
* Set *Site URL* to the production origin and add `http://localhost:5173` to the redirect allow-list for
  development.
* The API verifies the JWT itself (`server/jwt.js`) — issuer, audience, expiry and signature — instead of
  trusting a header. `AUTH_MODE=disabled` exists for local work and is refused in production unless
  `ALLOW_DISABLED_AUTH=true`.

## 4. Storage

Create a **private** bucket. The code addresses two buckets by name (`media`, `artefacts`); either create
both or create one and set the same name in both places — the constraint is that they must match
`media_assets.bucket`.

```sql
-- Verify from the SQL editor: neither bucket may be public.
select id, public from storage.buckets;
```

`public` must be `false`. Object keys are `<workspace_id>/<uuid>-<name>`, enforced by a check constraint on
`media_assets`, so a leaked key from one workspace cannot collide with another. Downloads are signed URLs
with a short expiry, minted by the API after the membership check.

Uploads: the SPA asks the API for a signed upload URL (`/api/media/uploads`), then PUTs the file to storage.
The API records the object in `media_assets` on completion. The bucket's own size limit should be at least
the largest plan's `max_upload_bytes` (20 GiB for Business).

## 5. Backups and recovery

* Enable **Point-in-time recovery** (paid plans). This is the primary recovery path.
* Add `scripts/db-backup.mjs` nightly for an off-provider copy (it writes `0600` JSON + a sha256 manifest).
* Storage is backed up by Supabase separately; the logical dump does not include objects. After a restore,
  run the retention job to reconcile `media_assets` with the bucket, and check for rows whose object is gone.

## 6. Cost and limits

Supabase pricing changes; the numbers that matter for sizing are the ones you can measure here:

* **Database size** — dominated by `job_stages`, `usage_events` and `media_assets` rows, not by media (which
  is in storage). A 300 s dub writes ~40 stage rows and a handful of usage events.
* **Egress** — every download of a rendered video is egress. Cached signing does not reduce it.
* **Connections** — workers hold short-lived connections; the pooler is the reason a 1 000-job day does not
  exhaust the connection limit.
* **Storage** — one 30 s source plus its dubbed output is ~5 MB in Phase 11's artefacts; plan for the
  retention window, not for a year.

## 7. Verifying the wiring

```bash
curl -s "$BASE/api/ready" | jq .            # tenancy/database capability
curl -s "$BASE/api/system/status" | jq .    # auth, storage, billing, providers
```

`/api/system/status` reports what is configured and nothing about secrets. If `storage` is `false` there,
the service-role key is missing or wrong — the storage adapter never guesses.
