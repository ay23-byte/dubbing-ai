/**
 * Voice review (Phase 05).
 *
 * What it shows, and why each thing is on screen:
 *
 *   - **The text, and what was actually spoken.** Normalisation changes the words a voice reads ("₹1,299" →
 *     "one thousand, two hundred and ninety-nine rupees"), so both are rendered. A reviewer who only saw the
 *     script could not tell a normalisation bug from a voice bug.
 *   - **Measurements, not a badge.** Peak, RMS, clipping, silence, WER and speaker consistency come from the
 *     worker's QA stage. `verified` is true only when a machine measured the clip and it passed; a flagged
 *     clip is *inspectable*, never presented as approved.
 *   - **Flags as reasons.** Every flag carries the numbers behind it (`qa`), so "sounds odd" becomes
 *     "clipping_ratio 0.02" or "WER 0.61 against the intended words".
 *   - **Unresolved segments are loud.** When the run left segments failing after regeneration, the panel says
 *     which ones and that they must not be used in a final render.
 *   - **What it cost.** Provider, model, cache hits, latency and cost come from the run row; `free` and
 *     `unknown` are shown as themselves rather than invented.
 *
 * Actions map 1:1 onto the API: `Speak` and `Re-render flagged` enqueue a job (202); nothing here writes
 * audio, and nothing here claims a language is verified — that is a measurement in `docs/phase05/`.
 */
import { useEffect, useState } from 'react';
import { AlertTriangle, Check, Flag, Loader2, Mic, RefreshCw, Volume2 } from 'lucide-react';
import { api, ApiError, type VoiceClip, type VoiceTrack } from '../lib/api';

interface Props {
  projectId: number;
  language: string;
}

const TONES = ['neutral', 'formal', 'casual', 'educational', 'documentary'] as const;
const EMOTIONS = ['neutral', 'warm', 'calm', 'excited', 'friendly', 'sad', 'serious', 'urgent'] as const;

const STATUS_STYLE: Record<VoiceClip['status'], string> = {
  ok: 'bg-emerald-400/15 text-emerald-200',
  flagged: 'bg-amber-400/15 text-amber-200',
  failed: 'bg-rose-400/15 text-rose-200',
  pending: 'bg-slate-400/15 text-slate-300',
  skipped: 'bg-slate-400/15 text-slate-300',
};

function describe(error: unknown): string {
  if (error instanceof ApiError) {
    return error.isNotConfigured
      ? 'This deployment has no voice provider configured, so nothing can be spoken. The reason comes from the server, not from this page.'
      : error.message;
  }
  return 'Something went wrong. Try again.';
}

function millis(value: number): string {
  const seconds = value / 1000;
  return seconds >= 60 ? `${Math.floor(seconds / 60)}m ${Math.round(seconds % 60)}s` : `${seconds.toFixed(2)}s`;
}

function percent(value: number | null): string {
  return value === null ? 'not measured' : `${(value * 100).toFixed(2)}%`;
}

