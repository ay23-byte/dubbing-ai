/**
 * Typed API client.
 *
 * Design rules:
 *   - the session token is attached to every authenticated call; nothing else identifies the user;
 *   - server errors are surfaced with their machine-readable code so the UI can explain *why*
 *     something is unavailable (e.g. PIPELINE_NOT_CONFIGURED) instead of failing vaguely;
 *   - there is no client-side way to change job state, credits or purchases — those endpoints were
 *     removed on the server and are therefore absent here too.
 */
import { getAccessToken } from './auth';
import type { ProjectStatus } from './pipeline';

export class ApiError extends Error {
  status: number;
  code: string;
  details?: unknown;
  requestId?: string;

  constructor(status: number, code: string, message: string, details?: unknown, requestId?: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.details = details;
    this.requestId = requestId;
  }

  /** True when the deployment simply lacks the integration needed for this feature. */
  get isNotConfigured(): boolean {
    return this.status === 503 || this.code === 'FEATURE_NOT_CONFIGURED';
  }
}

interface RequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
  body?: unknown;
  auth?: boolean;
}

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { method = 'GET', body, auth = true } = options;
  const headers: Record<string, string> = { Accept: 'application/json' };

  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (auth) {
    const token = await getAccessToken();
    if (token) headers.Authorization = `Bearer ${token}`;
  }

  let response: Response;
  try {
    response = await fetch(path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, 'NETWORK_ERROR', 'Could not reach the server. Check your connection and try again.');
  }

  const raw = await response.text();
  let payload: unknown;
  if (raw) {
    try {
      payload = JSON.parse(raw);
    } catch {
      payload = undefined;
    }
  }

  if (!response.ok) {
    const error = (payload as { error?: { code?: string; message?: string; details?: unknown; requestId?: string } } | undefined)?.error;
    throw new ApiError(
      response.status,
      error?.code ?? 'REQUEST_FAILED',
      error?.message ?? `Request failed (${response.status})`,
      error?.details,
      error?.requestId,
    );
  }

  return payload as T;
}

// --------------------------------------------------------------------------- types

export interface Language {
  id: number;
  code: string;
  name: string;
  native_name: string;
  flag: string;
  speakers: string;
  popular: boolean;
  voice_count: number;
  growth: string;
}

export interface Voice {
  id: number;
  name: string;
  gender: string;
  age_group: string;
  language_code: string;
  accent: string;
  description: string;
  color: string;
  is_verified: boolean;
  rating: number;
  uses_count: number;
  preview_text: string;
  category: string;
  authorized: boolean;
}

export interface Plan {
  id: number;
  name: string;
  price_monthly: number;
  credits_per_month: number;
  description: string;
  features: string[];
  popular: boolean;
  cta: string;
  overage_rate: number;
}

export interface CreditPack {
  id: number;
  name: string;
  minutes: number;
  price: number;
  bonus_minutes: number;
  popular: boolean;
  description: string;
  per_minute: number;
}

export interface Wallet {
  id?: number;
  email: string;
  credits_minutes: number;
  plan_id: number | null;
  updated_at?: string;
  provisioned?: boolean;
  note?: string;
}

export interface Project {
  id: number;
  title: string;
  source_language: string;
  target_language: string;
  status: ProjectStatus | string;
  progress: number;
  stage: string;
  duration_seconds: number;
  credits_used: number;
  video_url: string;
  thumbnail_url: string;
  created_at: string;
  user_email: string;
  voice_id: number | null;
  error_code?: string | null;
  error_message?: string | null;
  dubbed_video_url?: string | null;
  dubbed_audio_url?: string | null;
}

export interface Subtitle {
  id: number;
  project_id: number;
  start_time: number;
  end_time: number;
  source_text: string;
  translated_text: string;
  sequence: number;
}

export interface Purchase {
  id: number;
  user_email: string;
  type: string;
  item_name: string;
  amount: number;
  credits: number;
  status: string;
  created_at: string;
}

