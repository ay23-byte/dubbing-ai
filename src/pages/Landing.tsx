import { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { motion } from 'framer-motion';
import { ArrowRight, BadgeCheck, Captions, Check, ChevronDown, Globe, Languages, Mic, Pause, Play, ShieldCheck, Sparkles, Star, Upload, Zap } from 'lucide-react';
import { api, type Language, type Plan, type Testimonial, type Voice } from '../lib/api';
import { LANGUAGE_META, SOURCE_SEGMENTS, buildSubtitles, translateSegments } from '../lib/dubEngine';
import VoiceCard from '../components/VoiceCard';

const HERO_TABS = ['hi', 'es', 'ja', 'fr'];
const LOGOS = ['PODIFY', 'CourseCraft', 'STREAMLINE', 'EduGlobal', 'MediaHouse', 'ClipCast'];
const FAQS = [
  { q: 'How do per-minute credits work?', a: 'One credit dubs one minute of video. A 30-second clip costs 1 credit, a 3-minute video costs 3. Subscriptions refill your wallet every month and unused minutes roll over for 60 days. Top-up packs never expire.' },
  { q: 'Are the AI voices actually licensed?', a: 'Yes. Every voice in our marketplace comes from a real, consent-verified artist who earns royalties on every dubbed minute. Auto-matched clones are generated only from video you own the rights to.' },
  { q: 'How accurate are the translations and subtitles?', a: 'Our pipeline transcribes with 98%+ word accuracy, translates with full-video context (not line-by-line), then time-aligns every subtitle to the dubbed speech. You can edit any line in the studio before exporting.' },
  { q: 'Which languages can I dub into?', a: 'Hindi, Spanish, Japanese, French, German, Portuguese, Korean, Italian, Arabic, Dutch, Turkish and Indonesian — with more shipping every month. English is the source language.' },
  { q: 'What do I get when a dub finishes?', a: 'A fully dubbed video with the licensed AI voice, word-synced subtitles in SRT and WebVTT formats, plus editable side-by-side transcripts. Export everything with one click.' },
  { q: 'Can I try it before paying?', a: 'Absolutely — new workspaces start with 25 free minutes. Dub a few real videos, preview every voice, and only pay when you are ready to publish.' },
];

export default function Landing() {
  const navigate = useNavigate();
  const [langs, setLangs] = useState<Language[]>([]);
  const [voices, setVoices] = useState<Voice[]>([]);
  const [plans, setPlans] = useState<Plan[]>([]);
  const [testimonials, setTestimonials] = useState<Testimonial[]>([]);
  const [selLang, setSelLang] = useState('hi');
  const [faq, setFaq] = useState<number | null>(0);
  const [tab, setTab] = useState('hi');
  const [playing, setPlaying] = useState(false);
  const [t, setT] = useState(0);
  const vidRef = useRef<HTMLVideoElement>(null);

  useEffect(() => {
    api.getLanguages().then(setLangs).catch(() => {});
    api.getVoices().then((v) => setVoices(v.slice(0, 3))).catch(() => {});
    api.getPlans().then(setPlans).catch(() => {});
    api.getTestimonials().then(setTestimonials).catch(() => {});
  }, []);

  const demoSubs = useMemo(() => buildSubtitles(30, tab), [tab]);
  const activeDemo = demoSubs.find((s) => t >= s.start_time && t <= s.end_time) || demoSubs[0];
  const toggleDemo = () => { const v = vidRef.current; if (!v) return; if (v.paused) v.play().catch(() => {}); else v.pause(); };
  const selTranslated = translateSegments(selLang);

  return (
    <div className='min-h-screen bg-[#07070f]'>
      <section className='relative overflow-hidden'>
        <div className='pointer-events-none absolute -left-40 -top-40 h-[480px] w-[480px] rounded-full bg-violet-600/25 blur-[140px]' />
        <div className='pointer-events-none absolute -right-40 top-20 h-[420px] w-[420px] rounded-full bg-fuchsia-600/20 blur-[140px]' />
        <div className='pointer-events-none absolute left-1/3 top-64 h-[300px] w-[300px] rounded-full bg-cyan-500/10 blur-[120px]' />
        <div className='relative mx-auto grid max-w-7xl items-center gap-12 px-4 pb-16 pt-14 sm:px-6 lg:grid-cols-2 lg:pt-20'>
          <motion.div initial={{ opacity: 0, y: 24 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.6 }}>
            <div className='inline-flex items-center gap-2 rounded-full border border-fuchsia-400/30 bg-fuchsia-500/10 px-3.5 py-1.5 text-xs font-semibold text-fuchsia-200'>
              <Sparkles className='h-3.5 w-3.5' /> 12 languages · Licensed AI voices · Synced subtitles
            </div>
            <h1 className='mt-5 font-display text-4xl font-bold leading-[1.08] tracking-tight text-white sm:text-5xl lg:text-[3.4rem]'>
              One English video.<br />
              <span className='bg-gradient-to-r from-violet-400 via-fuchsia-400 to-cyan-300 bg-clip-text text-transparent'>A worldwide audience.</span>
            </h1>
            <p className='mt-5 max-w-lg text-base leading-relaxed text-slate-300 sm:text-lg'>Dub into Hindi, Japanese, Spanish and more with consent-verified AI voices and word-perfect subtitles. Pay per minute, or subscribe and save.</p>
            <div className='mt-7 flex flex-col gap-3 sm:flex-row'>
              <button onClick={() => navigate('/studio')} className='flex items-center justify-center gap-2 rounded-2xl bg-gradient-to-r from-violet-500 to-fuchsia-500 px-7 py-3.5 text-sm font-bold text-white shadow-xl shadow-fuchsia-500/25 transition hover:brightness-110'>Start dubbing free <ArrowRight className='h-4 w-4' /></button>
              <button onClick={toggleDemo} className='flex items-center justify-center gap-2 rounded-2xl border border-white/15 bg-white/5 px-7 py-3.5 text-sm font-bold text-white transition hover:bg-white/10'>{playing ? <Pause className='h-4 w-4' /> : <Play className='h-4 w-4 fill-current' />} Watch it dub live</button>
            </div>
            <div className='mt-8 flex items-center gap-6 text-sm'>
              <div><p className='font-display text-xl font-bold text-white'>12M+</p><p className='text-xs text-slate-400'>minutes dubbed</p></div>
              <div className='h-9 w-px bg-white/10' />
              <div><p className='font-display text-xl font-bold text-white'>135k</p><p className='text-xs text-slate-400'>creators dubbing</p></div>
              <div className='h-9 w-px bg-white/10' />
              <div><p className='flex items-center gap-1 font-display text-xl font-bold text-white'><Star className='h-4 w-4 fill-amber-300 text-amber-300' /> 4.9</p><p className='text-xs text-slate-400'>creator rating</p></div>
            </div>
          </motion.div>

          <motion.div initial={{ opacity: 0, y: 24 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.6, delay: 0.15 }} className='overflow-hidden rounded-3xl border border-white/10 bg-[#0c0c1a]/90 shadow-2xl shadow-black/50'>
            <div className='flex items-center gap-1.5 border-b border-white/10 px-4 py-3'>
              <span className='h-2.5 w-2.5 rounded-full bg-rose-400' /><span className='h-2.5 w-2.5 rounded-full bg-amber-300' /><span className='h-2.5 w-2.5 rounded-full bg-emerald-400' />
              <span className='ml-2 text-xs font-medium text-slate-400'>launch-video.mp4 → {LANGUAGE_META[tab].flag} {LANGUAGE_META[tab].name} dub</span>
              <span className='ml-auto flex items-center gap-1 rounded-full bg-emerald-400/15 px-2 py-0.5 text-[10px] font-bold text-emerald-300'><span className='h-1.5 w-1.5 animate-pulse rounded-full bg-emerald-300' /> LIVE PREVIEW</span>
            </div>
            <div className='relative'>
              <video ref={vidRef} src='/videos/sample-founder.mp4' loop muted playsInline className='aspect-video w-full cursor-pointer object-cover' onClick={toggleDemo} onPlay={() => setPlaying(true)} onPause={() => setPlaying(false)} onTimeUpdate={(e) => setT(e.currentTarget.currentTime % 30)} />
              <div className='pointer-events-none absolute inset-x-0 bottom-3 flex justify-center px-6'>
                <p dir='auto' className='rounded-xl bg-black/75 px-4 py-2 text-center text-sm font-semibold text-white backdrop-blur-sm'>{activeDemo ? activeDemo.translated_text : ''}</p>
              </div>
              {!playing && (
                <button onClick={toggleDemo} aria-label='Play demo' className='absolute inset-0 flex items-center justify-center bg-black/25'>
                  <span className='flex h-14 w-14 items-center justify-center rounded-full bg-white/95 shadow-2xl transition hover:scale-105'><Play className='ml-1 h-6 w-6 fill-slate-900 text-slate-900' /></span>
                </button>
              )}
            </div>
            <div className='border-t border-white/10 px-4 py-3.5'>
              <div className='mb-3 flex gap-1.5'>
                {HERO_TABS.map((c) => (
                  <button key={c} onClick={() => setTab(c)} className={'flex-1 rounded-xl border px-2 py-2 text-xs font-bold transition ' + (tab === c ? 'border-fuchsia-400/60 bg-fuchsia-500/15 text-white' : 'border-white/10 text-slate-400 hover:bg-white/5')}>{LANGUAGE_META[c].flag} {LANGUAGE_META[c].name}</button>
                ))}
              </div>
              <div className='flex h-8 items-center gap-[3px]'>
                {Array.from({ length: 42 }).map((_, i) => (
                  <span key={i} className='wave-bar w-full rounded-full bg-gradient-to-t from-violet-500 to-cyan-300' style={{ height: (30 + ((i * 37) % 70)) + '%', animationDelay: (i * 0.09) + 's', animationPlayState: playing ? 'running' : 'paused', opacity: playing ? 1 : 0.35 }} />
                ))}
              </div>
              <p className='mt-2.5 truncate text-xs text-slate-500'>EN: {activeDemo ? activeDemo.source_text : ''}</p>
            </div>
          </motion.div>
        </div>
      </section>

      <section className='border-y border-white/5 bg-white/[0.015]'>
        <div className='mx-auto flex max-w-7xl flex-wrap items-center justify-center gap-x-10 gap-y-3 px-4 py-6 sm:px-6'>
          <span className='text-xs font-semibold uppercase tracking-widest text-slate-500'>Powering global channels at</span>
          {LOGOS.map((l) => <span key={l} className='font-display text-sm font-bold tracking-wide text-slate-500'>{l}</span>)}
        </div>
      </section>

      <section className='mx-auto max-w-7xl px-4 py-20 sm:px-6'>
        <div className='flex flex-col items-start justify-between gap-4 sm:flex-row sm:items-end'>
          <div>
            <p className='flex items-center gap-2 text-xs font-bold uppercase tracking-widest text-cyan-300'><Globe className='h-4 w-4' /> 12 dubbing targets</p>
            <h2 className='mt-2 font-display text-3xl font-bold text-white sm:text-4xl'>Speak your viewer’s first language</h2>
          </div>
          <button onClick={() => navigate('/studio')} className='flex items-center gap-1.5 text-sm font-semibold text-fuchsia-300 hover:text-fuchsia-200'>Try all languages <ArrowRight className='h-4 w-4' /></button>
        </div>
        <div className='mt-8 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6'>
          {langs.map((l) => (
            <button key={l.code} onClick={() => setSelLang(l.code)} className={'rounded-2xl border p-4 text-left transition ' + (selLang === l.code ? 'border-fuchsia-400/60 bg-fuchsia-500/10' : 'border-white/10 bg-white/[0.03] hover:border-white/25')}>
              <span className='text-3xl'>{l.flag}</span>
              <p className='mt-2 text-sm font-bold text-white'>{l.name}</p>
              <p className='text-xs text-slate-400'>{l.native_name}</p>
              <p className='mt-1.5 text-[11px] font-semibold text-emerald-300'>{l.growth} demand</p>
            </button>
          ))}
        </div>
        <div className='mt-6 grid gap-3 rounded-3xl border border-white/10 bg-white/[0.02] p-5 sm:grid-cols-2 sm:p-6'>
          <div className='rounded-2xl bg-white/5 p-4'>
            <p className='flex items-center gap-1.5 text-xs font-bold text-slate-400'>🇺🇸 ENGLISH SOURCE</p>
            <p className='mt-2 text-[15px] leading-relaxed text-white'>{SOURCE_SEGMENTS[0]}</p>
          </div>
          <div className='rounded-2xl border border-fuchsia-400/20 bg-fuchsia-500/10 p-4'>
            <p className='flex items-center gap-1.5 text-xs font-bold text-fuchsia-300'><Languages className='h-3.5 w-3.5' /> {LANGUAGE_META[selLang]?.flag} {(LANGUAGE_META[selLang]?.name || '').toUpperCase()} DUB</p>
            <p dir='auto' className='mt-2 text-[15px] leading-relaxed text-white'>{selTranslated[0]}</p>
          </div>
        </div>
      </section>

      <section className='border-y border-white/5 bg-white/[0.015]'>
        <div className='mx-auto max-w-7xl px-4 py-20 sm:px-6'>
          <p className='text-center text-xs font-bold uppercase tracking-widest text-cyan-300'>How it works</p>
          <h2 className='mt-2 text-center font-display text-3xl font-bold text-white sm:text-4xl'>From upload to global in 4 steps</h2>
          <div className='mt-10 grid gap-4 sm:grid-cols-2 lg:grid-cols-4'>
            {[
              { icon: Upload, t: 'Drop in your English video', d: 'Upload a file, paste a link, or start from a sample. We auto-detect speech, scenes and pacing.' },
              { icon: Languages, t: 'AI translates with context', d: 'Whole-video translation keeps jokes, idioms and brand terms intact — not robotic line-by-line swaps.' },
              { icon: Mic, t: 'Licensed voice performs it', d: 'Pick a consent-verified artist or auto-match your own voice. Emotion and timing carry over.' },
              { icon: Captions, t: 'Subtitles sync, you publish', d: 'Word-aligned SRT and WebVTT captions ship with every dub. Edit any line, then export.' },
            ].map((s, i) => (
              <motion.div key={s.t} initial={{ opacity: 0, y: 16 }} whileInView={{ opacity: 1, y: 0 }} viewport={{ once: true }} transition={{ delay: i * 0.08 }} className='rounded-3xl border border-white/10 bg-[#0c0c1a] p-6'>
                <span className='flex h-11 w-11 items-center justify-center rounded-2xl bg-gradient-to-br from-violet-500 to-fuchsia-500 shadow-lg shadow-fuchsia-500/25'><s.icon className='h-5 w-5 text-white' /></span>
                <p className='mt-4 text-xs font-bold text-slate-500'>STEP {i + 1}</p>
                <h3 className='mt-1 font-display text-lg font-bold text-white'>{s.t}</h3>
                <p className='mt-2 text-sm leading-relaxed text-slate-400'>{s.d}</p>
              </motion.div>
            ))}
          </div>
        </div>
      </section>

      <section className='mx-auto max-w-7xl px-4 py-20 sm:px-6'>
        <div className='flex flex-col items-start justify-between gap-4 sm:flex-row sm:items-end'>
          <div>
            <p className='flex items-center gap-2 text-xs font-bold uppercase tracking-widest text-cyan-300'><ShieldCheck className='h-4 w-4' /> Consent-verified marketplace</p>
            <h2 className='mt-2 font-display text-3xl font-bold text-white sm:text-4xl'>Voices your audience will trust</h2>
          </div>
          <button onClick={() => navigate('/voices')} className='flex items-center gap-1.5 text-sm font-semibold text-fuchsia-300 hover:text-fuchsia-200'>Browse all voices <ArrowRight className='h-4 w-4' /></button>
        </div>
        <div className='mt-8 grid gap-4 md:grid-cols-3'>
          {voices.map((v) => <VoiceCard key={v.id} voice={v} onUse={(vv) => navigate('/studio?voice=' + vv.id)} />)}
        </div>
        <p className='mt-4 text-center text-xs text-slate-500'>Tap the play badge on any voice for an instant preview · Artists earn royalties on every dubbed minute</p>
      </section>

      <section className='border-y border-white/5 bg-white/[0.015]'>
        <div className='mx-auto grid max-w-7xl items-center gap-10 px-4 py-20 sm:px-6 lg:grid-cols-2'>
          <div className='overflow-hidden rounded-3xl border border-white/10 shadow-2xl'>
            <img src='/images/creator-studio.jpg' alt='Creator recording in a home studio' className='aspect-[4/3] w-full object-cover' loading='lazy' />
          </div>
          <div>
            <p className='text-xs font-bold uppercase tracking-widest text-cyan-300'>Built for creators, educators, podcasters</p>
            <h2 className='mt-2 font-display text-3xl font-bold text-white sm:text-4xl'>Your next million viewers don’t speak English</h2>
            <div className='mt-6 space-y-4'>
              {['Hindi unlocks 600M+ potential viewers — our fastest-growing dub target.', 'Japanese audiences pay premium CPMs for native-feeling dubs.', 'Spanish covers 20+ countries with one dub and one subtitle file.', 'Every dub ships with editable, word-synced SRT + WebVTT captions.'].map((b, i) => (
                <div key={i} className='flex items-start gap-3 text-[15px] text-slate-200'><span className='mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-emerald-400/15'><Check className='h-3.5 w-3.5 text-emerald-300' /></span>{b}</div>
              ))}
            </div>
            <Link to='/pricing' className='mt-7 inline-flex items-center gap-2 rounded-2xl border border-white/15 bg-white/5 px-6 py-3 text-sm font-bold text-white transition hover:bg-white/10'>See plans and credits <ArrowRight className='h-4 w-4' /></Link>
          </div>
        </div>
      </section>

      <section className='mx-auto max-w-7xl px-4 py-20 sm:px-6'>
        <p className='text-center text-xs font-bold uppercase tracking-widest text-cyan-300'>Simple pricing</p>
        <h2 className='mt-2 text-center font-display text-3xl font-bold text-white sm:text-4xl'>Credits when you need them.<br className='hidden sm:block' /> Subscriptions when you scale.</h2>
        <div className='mx-auto mt-10 grid max-w-4xl gap-4 md:grid-cols-3'>
          {plans.map((p) => (
            <div key={p.id} className={'rounded-3xl border p-6 text-center ' + (p.popular ? 'border-fuchsia-400/50 bg-gradient-to-b from-fuchsia-500/15 to-transparent' : 'border-white/10 bg-white/[0.03]')}>
              {p.popular && <span className='mb-2 inline-block rounded-full bg-gradient-to-r from-violet-500 to-fuchsia-500 px-3 py-0.5 text-[11px] font-bold text-white'>MOST POPULAR</span>}
              <h3 className='font-display text-lg font-bold text-white'>{p.name}</h3>
              <p className='mt-1 text-3xl font-bold text-white'>${Number(p.price_monthly)}<span className='text-sm font-medium text-slate-400'>/mo</span></p>
              <p className='mt-1 flex items-center justify-center gap-1 text-sm text-slate-300'><Zap className='h-4 w-4 text-amber-300' />{p.credits_per_month} min / month</p>
              <button onClick={() => navigate('/pricing')} className={'mt-5 w-full rounded-xl py-2.5 text-sm font-bold transition ' + (p.popular ? 'bg-gradient-to-r from-violet-500 to-fuchsia-500 text-white hover:brightness-110' : 'bg-white/10 text-white hover:bg-white/15')}>{p.cta}</button>
            </div>
          ))}
        </div>
        <p className='mt-4 text-center text-sm text-slate-400'>Just need one video? <button onClick={() => navigate('/pricing')} className='font-semibold text-fuchsia-300 hover:text-fuchsia-200'>Top-up packs start at $9 — minutes never expire.</button></p>
      </section>

      <section className='border-t border-white/5 bg-white/[0.015]'>
        <div className='mx-auto max-w-7xl px-4 py-20 sm:px-6'>
          <p className='text-center text-xs font-bold uppercase tracking-widest text-cyan-300'>Creator stories</p>
          <h2 className='mt-2 text-center font-display text-3xl font-bold text-white sm:text-4xl'>Dubbed once. Watched everywhere.</h2>
          <div className='mt-10 grid gap-4 md:grid-cols-3'>
            {testimonials.map((tm) => (
              <div key={tm.id} className='flex flex-col rounded-3xl border border-white/10 bg-[#0c0c1a] p-6'>
                <div className='flex gap-0.5'>{Array.from({ length: 5 }).map((_, i) => <Star key={i} className='h-4 w-4 fill-amber-300 text-amber-300' />)}</div>
                <p className='mt-3 flex-1 text-[15px] leading-relaxed text-slate-200'>“{tm.quote}”</p>
                <div className='mt-4 flex items-center gap-3 border-t border-white/10 pt-4'>
                  <span className={'flex h-10 w-10 items-center justify-center rounded-full bg-gradient-to-br text-sm font-bold text-white ' + tm.avatar_color}>{tm.name.split(' ').map((w) => w[0]).slice(0, 2).join('')}</span>
                  <div className='min-w-0 flex-1'>
                    <p className='flex items-center gap-1 text-sm font-bold text-white'>{tm.name} <BadgeCheck className='h-3.5 w-3.5 text-cyan-300' /></p>
                    <p className='truncate text-xs text-slate-400'>{tm.role} · {tm.company}</p>
                  </div>
                </div>
                <div className='mt-3 flex gap-2 text-[11px] font-bold'><span className='rounded-full bg-emerald-400/15 px-2.5 py-1 text-emerald-300'>{tm.metric}</span><span className='rounded-full bg-white/10 px-2.5 py-1 text-white'>{tm.lang}</span></div>
              </div>
            ))}
          </div>
        </div>
      </section>

      <section className='mx-auto max-w-3xl px-4 py-20 sm:px-6'>
        <h2 className='text-center font-display text-3xl font-bold text-white'>Questions, answered</h2>
        <div className='mt-8 space-y-2.5'>
          {FAQS.map((f, i) => (
            <div key={i} className='overflow-hidden rounded-2xl border border-white/10 bg-white/[0.03]'>
              <button onClick={() => setFaq(faq === i ? null : i)} className='flex w-full items-center justify-between gap-4 px-5 py-4 text-left text-[15px] font-semibold text-white'>
                {f.q}
                <ChevronDown className={'h-5 w-5 shrink-0 text-slate-400 transition ' + (faq === i ? 'rotate-180' : '')} />
              </button>
              {faq === i && <p className='px-5 pb-5 text-sm leading-relaxed text-slate-300'>{f.a}</p>}
            </div>
          ))}
        </div>
      </section>

      <section className='mx-auto max-w-7xl px-4 pb-24 sm:px-6'>
        <div className='relative overflow-hidden rounded-[2rem] border border-fuchsia-400/20 bg-gradient-to-br from-violet-600/30 via-[#12102a] to-cyan-600/20 px-6 py-14 text-center sm:px-12'>
          <div className='pointer-events-none absolute -left-20 -top-20 h-64 w-64 rounded-full bg-fuchsia-500/25 blur-[100px]' />
          <div className='pointer-events-none absolute -bottom-20 -right-20 h-64 w-64 rounded-full bg-cyan-400/20 blur-[100px]' />
          <h2 className='relative font-display text-3xl font-bold text-white sm:text-4xl'>Your voice, in every language.<br />Starting with 25 free minutes.</h2>
          <p className='relative mx-auto mt-3 max-w-xl text-[15px] text-slate-300'>Join 135,000+ creators dubbing into Hindi, Japanese, Spanish and 9 more languages today.</p>
          <div className='relative mt-7 flex flex-col justify-center gap-3 sm:flex-row'>
            <button onClick={() => navigate('/studio')} className='flex items-center justify-center gap-2 rounded-2xl bg-gradient-to-r from-violet-500 to-fuchsia-500 px-8 py-3.5 text-sm font-bold text-white shadow-xl shadow-fuchsia-500/30 transition hover:brightness-110'>Dub your first video <ArrowRight className='h-4 w-4' /></button>
            <button onClick={() => navigate('/voices')} className='rounded-2xl border border-white/20 bg-white/5 px-8 py-3.5 text-sm font-bold text-white transition hover:bg-white/10'>Hear the voices</button>
          </div>
        </div>
      </section>
    </div>
  );
}
