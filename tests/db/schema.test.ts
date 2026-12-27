import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import {
  addMember,
  asServer,
  createTestDatabase,
  seedUser,
  seedWorkspace,
  type SeededUser,
  type TestDatabase,
} from '../support/database';

/**
 * Fresh installation and database-level invariants.
 *
 * Every assertion runs real SQL against the shipped migrations. If a migration stops applying from an
 * empty database, or a constraint stops holding, this file fails — which is the acceptance criterion
 * "fresh database installation succeeds via migrations".
 */

let db: TestDatabase;
let alice: SeededUser;
let bob: SeededUser;

beforeAll(async () => {
  db = await createTestDatabase();
  alice = await seedUser(db, 'alice@example.com', 'Alice');
  bob = await seedUser(db, 'bob@example.com', 'Bob');
});

afterAll(async () => {
  await db.close();
});

describe('fresh installation', () => {
  it('creates all 34 entities the specification names', async () => {
    const expected = [
      'profiles',
      'workspaces',
      'workspace_members',
      'workspace_invites',
      'projects',
      'media_assets',
      'dubbing_jobs',
      'job_attempts',
      'transcript_segments',
      'translation_segments',
      'speakers',
      'voices',
      'voice_consents',
      'audio_segments',
      'subtitles',
      'exports',
      'subscriptions',
      'credit_ledger',
      'usage_events',
      'processed_webhooks',
      'audit_logs',
      'transcription_runs',
      'transcript_edits',
      'upload_sessions',
      'translation_runs',
      'translation_edits',
      'glossaries',
      'voice_runs',
      'pronunciation_entries',
      'synthesis_cache_entries',
      'job_stages',
      'worker_registry',
      'dead_letters',
      'schema_migrations',
    ];
    const { rows } = await db.query<{ table_name: string }>(
      `select table_name from information_schema.tables where table_schema = 'public'`,
    );
    const present = new Set(rows.map((row) => row.table_name));
    expect(expected.filter((table) => !present.has(table))).toEqual([]);
  });

  it('enables row-level security on every tenant-bearing table', async () => {
    const tenantTables = [
      'profiles',
      'workspaces',
      'workspace_members',
      'workspace_invites',
      'projects',
      'media_assets',
      'dubbing_jobs',
      'job_attempts',
      'transcript_segments',
      'translation_segments',
      'speakers',
      'voices',
      'voice_consents',
      'audio_segments',
      'subtitles',
      'exports',
      'subscriptions',
      'credit_ledger',
      'usage_events',
      'processed_webhooks',
      'audit_logs',
      'transcription_runs',
      'transcript_edits',
      'upload_sessions',
    ];
    const { rows } = await db.query<{ relname: string }>(
      `select c.relname
         from pg_class c join pg_namespace n on n.oid = c.relnamespace
        where n.nspname = 'public' and c.relkind = 'r' and c.relrowsecurity`,
    );
    const protectedTables = new Set(rows.map((row) => row.relname));
    expect(tenantTables.filter((table) => !protectedTables.has(table))).toEqual([]);
  });

  it('installs the policy set and keeps both storage buckets private', async () => {
    const { rows } = await db.query<{ core_tables: number; rls_policies: number; private_buckets: number }>(
      'select * from schema_health',
    );
    // 34 core tenancy/media tables + 7 commerce tables (0013).
    expect(Number(rows[0].core_tables)).toBe(41);
    expect(Number(rows[0].rls_policies)).toBeGreaterThanOrEqual(40);
    expect(Number(rows[0].private_buckets)).toBe(2);

    const buckets = await db.query<{ id: string; public: boolean }>('select id, public from storage.buckets order by id');
    expect(buckets.rows).toEqual([
      { id: 'artefacts', public: false },
      { id: 'media', public: false },
    ]);
  });

  it('creates a profile automatically when a user registers', async () => {
    const { rows } = await db.query<{ email: string; display_name: string; status: string }>(
      'select email, display_name, status from profiles where id = $1',
      [alice.id],
    );
    expect(rows[0]).toEqual({ email: 'alice@example.com', display_name: 'Alice', status: 'active' });
  });
});

