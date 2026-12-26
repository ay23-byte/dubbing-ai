import { describe, expect, it } from 'vitest';
import { createSupabaseRepository, RepositoryError } from '../server/repository.js';

/* eslint-disable @typescript-eslint/no-explicit-any */

/**
 * The route tests exercise an in-memory repository, so they prove the *contract* but not the real
 * SQL predicates. This suite inspects the queries the Supabase implementation actually builds, so a
 * missing `user_email` filter (i.e. a new IDOR) fails the build instead of reaching production.
 */

function createRecordingClient(respond: (state: any) => any = () => ({ data: null, error: null })) {
  const calls: any[] = [];

  const builder = (table: string) => {
    const state: any = { table, ops: [] as any[] };
    calls.push(state);

    const api: any = {
      select(columns: string) {
        state.ops.push({ op: 'select', columns });
        return api;
      },
      insert(row: any) {
        state.ops.push({ op: 'insert', row });
        return api;
      },
      update(patch: any) {
        state.ops.push({ op: 'update', patch });
        return api;
      },
      delete() {
        state.ops.push({ op: 'delete' });
        return api;
      },
      eq(column: string, value: any) {
        state.ops.push({ op: 'eq', column, value });
        return api;
      },
      in(column: string, values: any[]) {
        state.ops.push({ op: 'in', column, values });
        return api;
      },
      ilike(column: string, value: string) {
        state.ops.push({ op: 'ilike', column, value });
        return api;
      },
      order() {
        return api;
      },
      limit() {
        return api;
      },
      maybeSingle() {
        state.ops.push({ op: 'maybeSingle' });
        return Promise.resolve(respond(state));
      },
      single() {
        state.ops.push({ op: 'single' });
        return Promise.resolve(respond(state));
      },
      then(resolve: any, reject: any) {
        return Promise.resolve(respond(state)).then(resolve, reject);
      },
    };
    return api;
  };

  return { client: { from: (table: string) => builder(table) }, calls };
}

const opsFor = (calls: any[], table: string) => calls.filter((call) => call.table === table);
const hasEq = (state: any, column: string, value: any) =>
  state.ops.some((op: any) => op.op === 'eq' && op.column === column && op.value === value);

const OWNER = 'owner@example.com';
const FOREIGN = 'attacker@example.com';

function repositoryWith(respond?: (state: any) => any) {
  const { client, calls } = createRecordingClient(respond);
  const repo = createSupabaseRepository({ adminClient: () => client, publicClient: () => client });
  return { repo, calls };
}

describe('repository ownership predicates', () => {
  it('scopes project reads by owner', async () => {
    const { repo, calls } = repositoryWith(() => ({ data: { id: 5 }, error: null }));
    await repo.getProject(5, OWNER);
    const [state] = opsFor(calls, 'projects');
    expect(hasEq(state, 'id', 5)).toBe(true);
    expect(hasEq(state, 'user_email', OWNER)).toBe(true);
  });

  it('scopes project lists by owner', async () => {
    const { repo, calls } = repositoryWith(() => ({ data: [], error: null }));
    await repo.listProjects(OWNER);
    const [state] = opsFor(calls, 'projects');
    expect(hasEq(state, 'user_email', OWNER)).toBe(true);
  });

  it('scopes project updates by owner as well as id', async () => {
    const { repo, calls } = repositoryWith(() => ({ data: { id: 5 }, error: null }));
    await repo.updateProject(5, OWNER, { title: 'renamed' });
    const [state] = opsFor(calls, 'projects');
    expect(hasEq(state, 'id', 5)).toBe(true);
    expect(hasEq(state, 'user_email', OWNER)).toBe(true);
  });

  it('verifies ownership before deleting a project and scopes both deletes', async () => {
    const { repo, calls } = repositoryWith((state) =>
      state.table === 'projects' && state.ops.some((op: any) => op.op === 'select')
        ? { data: { id: 5 }, error: null }
        : { data: null, error: null },
    );
    await repo.deleteProject(5, OWNER);

    const projectStates = opsFor(calls, 'projects');
    const lookup = projectStates.find((state) => state.ops.some((op: any) => op.op === 'select'));
    expect(hasEq(lookup, 'user_email', OWNER)).toBe(true);

    const removal = projectStates.find((state) => state.ops.some((op: any) => op.op === 'delete'));
    expect(hasEq(removal, 'id', 5)).toBe(true);
    expect(hasEq(removal, 'user_email', OWNER)).toBe(true);

    const subtitleDelete = opsFor(calls, 'subtitles').find((state) => state.ops.some((op: any) => op.op === 'delete'));
    expect(hasEq(subtitleDelete, 'project_id', 5)).toBe(true);
  });

  it('refuses to delete a project the caller does not own', async () => {
    const { repo, calls } = repositoryWith(() => ({ data: null, error: null }));
    const deleted = await repo.deleteProject(5, FOREIGN);
    expect(deleted).toBe(false);
    expect(opsFor(calls, 'projects').some((state) => state.ops.some((op: any) => op.op === 'delete'))).toBe(false);
  });

  it('proves ownership before returning subtitles', async () => {
    const { repo, calls } = repositoryWith((state) =>
      state.table === 'projects' ? { data: { id: 5 }, error: null } : { data: [], error: null },
    );
    await repo.listProjectSubtitles(5, OWNER);
    const [projectLookup] = opsFor(calls, 'projects');
    expect(hasEq(projectLookup, 'user_email', OWNER)).toBe(true);
    const [subtitleQuery] = opsFor(calls, 'subtitles');
    expect(hasEq(subtitleQuery, 'project_id', 5)).toBe(true);
  });

  it('returns null instead of data when the project belongs to someone else', async () => {
    const { repo } = repositoryWith(() => ({ data: null, error: null }));
    const result = await repo.listProjectSubtitles(5, FOREIGN);
    expect(result).toBeNull();
  });

  it('scopes wallet and purchase reads by the caller', async () => {
    const { repo, calls } = repositoryWith(() => ({ data: null, error: null }));
    await repo.getWallet(OWNER);
    await repo.listPurchases(OWNER);
    expect(hasEq(opsFor(calls, 'wallets')[0], 'email', OWNER)).toBe(true);
    expect(hasEq(opsFor(calls, 'purchases')[0], 'user_email', OWNER)).toBe(true);
  });

  it('counts only the caller active jobs', async () => {
    const { repo, calls } = repositoryWith(() => ({ data: [], error: null }));
    await repo.countActiveProjects(OWNER);
    const [state] = opsFor(calls, 'projects');
    expect(hasEq(state, 'user_email', OWNER)).toBe(true);
    expect(state.ops.some((op: any) => op.op === 'in' && op.column === 'status')).toBe(true);
  });

  it('reads the public catalogue through the public client only', async () => {
    const adminCalls: string[] = [];
    const publicCalls: string[] = [];
    const admin = { from: (table: string) => (adminCalls.push(table), createRecordingClient().client.from(table)) };
    const publicClient = {
      from: (table: string) => (publicCalls.push(table), createRecordingClient().client.from(table)),
    };
    const repo = createSupabaseRepository({ adminClient: () => admin, publicClient: () => publicClient });

    await repo.listLanguages().catch(() => undefined);
    expect(publicCalls).toContain('languages');
    expect(adminCalls).toHaveLength(0);
  });

  it('wraps driver failures in a RepositoryError so the kernel can answer 502', async () => {
    const { repo } = repositoryWith(() => ({ data: null, error: { message: 'connection refused' } }));
    await expect(repo.getProject(1, OWNER)).rejects.toBeInstanceOf(RepositoryError);
  });
});
