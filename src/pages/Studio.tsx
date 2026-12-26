import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { AnimatePresence, motion } from 'framer-motion';
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Clock,
  Film,
  Loader2,
  LogIn,
  Plus,
  Search,
  Trash2,
  XCircle,
  Zap,
} from 'lucide-react';
import { api, ApiError, type Language, type Plan, type Project, type Voice } from '../lib/api';
import { LANGUAGE_META } from '../lib/languages';
import { isTerminal, STATUS_LABEL } from '../lib/pipeline';
import { formatClock } from '../lib/subtitles';
import { useSession } from '../contexts/session-context';
import CreateDubModal from '../components/CreateDubModal';
import SignInPanel from '../components/SignInPanel';

type Filter = 'all' | 'completed' | 'processing';

const POLL_INTERVAL_MS = 5000;

function statusBadgeClass(status: string): string {
  if (status === 'completed') return 'bg-emerald-400/90 text-slate-900';
  if (status === 'failed') return 'bg-rose-400/90 text-slate-900';
  if (status === 'cancelled') return 'bg-slate-400/90 text-slate-900';
  return 'bg-amber-300/90 text-slate-900';
}

function statusIcon(status: string) {
  if (status === 'completed') return <CheckCircle2 className='h-3.5 w-3.5' />;
  if (status === 'failed') return <XCircle className='h-3.5 w-3.5' />;
  if (status === 'cancelled') return <XCircle className='h-3.5 w-3.5' />;
  return <Loader2 className='h-3.5 w-3.5 animate-spin' />;
}

