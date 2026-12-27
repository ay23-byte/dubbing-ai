/**
 * Whole-account data export — the GDPR-shaped read that Phase 12 listed as not implemented.
 *
 * What it is: one authenticated request returns everything the caller's *own* account holds, as a single
 * JSON document with a manifest that states what was included, what was capped, and what was deliberately
 * left out and why. What it is not: a zip of every media file. The bytes live in object storage and are
 * downloaded through signed URLs; the export lists each asset's bucket and key so a person can fetch them.
 *
 * Three decisions worth stating, because each one is a promise:
 *
 *   1. **Scoping is membership, not authorship.** A member of a workspace sees that workspace's projects,
 *      media, jobs and invoices — the same rule every other endpoint applies — because "my data" in a shared
 *      studio means "the studio I belong to". Rows created by someone else are included and carry `created_by`.
 *   2. **Other people's identities are not exported.** Co-members appear as a role and a join date, never as a
 *      name or an email. Exporting a colleague's address to every member of a workspace is a privacy leak,
 *      however convenient it would be. The manifest says so, in `omitted`.
 *   3. **Operational internals stay inside.** Job payloads, worker leases, rate-limit counters, provider
 *      webhook bodies and signature ages are machinery, not personal data, and are listed as omitted.
 *
 * Every query takes the caller's id as its only parameter and derives scope with a subquery against
 * `workspace_members`, so a bug in this file cannot widen the export beyond the caller's memberships.
 */

/**
 * @typedef {Record<string, unknown>} ExportRow
 *
 * @typedef {object} AccountExportDocument
 * @property {string} format
 * @property {string} generated_at
 * @property {ExportRow} account
 * @property {ExportRow[]} workspaces
 * @property {ExportRow[]} projects
 * @property {ExportRow[]} media_assets
 * @property {ExportRow[]} jobs
 * @property {ExportRow[]} transcripts
 * @property {ExportRow[]} translations
 * @property {ExportRow[]} subtitles
 * @property {ExportRow[]} voices
 * @property {ExportRow[]} voice_consents
 * @property {ExportRow[]} subscriptions
 * @property {ExportRow[]} invoices
 * @property {ExportRow[]} credit_ledger
 * @property {ExportRow[]} usage_events
 * @property {ExportRow[]} audit_trail
 * @property {{row_counts: Record<string, number>, limits: Record<string, number>, truncated: Array<{collection: string, returned: number, cap: number}>, omitted: Array<{data: string, reason: string}>, source: string, note: string}} manifest
 */

export const EXPORT_FORMAT = 'dubverse-account-export/1';

/** Caps keep a large studio's export inside a response the browser can hold. Truncation is reported, never silent. */
export const DEFAULT_LIMITS = {
  workspaces: 200,
  projects: 1000,
  media_assets: 2000,
  jobs: 1000,
  segments: 5000,
  subtitles: 5000,
  voices: 500,
  consents: 500,
  invoices: 500,
  ledger: 2000,
  usage: 2000,
  audit: 500,
};

/** Stated in the document itself so a reader is not left guessing what "complete" means here. */
const OMISSIONS = [
  {
    data: 'other members of your workspaces (names, email addresses)',
    reason: 'Membership is exported as role and join date. A co-member\u2019s identity is their data, not yours: request it from them or from the workspace owner.',
  },
  {
    data: 'media and render files',
    reason: 'Each asset is listed with its bucket, object key, byte size and checksum; the file itself is downloadable with a signed URL rather than inlined into a JSON response.',
  },
  {
    data: 'job payloads, worker ids and leases, retry attempts',
    reason: 'Pipeline internals. The job\u2019s public state (status, stage, progress, timestamps, error code) is included.',
  },
  {
    data: 'rate-limit counters, provider webhook bodies, signature ages, processed event ids',
    reason: 'Security and anti-abuse records. Provider events are retained for reconciliation under the retention policy, not as personal data.',
  },
  {
    data: 'deleted workspaces you no longer belong to',
    reason: 'Membership is the scope of this export. A workspace you have left does not appear.',
  },
];

const PROJECT_SCOPE = `project_id in (
  select p.id from projects p
    join workspace_members m on m.workspace_id = p.workspace_id
   where m.profile_id = $1
)`;

const WORKSPACE_SCOPE = `workspace_id in (select workspace_id from workspace_members where profile_id = $1)`;

