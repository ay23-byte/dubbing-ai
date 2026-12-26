import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { AnimatePresence, motion } from 'framer-motion';
import { ArrowRight, CheckCircle2, Clock, Film, Loader2, Plus, Search, Trash2, Zap } from 'lucide-react';
import { api, type Language, type Plan, type Project, type Voice } from '../lib/api';
import { LANGUAGE_META, PIPELINE_STAGES, formatClock } from '../lib/dubEngine';
import { useWallet } from '../contexts/WalletContext';
import CreateDubModal from '../components/CreateDubModal';

type Filter = 'all' | 'completed' | 'processing';

export default function Studio() {
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const { wallet } = useWallet();
  const [projects, setProjects] = useState<Project[]>([]);
  const [langs, setLangs] = useState<Language[]>([]);
  const [voices, setVoices] = useState<Voice[]>([]);
  const [plans, setPlans] = useState<Plan[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [modalOpen, setModalOpen] = useState(false);
  const [search, setSearch] = useState('');
  const [filter, setFilter] = useState<Filter>('all');
  const [deleting, setDeleting] = useState<number | null>(null);
  const timers = useRef<Record<number, number>>({});
  const preselectedVoice = params.get('voice') ? Number(params.get('voice')) : null;

  const fetchAll = useCallback(async () => {
    try {
      const [p, l, v, pl] = await Promise.all([api.getProjects(), api.getLanguages(), api.getVoices(), api.getPlans()]);
      setProjects(p); setLangs(l); setVoices(v); setPlans(pl);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load studio');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { fetchAll(); }, [fetchAll]);
  useEffect(() => () => { Object.values(timers.current).forEach((t) => window.clearInterval(t)); }, []);

  useEffect(() => {
    if (preselectedVoice && voices.length > 0) {
      setModalOpen(true);
      setParams({}, { replace: true });
    }
  }, [preselectedVoice, voices.length, setParams]);

  const simulate = useCallback((project: Project) => {
    if (timers.current[project.id]) return;
    let progress = project.progress || 2;
    const tick = async () => {
      progress = Math.min(100, progress + 6 + Math.floor(Math.random() * 9));
      const stageIdx = progress < 25 ? 0 : progress < 50 ? 1 : progress < 72 ? 2 : progress < 100 ? 3 : 4;
      const done = progress >= 100;
      try {
        await api.updateProject({ id: project.id, progress, stage: done ? 'Dub complete' : PIPELINE_STAGES[stageIdx].label, status: done ? 'completed' : 'processing' });
        setProjects((prev) => prev.map((p) => (p.id === project.id ? { ...p, progress, stage: done ? 'Dub complete' : PIPELINE_STAGES[stageIdx].label, status: done ? 'completed' : 'processing' } : p)));
      } catch { /* keep ticking */ }
      if (done && timers.current[project.id]) { window.clearInterval(timers.current[project.id]); delete timers.current[project.id]; }
    };
    timers.current[project.id] = window.setInterval(tick, 900);
    void tick();
  }, []);

  useEffect(() => {
    projects.filter((p) => p.status !== 'completed').forEach((p) => simulate(p));
  }, [projects.length, simulate]);

  const remove = async (id: number) => {
    if (!window.confirm('Delete this dub and its subtitles?')) return;
    setDeleting(id);
    try {
      if (timers.current[id]) { window.clearInterval(timers.current[id]); delete timers.current[id]; }
      await api.deleteProject(id);
      setProjects((prev) => prev.filter((p) => p.id !== id));
    } catch (e) {
      alert(e instanceof Error ? e.message : 'Delete failed');
    } finally {
      setDeleting(null);
    }
  };

  const filtered = useMemo(() => projects.filter((p) => {
    if (filter === 'completed' && p.status !== 'completed') return false;
    if (filter === 'processing' && p.status === 'completed') return false;
    if (search && !p.title.toLowerCase().includes(search.toLowerCase()) && !(LANGUAGE_META[p.target_language]?.name || '').toLowerCase().includes(search.toLowerCase())) return false;
    return true;
  }), [projects, filter, search]);

  const minutesDubbed = projects.filter((p) => p.status === 'completed').reduce((a, p) => a + Number(p.credits_used), 0);
  const active = projects.filter((p) => p.status !== 'completed').length;
  const planName = wallet?.plan_id ? plans.find((p) => p.id === wallet.plan_id)?.name || 'Pro' : 'Free trial';
  const voiceName = (id: number | null) => voices.find((v) => v.id === id)?.name || 'Auto-matched voice';

  return (
    <div className='min-h-screen bg-[#07070f]'>
      <div className='mx-auto max-w-7xl px-4 py-10 sm:px-6'>
        <div className='flex flex-col justify-between gap-4 sm:flex-row sm:items-end'>
          <div>
            <h1 className='font-display text-3xl font-bold text-white sm:text-4xl'>Dubbing studio</h1>
            <p className='mt-1.5 text-sm text-slate-400'>Create dubs, track the AI pipeline, edit subtitles and export.</p>
          </div>
          <button onClick={() => setModalOpen(true)} className='flex items-center justify-center gap-2 rounded-2xl bg-gradient-to-r from-violet-500 to-fuchsia-500 px-6 py-3 text-sm font-bold text-white shadow-lg shadow-fuchsia-500/25 transition hover:brightness-110'><Plus className='h-4 w-4' /> New dub</button>
        </div>

        <div className='mt-7 grid grid-cols-2 gap-3 lg:grid-cols-4'>
          <div className='rounded-2xl border border-amber-300/20 bg-gradient-to-br from-amber-400/10 to-transparent p-4'>
            <p className='flex items-center gap-1.5 text-xs font-semibold text-amber-200'><Zap className='h-3.5 w-3.5' /> Credit balance</p>
            <p className='mt-1 font-display text-2xl font-bold text-white'>{wallet ? Number(wallet.credits_minutes) : '…'}<span className='ml-1 text-sm font-medium text-slate-400'>min</span></p>
            <Link to='/pricing' className='mt-1 inline-block text-xs font-semibold text-amber-300 hover:text-amber-200'>Top up →</Link>
          </div>
          <div className='rounded-2xl border border-white/10 bg-white/[0.03] p-4'>
            <p className='flex items-center gap-1.5 text-xs font-semibold text-slate-400'><CheckCircle2 className='h-3.5 w-3.5' /> Minutes dubbed</p>
            <p className='mt-1 font-display text-2xl font-bold text-white'>{minutesDubbed}</p>
            <p className='mt-1 text-xs text-slate-500'>{projects.filter((p) => p.status === 'completed').length} finished videos</p>
          </div>
          <div className='rounded-2xl border border-white/10 bg-white/[0.03] p-4'>
            <p className='flex items-center gap-1.5 text-xs font-semibold text-slate-400'><Clock className='h-3.5 w-3.5' /> In pipeline</p>
            <p className='mt-1 font-display text-2xl font-bold text-white'>{active}</p>
            <p className='mt-1 text-xs text-slate-500'>{active === 0 ? 'All caught up' : 'AI is dubbing now'}</p>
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
            <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder='Search dubs by title or language…' className='w-full rounded-xl border border-white/10 bg-white/5 py-2.5 pl-10 pr-4 text-sm text-white outline-none placeholder:text-slate-500 focus:border-fuchsia-400/60' />
          </div>
          <div className='flex gap-2'>
            {(['all', 'processing', 'completed'] as Filter[]).map((f) => (
              <button key={f} onClick={() => setFilter(f)} className={'rounded-xl px-4 py-2.5 text-xs font-bold capitalize transition ' + (filter === f ? 'bg-white text-slate-900' : 'bg-white/5 text-slate-300 hover:bg-white/10')}>{f}</button>
            ))}
          </div>
        </div>

        {loading ? (
          <div className='flex flex-col items-center py-20'><Loader2 className='h-8 w-8 animate-spin text-fuchsia-400' /><p className='mt-3 text-sm text-slate-400'>Loading your studio…</p></div>
        ) : error ? (
          <div className='mt-6 rounded-2xl border border-rose-400/30 bg-rose-400/10 p-6 text-center text-sm text-rose-200'>{error}</div>
        ) : filtered.length === 0 ? (
          <div className='mt-6 flex flex-col items-center rounded-3xl border border-dashed border-white/15 bg-white/[0.02] px-6 py-16 text-center'>
            <span className='flex h-14 w-14 items-center justify-center rounded-2xl bg-gradient-to-br from-violet-500 to-fuchsia-500'><Film className='h-7 w-7 text-white' /></span>
            <h3 className='mt-4 font-display text-xl font-bold text-white'>{projects.length === 0 ? 'Dub your first video' : 'No dubs match your filters'}</h3>
            <p className='mt-1.5 max-w-sm text-sm text-slate-400'>{projects.length === 0 ? 'Pick a sample, choose Hindi, Japanese or Spanish, and watch the AI pipeline do the rest.' : 'Try a different search or filter.'}</p>
            {projects.length === 0 && <button onClick={() => setModalOpen(true)} className='mt-5 flex items-center gap-2 rounded-xl bg-gradient-to-r from-violet-500 to-fuchsia-500 px-6 py-3 text-sm font-bold text-white transition hover:brightness-110'><Plus className='h-4 w-4' /> Create your first dub</button>}
          </div>
        ) : (
          <div className='mt-6 grid gap-4 md:grid-cols-2 xl:grid-cols-3'>
            <AnimatePresence>
              {filtered.map((p) => {
                const done = p.status === 'completed';
                const meta = LANGUAGE_META[p.target_language];
                return (
                  <motion.div key={p.id} layout initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, scale: 0.95 }} className='group overflow-hidden rounded-3xl border border-white/10 bg-[#0c0c1a] transition hover:border-fuchsia-400/30'>
                    <button onClick={() => navigate('/studio/' + p.id)} className='relative block w-full text-left'>
                      <video src={p.video_url} muted playsInline preload='metadata' className='aspect-video w-full object-cover' />
                      <span className={'absolute left-3 top-3 flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11px] font-bold ' + (done ? 'bg-emerald-400/90 text-slate-900' : 'bg-amber-300/90 text-slate-900')}>
                        {done ? <><CheckCircle2 className='h-3.5 w-3.5' /> Dubbed</> : <><Loader2 className='h-3.5 w-3.5 animate-spin' /> {p.progress}%</>}
                      </span>
                      <span className='absolute bottom-3 right-3 rounded-md bg-black/75 px-1.5 py-0.5 text-[11px] font-semibold text-white'>{formatClock(p.duration_seconds)}</span>
                    </button>
                    <div className='p-4'>
                      {!done && (
                        <div className='mb-3'>
                          <div className='h-1.5 overflow-hidden rounded-full bg-white/10'><div className='h-full rounded-full bg-gradient-to-r from-violet-500 via-fuchsia-500 to-cyan-400 transition-all duration-700' style={{ width: p.progress + '%' }} /></div>
                          <p className='mt-1.5 animate-pulse text-[11px] font-medium text-slate-400'>{p.stage}</p>
                        </div>
                      )}
                      <h3 className='truncate text-[15px] font-bold text-white'>{p.title}</h3>
                      <p className='mt-1 text-xs text-slate-400'>🇺🇸 English → {meta ? meta.flag + ' ' + meta.name : p.target_language} · {voiceName(p.voice_id)}</p>
                      <p className='mt-1 text-[11px] text-slate-500'>{Number(p.credits_used)} credits · {new Date(p.created_at).toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' })}</p>
                      <div className='mt-3 flex gap-2'>
                        <button onClick={() => navigate('/studio/' + p.id)} className='flex flex-1 items-center justify-center gap-1.5 rounded-xl bg-white/10 py-2 text-xs font-bold text-white transition hover:bg-gradient-to-r hover:from-violet-500 hover:to-fuchsia-500'>Open project <ArrowRight className='h-3.5 w-3.5' /></button>
                        <button onClick={() => remove(p.id)} disabled={deleting === p.id} aria-label='Delete dub' className='flex h-[34px] w-[38px] items-center justify-center rounded-xl bg-white/5 text-slate-400 transition hover:bg-rose-500/20 hover:text-rose-300 disabled:opacity-50'>
                          {deleting === p.id ? <Loader2 className='h-4 w-4 animate-spin' /> : <Trash2 className='h-4 w-4' />}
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
      <CreateDubModal open={modalOpen} onClose={() => setModalOpen(false)} languages={langs} voices={voices} preselectedVoiceId={preselectedVoice} onCreated={(p) => { setProjects((prev) => [p, ...prev]); simulate(p); }} />
    </div>
  );
}
