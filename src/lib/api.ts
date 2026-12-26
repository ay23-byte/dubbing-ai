export const DEMO_EMAIL = 'demo@dubverse.ai';

async function handle<T>(res: Response): Promise<T> {
  if (!res.ok) {
    const body = await res.json().catch(() => ({} as { error?: string }));
    throw new Error(body.error || 'Request failed (' + res.status + ')');
  }
  return res.json() as Promise<T>;
}

const get = <T,>(url: string): Promise<T> => fetch(url).then(handle<T>);
const post = <T,>(url: string, body: unknown): Promise<T> => fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then(handle<T>);
const put = <T,>(url: string, body: unknown): Promise<T> => fetch(url, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then(handle<T>);
const del = <T,>(url: string): Promise<T> => fetch(url, { method: 'DELETE' }).then(handle<T>);

export interface Language { id: number; code: string; name: string; native_name: string; flag: string; speakers: string; popular: boolean; voice_count: number; growth: string; }
export interface Voice { id: number; name: string; gender: string; age_group: string; language_code: string; accent: string; description: string; color: string; is_verified: boolean; rating: number; uses_count: number; preview_text: string; category: string; authorized: boolean; }
export interface Plan { id: number; name: string; price_monthly: number; credits_per_month: number; description: string; features: string[]; popular: boolean; cta: string; overage_rate: number; }
export interface CreditPack { id: number; name: string; minutes: number; price: number; bonus_minutes: number; popular: boolean; description: string; per_minute: number; }
export interface Wallet { id: number; email: string; credits_minutes: number; plan_id: number | null; updated_at: string; }
export interface Project { id: number; title: string; source_language: string; target_language: string; status: string; progress: number; duration_seconds: number; credits_used: number; video_url: string; thumbnail_url: string; created_at: string; user_email: string; voice_id: number | null; original_transcript: string; translated_transcript: string; stage: string; }
export interface Subtitle { id: number; project_id: number; start_time: number; end_time: number; source_text: string; translated_text: string; sequence: number; }
export interface Purchase { id: number; user_email: string; type: string; item_name: string; amount: number; credits: number; status: string; created_at: string; }
export interface Testimonial { id: number; name: string; role: string; company: string; quote: string; avatar_color: string; rating: number; lang: string; metric: string; }

export const api = {
  getLanguages: () => get<Language[]>('/api/languages'),
  getVoices: (params: Record<string, string> = {}) => {
    const qs = new URLSearchParams(params).toString();
    return get<Voice[]>('/api/voices' + (qs ? '?' + qs : ''));
  },
  getPlans: () => get<Plan[]>('/api/plans'),
  getPacks: () => get<CreditPack[]>('/api/credit-packs'),
  getTestimonials: () => get<Testimonial[]>('/api/testimonials'),
  getWallet: (email: string = DEMO_EMAIL) => get<Wallet>('/api/wallet?email=' + encodeURIComponent(email)),
  updateWallet: (body: { email: string; delta?: number; credits_minutes?: number; plan_id?: number | null }) => put<Wallet>('/api/wallet', body),
  getProjects: (email: string = DEMO_EMAIL) => get<Project[]>('/api/projects?email=' + encodeURIComponent(email)),
  getProject: (id: number | string) => get<Project>('/api/projects?id=' + id),
  createProject: (body: Partial<Project>) => post<Project>('/api/projects', body),
  updateProject: (body: Partial<Project> & { id: number }) => put<Project>('/api/projects', body),
  deleteProject: (id: number) => del<{ ok: boolean }>('/api/projects?id=' + id),
  getSubtitles: (project_id: number | string) => get<Subtitle[]>('/api/subtitles?project_id=' + project_id),
  bulkSubtitles: (subtitles: Array<Omit<Subtitle, 'id'>>) => post<Subtitle[]>('/api/subtitles', { subtitles }),
  updateSubtitle: (body: Partial<Subtitle> & { id: number }) => put<Subtitle>('/api/subtitles', body),
  getPurchases: (email: string = DEMO_EMAIL) => get<Purchase[]>('/api/purchases?email=' + encodeURIComponent(email)),
  createPurchase: (body: Partial<Purchase>) => post<Purchase>('/api/purchases', body),
  uploadVideo: (body: { fileName: string; fileBase64: string; contentType: string }) => post<{ url: string; fileName: string }>('/api/upload', body),
};
