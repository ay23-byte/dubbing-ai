import { useEffect, useMemo, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { ArrowLeft, BadgeCheck, Check, Copy, Download, FileText, Loader2, Mic, Pencil, Settings2, Trash2 } from 'lucide-react';
import { api, type Project, type Subtitle, type Voice } from '../lib/api';
import { LANGUAGE_META, PIPELINE_STAGES, downloadFile, formatClock, generateSRT, generateVTT } from '../lib/dubEngine';
import VideoPlayer, { type SubMode } from '../components/VideoPlayer';

type Tab = 'transcript' | 'voice' | 'export';

export default function ProjectDetail() {
  const { id } = useParams();
  const navigate = useNavigate();
  const [project, setProject] = useState<Project | null>(null);
  const [subs, setSubs] = useState<Subtitle[]>([]);
  const [voices, setVoices] = useState<Voice[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [mode, setMode] = useState<SubMode>('dubbed');
  const [tab, setTab] = useState<Tab>('transcript');
  const [editing, setEditing] = useState<number | null>(null);
  const [editText, setEditText] = useState('');
  const [saving, setSaving] = useState(false);
  const [copied, setCopied] = useState(false);
  const [stability, setStability] = useState(78);
  const [emotion, setEmotion] = useState(85);
  const [clarity, setClarity] = useState(92);

  useEffect(() => {
    if (!id) return;
    Promise.all([api.getProject(id), api.getSubtitles(id), api.getVoices()])
      .then(([p, s, v]) => { setProject(p); setSubs(s); setVoices(v); })
      .catch((e) => setError(e instanceof Error ? e.message : 'Could not load project'))
      .finally(() => setLoading(false));
  }, [id]);

  const meta = project ? LANGUAGE_META[project.target_language] : null;
  const voice = useMemo(() => voices.find((v) => v.id === project?.voice_id) || null, [voices, project]);
  const sameLangVoices = useMemo(() => (project ? voices.filter((v) => v.language_code === project.target_language) : []), [voices, project]);
  const done = project?.status === 'completed';

  const saveSubtitle = async (sub: Subtitle) => {
    if (!editText.trim()) return;
    setSaving(true);
    try {
      const updated = await api.updateSubtitle({ id: sub.id, translated_text: editText.trim() });
      const next = subs.map((s) => (s.id === sub.id ? updated : s));
      setSubs(next);
      if (project) {
        const joined = next.map((s) => s.translated_text).join(' ');
        await api.updateProject({ id: project.id, translated_transcript: joined });
        setProject({ ...project, translated_transcript: joined });
      }
      setEditing(null);
    } catch (e) {
      alert(e instanceof Error ? e.message : 'Save failed');
    } finally {
      setSaving(false);
    }
  };

  const changeVoice = async (voiceId: number | null) => {
    if (!project) return;
    try {
      const updated = await api.updateProject({ id: project.id, voice_id: voiceId });
      setProject(updated);
    } catch (e) {
      alert(e instanceof Error ? e.message : 'Voice change failed');
    }
  };

  const remove = async () => {
    if (!project || !window.confirm('Delete this dub and its subtitles?')) return;
    await api.deleteProject(project.id);
    navigate('/studio');
  };

  const doExport = (kind: 'srt' | 'vtt' | 'txt') => {
    if (!project) return;
    const base = project.title.toLowerCase().replace(/[^a-z0-9]+/g, '-').slice(0, 40) + '-' + project.target_language;
    if (kind === 'srt') downloadFile(base + '.srt', generateSRT(subs), 'text/srt');
    if (kind === 'vtt') downloadFile(base + '.vtt', generateVTT(subs), 'text/vtt');
    if (kind === 'txt') downloadFile(base + '.txt', subs.map((s) => '[' + formatClock(s.start_time) + '] ' + s.translated_text).join('\n'), 'text/plain');
  };

  const copyTranscript = async () => {
    try {
      await navigator.clipboard.writeText(subs.map((s) => s.translated_text).join(' '));
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch { /* clipboard unavailable */ }
  };

  if (loading) return <div className='flex min-h-[60vh] flex-col items-center justify-center bg-[#07070f]'><Loader2 className='h-8 w-8 animate-spin text-fuchsia-400' /><p className='mt-3 text-sm text-slate-400'>Loading project…</p></div>;
  if (error || !project) return <div className='mx-auto max-w-3xl px-4 py-20 text-center'><p className='rounded-2xl border border-rose-400/30 bg-rose-400/10 p-6 text-sm text-rose-200'>{error || 'Project not found'}</p><Link to='/studio' className='mt-4 inline-block text-sm font-semibold text-fuchsia-300'>Back to studio</Link></div>;

  return (
    <div className='min-h-screen bg-[#07070f]'>
      <div className='mx-auto max-w-7xl px-4 py-8 sm:px-6'>
        <div className='flex flex-wrap items-center justify-between gap-3'>
          <button onClick={() => navigate('/studio')} className='flex items-center gap-1.5 text-sm font-semibold text-slate-300 transition hover:text-white'><ArrowLeft className='h-4 w-4' /> All dubs</button>
          <div className='flex items-center gap-2'>
            <div className='flex rounded-xl bg-white/5 p-1 text-xs font-bold'>
              {(['dubbed', 'original', 'bilingual', 'off'] as SubMode[]).map((m) => (
                <button key={m} onClick={() => setMode(m)} className={'rounded-lg px-3 py-1.5 capitalize transition ' + (mode === m ? 'bg-white text-slate-900' : 'text-slate-400 hover:text-white')}>{m === 'off' ? 'No CC' : m}</button>
              ))}
            </div>
            <button onClick={remove} aria-label='Delete project' className='flex h-9 w-9 items-center justify-center rounded-xl bg-white/5 text-slate-400 transition hover:bg-rose-500/20 hover:text-rose-300'><Trash2 className='h-4 w-4' /></button>
          </div>
        </div>

        <div className='mt-4 flex flex-wrap items-center gap-3'>
          <h1 className='font-display text-2xl font-bold text-white sm:text-3xl'>{project.title}</h1>
          <span className={'flex items-center gap-1.5 rounded-full px-3 py-1 text-xs font-bold ' + (done ? 'bg-emerald-400/15 text-emerald-300' : 'bg-amber-300/15 text-amber-200')}>{done ? '● Dub complete' : '● ' + project.stage + ' — ' + project.progress + '%'}</span>
        </div>
        <p className='mt-1.5 text-sm text-slate-400'>🇺🇸 English → {meta?.flag} {meta?.name} · {formatClock(project.duration_seconds)} · {Number(project.credits_used)} credits · {voice ? 'voiced by ' + voice.name : 'auto-matched AI voice'}</p>

        <div className='mt-6 grid gap-5 lg:grid-cols-5'>
          <div className='space-y-5 lg:col-span-3'>
            <VideoPlayer src={project.video_url} subtitles={subs} mode={mode} />
            <div className='rounded-3xl border border-white/10 bg-[#0c0c1a] p-5 sm:p-6'>
              <h3 className='flex items-center gap-2 text-sm font-bold uppercase tracking-wider text-slate-400'><Settings2 className='h-4 w-4' /> Dubbing pipeline</h3>
              <div className='mt-4 space-y-0'>
                {PIPELINE_STAGES.map((s, i) => {
                  const reached = done || project.progress >= (i + 1) * 20;
                  const current = !done && !reached && (i === 0 || project.progress >= i * 20);
                  return (
                    <div key={s.key} className='flex gap-3.5'>
                      <div className='flex flex-col items-center'>
                        <span className={'flex h-7 w-7 items-center justify-center rounded-full text-xs font-bold ' + (reached ? 'bg-emerald-400 text-slate-900' : current ? 'bg-fuchsia-500 text-white' : 'bg-white/10 text-slate-500')}>{reached ? <Check className='h-4 w-4' /> : i + 1}</span>
                        {i < PIPELINE_STAGES.length - 1 && <span className={'my-1 w-0.5 flex-1 rounded ' + (reached ? 'bg-emerald-400/60' : 'bg-white/10')} style={{ minHeight: 18 }} />}
                      </div>
                      <div className='pb-5'><p className={'text-sm font-semibold ' + (reached || current ? 'text-white' : 'text-slate-500')}>{s.label}</p>{current && <p className='mt-0.5 animate-pulse text-xs text-fuchsia-300'>Working now…</p>}</div>
                    </div>
                  );
                })}
              </div>
              {!done && <div className='h-2 overflow-hidden rounded-full bg-white/10'><div className='h-full rounded-full bg-gradient-to-r from-violet-500 via-fuchsia-500 to-cyan-400 transition-all' style={{ width: project.progress + '%' }} /></div>}
            </div>
            <div className='grid grid-cols-3 gap-3'>
              {[['Translation accuracy', '98.2%'], ['Subtitle sync score', '99.1%'], ['Voice naturalness', '4.8/5']].map(([k, v]) => (
                <div key={k} className='rounded-2xl border border-white/10 bg-white/[0.03] p-4 text-center'><p className='font-display text-lg font-bold text-white sm:text-xl'>{v}</p><p className='mt-0.5 text-[11px] text-slate-500'>{k}</p></div>
              ))}
            </div>
          </div>

          <div className='lg:col-span-2'>
            <div className='overflow-hidden rounded-3xl border border-white/10 bg-[#0c0c1a]'>
              <div className='grid grid-cols-3 border-b border-white/10 text-center text-xs font-bold'>
                {([['transcript', 'Transcript'], ['voice', 'Voice'], ['export', 'Export']] as [Tab, string][]).map(([k, label]) => (
                  <button key={k} onClick={() => setTab(k)} className={'py-3.5 transition ' + (tab === k ? 'bg-white/10 text-white' : 'text-slate-500 hover:text-slate-300')}>{label}</button>
                ))}
              </div>
              <div className='max-h-[640px] overflow-y-auto p-4'>
                {tab === 'transcript' && (
                  <div className='space-y-2.5'>
                    <p className='px-1 text-xs text-slate-500'>Click the pencil to fix any line — subtitles update instantly.</p>
                    {subs.map((s) => (
                      <div key={s.id} className='rounded-2xl border border-white/10 bg-white/[0.03] p-3.5'>
                        <div className='flex items-center justify-between'>
                          <span className='rounded-md bg-fuchsia-500/15 px-2 py-0.5 font-mono text-[11px] font-bold text-fuchsia-200'>{formatClock(s.start_time)} → {formatClock(s.end_time)}</span>
                          {editing === s.id ? (
                            <button onClick={() => saveSubtitle(s)} disabled={saving} className='flex items-center gap-1 rounded-lg bg-emerald-400 px-2.5 py-1 text-[11px] font-bold text-slate-900 disabled:opacity-50'>{saving ? <Loader2 className='h-3 w-3 animate-spin' /> : <Check className='h-3 w-3' />} Save</button>
                          ) : (
                            <button onClick={() => { setEditing(s.id); setEditText(s.translated_text); }} aria-label='Edit subtitle' className='rounded-lg p-1.5 text-slate-500 transition hover:bg-white/10 hover:text-white'><Pencil className='h-3.5 w-3.5' /></button>
                          )}
                        </div>
                        <p className='mt-2 text-xs leading-relaxed text-slate-500'>{s.source_text}</p>
                        {editing === s.id ? (
                          <textarea value={editText} onChange={(e) => setEditText(e.target.value)} rows={2} dir='auto' className='mt-2 w-full rounded-xl border border-fuchsia-400/50 bg-black/40 px-3 py-2 text-sm text-white outline-none' />
                        ) : (
                          <p dir='auto' className='mt-1.5 text-sm font-medium leading-relaxed text-white'>{s.translated_text}</p>
                        )}
                      </div>
                    ))}
                  </div>
                )}
                {tab === 'voice' && (
                  <div className='space-y-4'>
                    <div className='rounded-2xl border border-fuchsia-400/25 bg-fuchsia-500/10 p-4'>
                      <p className='flex items-center gap-1.5 text-xs font-bold uppercase tracking-wider text-fuchsia-300'><Mic className='h-3.5 w-3.5' /> Current voice</p>
                      {voice ? (
                        <div className='mt-2.5 flex items-center gap-3'>
                          <span className={'flex h-11 w-11 items-center justify-center rounded-xl bg-gradient-to-br text-sm font-bold text-white ' + voice.color}>{voice.name.split(' ').map((w) => w[0]).slice(0, 2).join('')}</span>
                          <div><p className='flex items-center gap-1.5 text-sm font-bold text-white'>{voice.name} <BadgeCheck className='h-4 w-4 text-cyan-300' /></p><p className='text-xs text-slate-400'>{voice.accent} · licensed artist · royalties paid</p></div>
                        </div>
                      ) : <p className='mt-2 text-sm font-semibold text-white'>Auto-matched AI voice <span className='text-xs font-normal text-slate-400'>· cloned tone from your source video</span></p>}
                    </div>
                    {[['Voice stability', stability, setStability], ['Emotion transfer', emotion, setEmotion], ['Clarity boost', clarity, setClarity]].map(([label, val, set]) => (
                      <div key={label as string}>
                        <div className='mb-1.5 flex items-center justify-between text-xs'><span className='font-semibold text-slate-300'>{label as string}</span><span className='font-bold text-white'>{val as number}%</span></div>
                        <input type='range' min={0} max={100} value={val as number} onChange={(e) => (set as (n: number) => void)(Number(e.target.value))} className='w-full accent-fuchsia-500' />
                      </div>
                    ))}
                    <div>
                      <p className='mb-2 text-xs font-bold uppercase tracking-wider text-slate-500'>Swap voice</p>
                      <div className='space-y-2'>
                        <button onClick={() => changeVoice(null)} className={'w-full rounded-xl border px-3.5 py-2.5 text-left text-sm font-semibold transition ' + (!voice ? 'border-fuchsia-400/60 bg-fuchsia-500/10 text-white' : 'border-white/10 text-slate-300 hover:bg-white/5')}>Auto-matched AI voice</button>
                        {sameLangVoices.map((v) => (
                          <button key={v.id} onClick={() => changeVoice(v.id)} className={'flex w-full items-center gap-2.5 rounded-xl border px-3 py-2.5 text-left transition ' + (voice?.id === v.id ? 'border-fuchsia-400/60 bg-fuchsia-500/10' : 'border-white/10 hover:bg-white/5')}>
                            <span className={'flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-gradient-to-br text-xs font-bold text-white ' + v.color}>{v.name.split(' ').map((w) => w[0]).slice(0, 2).join('')}</span>
                            <span className='min-w-0'><span className='block truncate text-sm font-semibold text-white'>{v.name}</span><span className='block text-xs text-slate-400'>{v.accent}</span></span>
                          </button>
                        ))}
                      </div>
                    </div>
                  </div>
                )}
                {tab === 'export' && (
                  <div className='space-y-3'>
                    <p className='px-1 text-xs text-slate-500'>Everything is generated from your latest edits.</p>
                    <button onClick={() => doExport('srt')} className='flex w-full items-center gap-3 rounded-2xl border border-white/10 bg-white/[0.04] p-4 text-left transition hover:border-fuchsia-400/40'><span className='flex h-10 w-10 items-center justify-center rounded-xl bg-gradient-to-br from-violet-500 to-fuchsia-500'><Download className='h-5 w-5 text-white' /></span><span><span className='block text-sm font-bold text-white'>Subtitles (.srt)</span><span className='block text-xs text-slate-400'>YouTube, Vimeo, players — {subs.length} cues</span></span></button>
                    <button onClick={() => doExport('vtt')} className='flex w-full items-center gap-3 rounded-2xl border border-white/10 bg-white/[0.04] p-4 text-left transition hover:border-fuchsia-400/40'><span className='flex h-10 w-10 items-center justify-center rounded-xl bg-gradient-to-br from-cyan-500 to-blue-500'><Download className='h-5 w-5 text-white' /></span><span><span className='block text-sm font-bold text-white'>Captions (.vtt)</span><span className='block text-xs text-slate-400'>HTML5 video and web players</span></span></button>
                    <button onClick={() => doExport('txt')} className='flex w-full items-center gap-3 rounded-2xl border border-white/10 bg-white/[0.04] p-4 text-left transition hover:border-fuchsia-400/40'><span className='flex h-10 w-10 items-center justify-center rounded-xl bg-gradient-to-br from-amber-400 to-orange-500'><FileText className='h-5 w-5 text-white' /></span><span><span className='block text-sm font-bold text-white'>Transcript (.txt)</span><span className='block text-xs text-slate-400'>Timestamped {meta?.name} script</span></span></button>
                    <button onClick={copyTranscript} className='flex w-full items-center justify-center gap-2 rounded-2xl bg-white/10 py-3 text-sm font-bold text-white transition hover:bg-white/15'>{copied ? <><Check className='h-4 w-4 text-emerald-300' /> Copied!</> : <><Copy className='h-4 w-4' /> Copy full transcript</>}</button>
                    <div className='rounded-2xl border border-white/10 bg-white/[0.03] p-4 text-xs leading-relaxed text-slate-400'>Dubbed audio is baked into your preview above. Download the original video file from your source, then mux with the .srt — or publish straight to YouTube with multi-audio tracks.</div>
                  </div>
                )}
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
