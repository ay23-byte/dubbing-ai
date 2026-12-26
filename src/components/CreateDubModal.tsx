import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { AnimatePresence, motion } from 'framer-motion';
import { AlertCircle, BadgeCheck, Check, ChevronLeft, ChevronRight, Film, Link2, Loader2, Play, Square, Star, Upload, X, Zap } from 'lucide-react';
import { api, DEMO_EMAIL, type Language, type Project, type Voice } from '../lib/api';
import { LANGUAGE_META, SAMPLE_SOURCES, SOURCE_SEGMENTS, buildSubtitles, estimateCredits, formatClock, speakPreview, stopPreview, translateSegments } from '../lib/dubEngine';
import { useWallet } from '../contexts/WalletContext';

interface Props {
  open: boolean;
  onClose: () => void;
  onCreated: (p: Project) => void;
  languages: Language[];
  voices: Voice[];
  preselectedVoiceId?: number | null;
}

const STEPS = ['Source', 'Language', 'Voice', 'Review'];
const LENGTHS = [30, 60, 180, 300];

export default function CreateDubModal({ open, onClose, onCreated, languages, voices, preselectedVoiceId }: Props) {
  const { wallet, deduct } = useWallet();
  const [step, setStep] = useState(0);
  const [title, setTitle] = useState('');
  const [sourceType, setSourceType] = useState<'sample' | 'url' | 'upload'>('sample');
  const [sampleId, setSampleId] = useState(SAMPLE_SOURCES[0].id);
  const [urlInput, setUrlInput] = useState('');
  const [uploadedUrl, setUploadedUrl] = useState('');
  const [uploading, setUploading] = useState(false);
  const [duration, setDuration] = useState(SAMPLE_SOURCES[0].duration);
  const [target, setTarget] = useState('hi');
  const [voiceId, setVoiceId] = useState<number | null>(null);
  const [previewing, setPreviewing] = useState<number | null>(null);
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (open) {
      setStep(0); setError(''); setCreating(false);
      if (preselectedVoiceId) {
        const v = voices.find((x) => x.id === preselectedVoiceId);
        if (v) { setVoiceId(v.id); setTarget(v.language_code); }
      }
    }
  }, [open, preselectedVoiceId, voices]);

  useEffect(() => () => stopPreview(), []);

  const sample = useMemo(() => SAMPLE_SOURCES.find((s) => s.id === sampleId) || SAMPLE_SOURCES[0], [sampleId]);
  const targets = useMemo(() => languages.filter((l) => l.code !== 'en'), [languages]);
  const filteredVoices = useMemo(() => voices.filter((v) => v.language_code === target), [voices, target]);
  const voiceOptions = filteredVoices.length > 0 ? filteredVoices : voices;
  const cost = estimateCredits(duration);
  const balance = wallet ? Number(wallet.credits_minutes) : 0;

  if (!open) return null;

  const pickSample = (id: string) => {
    setSampleId(id);
    const s = SAMPLE_SOURCES.find((x) => x.id === id);
    if (s) setDuration(s.duration);
  };

  const handleFile = async (f: File | undefined) => {
    if (!f) return;
    setError('');
    if (f.size > 11 * 1024 * 1024) { setError('File is larger than 11MB. Pick a sample video or paste a URL instead.'); return; }
    const tmp = document.createElement('video');
    tmp.preload = 'metadata';
    tmp.src = URL.createObjectURL(f);
    tmp.onloadedmetadata = () => { if (tmp.duration && isFinite(tmp.duration)) setDuration(Math.max(5, Math.round(tmp.duration))); URL.revokeObjectURL(tmp.src); };
    setUploading(true);
    try {
      const base64 = await new Promise<string>((resolve, reject) => {
        const r = new FileReader();
        r.onload = () => resolve(String(r.result).split(',')[1]);
        r.onerror = reject;
        r.readAsDataURL(f);
      });
      const res = await api.uploadVideo({ fileName: f.name, fileBase64: base64, contentType: f.type || 'video/mp4' });
      setUploadedUrl(res.url);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Upload failed');
    } finally {
      setUploading(false);
    }
  };

  const togglePreview = (v: Voice) => {
    if (previewing === v.id) { stopPreview(); setPreviewing(null); }
    else { speakPreview(v.preview_text, v.language_code); setPreviewing(v.id); window.setTimeout(() => setPreviewing((p) => (p === v.id ? null : p)), 9000); }
  };

  const canNext = () => {
    if (step === 0) {
      if (sourceType === 'sample') return true;
      if (sourceType === 'url') return urlInput.trim().length > 8;
      return uploadedUrl.length > 0 && !uploading;
    }
    if (step === 1) return target.length > 0;
    if (step === 2) return true;
    return title.trim().length > 1;
  };

  const create = async () => {
    if (!canNext() || creating) return;
    if (cost > balance) { setError('Not enough minutes. Buy more credits to dub this video.'); return; }
    setCreating(true); setError('');
    try {
      const videoUrl = sourceType === 'sample' ? sample.url : sourceType === 'url' ? urlInput.trim() : uploadedUrl;
      const translated = translateSegments(target);
      const project = await api.createProject({
        title: title.trim(), source_language: 'en', target_language: target,
        duration_seconds: duration, credits_used: cost, video_url: videoUrl,
        thumbnail_url: videoUrl, user_email: DEMO_EMAIL,
        voice_id: voiceId, original_transcript: SOURCE_SEGMENTS.join(' '), translated_transcript: translated.join(' '),
      });
      const subs = buildSubtitles(duration, target).map((s) => ({ project_id: project.id, ...s }));
      await api.bulkSubtitles(subs);
      await deduct(cost);
      stopPreview();
      onCreated(project);
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not create dub');
    } finally {
      setCreating(false);
    }
  };

  const selectedVoice = voices.find((v) => v.id === voiceId) || null;

  return (
    <AnimatePresence>
      <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} className='fixed inset-0 z-[60] flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm' onClick={onClose}>
        <motion.div initial={{ scale: 0.95, y: 20 }} animate={{ scale: 1, y: 0 }} exit={{ scale: 0.95, y: 20 }} onClick={(e) => e.stopPropagation()} className='flex max-h-[92vh] w-full max-w-3xl flex-col overflow-hidden rounded-3xl border border-white/10 bg-[#0d0d1c] shadow-2xl'>
          <div className='flex items-center justify-between border-b border-white/10 px-6 py-4'>
            <div>
              <h3 className='text-lg font-bold text-white'>Create a new dub</h3>
              <div className='mt-2 flex items-center gap-1.5'>
                {STEPS.map((s, i) => (
                  <div key={s} className='flex items-center gap-1.5'>
                    <span className={'flex h-6 w-6 items-center justify-center rounded-full text-[11px] font-bold ' + (i < step ? 'bg-emerald-400 text-slate-900' : i === step ? 'bg-gradient-to-r from-violet-500 to-fuchsia-500 text-white' : 'bg-white/10 text-slate-400')}>{i < step ? <Check className='h-3.5 w-3.5' /> : i + 1}</span>
                    <span className={'text-xs font-medium ' + (i === step ? 'text-white' : 'text-slate-500')}>{s}</span>
                    {i < STEPS.length - 1 && <span className='mx-1 h-px w-4 bg-white/15 sm:w-8' />}
                  </div>
                ))}
              </div>
            </div>
            <button onClick={onClose} className='rounded-lg p-2 text-slate-400 hover:bg-white/10 hover:text-white' aria-label='Close'><X className='h-5 w-5' /></button>
          </div>

          <div className='flex-1 overflow-y-auto px-6 py-5'>
            {error && <div className='mb-4 flex items-start gap-2 rounded-xl border border-rose-400/30 bg-rose-400/10 p-3 text-sm text-rose-200'><AlertCircle className='mt-0.5 h-4 w-4 shrink-0' />{error}</div>}

            {step === 0 && (
              <div className='space-y-4'>
                <div className='grid grid-cols-3 gap-2'>
                  <button onClick={() => setSourceType('sample')} className={'flex items-center justify-center gap-2 rounded-xl border py-3 text-sm font-semibold transition ' + (sourceType === 'sample' ? 'border-fuchsia-400/60 bg-fuchsia-500/10 text-white' : 'border-white/10 bg-white/5 text-slate-300 hover:bg-white/10')}><Film className='h-4 w-4' /> Samples</button>
                  <button onClick={() => setSourceType('url')} className={'flex items-center justify-center gap-2 rounded-xl border py-3 text-sm font-semibold transition ' + (sourceType === 'url' ? 'border-fuchsia-400/60 bg-fuchsia-500/10 text-white' : 'border-white/10 bg-white/5 text-slate-300 hover:bg-white/10')}><Link2 className='h-4 w-4' /> URL</button>
                  <button onClick={() => setSourceType('upload')} className={'flex items-center justify-center gap-2 rounded-xl border py-3 text-sm font-semibold transition ' + (sourceType === 'upload' ? 'border-fuchsia-400/60 bg-fuchsia-500/10 text-white' : 'border-white/10 bg-white/5 text-slate-300 hover:bg-white/10')}><Upload className='h-4 w-4' /> Upload</button>
                </div>
                {sourceType === 'sample' && (
                  <div className='grid gap-3 sm:grid-cols-3'>
                    {SAMPLE_SOURCES.map((s) => (
                      <button key={s.id} onClick={() => pickSample(s.id)} className={'overflow-hidden rounded-2xl border text-left transition ' + (sampleId === s.id ? 'border-fuchsia-400/70 ring-2 ring-fuchsia-500/30' : 'border-white/10 hover:border-white/25')}>
                        <div className='relative'>
                          <video src={s.url} muted playsInline preload='metadata' className='aspect-video w-full object-cover' />
                          <span className='absolute left-2 top-2 rounded-md bg-black/70 px-1.5 py-0.5 text-[10px] font-bold text-white'>{s.tag}</span>
                          <span className='absolute bottom-2 right-2 rounded-md bg-black/70 px-1.5 py-0.5 text-[10px] font-semibold text-white'>{formatClock(s.duration)}</span>
                          {sampleId === s.id && <span className='absolute right-2 top-2 flex h-6 w-6 items-center justify-center rounded-full bg-fuchsia-500'><Check className='h-4 w-4 text-white' /></span>}
                        </div>
                        <p className='px-3 py-2.5 text-xs font-semibold text-white'>{s.title}</p>
                      </button>
                    ))}
                  </div>
                )}
                {sourceType === 'url' && (
                  <div className='space-y-3'>
                    <input value={urlInput} onChange={(e) => setUrlInput(e.target.value)} placeholder='https://…/my-video.mp4' className='w-full rounded-xl border border-white/10 bg-white/5 px-4 py-3 text-sm text-white outline-none placeholder:text-slate-500 focus:border-fuchsia-400/60' />
                    <p className='text-xs text-slate-500'>Paste a direct MP4 link. Then tell us the video length so we can reserve the right credits.</p>
                    <div className='flex flex-wrap gap-2'>
                      {LENGTHS.map((L) => (
                        <button key={L} onClick={() => setDuration(L)} className={'rounded-full border px-4 py-2 text-xs font-semibold transition ' + (duration === L ? 'border-fuchsia-400/60 bg-fuchsia-500/15 text-white' : 'border-white/10 text-slate-300 hover:bg-white/10')}>{L < 60 ? L + 's' : (L / 60) + ' min'} · {estimateCredits(L)} credit{estimateCredits(L) > 1 ? 's' : ''}</button>
                      ))}
                    </div>
                  </div>
                )}
                {sourceType === 'upload' && (
                  <div className='space-y-3'>
                    <label className={'flex cursor-pointer flex-col items-center justify-center rounded-2xl border-2 border-dashed px-4 py-10 text-center transition ' + (uploadedUrl ? 'border-emerald-400/50 bg-emerald-400/5' : 'border-white/15 bg-white/[0.03] hover:border-fuchsia-400/50 hover:bg-fuchsia-500/5')}>
                      {uploading ? <Loader2 className='h-8 w-8 animate-spin text-fuchsia-400' /> : <Upload className='h-8 w-8 text-slate-400' />}
                      <span className='mt-3 text-sm font-semibold text-white'>{uploading ? 'Uploading…' : uploadedUrl ? 'Video uploaded — pick another to replace' : 'Drop a video or click to browse'}</span>
                      <span className='mt-1 text-xs text-slate-500'>MP4, WebM or MOV · up to 11MB</span>
                      <input type='file' accept='video/*' className='hidden' onChange={(e) => handleFile(e.target.files?.[0])} />
                    </label>
                    {uploadedUrl && <p className='truncate rounded-xl bg-emerald-400/10 px-4 py-2.5 text-xs text-emerald-200'>✓ Stored securely — {formatClock(duration)} detected</p>}
                  </div>
                )}
              </div>
            )}

            {step === 1 && (
              <div>
                <div className='mb-4 flex items-center gap-3 rounded-2xl border border-white/10 bg-white/5 px-4 py-3 text-sm'>
                  <span className='text-2xl'>🇺🇸</span>
                  <div><p className='font-semibold text-white'>English → pick a target language</p><p className='text-xs text-slate-400'>Source is auto-detected as English · {targets.length} dubbing targets live</p></div>
                </div>
                <div className='grid grid-cols-2 gap-2.5 sm:grid-cols-3'>
                  {targets.map((l) => (
                    <button key={l.code} onClick={() => setTarget(l.code)} className={'rounded-2xl border p-3.5 text-left transition ' + (target === l.code ? 'border-fuchsia-400/70 bg-fuchsia-500/10 ring-2 ring-fuchsia-500/25' : 'border-white/10 bg-white/[0.03] hover:border-white/25 hover:bg-white/5')}>
                      <span className='text-3xl'>{l.flag}</span>
                      <p className='mt-2 text-sm font-bold text-white'>{l.name}</p>
                      <p className='text-xs text-slate-400'>{l.native_name} · {l.speakers}</p>
                    </button>
                  ))}
                </div>
              </div>
            )}

            {step === 2 && (
              <div className='space-y-2.5'>
                <button onClick={() => setVoiceId(null)} className={'flex w-full items-center gap-3 rounded-2xl border p-3.5 text-left transition ' + (voiceId === null ? 'border-fuchsia-400/70 bg-fuchsia-500/10 ring-2 ring-fuchsia-500/25' : 'border-white/10 bg-white/[0.03] hover:border-white/25')}>
                  <span className='flex h-11 w-11 items-center justify-center rounded-xl bg-gradient-to-br from-violet-500 to-cyan-400 text-sm font-bold text-white'>AI</span>
                  <span className='flex-1'><span className='block text-sm font-bold text-white'>Auto-match my voice {target && LANGUAGE_META[target] ? 'in ' + LANGUAGE_META[target].name : ''}</span><span className='block text-xs text-slate-400'>Clone tone and emotion from the source video</span></span>
                  {voiceId === null && <Check className='h-5 w-5 text-fuchsia-300' />}
                </button>
                {filteredVoices.length === 0 && <p className='rounded-xl bg-white/5 px-4 py-3 text-xs text-slate-400'>No dedicated {LANGUAGE_META[target]?.name} artist yet — showing licensed multilingual voices instead.</p>}
                {voiceOptions.map((v) => (
                  <div key={v.id} className={'flex items-center gap-3 rounded-2xl border p-3 transition ' + (voiceId === v.id ? 'border-fuchsia-400/70 bg-fuchsia-500/10' : 'border-white/10 bg-white/[0.03] hover:border-white/25')}>
                    <span className={'flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-gradient-to-br text-sm font-bold text-white ' + v.color}>{v.name.split(' ').map((w) => w[0]).slice(0, 2).join('')}</span>
                    <button onClick={() => togglePreview(v)} aria-label='Preview' className='flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-white/10 text-white transition hover:bg-white/20'>
                      {previewing === v.id ? <Square className='h-3.5 w-3.5 fill-current' /> : <Play className='ml-0.5 h-3.5 w-3.5 fill-current' />}
                    </button>
                    <button onClick={() => setVoiceId(v.id)} className='min-w-0 flex-1 text-left'>
                      <span className='flex items-center gap-1.5 text-sm font-bold text-white'>{v.name} {v.is_verified && <BadgeCheck className='h-4 w-4 text-cyan-300' />}</span>
                      <span className='mt-0.5 flex items-center gap-2 text-xs text-slate-400'><span className='flex items-center gap-1'><Star className='h-3 w-3 fill-amber-300 text-amber-300' />{Number(v.rating).toFixed(1)}</span> {v.accent} · {v.category}</span>
                    </button>
                    {voiceId === v.id && <Check className='h-5 w-5 shrink-0 text-fuchsia-300' />}
                  </div>
                ))}
              </div>
            )}

            {step === 3 && (
              <div className='space-y-4'>
                <div>
                  <label className='mb-1.5 block text-xs font-semibold text-slate-300'>Project title</label>
                  <input value={title} onChange={(e) => setTitle(e.target.value)} placeholder='e.g. Launch video — Hindi dub' className='w-full rounded-xl border border-white/10 bg-white/5 px-4 py-3 text-sm text-white outline-none placeholder:text-slate-500 focus:border-fuchsia-400/60' />
                </div>
                <div className='overflow-hidden rounded-2xl border border-white/10'>
                  <div className='flex items-center justify-between bg-white/5 px-4 py-3 text-sm'><span className='text-slate-400'>Source</span><span className='font-semibold text-white'>{sourceType === 'sample' ? sample.title : sourceType === 'url' ? 'Video URL' : 'Uploaded video'} · {formatClock(duration)}</span></div>
                  <div className='flex items-center justify-between px-4 py-3 text-sm'><span className='text-slate-400'>Route</span><span className='font-semibold text-white'>🇺🇸 English → {LANGUAGE_META[target]?.flag} {LANGUAGE_META[target]?.name}</span></div>
                  <div className='flex items-center justify-between bg-white/5 px-4 py-3 text-sm'><span className='text-slate-400'>Voice</span><span className='font-semibold text-white'>{selectedVoice ? selectedVoice.name + ' (licensed)' : 'Auto-matched AI voice'}</span></div>
                  <div className='flex items-center justify-between px-4 py-3 text-sm'><span className='text-slate-400'>Includes</span><span className='font-semibold text-white'>Dubbed audio + synced subtitles (SRT/VTT)</span></div>
                  <div className='flex items-center justify-between border-t border-fuchsia-400/20 bg-fuchsia-500/10 px-4 py-3 text-sm'><span className='flex items-center gap-1.5 font-semibold text-fuchsia-200'><Zap className='h-4 w-4' />Cost</span><span className='font-bold text-white'>{cost} credit{cost > 1 ? 's' : ''} · balance {balance}</span></div>
                </div>
                {cost > balance && (
                  <div className='rounded-2xl border border-amber-300/30 bg-amber-300/10 p-4 text-sm text-amber-100'>
                    You need {cost - balance} more minute{cost - balance > 1 ? 's' : ''} for this dub. <Link to='/pricing' onClick={onClose} className='font-bold underline underline-offset-2'>Buy credits or subscribe</Link> — it takes 20 seconds.
                  </div>
                )}
              </div>
            )}
          </div>

          <div className='flex items-center justify-between border-t border-white/10 px-6 py-4'>
            <button onClick={() => (step === 0 ? onClose() : setStep(step - 1))} className='flex items-center gap-1.5 rounded-xl px-4 py-2.5 text-sm font-semibold text-slate-300 transition hover:bg-white/10 hover:text-white'>
              {step === 0 ? 'Cancel' : <><ChevronLeft className='h-4 w-4' /> Back</>}
            </button>
            {step < 3 ? (
              <button onClick={() => canNext() && setStep(step + 1)} disabled={!canNext()} className='flex items-center gap-1.5 rounded-xl bg-gradient-to-r from-violet-500 to-fuchsia-500 px-6 py-2.5 text-sm font-bold text-white shadow-lg shadow-fuchsia-500/25 transition hover:brightness-110 disabled:cursor-not-allowed disabled:opacity-40'>Continue <ChevronRight className='h-4 w-4' /></button>
            ) : (
              <button onClick={create} disabled={!canNext() || creating || cost > balance} className='flex items-center gap-2 rounded-xl bg-gradient-to-r from-violet-500 to-fuchsia-500 px-6 py-2.5 text-sm font-bold text-white shadow-lg shadow-fuchsia-500/25 transition hover:brightness-110 disabled:cursor-not-allowed disabled:opacity-40'>
                {creating ? <><Loader2 className='h-4 w-4 animate-spin' /> Creating…</> : <><Play className='h-4 w-4 fill-current' /> Dub my video · {cost} credit{cost > 1 ? 's' : ''}</>}
              </button>
            )}
          </div>
        </motion.div>
      </motion.div>
    </AnimatePresence>
  );
}
