import { useMemo, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { motion } from 'framer-motion';
import {
  AlertTriangle,
  ArrowRight,
  Captions,
  Check,
  ChevronDown,
  Globe,
  Languages,
  Mic,
  ShieldCheck,
  Sparkles,
  Upload,
  Zap,
} from 'lucide-react';
import { api, type Language, type Plan, type Voice } from '../lib/api';
import { LANGUAGE_META, TARGET_LANGUAGE_COUNT } from '../lib/languages';
import { PIPELINE_STAGES } from '../lib/pipeline';
import { useSession } from '../contexts/session-context';
import VoiceCard from '../components/VoiceCard';
import { useEffect } from 'react';

const HERO_TABS = ['hi', 'es', 'ja', 'fr'];

const FAQS = [
  {
    q: 'How do per-minute credits work?',
    a: 'One credit dubs one minute of video, billed against the measured duration of the source media — not a client-supplied estimate. Balances can only change through a verified payment event; nothing in the browser can add or remove minutes.',
  },
  {
    q: 'Are the AI voices licensed, and what about cloned voices?',
    a: 'Every stock voice carries a licence record. Cloned voices are held behind a consent record that names the speaker, is limited to a language, project and purpose, expires, and can be revoked — and a clone may only reproduce the person who consented. Rendered files carry a synthetic-media disclosure in their metadata; that is a tag, not a watermark, and this release has no self-service voice cloning.',
  },
  {
    q: 'How accurate are the translations and subtitles?',
    a: 'We quote the numbers we measured and no others: on clean English speech at 30 seconds, word error rate was 0.315 and subtitle character error rate 0.180 across three repeated runs. Noisy audio scored 0.382; multi-speaker audio is a known weakness (0.538, with number and name recall below our threshold). Every project also reports its own signals — recognition confidence, line timing deviation, loudness — and you can edit any line before exporting.',
  },
  {
    q: 'Which languages can I dub into?',
    a: 'English (US) is the verified release language: it passed every quality threshold we set, including speech recognition accuracy, subtitle timing and loudness. Hindi, Hinglish and Spanish render correctly and pass the audio checks, but their transcription quality is not yet measured on our evaluation set; Japanese is currently slower than real time and is not offered as release quality. The full matrix, including which languages need extra provider configuration, is in the public documentation rather than hidden behind a marketing claim.',
  },
  {
    q: 'What do I get when a dub finishes?',
    a: 'A dubbed video rendered from your original (video stream copied, not re-encoded), the dubbed audio track, and synchronised SRT and WebVTT subtitles generated from the real speech timings.',
  },
  {
    q: 'Can I try it before paying?',
    a: 'Dubbing is enabled only once the speech, translation and voice providers are configured for this deployment. Until then the studio says so plainly instead of simulating a result — and nothing is charged.',
  },
];

export default function Landing() {
  const navigate = useNavigate();
  const { capabilities, authConfigured } = useSession();
  const [langs, setLangs] = useState<Language[]>([]);
  const [voices, setVoices] = useState<Voice[]>([]);
  const [plans, setPlans] = useState<Plan[]>([]);
  const [faq, setFaq] = useState<number | null>(0);
  const [tab, setTab] = useState('hi');

  useEffect(() => {
    let cancelled = false;
    api.getLanguages().then((value) => { if (!cancelled) setLangs(value); }).catch(() => {});
    api.getVoices().then((value) => { if (!cancelled) setVoices(value.slice(0, 3)); }).catch(() => {});
    api.getPlans().then((value) => { if (!cancelled) setPlans(value); }).catch(() => {});
    return () => { cancelled = true; };
  }, []);

  const pipelineLive = capabilities?.pipeline === true;
  const targetLanguages = useMemo(() => langs.filter((language) => language.code !== 'en'), [langs]);

  return (
    <div className='min-h-screen bg-[#07070f]'>
      <section className='relative overflow-hidden'>
        <div className='pointer-events-none absolute -left-40 -top-40 h-[480px] w-[480px] rounded-full bg-violet-600/25 blur-[140px]' />
        <div className='pointer-events-none absolute -right-40 top-20 h-[420px] w-[420px] rounded-full bg-fuchsia-600/20 blur-[140px]' />
        <div className='pointer-events-none absolute left-1/3 top-64 h-[300px] w-[300px] rounded-full bg-cyan-500/10 blur-[120px]' />
        <div className='relative mx-auto grid max-w-7xl items-center gap-12 px-4 pb-16 pt-14 sm:px-6 lg:grid-cols-2 lg:pt-20'>
          <motion.div initial={{ opacity: 0, y: 24 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.6 }}>
            <div className='inline-flex items-center gap-2 rounded-full border border-fuchsia-400/30 bg-fuchsia-500/10 px-3.5 py-1.5 text-xs font-semibold text-fuchsia-200'>
              <Sparkles className='h-3.5 w-3.5' /> {TARGET_LANGUAGE_COUNT} target languages · English verified end to end
            </div>
            <h1 className='mt-5 font-display text-4xl font-bold leading-[1.08] tracking-tight text-white sm:text-5xl lg:text-[3.4rem]'>
              One English video.<br />
              <span className='bg-gradient-to-r from-violet-400 via-fuchsia-400 to-cyan-300 bg-clip-text text-transparent'>A worldwide audience.</span>
            </h1>
            <p className='mt-5 max-w-lg text-base leading-relaxed text-slate-300 sm:text-lg'>
              Dub English video into Hindi, Hinglish and Spanish with licensed AI voices, keeping the original
              background audio and generating subtitles from the real speech timings. Every render is mastered
              to −14 LUFS and checked by seven gates before you can download it.
            </p>
            <div className='mt-7 flex flex-col gap-3 sm:flex-row'>
              <button onClick={() => navigate('/studio')} className='flex items-center justify-center gap-2 rounded-2xl bg-gradient-to-r from-violet-500 to-fuchsia-500 px-7 py-3.5 text-sm font-bold text-white shadow-xl shadow-fuchsia-500/25 transition hover:brightness-110'>
                Open the studio <ArrowRight className='h-4 w-4' />
              </button>
              <button onClick={() => navigate('/voices')} className='flex items-center justify-center gap-2 rounded-2xl border border-white/15 bg-white/5 px-7 py-3.5 text-sm font-bold text-white transition hover:bg-white/10'>
                <Mic className='h-4 w-4' /> Browse the voice library
              </button>
            </div>
            <dl className='mt-8 flex items-center gap-6 text-sm'>
              <div><dt className='text-xs text-slate-400'>Target languages</dt><dd className='font-display text-xl font-bold text-white'>{TARGET_LANGUAGE_COUNT}</dd></div>
              <div className='h-9 w-px bg-white/10' />
              <div><dt className='text-xs text-slate-400'>Billing unit</dt><dd className='font-display text-xl font-bold text-white'>1 min</dd></div>
              <div className='h-9 w-px bg-white/10' />
              <div><dt className='text-xs text-slate-400'>Subtitles</dt><dd className='font-display text-xl font-bold text-white'>SRT + VTT</dd></div>
            </dl>
          </motion.div>

          <motion.div initial={{ opacity: 0, y: 24 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.6, delay: 0.15 }} className='overflow-hidden rounded-3xl border border-white/10 bg-[#0c0c1a]/90 shadow-2xl shadow-black/50'>
            <div className='flex items-center gap-1.5 border-b border-white/10 px-4 py-3'>
              <span className='h-2.5 w-2.5 rounded-full bg-rose-400' /><span className='h-2.5 w-2.5 rounded-full bg-amber-300' /><span className='h-2.5 w-2.5 rounded-full bg-emerald-400' />
              <span className='ml-2 text-xs font-medium text-slate-400'>launch-video.mp4 → {LANGUAGE_META[tab]?.flag} {LANGUAGE_META[tab]?.name} dub</span>
              <span className={'ml-auto flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-bold ' + (pipelineLive ? 'bg-emerald-400/15 text-emerald-300' : 'bg-amber-300/15 text-amber-200')}>
                <span className={'h-1.5 w-1.5 rounded-full ' + (pipelineLive ? 'bg-emerald-300' : 'bg-amber-300')} />
                {pipelineLive ? 'ENGINE READY' : 'ENGINE OFFLINE'}
              </span>
            </div>

            <div className='px-4 py-4'>
              <div className='mb-3 flex gap-1.5'>
                {HERO_TABS.map((code) => (
                  <button key={code} onClick={() => setTab(code)} className={'flex-1 rounded-xl border px-2 py-2 text-xs font-bold transition ' + (tab === code ? 'border-fuchsia-400/60 bg-fuchsia-500/15 text-white' : 'border-white/10 text-slate-400 hover:bg-white/5')}>
                    {LANGUAGE_META[code]?.flag} {LANGUAGE_META[code]?.name}
                  </button>
                ))}
              </div>

              <p className='text-[11px] font-semibold uppercase tracking-wider text-slate-500'>What the {LANGUAGE_META[tab]?.name} pass does</p>
              <ol className='mt-2 space-y-1.5'>
                {PIPELINE_STAGES.slice(0, 5).map((stage) => (
                  <li key={stage.key} className='flex items-start gap-2 text-[13px] leading-snug text-slate-300'>
                    <span className='mt-1 h-1.5 w-1.5 shrink-0 rounded-full bg-gradient-to-r from-violet-400 to-cyan-300' />
                    <span><span className='font-semibold text-white'>{stage.label}.</span> {stage.description}</span>
                  </li>
                ))}
              </ol>

              {!pipelineLive && (
                <div className='mt-4 flex items-start gap-2 rounded-xl border border-amber-300/25 bg-amber-300/10 p-3 text-[12px] leading-relaxed text-amber-100'>
                  <AlertTriangle className='mt-0.5 h-4 w-4 shrink-0' />
                  <span>
                    No dubbing provider is configured on this deployment yet, so no dub can be produced. The studio will
                    say so instead of showing a simulated result, and nothing is charged.
                  </span>
                </div>
              )}
            </div>

            <div className='border-t border-white/10 px-4 py-3 text-[11px] text-slate-500'>
              Illustrative pipeline view — not a generated result.
            </div>
          </motion.div>
        </div>
      </section>

      <section className='border-y border-white/5 bg-white/[0.015]'>
        <div className='mx-auto flex max-w-7xl flex-wrap items-center justify-center gap-x-8 gap-y-2 px-4 py-5 text-center text-xs text-slate-400 sm:px-6'>
          <span className='flex items-center gap-1.5'><ShieldCheck className='h-4 w-4 text-emerald-300' /> Consent recorded per cloned voice</span>
          <span className='flex items-center gap-1.5'><Captions className='h-4 w-4 text-cyan-300' /> Subtitles from measured speech timings</span>
          <span className='flex items-center gap-1.5'><Zap className='h-4 w-4 text-amber-300' /> Balances are server-side only</span>
        </div>
      </section>

      <section className='mx-auto max-w-7xl px-4 py-20 sm:px-6'>
        <div className='flex flex-col items-start justify-between gap-4 sm:flex-row sm:items-end'>
          <div>
            <p className='flex items-center gap-2 text-xs font-bold uppercase tracking-widest text-cyan-300'><Globe className='h-4 w-4' /> {TARGET_LANGUAGE_COUNT} dubbing targets</p>
            <h2 className='mt-2 font-display text-3xl font-bold text-white sm:text-4xl'>Speak your viewer’s first language</h2>
          </div>
          <button onClick={() => navigate('/studio')} className='flex items-center gap-1.5 text-sm font-semibold text-fuchsia-300 hover:text-fuchsia-200'>Open the studio <ArrowRight className='h-4 w-4' /></button>
        </div>
        <div className='mt-8 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6'>
          {targetLanguages.map((language) => (
            <div key={language.code} className='rounded-2xl border border-white/10 bg-white/[0.03] p-4'>
              <span className='text-3xl'>{language.flag}</span>
              <p className='mt-2 text-sm font-bold text-white'>{language.name}</p>
              <p className='text-xs text-slate-400'>{language.native_name}</p>
              <p className='mt-1.5 text-[11px] font-semibold text-slate-500'>{language.voice_count} voice{language.voice_count === 1 ? '' : 's'}</p>
            </div>
          ))}
        </div>
        <div className='mt-6 rounded-3xl border border-white/10 bg-white/[0.02] p-5 sm:p-6'>
          <p className='flex items-center gap-1.5 text-xs font-bold uppercase tracking-widest text-slate-400'>
            <Languages className='h-4 w-4' /> Source → target
          </p>
          <p className='mt-2 text-[15px] leading-relaxed text-slate-300'>
            English source audio is transcribed with word-level timestamps, translated with whole-video context, then
            re-voiced per segment and fitted back into the original timing. We publish no translation or accuracy
            figures until they are measured on your own media.
          </p>
        </div>
      </section>

      <section className='border-y border-white/5 bg-white/[0.015]'>
        <div className='mx-auto max-w-7xl px-4 py-20 sm:px-6'>
          <p className='text-center text-xs font-bold uppercase tracking-widest text-cyan-300'>How it works</p>
          <h2 className='mt-2 text-center font-display text-3xl font-bold text-white sm:text-4xl'>From upload to global in 4 steps</h2>
          <div className='mt-10 grid gap-4 sm:grid-cols-2 lg:grid-cols-4'>
            {[
              { icon: Upload, t: 'Upload your English video', d: 'Direct-to-storage upload, validated with ffprobe: container, codec, duration and resolution are checked server-side.' },
              { icon: Languages, t: 'Translate with context', d: 'Sentence-level segmentation with a glossary, so names, numbers and brand terms survive the translation.' },
              { icon: Mic, t: 'Re-voice the speaker', d: 'A licensed voice — or your own, with recorded consent — performs each segment and is fitted to its time slot.' },
              { icon: Captions, t: 'Mix, mux, publish', d: 'Background audio is preserved, loudness normalised, subtitles generated from the real speech, and the video muxed without re-encoding.' },
            ].map((step, index) => (
              <motion.div key={step.t} initial={{ opacity: 0, y: 16 }} whileInView={{ opacity: 1, y: 0 }} viewport={{ once: true }} transition={{ delay: index * 0.08 }} className='rounded-3xl border border-white/10 bg-[#0c0c1a] p-6'>
                <span className='flex h-11 w-11 items-center justify-center rounded-2xl bg-gradient-to-br from-violet-500 to-fuchsia-500 shadow-lg shadow-fuchsia-500/25'><step.icon className='h-5 w-5 text-white' /></span>
                <p className='mt-4 text-xs font-bold text-slate-500'>STEP {index + 1}</p>
                <h3 className='mt-1 font-display text-lg font-bold text-white'>{step.t}</h3>
                <p className='mt-2 text-sm leading-relaxed text-slate-400'>{step.d}</p>
              </motion.div>
            ))}
          </div>
        </div>
      </section>

      <section className='mx-auto max-w-7xl px-4 py-20 sm:px-6'>
        <div className='flex flex-col items-start justify-between gap-4 sm:flex-row sm:items-end'>
          <div>
            <p className='flex items-center gap-2 text-xs font-bold uppercase tracking-widest text-cyan-300'><ShieldCheck className='h-4 w-4' /> Licensed voice library</p>
            <h2 className='mt-2 font-display text-3xl font-bold text-white sm:text-4xl'>Voices with a licence record</h2>
          </div>
          <button onClick={() => navigate('/voices')} className='flex items-center gap-1.5 text-sm font-semibold text-fuchsia-300 hover:text-fuchsia-200'>Browse all voices <ArrowRight className='h-4 w-4' /></button>
        </div>
        <div className='mt-8 grid gap-4 md:grid-cols-3'>
          {voices.map((voice) => <VoiceCard key={voice.id} voice={voice} onUse={() => navigate('/voices')} />)}
        </div>
        <p className='mt-4 text-center text-xs text-slate-500'>
          Previews play through your browser’s speech engine — not the licensed voice — until the voice provider is configured.
        </p>
      </section>

      <section className='mx-auto w-full max-w-7xl px-4 py-14 sm:px-6' data-testid='limitations'>
        <div className='rounded-3xl border border-white/10 bg-white/[0.02] p-7'>
          <h2 className='font-display text-2xl font-bold text-white'>What this release does not do</h2>
          <p className='mt-2 max-w-3xl text-sm text-slate-400'>
            A product page that only lists strengths is a product page you cannot plan with. These are the
            limitations recorded in the release audit, in the terms a buyer needs.
          </p>
          <ul className='mt-5 grid gap-3 text-sm text-slate-300 sm:grid-cols-2'>
            {[
              'English (US) is the verified release language. Hindi, Hinglish and Spanish render correctly but their transcription quality is not yet measured against our evaluation set.',
              'Japanese renders but is slower than real time (1.85–1.89× clip length against a 1.6× threshold), so it is not release quality.',
              'Multi-speaker audio is a weakness: number recall 0.50 and name recall 0.67 against a 0.80 threshold.',
              'Dense educational narration fails the word-error threshold (0.676 against 0.60).',
              'There is no lip-sync or face re-animation, and no self-service voice cloning.',
              'There is no scheduled retention purge: deleting a project flags it immediately, and object storage is emptied by an operator after 30 days.',
            ].map((item) => (
              <li key={item} className='flex items-start gap-2 rounded-xl border border-white/5 bg-white/[0.02] p-3'>
                <span className='mt-[3px] h-1.5 w-1.5 shrink-0 rounded-full bg-amber-300' /> {item}
              </li>
            ))}
          </ul>
        </div>
      </section>

      <section className='border-y border-white/5 bg-white/[0.015]'>
        <div className='mx-auto grid max-w-7xl items-center gap-10 px-4 py-20 sm:px-6 lg:grid-cols-2'>
          <div className='relative overflow-hidden rounded-3xl border border-fuchsia-400/20 bg-gradient-to-br from-violet-600/25 via-[#12102a] to-cyan-600/15 p-8'>
            <div className='pointer-events-none absolute -left-16 -top-16 h-48 w-48 rounded-full bg-fuchsia-500/20 blur-[80px]' />
            <ShieldCheck className='relative h-10 w-10 text-emerald-300' />
            <h3 className='relative mt-4 font-display text-2xl font-bold text-white'>Consent, provenance and control</h3>
            <ul className='relative mt-4 space-y-3 text-sm text-slate-300'>
              {[
                'Cloned voices require a consent record that names the speaker, scopes the use and can be revoked.',
                'Rendered files carry a synthetic-media disclosure in their metadata (a tag, not a watermark).',
                'Uploads require an ownership attestation before a job is accepted.',
                'Payments are handled by a hosted checkout — this app never sees card data.',
                'Balances are derived from a server-side ledger written only by verified payment events.',
              ].map((item) => (
                <li key={item} className='flex items-start gap-2'>
                  <Check className='mt-0.5 h-4 w-4 shrink-0 text-emerald-300' /> {item}
                </li>
              ))}
            </ul>
          </div>
          <div>
            <p className='text-xs font-bold uppercase tracking-widest text-cyan-300'>Built for creators, educators, podcasters</p>
            <h2 className='mt-2 font-display text-3xl font-bold text-white sm:text-4xl'>Your next million viewers don’t speak English</h2>
            <div className='mt-6 space-y-4'>
              {[
                'Hindi is our fastest-growing dub target, with a large pool of licensed voices.',
                'Japanese and Korean audiences reward native-feeling delivery.',
                'Spanish covers 20+ countries with one dub and one subtitle file.',
                'Every dub ships with editable SRT and WebVTT captions generated from measured timings.',
              ].map((item) => (
                <div key={item} className='flex items-start gap-3 text-[15px] text-slate-200'>
                  <span className='mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-emerald-400/15'><Check className='h-3.5 w-3.5 text-emerald-300' /></span>
                  {item}
                </div>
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
          {plans.map((plan) => (
            <div key={plan.id} className={'rounded-3xl border p-6 text-center ' + (plan.popular ? 'border-fuchsia-400/50 bg-gradient-to-b from-fuchsia-500/15 to-transparent' : 'border-white/10 bg-white/[0.03]')}>
              {plan.popular && <span className='mb-2 inline-block rounded-full bg-gradient-to-r from-violet-500 to-fuchsia-500 px-3 py-0.5 text-[11px] font-bold text-white'>MOST POPULAR</span>}
              <h3 className='font-display text-lg font-bold text-white'>{plan.name}</h3>
              <p className='mt-1 text-3xl font-bold text-white'>${Number(plan.price_monthly)}<span className='text-sm font-medium text-slate-400'>/mo</span></p>
              <p className='mt-1 flex items-center justify-center gap-1 text-sm text-slate-300'><Zap className='h-4 w-4 text-amber-300' />{plan.credits_per_month} min / month</p>
              <button onClick={() => navigate('/pricing')} className={'mt-5 w-full rounded-xl py-2.5 text-sm font-bold transition ' + (plan.popular ? 'bg-gradient-to-r from-violet-500 to-fuchsia-500 text-white hover:brightness-110' : 'bg-white/10 text-white hover:bg-white/15')}>{plan.cta}</button>
            </div>
          ))}
        </div>
        <p className='mt-4 text-center text-sm text-slate-400'>
          Just need one video? <button onClick={() => navigate('/pricing')} className='font-semibold text-fuchsia-300 hover:text-fuchsia-200'>Top-up packs are on the pricing page.</button>
        </p>
      </section>

      <section className='mx-auto max-w-3xl px-4 py-20 sm:px-6'>
        <h2 className='text-center font-display text-3xl font-bold text-white'>Questions, answered</h2>
        <div className='mt-8 space-y-2.5'>
          {FAQS.map((item, index) => (
            <div key={item.q} className='overflow-hidden rounded-2xl border border-white/10 bg-white/[0.03]'>
              <button onClick={() => setFaq(faq === index ? null : index)} className='flex w-full items-center justify-between gap-4 px-5 py-4 text-left text-[15px] font-semibold text-white'>
                {item.q}
                <ChevronDown className={'h-5 w-5 shrink-0 text-slate-400 transition ' + (faq === index ? 'rotate-180' : '')} />
              </button>
              {faq === index && <p className='px-5 pb-5 text-sm leading-relaxed text-slate-300'>{item.a}</p>}
            </div>
          ))}
        </div>
      </section>

      <section className='mx-auto max-w-7xl px-4 pb-24 sm:px-6'>
        <div className='relative overflow-hidden rounded-[2rem] border border-fuchsia-400/20 bg-gradient-to-br from-violet-600/30 via-[#12102a] to-cyan-600/20 px-6 py-14 text-center sm:px-12'>
          <div className='pointer-events-none absolute -left-20 -top-20 h-64 w-64 rounded-full bg-fuchsia-500/25 blur-[100px]' />
          <div className='pointer-events-none absolute -bottom-20 -right-20 h-64 w-64 rounded-full bg-cyan-400/20 blur-[100px]' />
          <h2 className='relative font-display text-3xl font-bold text-white sm:text-4xl'>Your voice, in every language.</h2>
          <p className='relative mx-auto mt-3 max-w-xl text-[15px] text-slate-300'>
            {pipelineLive
              ? 'The dubbing engine is live on this deployment. Start with the minutes already in your wallet.'
              : authConfigured
                ? 'Sign in to see your balance. Dubbing unlocks as soon as the speech, translation and voice providers are configured.'
                : 'This deployment has no authentication or dubbing provider configured yet — the studio explains exactly what is missing.'}
          </p>
          <div className='relative mt-7 flex flex-col justify-center gap-3 sm:flex-row'>
            <button onClick={() => navigate('/studio')} className='flex items-center justify-center gap-2 rounded-2xl bg-gradient-to-r from-violet-500 to-fuchsia-500 px-8 py-3.5 text-sm font-bold text-white shadow-xl shadow-fuchsia-500/30 transition hover:brightness-110'>Open the studio <ArrowRight className='h-4 w-4' /></button>
            <button onClick={() => navigate('/voices')} className='rounded-2xl border border-white/20 bg-white/5 px-8 py-3.5 text-sm font-bold text-white transition hover:bg-white/10'>Hear the voices</button>
          </div>
        </div>
      </section>
    </div>
  );
}