export interface Testimonial {
  id: number;
  name: string;
  role: string;
  company: string;
  quote: string;
  avatar_color: string;
  rating: number;
  lang: string;
  metric: string;
}

export interface Capabilities {
  auth: boolean;
  database: boolean;
  billing: boolean;
  pipeline: boolean;
  providers: { asr: string; mt: string; tts: string; separation: string };
  spendCapUsd: number;
  limits: { maxConcurrentJobsPerUser: number };
}

export interface SystemStatus {
  service: string;
  version: string;
  time: string;
  capabilities: Capabilities;
}

// --------------------------------------------------------------------------- transcripts (Phase 03)

export interface TranscriptWord {
  text: string;
  start: number;
  end: number;
  confidence?: number;
}

export interface TranscriptSegment {
  id: number;
  sequence: number;
  start_ms: number;
  end_ms: number;
  text: string;
  language: string;
  confidence: number | null;
  speaker_label: string | null;
  words: TranscriptWord[];
  /** `asr` means the recogniser wrote it; `edited` means a human corrected it afterwards. */
  source: 'asr' | 'edited';
  asr_provider: string | null;
  asr_model: string | null;
  edit_count: number;
  edited_at: string | null;
}

export interface TranscriptionRun {
  id: number;
  status: 'queued' | 'running' | 'succeeded' | 'empty' | 'failed';
  provider: string | null;
  model: string | null;
  language: string | null;
  language_probability: number | null;
  chunks: number;
  segment_count: number;
  word_count: number;
  realtime_factor: number | null;
  vad_detector: string | null;
  silent_ratio: number | null;
  error_code: string | null;
  error_message: string | null;
  created_at: string;
}

export interface Transcript {
  project_id: number;
  segments: TranscriptSegment[];
  latest_run: TranscriptionRun | null;
  has_edits: boolean;
}

export interface UploadSession {
  id: string;
  project_id: number;
  object_key: string;
  filename: string;
  declared_mime: string;
  declared_bytes: number;
  received_bytes: number;
  status: 'open' | 'completed' | 'aborted' | 'failed';
  expires_at: string;
  created_at: string;
  upload?: { method: 'PUT'; url: string | null; headers: Record<string, string>; resumable: boolean };
}

export interface TranslationSegment {
  id: number;
  transcript_segment_id: number;
  sequence: number;
  start_ms: number;
  end_ms: number;
  /** The transcript line this was translated from — what the reviewer compares against. */
  source_text: string;
  text: string;
  language: string;
  speaker_label: string | null;
  status: 'machine' | 'flagged' | 'edited' | 'missing' | 'rejected';
  /** Machine-readable reasons a reviewer was asked to look, e.g. `number_missing`, `name_invented`. */
  flags: string[];
  qa: Record<string, unknown>;
  confidence: number | null;
  provider: string | null;
  model: string | null;
  tone: string | null;
  prompt_version: string | null;
  transliteration: string | null;
  pronunciation: string | null;
  edit_count: number;
  edited_at: string | null;
  /** True when the transcript line changed after this translation was produced. */
  stale: boolean;
}


export interface VoiceClip {
  id: number;
  sequence: number | null;
  start_ms: number;
  end_ms: number;
  /** The text this clip is meant to speak. */
  text: string;
  /** What was actually spoken after normalisation, in the script the voice reads. */
  spoken_text: string | null;
  speaker_label: string | null;
  voice_label: string | null;
  provider: string | null;
  model: string | null;
  language: string | null;
  sample_rate: number | null;
  status: 'pending' | 'ok' | 'flagged' | 'failed' | 'skipped';
  /** Machine-readable reasons a reviewer was asked to listen, e.g. `silent`, `asr_noise_floor`. */
  flags: string[];
  qa: Record<string, unknown>;
  peak: number | null;
  rms: number | null;
  clipping_ratio: number | null;
  silence_ratio: number | null;
  wer: number | null;
  consistency: number | null;
  clip_sha256: string | null;
  bytes: number | null;
  cached: boolean;
  attempts: number;
  regenerated: number;
  /** True only when a machine measured this clip and it passed; a flagged clip is inspectable, not approved. */
  verified: boolean;
}

