import { useEffect, useMemo, useRef, useState } from 'react';
import { AnimatePresence, motion } from 'framer-motion';
import { Maximize, Pause, Play, Volume2, VolumeX } from 'lucide-react';
import { formatClock } from '../lib/subtitles';

export type SubMode = 'dubbed' | 'original' | 'bilingual' | 'off';

export interface PlayerSub { start_time: number; end_time: number; source_text: string; translated_text: string; }

interface Props {
  src: string;
  subtitles: PlayerSub[];
  mode?: SubMode;
  autoPlay?: boolean;
}

const RATES = [1, 1.25, 1.5, 2];

export default function VideoPlayer({ src, subtitles, mode = 'dubbed', autoPlay = false }: Props) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const boxRef = useRef<HTMLDivElement>(null);
  const [playing, setPlaying] = useState(false);
  const [time, setTime] = useState(0);
  const [duration, setDuration] = useState(0);
  const [volume, setVolume] = useState(0.9);
  const [muted, setMuted] = useState(false);
  const [rateIdx, setRateIdx] = useState(0);

  // Resetting playback state is derived from the prop, not an effect: a new source means a new
  // playback session, so the reset happens during render (React's documented pattern).
  const [loadedSrc, setLoadedSrc] = useState(src);
  if (loadedSrc !== src) {
    setLoadedSrc(src);
    setTime(0);
    setPlaying(false);
    setRateIdx(0);
  }

  useEffect(() => {
    const v = videoRef.current;
    if (!v) return;
    v.playbackRate = 1;
    if (autoPlay) v.play().catch(() => undefined);
  }, [src, autoPlay]);

  const active = useMemo(() => subtitles.find((s) => time >= s.start_time && time <= s.end_time) || null, [subtitles, time]);

  const toggle = () => {
    const v = videoRef.current; if (!v) return;
    if (v.paused) { v.play().catch(() => {}); } else { v.pause(); }
  };

  const seek = (val: number) => { const v = videoRef.current; if (!v) return; v.currentTime = val; setTime(val); };

  const cycleRate = () => {
    const next = (rateIdx + 1) % RATES.length;
    setRateIdx(next);
    if (videoRef.current) videoRef.current.playbackRate = RATES[next];
  };

  const goFull = () => { if (boxRef.current) { if (document.fullscreenElement) document.exitFullscreen().catch(() => {}); else boxRef.current.requestFullscreen().catch(() => {}); } };

  return (
    <div ref={boxRef} className='group/player relative overflow-hidden rounded-2xl border border-white/10 bg-black shadow-2xl shadow-black/60'>
      <video
        ref={videoRef}
        src={src}
        className='aspect-video w-full cursor-pointer object-cover'
        onClick={toggle}
        onPlay={() => setPlaying(true)}
        onPause={() => setPlaying(false)}
        onTimeUpdate={(e) => setTime(e.currentTarget.currentTime)}
        onLoadedMetadata={(e) => { setDuration(e.currentTarget.duration || 0); e.currentTarget.volume = volume; }}
        onVolumeChange={(e) => { setVolume(e.currentTarget.volume); setMuted(e.currentTarget.muted); }}
        onEnded={() => setPlaying(false)}
        playsInline
      />
      <div className='pointer-events-none absolute inset-x-0 bottom-16 flex justify-center px-6 sm:bottom-[4.5rem]'>
        <AnimatePresence mode='wait'>
          {active && mode !== 'off' && (
            <motion.div key={active.start_time + '-' + mode} initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -6 }} transition={{ duration: 0.18 }} className='max-w-2xl rounded-xl bg-black/75 px-4 py-2 text-center backdrop-blur-sm'>
              {(mode === 'dubbed' || mode === 'bilingual') && <p dir='auto' className='text-sm font-semibold leading-snug text-white sm:text-base'>{active.translated_text}</p>}
              {(mode === 'original' || mode === 'bilingual') && <p dir='auto' className={(mode === 'bilingual' ? 'mt-1 text-[11px] text-cyan-200/90 sm:text-xs' : 'text-sm font-medium text-white sm:text-base')}>{active.source_text}</p>}
            </motion.div>
          )}
        </AnimatePresence>
      </div>
      {!playing && (
        <button onClick={toggle} aria-label='Play' className='absolute inset-0 flex items-center justify-center bg-black/20 transition hover:bg-black/10'>
          <span className='flex h-16 w-16 items-center justify-center rounded-full bg-white/95 shadow-2xl transition hover:scale-105'><Play className='ml-1 h-7 w-7 fill-slate-900 text-slate-900' /></span>
        </button>
      )}
      <div className='absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/90 via-black/50 to-transparent px-3 pb-2.5 pt-8 sm:px-4'>
        <input type='range' min={0} max={Math.max(duration, 0.1)} step={0.1} value={time} onChange={(e) => seek(Number(e.target.value))} className='w-full accent-fuchsia-500' aria-label='Seek' />
        <div className='mt-1 flex items-center gap-2 text-white sm:gap-3'>
          <button onClick={toggle} aria-label={playing ? 'Pause' : 'Play'} className='rounded-lg p-1.5 transition hover:bg-white/15'>{playing ? <Pause className='h-5 w-5 fill-current' /> : <Play className='h-5 w-5 fill-current' />}</button>
          <span className='text-xs font-medium tabular-nums text-slate-200'>{formatClock(time)} <span className='text-slate-400'>/ {formatClock(duration)}</span></span>
          <div className='ml-auto flex items-center gap-1 sm:gap-2'>
            {mode !== 'off' && <span className='hidden rounded bg-fuchsia-500/80 px-1.5 py-0.5 text-[10px] font-bold sm:block'>CC</span>}
            <button onClick={cycleRate} className='rounded-lg px-2 py-1 text-xs font-bold transition hover:bg-white/15' title='Playback speed'>{RATES[rateIdx]}x</button>
            <button onClick={() => { if (videoRef.current) videoRef.current.muted = !muted; }} aria-label='Mute' className='rounded-lg p-1.5 transition hover:bg-white/15'>{muted || volume === 0 ? <VolumeX className='h-4.5 w-4.5' /> : <Volume2 className='h-4.5 w-4.5' />}</button>
            <input type='range' min={0} max={1} step={0.05} value={muted ? 0 : volume} onChange={(e) => { const v = Number(e.target.value); if (videoRef.current) { videoRef.current.muted = false; videoRef.current.volume = v; } }} className='hidden w-20 accent-fuchsia-500 sm:block' aria-label='Volume' />
            <button onClick={goFull} aria-label='Fullscreen' className='rounded-lg p-1.5 transition hover:bg-white/15'><Maximize className='h-4.5 w-4.5' /></button>
          </div>
        </div>
      </div>
    </div>
  );
}
