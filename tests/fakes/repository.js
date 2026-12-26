/**
 * TEST-ONLY in-memory repository implementing the same interface as
 * server/repository.js (createSupabaseRepository). Ownership semantics must match exactly, otherwise
 * a passing test would prove nothing about production.
 */

const OWNER_A = 'a@example.com';
const OWNER_B = 'b@example.com';

export function createFakeRepository() {
  const state = {
    languages: [{ id: 1, code: 'hi', name: 'Hindi' }],
    voices: [{ id: 7, name: 'Aravind', language_code: 'hi' }],
    plans: [{ id: 1, name: 'Starter', price_monthly: 19 }],
    credit_packs: [{ id: 1, name: 'Pack 60', minutes: 60 }],
    testimonials: [{ id: 1, name: 'Great' }],
    projects: [
      {
        id: 1,
        user_email: OWNER_A,
        title: "A's video",
        status: 'queued',
        progress: 0,
        stage: 'Queued',
        target_language: 'hi',
        source_language: 'en',
        duration_seconds: 30,
        credits_used: 0,
      },
      {
        id: 2,
        user_email: OWNER_B,
        title: "B's video",
        status: 'queued',
        progress: 0,
        stage: 'Queued',
        target_language: 'hi',
        source_language: 'en',
        duration_seconds: 30,
        credits_used: 0,
      },
    ],
    subtitles: [
      { id: 10, project_id: 1, sequence: 1, start_time: 0, end_time: 2, translated_text: 'नमस्ते' },
      { id: 20, project_id: 2, sequence: 1, start_time: 0, end_time: 2, translated_text: 'नमस्ते' },
    ],
    wallets: [{ id: 1, email: OWNER_A, credits_minutes: 25, plan_id: null }],
    purchases: [{ id: 1, user_email: OWNER_A, item_name: 'Pack 60', amount: 29, credits: 60, status: 'completed' }],
    jobs: [],
    queueReady: true,
    failPing: false,
    failEnqueue: false,
    calls: [],
  };

  const record = (name, args) => state.calls.push({ name, args });
  const ownedProject = (id, ownerEmail) =>
    state.projects.find((project) => project.id === Number(id) && project.user_email === ownerEmail);

  return {
    state,
    calls: state.calls,

    listLanguages: () => state.languages,
    listVoices: (filters = {}) =>
      state.voices.filter(
        (voice) =>
          (!filters.language_code || voice.language_code === filters.language_code) &&
          (!filters.search || voice.name.toLowerCase().includes(String(filters.search).toLowerCase())),
      ),
    listPlans: () => state.plans,
    listCreditPacks: () => state.credit_packs,
    listTestimonials: () => state.testimonials,

    listProjects: (ownerEmail, status) => {
      record('listProjects', { ownerEmail, status });
      return state.projects.filter(
        (project) => project.user_email === ownerEmail && (!status || project.status === status),
      );
    },
    getProject: (id, ownerEmail) => {
      record('getProject', { id, ownerEmail });
      return ownedProject(id, ownerEmail) ?? null;
    },
    countActiveProjects: (ownerEmail) => {
      record('countActiveProjects', { ownerEmail });
      return state.projects.filter(
        (project) => project.user_email === ownerEmail && ['queued', 'processing'].includes(project.status),
      ).length;
    },
    createProject: (row) => {
      record('createProject', row);
      const project = { id: state.projects.length + 1, ...row };
      state.projects.push(project);
      return project;
    },
    updateProject: (id, ownerEmail, patch) => {
      record('updateProject', { id, ownerEmail, patch });
      const project = ownedProject(id, ownerEmail);
      if (!project) return null;
      Object.assign(project, patch);
      return project;
    },
    deleteProject: (id, ownerEmail) => {
      record('deleteProject', { id, ownerEmail });
      const project = ownedProject(id, ownerEmail);
      if (!project) return false;
      state.projects = state.projects.filter((candidate) => candidate.id !== project.id);
      state.subtitles = state.subtitles.filter((subtitle) => subtitle.project_id !== project.id);
      return true;
    },

    listProjectSubtitles: (projectId, ownerEmail) => {
      record('listProjectSubtitles', { projectId, ownerEmail });
      if (!ownedProject(projectId, ownerEmail)) return null;
      return state.subtitles.filter((subtitle) => subtitle.project_id === Number(projectId));
    },
    updateSubtitle: (id, ownerEmail, patch) => {
      record('updateSubtitle', { id, ownerEmail, patch });
      const subtitle = state.subtitles.find((candidate) => candidate.id === Number(id));
      if (!subtitle || !ownedProject(subtitle.project_id, ownerEmail)) return null;
      Object.assign(subtitle, patch);
      return subtitle;
    },
    deleteSubtitle: (id, ownerEmail) => {
      record('deleteSubtitle', { id, ownerEmail });
      const subtitle = state.subtitles.find((candidate) => candidate.id === Number(id));
      if (!subtitle || !ownedProject(subtitle.project_id, ownerEmail)) return false;
      state.subtitles = state.subtitles.filter((candidate) => candidate.id !== subtitle.id);
      return true;
    },

    getWallet: (ownerEmail) => {
      record('getWallet', { ownerEmail });
      return state.wallets.find((wallet) => wallet.email === ownerEmail) ?? null;
    },
    listPurchases: (ownerEmail) => {
      record('listPurchases', { ownerEmail });
      return state.purchases.filter((purchase) => purchase.user_email === ownerEmail);
    },

    // ---------------------------------------------------------------- operations + queue
    ping: () => {
      record('ping', {});
      if (state.failPing) throw new Error('database unreachable (fake)');
      return true;
    },
    queueReady: () => {
      record('queueReady', {});
      return state.queueReady !== false;
    },
    enqueueJob: (job) => {
      record('enqueueJob', job);
      if (state.failEnqueue) throw new Error('jobs table missing (fake)');
      const stored = { id: state.jobs.length + 1, status: 'queued', attempts: 0, ...job };
      state.jobs.push(stored);
      return stored;
    },
  };
}

export const TEST_CONFIG = Object.freeze({
  allowedOrigins: ['https://app.example.com'],
  supabaseUrl: 'https://example.supabase.co',
  serviceRoleKey: 'test-service-role',
  anonKey: 'test-anon',
  authConfigured: true,
  databaseConfigured: true,
  billingConfigured: false,
  resendConfigured: false,
  providers: { asr: '', mt: '', tts: '', separation: '' },
  pipelineConfigured: false,
  spendCapUsd: 0,
  maxConcurrentJobsPerUser: 2,
});

export function makeDeps({ repository = createFakeRepository(), config = TEST_CONFIG } = {}) {
  const tokens = {
    'token-owner-a': { id: 'user-a', email: OWNER_A },
    'token-owner-b': { id: 'user-b', email: OWNER_B },
    'token-no-email': { id: 'user-c', email: null },
  };
  const deps = {
    repository,
    verifyToken: async (token) => tokens[token] ?? null,
  };
  return { deps, config, repository };
}

export { OWNER_A, OWNER_B };