export default function Studio() {
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const { email, ready, wallet, capabilities } = useSession();
  const [projects, setProjects] = useState<Project[]>([]);
  const [langs, setLangs] = useState<Language[]>([]);
  const [voices, setVoices] = useState<Voice[]>([]);
  const [plans, setPlans] = useState<Plan[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [search, setSearch] = useState('');
  const [filter, setFilter] = useState<Filter>('all');
  const [deleting, setDeleting] = useState<number | null>(null);
  const [modalDismissed, setModalDismissed] = useState(false);
  const [userOpenedModal, setUserOpenedModal] = useState(false);

  // Deep link: /studio?voice=12 opens the create flow once voices have loaded. Dismissing it must
  // stick, so the open state is derived rather than written from an effect.
  const preselectedVoiceId = useMemo(() => {
    const raw = params.get('voice');
    if (!raw) return null;
    const parsed = Number(raw);
    return Number.isInteger(parsed) && parsed > 0 ? parsed : null;
  }, [params]);

  const modalOpen = !modalDismissed && (userOpenedModal || (preselectedVoiceId !== null && voices.length > 0));

  const closeModal = useCallback(() => {
    setModalDismissed(true);
    setUserOpenedModal(false);
    if (preselectedVoiceId !== null) setParams({}, { replace: true });
  }, [preselectedVoiceId, setParams]);

  const openModal = useCallback(() => {
    setModalDismissed(false);
    setUserOpenedModal(true);
  }, []);

  useEffect(() => {
    let cancelled = false;
    Promise.all([api.getLanguages(), api.getVoices(), api.getPlans()])
      .then(([languageList, voiceList, planList]) => {
        if (cancelled) return;
        setLangs(languageList);
        setVoices(voiceList);
        setPlans(planList);
      })
      .catch((cause: unknown) => {
        if (!cancelled) setError(cause instanceof ApiError ? cause.message : 'Could not load the voice catalogue');
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (!email) return undefined;
    let cancelled = false;
    api
      .getProjects()
      .then((list) => {
        if (!cancelled) {
          setProjects(list);
          setError('');
        }
      })
      .catch((cause: unknown) => {
        if (!cancelled) setError(cause instanceof ApiError ? cause.message : 'Could not load your studio');
      });
    return () => {
      cancelled = true;
    };
  }, [email]);

  // Polling only while something is genuinely in flight. The server owns the state; this merely
  // re-reads it (the previous implementation invented progress locally, defect D-02).
  const hasActiveJob = projects.some((project) => !isTerminal(project.status));

  useEffect(() => {
    if (!email || !hasActiveJob) return undefined;
    const timer = window.setInterval(() => {
      api
        .getProjects()
        .then(setProjects)
        .catch(() => {
          /* transient polling failure: keep the last known server state */
        });
    }, POLL_INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, [email, hasActiveJob]);

  const remove = async (id: number) => {
    if (!window.confirm('Delete this project and its subtitles?')) return;
    setDeleting(id);
    try {
      await api.deleteProject(id);
      setProjects((previous) => previous.filter((project) => project.id !== id));
    } catch (cause) {
      window.alert(cause instanceof ApiError ? cause.message : 'Delete failed');
    } finally {
      setDeleting(null);
    }
  };

  const filtered = useMemo(
    () =>
      projects.filter((project) => {
        if (filter === 'completed' && project.status !== 'completed') return false;
        if (filter === 'processing' && project.status === 'completed') return false;
        if (search) {
          const haystack = (project.title + ' ' + (LANGUAGE_META[project.target_language]?.name ?? '')).toLowerCase();
          if (!haystack.includes(search.toLowerCase())) return false;
        }
        return true;
      }),
    [projects, filter, search],
  );

  const minutesDubbed = projects
    .filter((project) => project.status === 'completed')
    .reduce((total, project) => total + Number(project.credits_used ?? 0), 0);
  const activeCount = projects.filter((project) => !isTerminal(project.status)).length;
  const planName = wallet?.plan_id ? plans.find((plan) => plan.id === wallet.plan_id)?.name ?? 'Subscribed' : 'No plan yet';
  const voiceName = (id: number | null) => voices.find((voice) => voice.id === id)?.name ?? 'Auto-matched voice';
  const pipelineLive = capabilities?.pipeline === true;

  return (
    <div className='min-h-screen bg-[#07070f]'>
      <div className='mx-auto max-w-7xl px-4 py-10 sm:px-6'>
        <div className='flex flex-col justify-between gap-4 sm:flex-row sm:items-end'>
          <div>
            <h1 className='font-display text-3xl font-bold text-white sm:text-4xl'>Dubbing studio</h1>
            <p className='mt-1.5 text-sm text-slate-400'>Create dubs, follow the real pipeline, edit subtitles and export.</p>
          </div>
          <button
            onClick={openModal}
            disabled={!pipelineLive}
            title={pipelineLive ? 'Create a new dub' : 'Dubbing is not configured on this deployment'}
            className='flex items-center justify-center gap-2 rounded-2xl bg-gradient-to-r from-violet-500 to-fuchsia-500 px-6 py-3 text-sm font-bold text-white shadow-lg shadow-fuchsia-500/25 transition hover:brightness-110 disabled:cursor-not-allowed disabled:opacity-40'
          >
            <Plus className='h-4 w-4' /> New dub
          </button>
        </div>

        {capabilities && !pipelineLive && (
          <div className='mt-6 flex items-start gap-3 rounded-2xl border border-amber-300/25 bg-amber-300/10 p-4 text-sm text-amber-100'>
            <AlertTriangle className='mt-0.5 h-4 w-4 shrink-0' />
            <div>
              <p className='font-semibold'>The dubbing engine is not configured on this deployment.</p>
              <p className='mt-1 leading-relaxed text-amber-100/85'>
                Speech recognition, translation and voice synthesis each need a configured provider. Until then no job can
                be accepted or processed, so the studio does not fake progress and nothing is charged.
                {' '}
                <Link to='/pricing' className='font-semibold underline underline-offset-2'>See plans</Link>.
              </p>
            </div>
          </div>
        )}

        {!email && ready && <SignInPanel />}

        <div className='mt-7 grid grid-cols-2 gap-3 lg:grid-cols-4'>
          <div className='rounded-2xl border border-amber-300/20 bg-gradient-to-br from-amber-400/10 to-transparent p-4'>
            <p className='flex items-center gap-1.5 text-xs font-semibold text-amber-200'><Zap className='h-3.5 w-3.5' /> Credit balance</p>
            <p className='mt-1 font-display text-2xl font-bold text-white'>
              {wallet ? Number(wallet.credits_minutes) : email ? '…' : '—'}<span className='ml-1 text-sm font-medium text-slate-400'>min</span>
            </p>
            <Link to='/pricing' className='mt-1 inline-block text-xs font-semibold text-amber-300 hover:text-amber-200'>Top up →</Link>
          </div>
          <div className='rounded-2xl border border-white/10 bg-white/[0.03] p-4'>
            <p className='flex items-center gap-1.5 text-xs font-semibold text-slate-400'><CheckCircle2 className='h-3.5 w-3.5' /> Minutes dubbed</p>
            <p className='mt-1 font-display text-2xl font-bold text-white'>{minutesDubbed}</p>
            <p className='mt-1 text-xs text-slate-500'>{projects.filter((project) => project.status === 'completed').length} finished</p>
          </div>
          <div className='rounded-2xl border border-white/10 bg-white/[0.03] p-4'>
            <p className='flex items-center gap-1.5 text-xs font-semibold text-slate-400'><Clock className='h-3.5 w-3.5' /> In pipeline</p>
            <p className='mt-1 font-display text-2xl font-bold text-white'>{activeCount}</p>
            <p className='mt-1 text-xs text-slate-500'>{activeCount === 0 ? 'Nothing running' : 'Reported by the worker'}</p>
          </div>
          <div className='rounded-2xl border border-white/10 bg-white/[0.03] p-4'>
            <p className='flex items-center gap-1.5 text-xs font-semibold text-slate-400'><Film className='h-3.5 w-3.5' /> Current plan</p>
            <p className='mt-1 font-display text-2xl font-bold text-white'>{planName}</p>
            <Link to='/pricing' className='mt-1 inline-block text-xs font-semibold text-fuchsia-300 hover:text-fuchsia-200'>Change plan →</Link>
          </div>
        </div>

        <div className='mt-7 flex flex-col gap-3 sm:flex-row sm:items-center'>
          <div className='relative flex-1'>
            <Search className='absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-500' />
            <input value={search} onChange={(event) => setSearch(event.target.value)} placeholder='Search dubs by title or language…' className='w-full rounded-xl border border-white/10 bg-white/5 py-2.5 pl-10 pr-4 text-sm text-white outline-none placeholder:text-slate-500 focus:border-fuchsia-400/60' />
          </div>
          <div className='flex gap-2'>
            {(['all', 'processing', 'completed'] as Filter[]).map((option) => (
              <button key={option} onClick={() => setFilter(option)} className={'rounded-xl px-4 py-2.5 text-xs font-bold capitalize transition ' + (filter === option ? 'bg-white text-slate-900' : 'bg-white/5 text-slate-300 hover:bg-white/10')}>{option}</button>
            ))}
          </div>
        </div>

        {loading ? (
          <div className='flex flex-col items-center py-20'><Loader2 className='h-8 w-8 animate-spin text-fuchsia-400' /><p className='mt-3 text-sm text-slate-400'>Loading your studio…</p></div>
        ) : error ? (
          <div className='mt-6 rounded-2xl border border-rose-400/30 bg-rose-400/10 p-6 text-center text-sm text-rose-200'>{error}</div>
        ) : !email ? (
          <div className='mt-6 flex flex-col items-center rounded-3xl border border-dashed border-white/15 bg-white/[0.02] px-6 py-16 text-center'>
            <span className='flex h-14 w-14 items-center justify-center rounded-2xl bg-gradient-to-br from-violet-500 to-fuchsia-500'><LogIn className='h-7 w-7 text-white' /></span>
            <h3 className='mt-4 font-display text-xl font-bold text-white'>Sign in to see your projects</h3>
            <p className='mt-1.5 max-w-sm text-sm text-slate-400'>Projects are private to your account. The API answers 401 until a valid session token is presented.</p>
          </div>
        ) : filtered.length === 0 ? (
          <div className='mt-6 flex flex-col items-center rounded-3xl border border-dashed border-white/15 bg-white/[0.02] px-6 py-16 text-center'>
            <span className='flex h-14 w-14 items-center justify-center rounded-2xl bg-gradient-to-br from-violet-500 to-fuchsia-500'><Film className='h-7 w-7 text-white' /></span>
            <h3 className='mt-4 font-display text-xl font-bold text-white'>{projects.length === 0 ? 'No projects yet' : 'No dubs match your filters'}</h3>
            <p className='mt-1.5 max-w-sm text-sm text-slate-400'>
              {projects.length === 0
                ? pipelineLive
                  ? 'Create your first dub: choose a source, a target language and a voice.'
                  : 'Creating a dub requires a configured dubbing engine.'
                : 'Try a different search or filter.'}
            </p>
            {projects.length === 0 && pipelineLive && (
              <button onClick={openModal} className='mt-5 flex items-center gap-2 rounded-xl bg-gradient-to-r from-violet-500 to-fuchsia-500 px-6 py-3 text-sm font-bold text-white transition hover:brightness-110'><Plus className='h-4 w-4' /> Create your first dub</button>
            )}
          </div>
        ) : (
          <div className='mt-6 grid gap-4 md:grid-cols-2 xl:grid-cols-3'>
            <AnimatePresence>
              {filtered.map((project) => {
                const meta = LANGUAGE_META[project.target_language];
                const terminal = isTerminal(project.status);
                return (
                  <motion.div key={project.id} layout initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, scale: 0.95 }} className='group overflow-hidden rounded-3xl border border-white/10 bg-[#0c0c1a] transition hover:border-fuchsia-400/30'>
                    <button onClick={() => navigate('/studio/' + project.id)} className='relative block w-full text-left'>
                      <video src={project.thumbnail_url || project.video_url} muted playsInline preload='metadata' className='aspect-video w-full object-cover' />
                      <span className={'absolute left-3 top-3 flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11px] font-bold ' + statusBadgeClass(project.status)}>
                        {statusIcon(project.status)} {STATUS_LABEL[project.status as keyof typeof STATUS_LABEL] ?? project.status}
                      </span>
                      <span className='absolute bottom-3 right-3 rounded-md bg-black/75 px-1.5 py-0.5 text-[11px] font-semibold text-white'>{formatClock(project.duration_seconds)}</span>
                    </button>
                    <div className='p-4'>
                      {!terminal && (
                        <div className='mb-3'>
                          <div className='h-1.5 overflow-hidden rounded-full bg-white/10'>
                            <div className='h-full rounded-full bg-gradient-to-r from-violet-500 via-fuchsia-500 to-cyan-400 transition-all duration-700' style={{ width: `${Math.max(0, Math.min(100, project.progress))}%` }} />
                          </div>
                          <p className='mt-1.5 text-[11px] font-medium text-slate-400'>{project.stage || 'Waiting for the worker'} · {project.progress}%</p>
                        </div>
                      )}
                      {project.status === 'failed' && (
                        <p className='mb-3 rounded-lg bg-rose-400/10 px-2 py-1.5 text-[11px] text-rose-200'>
                          Failed{project.error_code ? `: ${project.error_code}` : ''} — see the project for details.
                        </p>
                      )}
                      <h3 className='truncate text-[15px] font-bold text-white'>{project.title}</h3>
                      <p className='mt-1 text-xs text-slate-400'>🇺🇸 English → {meta ? `${meta.flag} ${meta.name}` : project.target_language} · {voiceName(project.voice_id)}</p>
                      <p className='mt-1 text-[11px] text-slate-500'>{Number(project.credits_used)} credits · {new Date(project.created_at).toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' })}</p>
                      <div className='mt-3 flex gap-2'>
                        <button onClick={() => navigate('/studio/' + project.id)} className='flex flex-1 items-center justify-center gap-1.5 rounded-xl bg-white/10 py-2 text-xs font-bold text-white transition hover:bg-gradient-to-r hover:from-violet-500 hover:to-fuchsia-500'>Open project <ArrowRight className='h-3.5 w-3.5' /></button>
                        <button onClick={() => remove(project.id)} disabled={deleting === project.id} aria-label='Delete project' className='flex h-[34px] w-[38px] items-center justify-center rounded-xl bg-white/5 text-slate-400 transition hover:bg-rose-500/20 hover:text-rose-300 disabled:opacity-50'>
                          {deleting === project.id ? <Loader2 className='h-4 w-4 animate-spin' /> : <Trash2 className='h-4 w-4' />}
                        </button>
                      </div>
                    </div>
                  </motion.div>
                );
              })}
            </AnimatePresence>
          </div>
        )}
      </div>

      {modalOpen && (
        <CreateDubModal
          open
          onClose={closeModal}
          onCreated={(project) => setProjects((previous) => [project, ...previous])}
          languages={langs}
          voices={voices}
          preselectedVoiceId={preselectedVoiceId}
        />
      )}
    </div>
  );
}
