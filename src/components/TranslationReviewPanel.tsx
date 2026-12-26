/**
 * Translation review (Phase 04).
 *
 * What it shows, and why each thing is on screen:
 *
 *   - **Source and translation side by side.** A reviewer cannot judge a translation without the line it
 *     came from, so both are always rendered.
 *   - **Flags, not a pass/fail badge.** Each row carries the reasons the worker asked for a human
 *     (`number_missing`, `name_invented`, `untranslated`, …). Editing a row does not clear them: the flags
 *     describe the machine's output, and the row keeps them as history.
 *   - **Staleness.** When the transcript line was corrected after the translation was produced, the row says
 *     so, because the alternative is shipping a dub of a sentence that no longer exists.
 *   - **What the run cost.** Provider, model, latency and cost come from the run row; `free` and `unknown`
 *     are shown as themselves rather than rendered as a made-up number.
 *
 * Actions map 1:1 onto the API: `Translate` and `Regenerate flagged` enqueue a job (202) and say when the
 * worker will fill the rows in; nothing here writes translated text except the reviewer's own edit, which is
 * attributed server-side.
 */
import { useEffect, useState } from 'react';
import { AlertTriangle, Check, Flag, Languages, Loader2, Pencil, RefreshCw, Sparkles } from 'lucide-react';
import {
  api,
  ApiError,
  type Translation,
  type TranslationSegment,
} from '../lib/api';

interface Props {
  projectId: number;
  language: string;
}

const TONES = ['neutral', 'formal', 'casual', 'educational', 'documentary'] as const;

const STATUS_STYLE: Record<TranslationSegment['status'], string> = {
  machine: 'bg-cyan-400/15 text-cyan-200',
  flagged: 'bg-amber-400/15 text-amber-200',
  edited: 'bg-emerald-400/15 text-emerald-200',
  missing: 'bg-slate-400/15 text-slate-300',
  rejected: 'bg-rose-400/15 text-rose-200',
};

function describe(error: unknown): string {
  if (error instanceof ApiError) {
    return error.isNotConfigured
      ? 'This deployment has no translation provider configured, so nothing can be queued. The reason comes from the server, not from this page.'
      : error.message;
  }
  return 'Something went wrong. Try again.';
}

