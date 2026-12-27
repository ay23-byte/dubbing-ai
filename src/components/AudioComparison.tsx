/**
 * Original versus dubbed audio, explicitly distinguished (P09).
 *
 * The two sources are labelled, colour-coded and reported to assistive technology as *different*
 * tracks; the browser never plays them as if they were the same thing, and a missing dubbed track is
 * stated rather than replaced with the original.
 */
import { useRef, useState } from 'react';
import Waveform from './Waveform';

export interface AudioComparisonProps {
  originalSrc: string | null;
  dubbedSrc: string | null;
  dubbedLanguage: string | null;
  onOriginalSeek?: (seconds: number) => void;
  onDubbedSeek?: (seconds: number) => void;
}

export default function AudioComparison({
  originalSrc,
  dubbedSrc,
  dubbedLanguage,
  onOriginalSeek,
  onDubbedSeek,
}: AudioComparisonProps) {
  const [mode, setMode] = useState<'original' | 'dubbed'>('original');
  const originalRef = useRef<HTMLAudioElement | null>(null);
  const dubbedRef = useRef<HTMLAudioElement | null>(null);

  const play = async (which: 'original' | 'dubbed') => {
    const a = originalRef.current;
    const b = dubbedRef.current;
    if (!a || !b) return;
    if (which === 'original') {
      b.pause();
      await a.play().catch(() => undefined);
    } else {
      a.pause();
      await b.play().catch(() => undefined);
    }
    setMode(which);
  };

  return (
    <section aria-labelledby="compare-heading" data-testid="audio-comparison" className="space-y-2">
      <h2 id="compare-heading" className="text-sm font-semibold text-slate-800">
        Audio comparison
      </h2>
      <div className="flex gap-2" role="group" aria-label="Choose which track to compare">
        <button
          type="button"
          data-testid="compare-original"
          aria-pressed={mode === 'original'}
          className={`rounded border px-3 py-1 text-xs ${mode === 'original' ? 'border-slate-900 bg-slate-900 text-white' : ''}`}
          onClick={() => void play('original')}
          disabled={!originalSrc}
        >
          Original audio
        </button>
        <button
          type="button"
          data-testid="compare-dubbed"
          aria-pressed={mode === 'dubbed'}
          className={`rounded border px-3 py-1 text-xs ${mode === 'dubbed' ? 'border-indigo-600 bg-indigo-600 text-white' : ''}`}
          onClick={() => void play('dubbed')}
          disabled={!dubbedSrc}
        >
          Dubbed audio{dubbedLanguage ? ` (${dubbedLanguage.toUpperCase()})` : ''}
        </button>
      </div>

      <div data-testid="track-original" data-track="original" className="rounded border border-slate-200 p-2">
        <Waveform src={originalSrc} label="Original audio — as recorded" onSeek={onOriginalSeek} color="#475569" />
        <audio ref={originalRef} src={originalSrc ?? undefined} controls className="mt-1 w-full" data-testid="audio-original" aria-label="Original audio track" />
      </div>

      <div data-testid="track-dubbed" data-track="dubbed" className="rounded border border-indigo-200 p-2">
        {dubbedSrc ? (
          <>
            <Waveform src={dubbedSrc} label={`Dubbed audio — ${dubbedLanguage?.toUpperCase() ?? 'target language'}`} onSeek={onDubbedSeek} color="#4f46e5" />
            <audio ref={dubbedRef} src={dubbedSrc} controls className="mt-1 w-full" data-testid="audio-dubbed" aria-label="Dubbed audio track" />
          </>
        ) : (
          <p role="status" data-testid="dubbed-missing" className="p-3 text-xs text-slate-600">
            No dubbed track exists for this project yet. Nothing is substituted here — the original audio is
            shown above and stays labelled as the original.
          </p>
        )}
      </div>
    </section>
  );
}