describe('constraints that encode product rules', () => {
  it('keeps exactly one owner per workspace and refuses to delete that membership', async () => {
    const workspace = await seedWorkspace(db, alice.id, 'Ownership rules');
    await expect(
      db.query('insert into workspace_members (workspace_id, profile_id, role) values ($1, $2, $3::workspace_role)', [
        workspace.id,
        bob.id,
        'owner',
      ]),
    ).rejects.toThrow(/workspace_members_single_owner|duplicate key/);

    await expect(
      db.query('delete from workspace_members where workspace_id = $1 and role = $2::workspace_role', [workspace.id, 'owner']),
    ).rejects.toThrow(/cannot be removed/);
  });

  it('rejects a workspace slug that is not url-safe', async () => {
    await expect(
      db.query('insert into workspaces (name, slug, owner_id) values ($1, $2, $3)', ['Bad', 'Not A Slug', alice.id]),
    ).rejects.toThrow();
  });

  it('stores only hashed invite tokens and enforces one pending invite per address', async () => {
    const workspace = await seedWorkspace(db, alice.id, 'Invites');
    const hash = 'a'.repeat(64);
    await db.query(
      `insert into workspace_invites (workspace_id, email, role, token_hash, expires_at, created_by)
       values ($1, $2, 'viewer', $3, now() + interval '1 day', $4)`,
      [workspace.id, 'carol@example.com', hash, alice.id],
    );
    await expect(
      db.query(
        `insert into workspace_invites (workspace_id, email, role, token_hash, expires_at, created_by)
         values ($1, $2, 'viewer', $3, now() + interval '1 day', $4)`,
        [workspace.id, 'carol@example.com', 'b'.repeat(64), alice.id],
      ),
    ).rejects.toThrow(/workspace_invites_pending_key|duplicate key/);

    // Ownership can never be granted through an invitation.
    await expect(
      db.query(
        `insert into workspace_invites (workspace_id, email, role, token_hash, expires_at, created_by)
         values ($1, $2, 'owner', $3, now() + interval '1 day', $4)`,
        [workspace.id, 'dave@example.com', 'c'.repeat(64), alice.id],
      ),
    ).rejects.toThrow();
  });

  it('namespaces media and export object keys by workspace', async () => {
    const workspace = await seedWorkspace(db, alice.id, 'Storage keys');
    await expect(
      db.query(
        `insert into media_assets (workspace_id, kind, object_key) values ($1, 'source', $2)`,
        [workspace.id, 'not-a-workspace/1/source/x.wav'],
      ),
    ).rejects.toThrow(/media_assets_key_namespaced/);

    const project = await db.query<{ id: string }>(
      `insert into projects (workspace_id, title, target_language) values ($1, 'Demo', 'hi') returning id`,
      [workspace.id],
    );
    await expect(
      db.query(
        `insert into exports (workspace_id, project_id, kind, object_key) values ($1, $2, 'video', $3)`,
        [workspace.id, project.rows[0].id, `${bob.id}/1/video/out.mp4`],
      ),
    ).rejects.toThrow(/exports_key_namespaced/);
  });

  it('keeps segment timing monotonic and refuses empty text', async () => {
    const workspace = await seedWorkspace(db, alice.id, 'Timing');
    const project = await db.query<{ id: string }>(
      `insert into projects (workspace_id, title, target_language) values ($1, 'Timing', 'hi') returning id`,
      [workspace.id],
    );
    await expect(
      db.query(
        `insert into transcript_segments (project_id, sequence, start_ms, end_ms, text)
         values ($1, 0, 2000, 1000, 'backwards')`,
        [project.rows[0].id],
      ),
    ).rejects.toThrow(/transcript_segments_timing/);
  });

  it('treats the credit ledger and the audit log as append-only', async () => {
    const workspace = await seedWorkspace(db, alice.id, 'Ledger');
    const ledger = await db.query<{ id: string; delta_minutes: string }>(
      `select id, delta_minutes from credit_ledger where workspace_id = $1`,
      [workspace.id],
    );
    // Workspace creation writes exactly one explicit grant.
    expect(Number(ledger.rows[0].delta_minutes)).toBe(15);

    await expect(db.query('update credit_ledger set delta_minutes = 1000 where id = $1', [ledger.rows[0].id])).rejects.toThrow(
      /append-only/,
    );
    await expect(db.query('delete from credit_ledger where id = $1', [ledger.rows[0].id])).rejects.toThrow(/append-only/);

    const balance = await db.query<{ balance: string }>('select app.workspace_credit_balance($1) as balance', [workspace.id]);
    expect(Number(balance.rows[0].balance)).toBe(15);

    await expect(db.query('update audit_logs set action = $1', ['tampered'])).rejects.toThrow(/append-only/);
  });

  it('counts rate-limit windows atomically and refuses past the limit', async () => {
    const bucket = `test:${Math.random().toString(36).slice(2)}`;
    const results = [];
    for (let i = 0; i < 4; i += 1) {
      const { rows } = await db.query<{ allowed: boolean; remaining: number }>(
        'select * from app.consume_rate_limit($1, 60, 3)',
        [bucket],
      );
      results.push(rows[0].allowed);
    }
    expect(results).toEqual([true, true, true, false]);

    await expect(db.query('select * from app.consume_rate_limit($1, 0, 3)', [bucket])).rejects.toThrow(/invalid rate limit/);
  });

  it('refuses to assign ownership through a role change', async () => {
    const workspace = await seedWorkspace(db, alice.id, 'Role change');
    await expect(db.query('select app.change_member_role($1, $2, $3, $4::workspace_role, $5)', [alice.id, workspace.id, bob.id, 'owner', 'req'])).rejects.toThrow(
      /ownership must be transferred/,
    );
  });

  it('rolls back the whole invite acceptance when the token is wrong', async () => {
    const workspace = await seedWorkspace(db, alice.id, 'Atomic accept');
    const before = await db.query<{ count: string }>(
      'select count(*)::text as count from workspace_members where workspace_id = $1',
      [workspace.id],
    );
    await expect(
      db.query('select app.accept_invite($1, $2, $3)', [bob.id, 'd'.repeat(64), 'req']),
    ).rejects.toThrow(/invite not found/);
    const after = await db.query<{ count: string }>(
      'select count(*)::text as count from workspace_members where workspace_id = $1',
      [workspace.id],
    );
    expect(after.rows[0].count).toBe(before.rows[0].count);
  });

  it('accepts an invitation only for the invited address', async () => {
    const workspace = await seedWorkspace(db, alice.id, 'Invite matching');
    const tokenHash = 'e'.repeat(64);
    await db.query(
      `insert into workspace_invites (workspace_id, email, role, token_hash, expires_at, created_by)
       values ($1, $2, 'editor', $3, now() + interval '1 hour', $4)`,
      [workspace.id, 'carol@example.com', tokenHash, alice.id],
    );

    await expect(db.query('select app.accept_invite($1, $2, $3)', [bob.id, tokenHash, 'req'])).rejects.toThrow(
      /different address/,
    );

    const carol = await seedUser(db, 'carol@example.com', 'Carol');
    const accepted = await db.query<{ workspace_id: string }>('select app.accept_invite($1, $2, $3) as workspace_id', [
      carol.id,
      tokenHash,
      'req',
    ]);
    expect(accepted.rows[0].workspace_id).toBe(workspace.id);

    const role = await db.query<{ role: string }>(
      'select role from workspace_members where workspace_id = $1 and profile_id = $2',
      [workspace.id, carol.id],
    );
    expect(role.rows[0].role).toBe('editor');

    // Single use: a replay must fail.
    await expect(db.query('select app.accept_invite($1, $2, $3)', [carol.id, tokenHash, 'req'])).rejects.toThrow(
      /already used/,
    );
  });

  it('deletes an account as a workflow: profile marked, workspaces soft-deleted, media flagged', async () => {
    const doomed = await seedUser(db, 'doomed@example.com', 'Doomed');
    const workspace = await seedWorkspace(db, doomed.id, 'Doomed workspace');
    const project = await db.query<{ id: string }>(
      `insert into projects (workspace_id, title, target_language) values ($1, 'Doomed', 'hi') returning id`,
      [workspace.id],
    );
    await db.query(
      `insert into media_assets (workspace_id, project_id, kind, object_key)
       values ($1, $2, 'source', $3)`,
      [workspace.id, project.rows[0].id, `${workspace.id}/1/source/a.wav`],
    );

    const result = await db.query<{ workspaces_deleted: number; memberships_removed: number; media_flagged: number }>(
      'select * from app.request_account_deletion($1, $2)',
      [doomed.id, 'req-delete'],
    );
    expect(Number(result.rows[0].workspaces_deleted)).toBe(1);
    expect(Number(result.rows[0].media_flagged)).toBe(1);

    const profile = await db.query<{ status: string }>('select status from profiles where id = $1', [doomed.id]);
    expect(profile.rows[0].status).toBe('deletion_requested');

    // A requested-deletion account can no longer participate in anything.
    await expect(db.query('select app.create_workspace($1, $2, $3, $4)', [doomed.id, 'Nope', 'nope-ws', 'req'])).rejects.toThrow(
      /not active/,
    );
    await asServer(db);
  });
});

