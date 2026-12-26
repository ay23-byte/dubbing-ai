/**
 * Repository boundary.
 *
 * Every ownership predicate lives here, in one reviewable place, instead of being re-derived in
 * each handler (the previous code trusted `?email=` / `body.user_email`, defect D-07/D-09). Handlers
 * call this interface only, so they are testable with an in-memory fake (tests/fakes/repository.js)
 * and the Supabase schema can change in Phase 03 without touching route logic.
 */

export class RepositoryError extends Error {
  constructor(operation, cause) {
    super(`Repository operation failed: ${operation}`);
    this.name = 'RepositoryError';
    this.operation = operation;
    this.cause = cause;
  }
}

function wrap(operation) {
  return (error) => {
    throw new RepositoryError(operation, error);
  };
}

/**
 * @param {{ adminClient: () => any, publicClient: () => any }} clients
 */
export function createSupabaseRepository({ adminClient, publicClient }) {
  const admin = async (operation, fn) => {
    try {
      return await fn(adminClient());
    } catch (error) {
      wrap(operation)(error);
    }
  };

  const publicRead = async (operation, fn) => {
    try {
      return await fn(publicClient());
    } catch (error) {
      wrap(operation)(error);
    }
  };

  const assertOk = (operation, result) => {
    if (result.error) throw new RepositoryError(operation, result.error);
    return result.data;
  };

  return {
    // ---------------------------------------------------------------- operations

    /** Cheapest possible round-trip: used by /api/ready, never by a user-facing route. */
    ping: () =>
      admin('ping', async (db) => {
        const { error } = await db.from('languages').select('id').limit(1);
        if (error) throw new RepositoryError('ping', error);
        return true;
      }),

    /** True when the durable job queue exists; the worker owns consumption (see worker/). */
    queueReady: () =>
      admin('queueReady', async (db) => {
        const { error } = await db.from('dubbing_jobs').select('id').limit(1);
        if (error) {
          // 42P01 / PGRST205 = relation not found in the exposed schema.
          if (error.code === '42P01' || error.code === 'PGRST205') return false;
          throw new RepositoryError('queueReady', error);
        }
        return true;
      }),

    enqueueJob: ({ projectId, workspaceId, ownerEmail, createdBy, correlationId, payload = {} }) =>
      admin('enqueueJob', async (db) =>
        assertOk(
          'enqueueJob',
          await db
            .from('dubbing_jobs')
            .insert({
              workspace_id: workspaceId,
              project_id: projectId,
              created_by: createdBy ?? null,
              correlation_id: correlationId,
              payload,
              kind: 'dub',
              status: 'queued',
              attempts: 0,
            })
            .select()
            .single(),
        ),
      ),

    // ---------------------------------------------------------------- public catalogue
    listLanguages: () =>
      publicRead('listLanguages', async (db) =>
        assertOk('listLanguages', await db.from('languages').select('*').order('id')),
      ),

    listVoices: (filters = {}) =>
      publicRead('listVoices', async (db) => {
        let query = db.from('voices').select('*').order('uses_count', { ascending: false });
        if (filters.language_code) query = query.eq('language_code', filters.language_code);
        if (filters.gender) query = query.eq('gender', filters.gender);
        if (filters.category) query = query.eq('category', filters.category);
        if (filters.search) query = query.ilike('name', `%${filters.search}%`);
        return assertOk('listVoices', await query);
      }),

    listPlans: () =>
      publicRead('listPlans', async (db) =>
        assertOk('listPlans', await db.from('plans').select('*').order('id', { ascending: true })),
      ),

    listCreditPacks: () =>
      publicRead('listCreditPacks', async (db) =>
        assertOk('listCreditPacks', await db.from('credit_packs').select('*').order('id', { ascending: true })),
      ),

    listTestimonials: () =>
      publicRead('listTestimonials', async (db) =>
        assertOk('listTestimonials', await db.from('testimonials').select('*').order('id', { ascending: true })),
      ),

    // ---------------------------------------------------------------- projects (owned)
    listProjects: (ownerEmail, status) =>
      admin('listProjects', async (db) => {
        let query = db.from('projects').select('*').eq('user_email', ownerEmail).order('created_at', { ascending: false });
        if (status) query = query.eq('status', status);
        return assertOk('listProjects', await query);
      }),

    getProject: (id, ownerEmail) =>
      admin('getProject', async (db) =>
        assertOk(
          'getProject',
          await db.from('projects').select('*').eq('id', id).eq('user_email', ownerEmail).maybeSingle(),
        ),
      ),

    countActiveProjects: (ownerEmail) =>
      admin('countActiveProjects', async (db) => {
        const data = assertOk(
          'countActiveProjects',
          await db
            .from('projects')
            .select('id')
            .eq('user_email', ownerEmail)
            .in('status', ['queued', 'processing']),
        );
        return Array.isArray(data) ? data.length : 0;
      }),

    createProject: (row) =>
      admin('createProject', async (db) => assertOk('createProject', await db.from('projects').insert(row).select().single())),

    updateProject: (id, ownerEmail, patch) =>
      admin('updateProject', async (db) =>
        assertOk(
          'updateProject',
          await db.from('projects').update(patch).eq('id', id).eq('user_email', ownerEmail).select().maybeSingle(),
        ),
      ),

    deleteProject: (id, ownerEmail) =>
      admin('deleteProject', async (db) => {
        const project = assertOk(
          'deleteProject:lookup',
          await db.from('projects').select('id').eq('id', id).eq('user_email', ownerEmail).maybeSingle(),
        );
        if (!project) return false;
        // Subtitles are removed first: no FK cascade exists in the legacy schema.
        assertOk('deleteProject:subtitles', await db.from('subtitles').delete().eq('project_id', id));
        // The ownership filter is repeated on the DELETE itself: if the row changed hands between
        // the lookup and the delete, this must not delete someone else's project.
        assertOk('deleteProject', await db.from('projects').delete().eq('id', id).eq('user_email', ownerEmail));
        return true;
      }),

    // ---------------------------------------------------------------- subtitles (owned via project)
    listProjectSubtitles: (projectId, ownerEmail) =>
      admin('listProjectSubtitles', async (db) => {
        const project = assertOk(
          'listProjectSubtitles:lookup',
          await db.from('projects').select('id').eq('id', projectId).eq('user_email', ownerEmail).maybeSingle(),
        );
        if (!project) return null;
        return assertOk(
          'listProjectSubtitles',
          await db.from('subtitles').select('*').eq('project_id', projectId).order('sequence', { ascending: true }),
        );
      }),

    updateSubtitle: (id, ownerEmail, patch) =>
      admin('updateSubtitle', async (db) => {
        const subtitle = assertOk(
          'updateSubtitle:lookup',
          await db.from('subtitles').select('id, project_id').eq('id', id).maybeSingle(),
        );
        if (!subtitle) return null;
        const project = assertOk(
          'updateSubtitle:project',
          await db.from('projects').select('id').eq('id', subtitle.project_id).eq('user_email', ownerEmail).maybeSingle(),
        );
        if (!project) return null;
        return assertOk(
          'updateSubtitle',
          await db.from('subtitles').update(patch).eq('id', id).select().maybeSingle(),
        );
      }),

    deleteSubtitle: (id, ownerEmail) =>
      admin('deleteSubtitle', async (db) => {
        const subtitle = assertOk(
          'deleteSubtitle:lookup',
          await db.from('subtitles').select('id, project_id').eq('id', id).maybeSingle(),
        );
        if (!subtitle) return false;
        const project = assertOk(
          'deleteSubtitle:project',
          await db.from('projects').select('id').eq('id', subtitle.project_id).eq('user_email', ownerEmail).maybeSingle(),
        );
        if (!project) return false;
        assertOk('deleteSubtitle', await db.from('subtitles').delete().eq('id', id));
        return true;
      }),

    // ---------------------------------------------------------------- wallet (read-only to clients)
    getWallet: (ownerEmail) =>
      admin('getWallet', async (db) =>
        assertOk('getWallet', await db.from('wallets').select('*').eq('email', ownerEmail).limit(1).maybeSingle()),
      ),

    listPurchases: (ownerEmail) =>
      admin('listPurchases', async (db) =>
        assertOk(
          'listPurchases',
          await db.from('purchases').select('*').eq('user_email', ownerEmail).order('created_at', { ascending: false }).limit(50),
        ),
      ),
  };
}