export interface VoiceRun {
  id: number;
  status: 'running' | 'succeeded' | 'flagged' | 'failed';
  language: string;
  spoken_language: string | null;
  tone: string;
  emotion: string;
  rate: number;
  provider: string | null;
  model: string | null;
  voice_ids: string[];
  segment_count: number;
  ok_count: number;
  flagged_count: number;
  failed_count: number;
  chars: number;
  audio_ms: number;
  cache_hits: number;
  requests: number;
  retries: number;
  latency_ms: number | null;
  cost_usd: number | null;
  cost_status: 'known' | 'unknown' | 'free';
  quality: Record<string, unknown>;
  notes: string[];
  /** Segment ids that still fail QA. A run with any of these is `failed`, not "shipped". */
  unresolved: number[];
  error_code: string | null;
  error_message: string | null;
  created_at: string;
}

export interface VoiceTrack {
  project_id: number;
  language: string;
  clips: VoiceClip[];
  latest_run: VoiceRun | null;
  counts: {
    clips: number;
    ok: number;
    flagged: number;
    failed: number;
    cached: number;
    unverified: number;
  };
}

export interface VoiceCapabilities {
  languages: string[];
  tones: string[];
  emotions: string[];
  providers: { id: string; configured: boolean; detail: string; voices: number; licence: string | null }[];
  voices: {
    id: string;
    name: string;
    language: string;
    gender: string;
    licence: string;
    commercial_use: 'allowed' | 'requires_review' | 'not_allowed';
  }[];
  cloning: { status: string; detail: string };
  note: string;
}

export interface TranslationRun {
  id: number;
  status: 'running' | 'succeeded' | 'flagged' | 'failed';
  source_language: string;
  target_language: string;
  tone: string;
  provider: string | null;
  model: string | null;
  prompt_version: string | null;
  segment_count: number;
  translated_count: number;
  flagged_count: number;
  error_count: number;
  cost_usd: number | null;
  cost_status: 'known' | 'unknown' | 'free';
  latency_ms: number | null;
  error_code: string | null;
  error_message: string | null;
  quality: Record<string, unknown>;
  created_at: string;
}

export interface TranslationCounts {
  segments: number;
  machine: number;
  flagged: number;
  edited: number;
  missing: number;
  stale: number;
}

export interface Translation {
  project_id: number;
  language: string;
  segments: TranslationSegment[];
  latest_run: TranslationRun | null;
  counts: TranslationCounts;
}

export interface TranslationEdit {
  id: number;
  translation_segment_id: number;
  previous_text: string;
  text: string;
  actor: string | null;
  created_at: string;
}

export interface QueuedJob {
  job: { id: string; status: string; created_at: string };
  message: string;
}

// --------------------------------------------------------------------------- endpoints

