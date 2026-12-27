import { useEffect, useState } from 'react';
import { ArrowRight, BadgeCheck, Play, ShieldCheck, Square, Star } from 'lucide-react';
import type { Voice } from '../lib/api';
import { BCP47, LANGUAGE_META, VOICE_ONLY_LANGUAGE_META } from '../lib/languages';
import { speakBrowserPreview, stopBrowserPreview } from '../lib/preview';

interface Props { voice: Voice; onUse?: (v: Voice) => void; }

function formatUses(n: number): string {
  if (n >= 1000) return (n / 1000).toFixed(1).replace('.0', '') + 'k';
  return String(n);
}

export default function VoiceCard({ voice, onUse }: Props) {
  const [playing, setPlaying] = useState(false);
  const meta = LANGUAGE_META[voice.language_code] ?? VOICE_ONLY_LANGUAGE_META[voice.language_code];
  const initials = voice.name.split(' ').map((w) => w[0]).slice(0, 2).join('');

  useEffect(() => () => { if (playing) stopBrowserPreview(); }, [playing]);

  const toggle = () => {
    if (playing) { stopBrowserPreview(); setPlaying(false); }
    else { speakBrowserPreview(voice.preview_text, voice.language_code, BCP47); setPlaying(true); window.setTimeout(() => setPlaying(false), 9000); }
  };

  return (
    <div className='group relative overflow-hidden rounded-2xl border border-white/10 bg-white/[0.04] p-5 transition hover:border-fuchsia-400/30 hover:bg-white/[0.06]'>
      <div className='flex items-start gap-4'>
        <div className={'relative flex h-14 w-14 shrink-0 items-center justify-center rounded-2xl bg-gradient-to-br text-lg font-bold text-white shadow-lg ' + voice.color}>
          {initials}
          <button onClick={toggle} aria-label='Preview voice' className='absolute -bottom-2 -right-2 flex h-8 w-8 items-center justify-center rounded-full bg-white text-slate-900 shadow-lg transition hover:scale-110'>
            {playing ? <Square className='h-3.5 w-3.5 fill-current' /> : <Play className='ml-0.5 h-3.5 w-3.5 fill-current' />}
          </button>
        </div>
        <div className='min-w-0 flex-1'>
          <div className='flex items-center gap-1.5'>
            <h3 className='truncate text-[15px] font-bold text-white'>{voice.name}</h3>
            {voice.is_verified && <BadgeCheck className='h-4 w-4 shrink-0 text-cyan-300' />}
          </div>
          <p className='mt-0.5 text-xs text-slate-400'>{voice.accent} · {voice.age_group} {voice.gender}</p>
          <div className='mt-2 flex flex-wrap items-center gap-1.5'>
            <span className='rounded-full bg-white/10 px-2 py-0.5 text-[11px] font-medium text-white'>{meta ? meta.flag + ' ' + meta.name : voice.language_code}</span>
            <span className='rounded-full bg-white/5 px-2 py-0.5 text-[11px] text-slate-300'>{voice.category}</span>
          </div>
        </div>
      </div>
      <p className='mt-4 line-clamp-2 min-h-[2.5rem] text-[13px] leading-relaxed text-slate-300'>{voice.description}</p>
      <div className='mt-3 flex items-center justify-between border-t border-white/10 pt-3 text-xs text-slate-400'>
        <span className='flex items-center gap-1'><Star className='h-3.5 w-3.5 fill-amber-300 text-amber-300' /><span className='font-semibold text-white'>{Number(voice.rating).toFixed(1)}</span> · {formatUses(voice.uses_count)} dubs</span>
        <span className='flex items-center gap-1 text-emerald-300'><ShieldCheck className='h-3.5 w-3.5' /> Licensed · browser preview</span>
      </div>
      {onUse && (
        <button onClick={() => onUse(voice)} className='mt-3 flex w-full items-center justify-center gap-1.5 rounded-xl bg-white/5 py-2.5 text-sm font-semibold text-white transition group-hover:bg-gradient-to-r group-hover:from-violet-500 group-hover:to-fuchsia-500'>Dub with {voice.name.split(' ')[0]} <ArrowRight className='h-4 w-4' /></button>
      )}
    </div>
  );
}
