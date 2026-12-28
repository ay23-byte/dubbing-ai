/**
 * Row normalisation for responses.
 *
 * Postgres hands back `Date` objects for timestamptz and *strings* for `numeric` (to avoid silent
 * precision loss). The API contract is JSON with ISO-8601 timestamps and JSON numbers, so rows are
 * converted once, here, instead of in every handler — and the response contracts in
 * `contracts-tenancy.js` can then be strict about types.
 */

export function iso(value) {
  if (!value) return null;
  if (value instanceof Date) return value.toISOString();
  return String(value);
}

export function num(value) {
  if (value === null || value === undefined) return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

export function workspaceRow(row) {
  if (!row) return null;
  return {
    id: row.id,
    name: row.name,
    slug: row.slug,
    role: row.role ?? null,
    credit_balance: num(row.credit_balance),
    created_at: iso(row.created_at),
  };
}

export function memberRow(row) {
  return {
    profile_id: row.profile_id,
    email: row.email,
    display_name: row.display_name ?? null,
    role: row.role,
    created_at: iso(row.created_at),
  };
}

export function inviteRow(row) {
  return {
    id: row.id,
    email: row.email,
    role: row.role,
    expires_at: iso(row.expires_at),
    accepted_at: iso(row.accepted_at),
    revoked_at: iso(row.revoked_at),
    created_at: iso(row.created_at),
  };
}

export function auditRow(row) {
  return {
    id: Number(row.id),
    actor_id: row.actor_id ?? null,
    action: row.action,
    target_type: row.target_type ?? null,
    target_id: row.target_id ?? null,
    outcome: row.outcome,
    metadata: row.metadata ?? {},
    request_id: row.request_id ?? null,
    created_at: iso(row.created_at),
  };
}

export function projectRow(row) {
  return {
    id: Number(row.id),
    workspace_id: row.workspace_id ?? null,
    title: row.title,
    source_language: row.source_language,
    target_language: row.target_language,
    status: row.status,
    stage: row.stage ?? null,
    progress: Number(row.progress ?? 0),
    duration_seconds: Number(row.duration_seconds ?? 0),
    consent_attested: Boolean(row.consent_attested),
    created_at: iso(row.created_at),
    updated_at: iso(row.updated_at),
  };
}

export function mediaRow(row) {
  return {
    id: row.id,
    project_id: row.project_id === null || row.project_id === undefined ? null : Number(row.project_id),
    kind: row.kind,
    bucket: row.bucket,
    object_key: row.object_key,
    mime_type: row.mime_type ?? null,
    bytes: num(row.bytes),
    duration_seconds: num(row.duration_seconds),
    created_at: iso(row.created_at),
  };
}

export function exportRow(row) {
  return {
    id: row.id,
    project_id: Number(row.project_id),
    kind: row.kind,
    bucket: row.bucket,
    object_key: row.object_key,
    bytes: num(row.bytes),
    created_at: iso(row.created_at),
    expires_at: iso(row.expires_at),
    status: row.status,
    language: row.language ?? null,
    verified_at: iso(row.verified_at),
  };
}

export function subtitleRow(row) {
  return {
    id: Number(row.id),
    sequence: Number(row.sequence),
    start_ms: Number(row.start_ms ?? 0),
    end_ms: Number(row.end_ms ?? 0),
    language: row.language,
    source_text: row.source_text ?? '',
    translated_text: row.translated_text ?? '',
  };
}

export function profileRow(row) {
  return {
    id: row.id,
    email: row.email,
    display_name: row.display_name ?? null,
    avatar_url: row.avatar_url ?? null,
    locale: row.locale ?? 'en',
    status: row.status,
    created_at: iso(row.created_at),
  };
}