export const api = {
  getSystemStatus: () => request<SystemStatus>('/api/system/status', { auth: false }),

  getLanguages: () => request<Language[]>('/api/languages', { auth: false }),
  getVoices: (params: Record<string, string> = {}) => {
    const query = new URLSearchParams(params).toString();
    return request<Voice[]>('/api/voices' + (query ? `?${query}` : ''), { auth: false });
  },
  getPlans: () => request<Plan[]>('/api/plans', { auth: false }),
  getPacks: () => request<CreditPack[]>('/api/credit-packs', { auth: false }),
  getTestimonials: () => request<Testimonial[]>('/api/testimonials', { auth: false }),

  getWallet: () => request<Wallet>('/api/wallet'),
  getPurchases: () => request<Purchase[]>('/api/purchases'),

  getProjects: (status?: string) =>
    request<Project[]>('/api/projects' + (status ? `?status=${encodeURIComponent(status)}` : '')),
  getProject: (id: number | string) => request<Project>(`/api/projects?id=${encodeURIComponent(String(id))}`),
  createProject: (body: {
    title: string;
    target_language: string;
    source_language?: string;
    video_url: string;
    duration_seconds?: number;
    voice_id?: number | null;
    consent_attested: boolean;
  }) => request<Project>('/api/projects', { method: 'POST', body }),
  updateProject: (body: { id: number; title?: string; voice_id?: number | null }) =>
    request<Project>(`/api/projects?id=${body.id}`, { method: 'PUT', body }),
  renameProject: (id: number, title: string) =>
    request<Project>(`/api/projects?id=${id}`, { method: 'PUT', body: { id, title } }),
  setProjectVoice: (id: number, voiceId: number | null) =>
    request<Project>(`/api/projects?id=${id}`, { method: 'PUT', body: { id, voice_id: voiceId } }),
  deleteProject: (id: number) => request<{ ok: boolean }>(`/api/projects?id=${id}`, { method: 'DELETE' }),

  getSubtitles: (projectId: number | string) =>
    request<Subtitle[]>(`/api/subtitles?project_id=${encodeURIComponent(String(projectId))}`),
  updateSubtitle: (body: { id: number; translated_text?: string; start_time?: number; end_time?: number }) =>
    request<Subtitle>('/api/subtitles', { method: 'PUT', body }),
  deleteSubtitle: (id: number) => request<{ ok: boolean }>(`/api/subtitles?id=${id}`, { method: 'DELETE' }),

  getTranscript: (projectId: number | string, includeRuns = true) =>
    request<Transcript>(
      `/api/workspace/transcript?project_id=${encodeURIComponent(String(projectId))}` +
        (includeRuns ? '&include_runs=true' : ''),
    ),
  editTranscriptSegment: (body: { project_id: number; segment_id: number; text: string }) =>
    request<{ segment: TranscriptSegment; changed: boolean }>('/api/workspace/transcript', {
      method: 'PATCH',
      body,
    }),
  regenerateTranscript: (body: { project_id: number; language?: string; diarize?: boolean }) =>
    request<{ job: { id: string; status: string; created_at: string }; message: string }>(
      '/api/workspace/transcript/regenerate',
      { method: 'POST', body },
    ),

  createUpload: (body: { project_id: number; filename: string; mime_type?: string; bytes: number }) =>
    request<UploadSession>('/api/media/uploads', { method: 'POST', body }),
  reportUploadProgress: (body: { session_id: string; received_bytes: number; checksum_sha256?: string }) =>
    request<UploadSession>('/api/media/uploads', { method: 'PUT', body }),
  getUploadSession: (sessionId: string) =>
    request<UploadSession>(`/api/media/uploads?session_id=${encodeURIComponent(sessionId)}`),
  completeUpload: (body: { session_id: string; bytes: number; detected_mime?: string }) =>
    request<{ session: UploadSession; asset: { id: string; project_id: number | null; bytes: number | null }; next: string }>(
      '/api/media/uploads/complete',
      { method: 'POST', body },
    ),

  getTranslations: (projectId: number | string, language: string, includeRuns = true) =>
    request<Translation>(
      `/api/workspace/translations?project_id=${encodeURIComponent(String(projectId))}` +
        `&language=${encodeURIComponent(language)}` +
        (includeRuns ? '&include_runs=true' : ''),
    ),
  editTranslation: (body: { project_id: number; segment_id: number; language: string; text: string }) =>
    request<{ segment: TranslationSegment; changed: boolean }>('/api/workspace/translations', {
      method: 'PATCH',
      body,
    }),
  getTranslationHistory: (projectId: number | string, language: string, segmentId?: number) =>
    request<{ project_id: number; language: string; edits: TranslationEdit[] }>(
      `/api/workspace/translations/history?project_id=${encodeURIComponent(String(projectId))}` +
        `&language=${encodeURIComponent(language)}` +
        (segmentId ? `&segment_id=${segmentId}` : ''),
    ),
  requestTranslation: (body: {
    project_id: number;
    target_languages: string[];
    source_language?: string;
    tone?: string;
    glossary_id?: number;
    back_translate?: boolean;
  }) => request<QueuedJob>('/api/workspace/translations/request', { method: 'POST', body }),
  regenerateTranslation: (body: {
    project_id: number;
    language: string;
    segment_ids?: number[];
    only_flagged?: boolean;
    tone?: string;
    glossary_id?: number;
  }) => request<QueuedJob>('/api/workspace/translations/regenerate', { method: 'POST', body }),

  getVoiceTrack: (projectId: number | string, language: string, includeRuns = true) =>
    request<VoiceTrack>(
      `/api/workspace/voice?project_id=${encodeURIComponent(String(projectId))}` +
        `&language=${encodeURIComponent(language)}` +
        (includeRuns ? '&include_runs=true' : ''),
    ),
  getVoiceCapabilities: () => request<VoiceCapabilities>('/api/workspace/voice/capabilities'),
  requestSynthesis: (body: {
    project_id: number;
    language: string;
    tone?: string;
    emotion?: string;
    rate?: number;
    voices?: Record<string, string>;
    segment_ids?: number[];
    regeneration_rounds?: number;
    pronounce?: boolean;
  }) => request<QueuedJob>('/api/workspace/voice/request', { method: 'POST', body }),
  regenerateVoiceClips: (body: {
    project_id: number;
    language: string;
    segment_ids?: number[];
    only_flagged?: boolean;
    tone?: string;
    emotion?: string;
  }) => request<QueuedJob>('/api/workspace/voice/regenerate', { method: 'POST', body }),
  savePronunciation: (body: {
    project_id: number;
    language: string;
    term: string;
    spoken: string;
    kind?: 'term' | 'phoneme' | 'literal';
    note?: string;
  }) =>
    request<{ entry: { id: number }; message: string }>('/api/workspace/voice/pronunciation', {
      method: 'POST',
      body,
    }),

};

