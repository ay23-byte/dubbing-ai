/**
 * Waveform visualisation (P09).
 *
 * Peaks come from decoding the actual media in the browser with the Web Audio API — there is no
 * synthesised shape. If the browser cannot decode the file (unsupported codec, CORS, missing URL)
 * the component says so instead of drawing a plausible-looking wave.
 */
import { useEffect, useRef, useState } from 'react';
import { type Peaks, peaksFromBuffer } from '../lib/waveform';

export interface WaveformProps {
  src: string | null;
  /** Playback position in seconds, drawn as a playhead. */
  position?: number;
  /** Clicking the wave seeks: receives seconds. */
  onSeek?: (seconds: number) => void;
  height?: number;
  color?: string;
  label: string;
}

export default function Waveform({
  src,
  position = 0,
  onSeek,
  height = 72,
  color = 'var(--accent, #6366f1)',
  label,
}: WaveformProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [peaks, setPeaks] = useState<Peaks | null>(null);
  const peaksRef = useRef<Peaks | null>(null);
  useEffect(() => {
    peaksRef.current = peaks;
  }, [peaks]);
  // No source means nothing to draw: the component reports empty rather than reusing stale peaks.
  const shown = src ? peaks : null;
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!src) return;
    let cancelled = false;
    const AudioContextClass = window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!AudioContextClass) {
      void Promise.resolve().then(() => setError('This browser cannot decode audio for a waveform.'));
      return;
    }
    const context = new AudioContextClass();
    void Promise.resolve().then(() => {
      if (cancelled) return;
      setLoading(true);
      setError(null);
    });
    fetch(src, { credentials: 'omit' })
      .then((response) => {
        if (!response.ok) throw new Error(`media responded ${response.status}`);
        return response.arrayBuffer();
      })
      .then((bytes) => context.decodeAudioData(bytes))
      .then((buffer) => {
        if (!cancelled) setPeaks(peaksFromBuffer(buffer));
      })
      .catch((cause: unknown) => {
        if (!cancelled) setError(cause instanceof Error ? cause.message : 'Could not read this media');
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
        void context.close();
      });
    return () => {
      cancelled = true;
    };
  }, [src]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || !shown) return;
    const ratio = window.devicePixelRatio || 1;
    const width = canvas.clientWidth || 640;
    canvas.width = width * ratio;
    canvas.height = height * ratio;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.scale(ratio, ratio);
    ctx.clearRect(0, 0, width, height);
    const barWidth = width / shown.values.length;
    shown.values.forEach((value, index) => {
      const barHeight = Math.max(1, value * (height - 8));
      ctx.fillStyle = color;
      ctx.globalAlpha = 0.85;
      ctx.fillRect(index * barWidth, (height - barHeight) / 2, Math.max(1, barWidth - 1), barHeight);
    });
    if (shown.duration > 0 && position > 0) {
      const x = Math.min(width, (position / shown.duration) * width);
      ctx.globalAlpha = 1;
      ctx.fillStyle = '#0f172a';
      ctx.fillRect(x, 0, 2, height);
    }
  }, [shown, position, height, color]);

  const duration = shown?.duration ?? 0;

  return (
    <figure className="w-full" data-testid="waveform" data-waveform-state={!src ? 'empty' : loading ? 'loading' : error ? 'error' : shown ? 'ready' : 'empty'}>
      <figcaption className="mb-1 flex items-center justify-between text-xs text-slate-500">
        <span>{label}</span>
        {shown && <span>{duration.toFixed(1)}s decoded</span>}
      </figcaption>
      {error ? (
        <p role="status" className="rounded border border-amber-300 bg-amber-50 p-2 text-xs text-amber-900">
          Waveform unavailable: {error}
        </p>
      ) : (
        <canvas
          ref={canvasRef}
          style={{ width: '100%', height }}
          className="cursor-crosshair rounded bg-slate-100"
          role="img"
          aria-label={`${label} waveform${duration ? `, ${duration.toFixed(1)} seconds` : ''}`}
          onClick={(event) => {
            if (!onSeek || !shown || duration === 0) return;
            const rect = event.currentTarget.getBoundingClientRect();
            onSeek(((event.clientX - rect.left) / rect.width) * duration);
          }}
        />
      )}
      {loading && <p className="text-xs text-slate-500">Decoding media…</p>}
    </figure>
  );
}