describe('entity coverage: the remaining tables enforce their rules', () => {
  it('refuses usage metering with a negative quantity and unknown kinds', async () => {
    const workspace = await seedWorkspace(db, alice.id, 'Metering');
    await expect(
      db.query(
        `insert into usage_events (workspace_id, kind, quantity) values ($1, 'tts_characters', -5)`,
        [workspace.id],
      ),
    ).rejects.toThrow();
    await expect(
      db.query(`insert into usage_events (workspace_id, kind, quantity) values ($1, 'not_a_kind', 5)`, [workspace.id]),
    ).rejects.toThrow();
  });

  it('keeps payment events idempotent by (provider, event_id)', async () => {
    await db.query(`insert into processed_webhooks (provider, event_id) values ('stripe', 'evt_test_1')`);
    await expect(
      db.query(`insert into processed_webhooks (provider, event_id) values ('stripe', 'evt_test_1')`),
    ).rejects.toThrow(/duplicate key/);
  });

  it('accepts only known subscription states', async () => {
    const workspace = await seedWorkspace(db, alice.id, 'Subscription');
    await expect(
      db.query(`insert into subscriptions (workspace_id, status) values ($1, 'platinum')`, [workspace.id]),
    ).rejects.toThrow();
    const row = await db.query<{ status: string }>(
      `insert into subscriptions (workspace_id, status) values ($1, 'trialing') returning status`,
      [workspace.id],
    );
    expect(row.rows[0].status).toBe('trialing');
    // One subscription per workspace.
    await expect(
      db.query(`insert into subscriptions (workspace_id, status) values ($1, 'active')`, [workspace.id]),
    ).rejects.toThrow(/duplicate key/);
  });

  it('ties a voice consent to a voice and records who granted it', async () => {
    const workspace = await seedWorkspace(db, alice.id, 'Consent');
    const voice = await db.query<{ id: string }>(
      // A cloned voice must carry the disclosure that will accompany its output: the schema refuses a clone
      // nobody could label as synthetic (`voices_clone_disclosure`).
      `insert into voices (name, language_code, kind, owner_profile_id, disclosure)
       values ('Alice clone', 'hi', 'cloned', $1, 'Synthetic voice created with Alice''s consent') returning id`,
      [alice.id],
    );
    const consent = await db.query<{ id: string }>(
      `insert into voice_consents
         (voice_id, granted_by_profile_id, subject_name, scope, artefact_object_key, purposes)
       values ($1, $2, 'Alice', 'cloning', $3, '["dubbing"]'::jsonb) returning id`,
      [voice.rows[0].id, alice.id, `${workspace.id}/0/consent/consent.pdf`],
    );
    await db.query('update voices set consent_id = $1 where id = $2', [consent.rows[0].id, voice.rows[0].id]);

    // A consent that expires before it was recorded is nonsense; so is an unnamed subject.
    await expect(
      db.query(
        `insert into voice_consents (voice_id, granted_by_profile_id, subject_name, artefact_object_key, expires_at)
         values ($1, $2, 'Alice', 'x', now() - interval '1 day')`,
        [voice.rows[0].id, alice.id],
      ),
    ).rejects.toThrow(/voice_consents_expiry/);
    await expect(
      db.query(
        `insert into voice_consents (voice_id, granted_by_profile_id, subject_name, artefact_object_key)
         values ($1, $2, '', 'x')`,
        [voice.rows[0].id, alice.id],
      ),
    ).rejects.toThrow();
  });

  it('keeps one primary speaker per project and enforces the job state machine', async () => {
    const workspace = await seedWorkspace(db, alice.id, 'Speakers');
    const project = await db.query<{ id: string }>(
      `insert into projects (workspace_id, title, target_language) values ($1, 'Speakers', 'hi') returning id`,
      [workspace.id],
    );
    await db.query(`insert into speakers (project_id, label, is_primary) values ($1, 'S1', true)`, [project.rows[0].id]);
    await expect(
      db.query(`insert into speakers (project_id, label, is_primary) values ($1, 'S2', true)`, [project.rows[0].id]),
    ).rejects.toThrow(/speakers_single_primary|duplicate key/);

    await expect(
      db.query(
        `insert into dubbing_jobs (workspace_id, project_id, correlation_id, status, progress)
         values ($1, $2, 'req-1', 'finished', 0)`,
        [workspace.id, project.rows[0].id],
      ),
    ).rejects.toThrow();
    await expect(
      db.query(
        `insert into dubbing_jobs (workspace_id, project_id, correlation_id, progress)
         values ($1, $2, 'req-2', 140)`,
        [workspace.id, project.rows[0].id],
      ),
    ).rejects.toThrow();
  });

  it('appends a job attempt, a job event and a claimable job in one flow', async () => {
    const workspace = await seedWorkspace(db, alice.id, 'Queue');
    const project = await db.query<{ id: string }>(
      `insert into projects (workspace_id, title, target_language) values ($1, 'Queue', 'hi') returning id`,
      [workspace.id],
    );
    const job = await db.query<{ id: string }>(
      `insert into dubbing_jobs (workspace_id, project_id, correlation_id, payload)
       values ($1, $2, 'req-queue', '{"stages":["asr","mt","tts"]}'::jsonb) returning id`,
      [workspace.id, project.rows[0].id],
    );
    await db.query(`insert into job_attempts (job_id, attempt, worker_id) values ($1, 1, 'worker-a')`, [job.rows[0].id]);
    await db.query(`insert into job_events (job_id, correlation_id, stage, message) values ($1, 'req-queue', 'claim', 'claimed')`, [
      job.rows[0].id,
    ]);
    await expect(
      db.query(`insert into job_attempts (job_id, attempt, worker_id) values ($1, 1, 'worker-b')`, [job.rows[0].id]),
    ).rejects.toThrow(/duplicate key/);

    // Finishing a job stamps finished_at and drops the lease, without trusting the caller.
    const finished = await db.query<{ status: string; finished_at: string | null; leased_until: string | null }>(
      `update dubbing_jobs set status = 'succeeded', leased_until = now() + interval '1 hour'
        where id = $1 returning status, finished_at, leased_until`,
      [job.rows[0].id],
    );
    expect(finished.rows[0].status).toBe('succeeded');
    expect(finished.rows[0].finished_at).not.toBeNull();
    expect(finished.rows[0].leased_until).toBeNull();
  });
});

describe('membership bookkeeping', () => {
  it('records the owner membership and the grant in one transaction', async () => {
    const workspace = await seedWorkspace(db, alice.id, 'Atomic creation');
    const members = await db.query<{ role: string }>('select role from workspace_members where workspace_id = $1', [
      workspace.id,
    ]);
    expect(members.rows).toEqual([{ role: 'owner' }]);

    const ledger = await db.query<{ reason: string }>('select reason from credit_ledger where workspace_id = $1', [
      workspace.id,
    ]);
    expect(ledger.rows).toEqual([{ reason: 'signup_grant' }]);
  });

  it('refuses a duplicate membership for the same profile', async () => {
    const workspace = await seedWorkspace(db, alice.id, 'Duplicates');
    await expect(addMember(db, workspace.id, alice.id, 'editor')).rejects.toThrow(/duplicate key|already exists/);
  });
});