/** Team, audit and settings surface (Phase 09). Shapes mirror `server/contracts-tenancy.js`. */
export interface Member {
  profile_id: string;
  email: string;
  display_name: string | null;
  role: 'owner' | 'admin' | 'editor' | 'viewer';
  created_at: string;
}

export interface Invite {
  id: string;
  email: string;
  role: 'admin' | 'editor' | 'viewer';
  expires_at: string;
  accepted_at: string | null;
  revoked_at: string | null;
  created_at: string;
}

export interface AuditEntry {
  id: number;
  actor_id: string | null;
  action: string;
  target_type: string | null;
  target_id: string | null;
  outcome: 'success' | 'failure' | 'denied';
  metadata: Record<string, unknown>;
  request_id: string | null;
  created_at: string;
}

export interface WorkspaceSummary {
  id: string;
  name: string;
  slug: string;
  role?: string;
}

/**
 * Fetch the account export and hand it to the browser as a file.
 *
 * The filename comes from `Content-Disposition` when the server sets it (it does, dated), so a person who
 * exports twice in a month gets two distinguishable files rather than `data (1).json`.
 */
export const ACCOUNT_EXPORT_PATH = '/api/account/export';

export async function downloadAccountExport(): Promise<{ filename: string; truncated: boolean }> {
  const token = await getAccessToken();
  let response: Response;
  try {
    response = await fetch(ACCOUNT_EXPORT_PATH, {
      headers: { Accept: 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    });
  } catch {
    throw new ApiError(0, 'NETWORK_ERROR', 'Could not reach the server. Check your connection and try again.');
  }

  if (!response.ok) {
    // Error bodies are the usual envelope; a rate limit or a suspended account lands here.
    let code = 'EXPORT_FAILED';
    let message = 'The export could not be produced.';
    try {
      const payload = (await response.json()) as { error?: { code?: string; message?: string } };
      code = payload.error?.code ?? code;
      message = payload.error?.message ?? message;
    } catch {
      // keep the defaults
    }
    throw new ApiError(response.status, code, message);
  }

  const disposition = response.headers.get('content-disposition') ?? '';
  const match = /filename="([^"]+)"/.exec(disposition);
  const filename = match?.[1] ?? `dubverse-account-${new Date().toISOString().slice(0, 10)}.json`;
  const text = await response.text();
  const blob = new Blob([text], { type: 'application/json' });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  URL.revokeObjectURL(url);
  return { filename, truncated: response.headers.get('x-export-truncated') === 'true' };
}

