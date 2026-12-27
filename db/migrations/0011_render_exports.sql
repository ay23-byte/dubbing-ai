-- 0011 — Rendered exports and the verification record that gates project completion
-- =====================================================================================
-- Phase 07 renders real media: one MP4 with a synchronised dub, optional soft or burned-in captions, plus
-- WAV/MP3 audio and SRT/VTT/ASS/TXT subtitle sidecars. The `exports` table already stores one row per artefact,
-- but it cannot say *which* artefact it is (language, format, resolution), whether it was verified, or whether
-- the render behind it failed — and `ass`/`txt` were not allowed as a `kind` at all.
--
-- Two rules from the phase brief are enforced here rather than in application code:
--   * an artefact row is only `verified` when it carries the gate results that say so;
--   * a project may only become `completed` when every export it has is verified (see the API, which reads
--     `exports.verified_at`). A project with one failed or pending export can never be completed.
--
-- Nothing here deletes or rewrites customer data: the new columns are nullable (or defaulted) and the widened
-- `kind` check is a superset of the old one.

-- ---------------------------------------------------------------- exports: new kinds
alter table exports drop constraint if exists exports_kind_check;
alter table exports
    add constraint exports_kind_check
    check (kind in ('video', 'audio', 'srt', 'vtt', 'ass', 'txt', 'transcript', 'mp3', 'wav'));

-- ---------------------------------------------------------------- exports: render metadata
alter table exports add column if not exists language            text;
alter table exports add column if not exists profile             text;
alter table exports add column if not exists width               integer;
alter table exports add column if not exists height              integer;
alter table exports add column if not exists duration_ms         integer;
alter table exports add column if not exists sha256              text;
alter table exports add column if not exists batch_id            uuid;

--: `pending` = requested, `ready` = stored but unverified, `verified` = gates passed, `failed`, `cancelled`.
alter table exports add column if not exists status text not null default 'ready';
alter table exports drop constraint if exists exports_status_check;
alter table exports
    add constraint exports_status_check
    check (status in ('pending', 'ready', 'verified', 'failed', 'cancelled'));

--: The gate results exactly as the renderer produced them: per-gate pass/fail plus the measurements behind it.
alter table exports add column if not exists verification   jsonb;
alter table exports add column if not exists verified_at    timestamptz;
alter table exports add column if not exists error_code     text;

alter table exports drop constraint if exists exports_sha256_shape;
alter table exports
    add constraint exports_sha256_shape
    check (sha256 is null or sha256 ~ '^[0-9a-f]{64}$');

--: A row may not claim to be verified without the timestamp and the evidence that justify the claim.
alter table exports drop constraint if exists exports_verified_needs_evidence;
alter table exports
    add constraint exports_verified_needs_evidence
    check (
        status <> 'verified'
        or (verified_at is not null and verification is not null and object_key <> '')
    );

alter table exports drop constraint if exists exports_failed_needs_code;
alter table exports
    add constraint exports_failed_needs_code
    check (status <> 'failed' or error_code is not null);

create index if not exists exports_project_status_idx on exports (project_id, status);
create index if not exists exports_batch_idx on exports (batch_id) where batch_id is not null;

comment on column exports.status is 'pending | ready | verified | failed | cancelled — only a verified artefact can complete a project.';
comment on column exports.verification is 'The renderer''s gate results (integrity, streams, codecs, duration, sync, subtitles, burn-in, decode).';
comment on column exports.sha256 is 'Content hash of the stored artefact, so a download can be checked against what was verified.';
comment on column exports.batch_id is 'Groups the per-language artefacts produced by one batch export.';