export default function VoiceReviewPanel({ projectId, language }: Props) {
  const [track, setTrack] = useState<VoiceTrack | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const [tone, setTone] = useState<(typeof TONES)[number]>('neutral');
  const [emotion, setEmotion] = useState<(typeof EMOTIONS)[number]>('neutral');
  const [reloadToken, setReloadToken] = useState(0);

  useEffect(() => {
    let cancelled = false;
    api
      .getVoiceTrack(projectId, language)
      .then((data) => {
        if (cancelled) return;
        setTrack(data);
        setError('');
      })
      .catch((cause: unknown) => {
        if (!cancelled) setError(describe(cause));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [projectId, language, reloadToken]);

  const queue = async (action: () => Promise<{ job: { id: string } }>) => {
    setBusy(true);
    setNotice('');
    setError('');
    try {
      const queued = await action();
      setNotice(`Queued job ${queued.job.id}. Clips appear here once the worker has measured them.`);
    } catch (cause) {
      setError(describe(cause));
    } finally {
      setBusy(false);
    }
  };

  const speak = () =>
    queue(() =>
      api.requestSynthesis({ project_id: projectId, language, tone, emotion, pronounce: true }),
    );

  const reRenderFlagged = () =>
    queue(() => api.regenerateVoiceClips({ project_id: projectId, language, only_flagged: true }));

  const run = track?.latest_run ?? null;
  const counts = track?.counts;

  return (
    <section className="space-y-4">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="flex items-center gap-2 text-lg font-semibold text-white">
            <Volume2 className="h-5 w-5" aria-hidden /> Voice
          </h2>
          <p className="text-sm text-slate-400">
            Every clip below was synthesised, re-transcribed and measured. A clip is only marked verified when it
            passed; flags are shown with their numbers.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <select
            aria-label="Tone"
            className="rounded-md border border-white/10 bg-slate-900 px-2 py-1 text-sm text-white"
            value={tone}
            onChange={(event) => setTone(event.target.value as (typeof TONES)[number])}
          >
            {TONES.map((value) => (
              <option key={value} value={value}>
                {value}
              </option>
            ))}
          </select>
          <select
            aria-label="Emotion"
            className="rounded-md border border-white/10 bg-slate-900 px-2 py-1 text-sm text-white"
            value={emotion}
            onChange={(event) => setEmotion(event.target.value as (typeof EMOTIONS)[number])}
          >
            {EMOTIONS.map((value) => (
              <option key={value} value={value}>
                {value}
              </option>
            ))}
          </select>
          <button
            type="button"
            className="inline-flex items-center gap-2 rounded-md bg-cyan-500 px-3 py-1.5 text-sm font-medium text-slate-950 disabled:opacity-50"
            onClick={speak}
            disabled={busy}
          >
            {busy ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : <Mic className="h-4 w-4" aria-hidden />}
            Speak
          </button>
          <button
            type="button"
            className="inline-flex items-center gap-2 rounded-md border border-white/15 px-3 py-1.5 text-sm text-white disabled:opacity-50"
            onClick={reRenderFlagged}
            disabled={busy || !counts || counts.flagged + counts.failed === 0}
          >
            <RefreshCw className="h-4 w-4" aria-hidden /> Re-render flagged
          </button>
          <button
            type="button"
            aria-label="Refresh"
            className="rounded-md border border-white/15 p-1.5 text-white"
            onClick={() => setReloadToken((value) => value + 1)}
          >
            <RefreshCw className="h-4 w-4" aria-hidden />
          </button>
        </div>
      </header>

      {notice ? (
        <p className="flex items-center gap-2 rounded-md bg-cyan-400/10 px-3 py-2 text-sm text-cyan-200">
          <Check className="h-4 w-4" aria-hidden /> {notice}
        </p>
      ) : null}
      {error ? (
        <p className="flex items-center gap-2 rounded-md bg-rose-400/10 px-3 py-2 text-sm text-rose-200">
          <AlertTriangle className="h-4 w-4" aria-hidden /> {error}
        </p>
      ) : null}

      {run && run.unresolved.length > 0 ? (
        <p className="flex items-start gap-2 rounded-md bg-rose-500/15 px-3 py-2 text-sm text-rose-100">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
          <span>
            {run.unresolved.length} segment(s) still fail QA after regeneration: {run.unresolved.join(', ')}. These
            clips must not be used in a final render.
          </span>
        </p>
      ) : null}

      {run ? (
        <dl className="grid grid-cols-2 gap-2 rounded-md border border-white/10 p-3 text-sm text-slate-300 sm:grid-cols-4">
          <div>
            <dt className="text-xs uppercase tracking-wide text-slate-500">Provider</dt>
            <dd>
              {run.provider ?? 'unknown'} · {run.model ?? 'unknown'}
            </dd>
          </div>
          <div>
            <dt className="text-xs uppercase tracking-wide text-slate-500">Voices</dt>
            <dd>{run.voice_ids.join(', ') || 'none assigned'}</dd>
          </div>
          <div>
            <dt className="text-xs uppercase tracking-wide text-slate-500">Audio</dt>
            <dd>{millis(run.audio_ms)}</dd>
          </div>
          <div>
            <dt className="text-xs uppercase tracking-wide text-slate-500">Cost</dt>
            <dd>{run.cost_status === 'known' ? `$${run.cost_usd?.toFixed(4)}` : run.cost_status}</dd>
          </div>
          <div>
            <dt className="text-xs uppercase tracking-wide text-slate-500">Cache hits</dt>
            <dd>
              {run.cache_hits}/{run.segment_count}
            </dd>
          </div>
          <div>
            <dt className="text-xs uppercase tracking-wide text-slate-500">OK / flagged / failed</dt>
            <dd>
              {run.ok_count} / {run.flagged_count} / {run.failed_count}
            </dd>
          </div>
          <div>
            <dt className="text-xs uppercase tracking-wide text-slate-500">Latency</dt>
            <dd>{run.latency_ms === null ? 'unknown' : millis(run.latency_ms)}</dd>
          </div>
          <div>
            <dt className="text-xs uppercase tracking-wide text-slate-500">Run status</dt>
            <dd>{run.status}</dd>
          </div>
        </dl>
      ) : null}

      {loading ? (
        <p className="flex items-center gap-2 text-sm text-slate-400">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> Loading clips…
        </p>
      ) : null}

      {!loading && track && track.clips.length === 0 ? (
        <p className="rounded-md border border-dashed border-white/10 px-3 py-6 text-center text-sm text-slate-400">
          No clips in {language} yet. &ldquo;Speak&rdquo; queues a synthesis run; the worker stores a clip, its
          measurements and its checksum.
        </p>
      ) : null}

      <ol className="space-y-2">
        {(track?.clips ?? []).map((clip) => (
          <li key={clip.id} className="rounded-md border border-white/10 p-3">
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <span className={`rounded px-1.5 py-0.5 font-medium ${STATUS_STYLE[clip.status]}`}>{clip.status}</span>
              {clip.verified ? (
                <span className="inline-flex items-center gap-1 rounded bg-emerald-400/15 px-1.5 py-0.5 text-emerald-200">
                  <Check className="h-3 w-3" aria-hidden /> verified
                </span>
              ) : (
                <span className="inline-flex items-center gap-1 rounded bg-amber-400/15 px-1.5 py-0.5 text-amber-200">
                  <Flag className="h-3 w-3" aria-hidden /> not verified
                </span>
              )}
              <span className="text-slate-400">
                {millis(clip.start_ms)}–{millis(clip.end_ms)}
              </span>
              <span className="text-slate-400">{clip.voice_label ?? 'no voice'}</span>
              {clip.cached ? <span className="text-slate-400">cache hit</span> : null}
              {clip.regenerated > 0 ? (
                <span className="text-slate-400">re-rendered {clip.regenerated}×</span>
              ) : null}
              {clip.clip_sha256 ? (
                <span className="font-mono text-[10px] text-slate-500" title={clip.clip_sha256}>
                  {clip.clip_sha256.slice(0, 12)}
                </span>
              ) : null}
            </div>

            <p className="mt-2 text-sm text-white">{clip.text}</p>
            {clip.spoken_text && clip.spoken_text !== clip.text ? (
              <p className="mt-1 text-xs text-slate-400">
                spoken as: <span className="text-slate-300">{clip.spoken_text}</span>
              </p>
            ) : null}

            <dl className="mt-2 grid grid-cols-2 gap-x-4 gap-y-1 text-xs text-slate-400 sm:grid-cols-4">
              <div>
                <dt className="inline text-slate-500">peak </dt>
                <dd className="inline">{clip.peak === null ? '—' : clip.peak.toFixed(3)}</dd>
              </div>
              <div>
                <dt className="inline text-slate-500">rms </dt>
                <dd className="inline">{clip.rms === null ? '—' : clip.rms.toFixed(3)}</dd>
              </div>
              <div>
                <dt className="inline text-slate-500">clipping </dt>
                <dd className="inline">{percent(clip.clipping_ratio)}</dd>
              </div>
              <div>
                <dt className="inline text-slate-500">silence </dt>
                <dd className="inline">{percent(clip.silence_ratio)}</dd>
              </div>
              <div>
                <dt className="inline text-slate-500">wer </dt>
                <dd className="inline">{clip.wer === null ? 'not measured' : clip.wer.toFixed(3)}</dd>
              </div>
              <div>
                <dt className="inline text-slate-500">consistency </dt>
                <dd className="inline">{clip.consistency === null ? 'not measured' : clip.consistency.toFixed(3)}</dd>
              </div>
              <div>
                <dt className="inline text-slate-500">rate </dt>
                <dd className="inline">{clip.sample_rate ? `${clip.sample_rate} Hz` : '—'}</dd>
              </div>
              <div>
                <dt className="inline text-slate-500">size </dt>
                <dd className="inline">{clip.bytes === null ? '—' : `${Math.round(clip.bytes / 1024)} KB`}</dd>
              </div>
            </dl>

            {clip.flags.length > 0 ? (
              <p className="mt-2 flex flex-wrap items-center gap-1 text-xs">
                {clip.flags.map((flag) => (
                  <span key={flag} className="rounded bg-amber-400/15 px-1.5 py-0.5 text-amber-200">
                    {flag}
                  </span>
                ))}
              </p>
            ) : null}
          </li>
        ))}
      </ol>
    </section>
  );
}