export const workspaceApi = {
  getWorkspaces: () => request<WorkspaceSummary[]>('/api/workspaces'),
  createPrivateProject: (body: { workspace_id: string; title: string; source_language: string; target_language: string; consent_attested: boolean }) =>
    request<Project>('/api/workspace/projects', { method: 'POST', body }),
  startPrivateDub: (projectId: number, sourceAssetId: string) =>
    request<{ id: string; status: string }>('/api/workspace/jobs', { method: 'POST', body: { project_id: projectId, source_asset_id: sourceAssetId } }),

  getMembers: (workspaceId?: string) =>
    request<Member[]>('/api/workspace/members' + (workspaceId ? `?workspace_id=${encodeURIComponent(workspaceId)}` : '')),
  invite: (body: { email: string; role: 'admin' | 'editor' | 'viewer'; workspace_id?: string }) =>
    request<Invite>('/api/workspace/invites', { method: 'POST', body }),
  getInvites: (workspaceId?: string) =>
    request<Invite[]>('/api/workspace/invites' + (workspaceId ? `?workspace_id=${encodeURIComponent(workspaceId)}` : '')),
  revokeInvite: (id: string) =>
    request<{ ok: boolean }>(`/api/workspace/invites?id=${encodeURIComponent(id)}`, { method: 'DELETE' }),
  setMemberRole: (profileId: string, role: 'admin' | 'editor' | 'viewer') =>
    request<Member>('/api/workspace/members', {
      method: 'PUT',
      body: { profile_id: profileId, role },
    }),
  removeMember: (profileId: string) =>
    request<{ ok: boolean }>(`/api/workspace/members?profile_id=${encodeURIComponent(profileId)}`, {
      method: 'DELETE',
    }),
  getAuditLog: (limit = 50, workspaceId?: string) =>
    request<AuditEntry[]>(
      `/api/workspace/audit-logs?limit=${limit}` + (workspaceId ? `&workspace_id=${encodeURIComponent(workspaceId)}` : ''),
    ),
  getAccount: () => request<{ id: string; email: string | null; display_name: string | null }>('/api/account'),
  /**
   * Whole-account data export. This one call cannot go through `request()`: the response is a JSON document
   * delivered as an attachment, and the browser needs the raw body plus the server's filename.
   */
  exportAccountData: () => downloadAccountExport(),
  getExports: (projectId: number | string) =>
    request<ExportRecord[]>(`/api/workspace/exports?project_id=${encodeURIComponent(String(projectId))}`),
  signExport: (exportId: string) => request<{ url: string; expires_at: string; ttl_seconds: number }>(
    '/api/media/signed-url', { method: 'POST', body: { export_id: exportId } },
  ),
};

export interface ExportRecord {
  id: string;
  project_id: number;
  kind: string;
  status: string;
  language: string | null;
  object_key: string;
  bytes: number | null;
  created_at: string;
  expires_at: string;
  verified_at: string | null;
}