/** Columns are named, never `*`: an internal column added later must not leak into a person's export by default. */
const COLLECTIONS = [
  {
    key: 'projects',
    limit: 'projects',
    sql: `select id, workspace_id, created_by, title, source_language, target_language, status, stage, progress,
                 duration_seconds, credits_used, consent_attested, consent_attested_at, error_code,
                 created_at, updated_at, deleted_at
            from projects
           where ${WORKSPACE_SCOPE}
           order by created_at desc`,
  },
  {
    key: 'media_assets',
    limit: 'media_assets',
    sql: `select id, workspace_id, project_id, kind, bucket, object_key, mime_type, codec, bytes, duration_seconds,
                 sha256, created_by, created_at, deleted_at
            from media_assets
           where ${WORKSPACE_SCOPE}
           order by created_at desc`,
  },
  {
    key: 'jobs',
    limit: 'jobs',
    sql: `select id, workspace_id, project_id, created_by, kind, status, stage, progress, correlation_id,
                 error_code, error_message, created_at, updated_at, finished_at
            from dubbing_jobs
           where ${WORKSPACE_SCOPE}
           order by created_at desc`,
  },
  {
    key: 'transcripts',
    limit: 'segments',
    sql: `select id, project_id, speaker_id, sequence, start_ms, end_ms, text, language, confidence, created_at
            from transcript_segments
           where ${PROJECT_SCOPE}
           order by project_id, sequence`,
  },
  {
    key: 'translations',
    limit: 'segments',
    sql: `select id, project_id, language, text, model, created_at
            from translation_segments
           where ${PROJECT_SCOPE}
           order by project_id, language, id`,
  },
  {
    key: 'subtitles',
    limit: 'subtitles',
    sql: `select id, project_id, sequence, start_ms, end_ms, language, source_text, translated_text, created_at
            from subtitles
           where ${PROJECT_SCOPE}
           order by project_id, sequence`,
  },
  {
    key: 'voices',
    limit: 'voices',
    sql: `select id, name, language_code, kind, license, watermark, is_active, created_at
            from voices
           where owner_profile_id = $1
           order by created_at desc`,
  },
  {
    key: 'voice_consents',
    limit: 'consents',
    sql: `select c.id, c.voice_id, c.subject_name, c.scope, c.recorded_at, c.expires_at, c.revoked_at, c.created_at
            from voice_consents c
           where c.granted_by_profile_id = $1
              or c.voice_id in (select id from voices where owner_profile_id = $1)
           order by c.created_at desc`,
  },
  {
    key: 'subscriptions',
    limit: 'invoices',
    sql: `select id, workspace_id, plan_id, status, provider, current_period_end, cancel_at_period_end, created_at, updated_at
            from subscriptions
           where ${WORKSPACE_SCOPE}
           order by created_at desc`,
  },
  {
    key: 'invoices',
    limit: 'invoices',
    sql: `select id, workspace_id, provider, status, amount_due_cents, amount_paid_cents, amount_refunded_cents,
                 currency, period_start, period_end, hosted_invoice_url, paid_at, created_at
            from invoices
           where ${WORKSPACE_SCOPE}
           order by created_at desc`,
  },
  {
    key: 'credit_ledger',
    limit: 'ledger',
    sql: `select id, workspace_id, delta_minutes, reason, reference_type, reference_id, note, created_at
            from credit_ledger
           where ${WORKSPACE_SCOPE}
           order by created_at desc`,
  },
  {
    key: 'usage_events',
    limit: 'usage',
    sql: `select id, workspace_id, project_id, kind, quantity, provider, cost_usd, created_at
            from usage_events
           where ${WORKSPACE_SCOPE}
           order by created_at desc`,
  },
  {
    key: 'audit_trail',
    limit: 'audit',
    sql: `select id, workspace_id, action, target_type, target_id, outcome, metadata, created_at
            from audit_logs
           where actor_id = $1
           order by created_at desc`,
  },
];

/**
 * @param {(sql: string, params?: unknown[]) => Promise<any[]>} run
 */
export function createAccountExport(run) {
  return {
    /**
     * Collect the caller's account into one document.
     *
     * @param {string} actor verified profile id (the kernel has already validated the token)
     * @param {{now?: Date, limits?: Partial<typeof DEFAULT_LIMITS>}} [options]
     * @returns {Promise<AccountExportDocument | null>}
     */
    async collect(actor, options = {}) {
      const now = options.now ?? new Date();
      const limits = { ...DEFAULT_LIMITS, ...(options.limits ?? {}) };

      const profiles = await run(
        `select id, email, display_name, avatar_url, locale, status, deletion_requested_at, created_at, updated_at
           from profiles where id = $1`,
        [actor],
      );
      const account = profiles[0];
      if (!account) return null;

      const memberships = await run(
        `select w.id as workspace_id, w.name, w.slug, w.owner_id, w.created_at as workspace_created_at,
                w.deleted_at as workspace_deleted_at, m.role, m.created_at as joined_at
           from workspace_members m
           join workspaces w on w.id = m.workspace_id
          where m.profile_id = $1
          order by m.created_at`,
        [actor],
      );

      /** @type {Record<string, ExportRow[]>} */
      const collections = {};
      const rowCounts = { account: 1, workspaces: memberships.length };
      const truncated = [];

      for (const collection of COLLECTIONS) {
        const cap = limits[collection.limit];
        // Fetch one extra row: the extra row is how truncation is detected without a second count query.
        const rows = await run(`${collection.sql} limit ${Number(cap) + 1}`, [actor]);
        const kept = rows.slice(0, cap);
        collections[collection.key] = kept;
        rowCounts[collection.key] = kept.length;
        if (rows.length > cap) truncated.push({ collection: collection.key, returned: kept.length, cap });
      }

      return {
        format: EXPORT_FORMAT,
        generated_at: now.toISOString(),
        account,
        workspaces: memberships,
        ...collections,
        manifest: {
          row_counts: rowCounts,
          limits,
          truncated,
          omitted: OMISSIONS,
          // A person should know what "the export" was assembled from, not only what it contains.
          source: 'postgres, scoped by workspace membership',
          note:
            'This document is everything the account holds that is yours to read, plus a statement of what was left out and why. Media bytes are not inlined.',
        },
      };
    },
  };
}