export default function TranslationReviewPanel({ projectId, language }: Props) {
  const [translation, setTranslation] = useState<Translation | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const [tone, setTone] = useState<(typeof TONES)[number]>('neutral');
  const [editingId, setEditingId] = useState<number | null>(null);
  const [draft, setDraft] = useState('');
  const [savingId, setSavingId] = useState<number | null>(null);
  const [reloadToken, setReloadToken] = useState(0);

  /**
   * One read, keyed by project/language and by `reloadToken` (the refresh button bumps it). The request is
   * issued from the effect rather than a callback so a stale response for the previous language can never
   * overwrite fresh rows — the cancelled flag discards it.
   */
  useEffect(() => {
    let cancelled = false;
    api
      .getTranslations(projectId, language)
      .then((data) => {
        if (cancelled) return;
        setTranslation(data);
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

  const queue = async (action: () => Promise<{ message: string }>) => {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const result = await action();
      setNotice(result.message);
    } catch (cause) {
      setError(describe(cause));
    } finally {
      setBusy(false);
    }
  };

  const save = async (segment: TranslationSegment) => {
    setSavingId(segment.id);
    setError('');
    try {
      const result = await api.editTranslation({
        project_id: projectId,
        segment_id: segment.transcript_segment_id,
        language,
        text: draft.trim(),
      });
      setTranslation((current) =>
        current
          ? {
              ...current,
              segments: current.segments.map((row) => (row.id === segment.id ? result.segment : row)),
            }
          : current,
      );
      setNotice(result.changed ? 'Correction saved — it is attributed to you and kept in the edit history.' : 'No change to save.');
      setEditingId(null);
    } catch (cause) {
      setError(describe(cause));
    } finally {
      setSavingId(null);
    }
  };

  const counts = translation?.counts;
  const run = translation?.latest_run ?? null;
  const flaggedIds = (translation?.segments ?? [])
    .filter((segment) => segment.status === 'flagged' || segment.stale)
    .map((segment) => segment.transcript_segment_id);

  return (
    <div className='space-y-3'>
      <div className='rounded-2xl border border-white/10 bg-white/[0.03] p-3.5'>
        <div className='flex items-center justify-between gap-2'>
          <p className='flex items-center gap-1.5 text-[11px] font-bold uppercase tracking-wider text-slate-500'>
            <Languages className='h-3.5 w-3.5' /> Translation · {language}
          </p>
          <button
            onClick={() => {
              setLoading(true);
              setReloadToken((token) => token + 1);
            }}
            disabled={loading}
            aria-label='Reload translations'
            className='rounded-lg p-1.5 text-slate-500 transition hover:bg-white/10 hover:text-white disabled:opacity-40'
          >
            {loading ? <Loader2 className='h-3.5 w-3.5 animate-spin' /> : <RefreshCw className='h-3.5 w-3.5' />}
          </button>
        </div>

        {run ? (
          <p className='mt-1 text-xs text-slate-400'>
            {run.provider ?? 'provider'} · {run.model ?? 'model'} · {run.tone} tone ·{' '}
            {run.cost_status === 'known' && run.cost_usd !== null
              ? `$${run.cost_usd.toFixed(6)}`
              : run.cost_status === 'free'
                ? 'free — local model'
                : 'cost unknown (provider did not report usage)'}
            {run.latency_ms !== null ? ` · ${(run.latency_ms / 1000).toFixed(1)}s` : ''}
          </p>
        ) : (
          <p className='mt-1 text-xs text-slate-500'>Nothing translated into {language} yet.</p>
        )}

        {counts && counts.segments > 0 && (
          <div className='mt-2 flex flex-wrap gap-1.5 text-[10px] font-bold'>
            <span className='rounded-md bg-white/10 px-1.5 py-0.5 text-slate-300'>{counts.segments} lines</span>
            <span className='rounded-md bg-cyan-400/15 px-1.5 py-0.5 text-cyan-200'>{counts.machine} machine</span>
            <span className='rounded-md bg-amber-400/15 px-1.5 py-0.5 text-amber-200'>{counts.flagged} flagged</span>
            <span className='rounded-md bg-emerald-400/15 px-1.5 py-0.5 text-emerald-200'>{counts.edited} edited</span>
            {counts.missing > 0 && <span className='rounded-md bg-rose-400/15 px-1.5 py-0.5 text-rose-200'>{counts.missing} missing</span>}
            {counts.stale > 0 && <span className='rounded-md bg-orange-400/15 px-1.5 py-0.5 text-orange-200'>{counts.stale} stale</span>}
          </div>
        )}

        <div className='mt-3 flex flex-wrap items-center gap-2'>
          <label className='flex items-center gap-1.5 text-[11px] text-slate-400'>
            Tone
            <select
              value={tone}
              onChange={(event) => setTone(event.target.value as (typeof TONES)[number])}
              className='rounded-lg border border-white/10 bg-black/40 px-2 py-1 text-[11px] text-white outline-none'
            >
              {TONES.map((option) => (
                <option key={option} value={option}>
                  {option}
                </option>
              ))}
            </select>
          </label>
          <button
            disabled={busy}
            onClick={() =>
              void queue(() => api.requestTranslation({ project_id: projectId, target_languages: [language], tone }))
            }
            className='flex items-center gap-1 rounded-lg bg-fuchsia-500 px-2.5 py-1.5 text-[11px] font-bold text-white transition hover:bg-fuchsia-400 disabled:opacity-50'
          >
            {busy ? <Loader2 className='h-3 w-3 animate-spin' /> : <Sparkles className='h-3 w-3' />} Translate
          </button>
          <button
            disabled={busy || flaggedIds.length === 0}
            onClick={() =>
              void queue(() =>
                api.regenerateTranslation({ project_id: projectId, language, only_flagged: true, tone }),
              )
            }
            className='flex items-center gap-1 rounded-lg bg-white/10 px-2.5 py-1.5 text-[11px] font-bold text-white transition hover:bg-white/15 disabled:opacity-40'
          >
            <RefreshCw className='h-3 w-3' /> Regenerate {flaggedIds.length > 0 ? `${flaggedIds.length} flagged` : 'flagged'}
          </button>
        </div>

        <p className='mt-2 text-[11px] leading-relaxed text-slate-500'>
          A queued job is not a translation: the worker stores translated text and the quality report when the run finishes.
          Lines you corrected by hand are kept unless you regenerate them explicitly.
        </p>
      </div>

      {error && <p className='rounded-xl border border-rose-400/30 bg-rose-400/10 p-3 text-xs text-rose-200'>{error}</p>}
      {notice && <p className='rounded-xl border border-emerald-400/30 bg-emerald-400/10 p-3 text-xs text-emerald-200'>{notice}</p>}

      {loading && !translation && (
        <p className='flex items-center gap-2 px-1 py-4 text-xs text-slate-500'>
          <Loader2 className='h-3.5 w-3.5 animate-spin' /> Loading translations…
        </p>
      )}

      {translation && translation.segments.length === 0 && !loading && (
        <p className='px-1 py-6 text-center text-xs leading-relaxed text-slate-500'>
          No translated lines for {language}. Request a translation above; the rows appear when the worker stores the run.
        </p>
      )}

      {(translation?.segments ?? []).map((segment) => (
        <div key={segment.id} className='rounded-2xl border border-white/10 bg-white/[0.03] p-3.5'>
          <div className='flex flex-wrap items-center gap-1.5'>
            <span className='rounded-md bg-fuchsia-500/15 px-2 py-0.5 font-mono text-[11px] font-bold text-fuchsia-200'>
              {segment.speaker_label ?? 'SPK'}
            </span>
            <span className={'rounded-md px-1.5 py-0.5 text-[10px] font-bold ' + STATUS_STYLE[segment.status]}>
              {segment.status}
            </span>
            {segment.stale && (
              <span className='flex items-center gap-1 rounded-md bg-orange-400/15 px-1.5 py-0.5 text-[10px] font-bold text-orange-200'>
                <AlertTriangle className='h-2.5 w-2.5' /> source changed since translation
              </span>
            )}
            {segment.flags.map((flag) => (
              <span key={flag} className='flex items-center gap-1 rounded-md bg-amber-400/10 px-1.5 py-0.5 text-[10px] font-bold text-amber-200'>
                <Flag className='h-2.5 w-2.5' /> {flag}
              </span>
            ))}
            <span className='ml-auto'>
              {editingId === segment.id ? (
                <button
                  onClick={() => void save(segment)}
                  disabled={savingId === segment.id || draft.trim().length === 0}
                  className='flex items-center gap-1 rounded-lg bg-emerald-400 px-2.5 py-1 text-[11px] font-bold text-slate-900 disabled:opacity-50'
                >
                  {savingId === segment.id ? <Loader2 className='h-3 w-3 animate-spin' /> : <Check className='h-3 w-3' />} Save
                </button>
              ) : (
                <button
                  onClick={() => {
                    setEditingId(segment.id);
                    setDraft(segment.text);
                  }}
                  aria-label='Correct this translation'
                  className='rounded-lg p-1.5 text-slate-500 transition hover:bg-white/10 hover:text-white'
                >
                  <Pencil className='h-3.5 w-3.5' />
                </button>
              )}
            </span>
          </div>

          <p className='mt-2 text-xs leading-relaxed text-slate-500' dir='auto'>
            {segment.source_text}
          </p>
          {editingId === segment.id ? (
            <textarea
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
              rows={2}
              dir='auto'
              className='mt-2 w-full rounded-xl border border-fuchsia-400/50 bg-black/40 px-3 py-2 text-sm text-white outline-none'
            />
          ) : (
            <p dir='auto' className='mt-1.5 text-sm font-medium leading-relaxed text-white'>
              {segment.text || '— no text stored for this line —'}
            </p>
          )}
          {segment.transliteration && (
            <p dir='auto' className='mt-1 text-xs italic text-slate-400'>
              transliteration: {segment.transliteration}
            </p>
          )}
          <p className='mt-1 text-[10px] text-slate-500'>
            {segment.provider ?? 'provider'} · {segment.model ?? 'model'}
            {segment.tone ? ` · ${segment.tone}` : ''}
            {segment.confidence !== null ? ` · confidence ${(segment.confidence * 100).toFixed(0)}%` : ''}
            {segment.edit_count > 0 ? ` · ${segment.edit_count} correction${segment.edit_count === 1 ? '' : 's'}` : ''}
            {segment.prompt_version ? ` · prompt ${segment.prompt_version}` : ''}
          </p>
        </div>
      ))}
    </div>
  );
}