/** Billing and entitlement surface (P10). Provider-hosted checkout only — no card fields exist. */
export interface BillingPlan {
  code: string;
  name: string;
  monthly_minutes: number | string;
  max_concurrent_jobs: number;
  max_upload_bytes: number | string;
  gpu_rendering: boolean;
  price_cents: number;
  currency: string;
  features: Record<string, unknown>;
}

export interface BillingPack {
  code: string;
  name: string;
  minutes: number | string;
  price_cents: number;
  currency: string;
}

export interface BillingSubscription {
  plan_code: string | null;
  plan_name: string | null;
  status: string;
  monthly_minutes: number | string | null;
  cancel_at_period_end: boolean;
  current_period_end: string | null;
}

export interface BillingInvoice {
  id: number;
  provider: string;
  provider_invoice_id: string;
  status: string;
  amount_paid_cents: number;
  amount_refunded_cents: number;
  currency: string;
  hosted_invoice_url: string | null;
  paid_at: string | null;
  created_at: string;
}

export interface CheckoutSession {
  id: string;
  url: string;
  provider: string;
  livemode: boolean;
  mode: string;
  amount_cents: number;
  currency: string;
  sandbox: boolean;
}

export interface OpsHealthPayload {
  as_of: string;
  jobs: Record<string, number>;
  queue: { oldest_queued_seconds: number; queued_stuck: number; healthy: boolean };
  failures: { failed_last_24h: number; dead_lettered: number; dead_letters_open: number };
  throughput: { succeeded_last_24h: number; mean_job_seconds: number; worst_job_seconds: number };
  workers: { registered: number; live: number; stale: number; by_pool: Record<string, number>; detail: Array<Record<string, unknown>> };
  spend: { last_24h_usd: number; total_usd: number };
  storage: { bytes: number; objects: number; media_bytes: number; artefacts_bytes: number };
  providers: Record<string, unknown>;
  /** Commercial readiness; absent when the billing catalogue could not be read. */
  billing?: {
    mode: string;
    live_ready: boolean;
    placeholders: Array<{ kind: string; code: string; price_id: string; env: string }>;
    required_variables: string[];
  };
}

export interface OpsUsageRow {
  kind: string;
  provider: string | null;
  events: number;
  cost_usd: number | string;
}

/**
 * Platform-administrator operations endpoints (P12). A non-administrator gets a 403 from the same
 * handler, so the UI treats `FORBIDDEN` as "this account does not have the role", not as an outage.
 */
export const opsApi = {
  getHealth: () => request<OpsHealthPayload>('/api/admin/health'),
  getUsage: () => request<{ window: string; rows: OpsUsageRow[] }>('/api/admin/usage'),
};

export const billingApi = {
  getCatalogue: () => request<{ plans: BillingPlan[]; packs: BillingPack[] }>('/api/billing/catalogue'),
  getSubscription: (workspaceId: string) =>
    request<{
      subscription: BillingSubscription | null;
      allowance_minutes: number | string;
      consumed_minutes: number | string;
      balance_minutes: number | string;
    }>(`/api/billing/subscription?workspace_id=${encodeURIComponent(workspaceId)}`),
  createCheckout: (body: { workspace_id: string; kind: 'plan' | 'pack'; code: string; billing_cycle?: 'monthly' | 'yearly' }) =>
    request<CheckoutSession>('/api/billing/checkout', { method: 'POST', body }),
  changeSubscription: (body: {
    workspace_id: string;
    action: 'upgrade' | 'downgrade' | 'cancel' | 'resume';
    plan_code?: string;
  }) =>
    request<{ status: 'pending_provider'; message: string }>('/api/billing/subscription', {
      method: 'POST',
      body,
    }),
  getInvoices: (workspaceId: string) =>
    request<{ invoices: BillingInvoice[] }>(
      `/api/billing/invoices?workspace_id=${encodeURIComponent(workspaceId)}`,
    ),
};
