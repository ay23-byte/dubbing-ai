/**
 * Timeline-based subtitle and segment editor (P09).
 *
 * Every edit is a real `PATCH` against `/api/workspace/translations` (translated text) or
 * `/api/workspace/transcript` (source text). Nothing is stored in the browser as if it were
 * persisted: the timeline shows `unsaved`, `saving`, `saved <time>` or `not saved — retry`, and undo
 * replays the previous value through the same endpoint.
 *
 * Regeneration and pronunciation are wired to the pipeline endpoints; when the deployment has no
 * provider the server's refusal is displayed verbatim, so the user sees *why* nothing was produced.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api, ApiError, type TranslationEdit, type TranslationSegment } from '../lib/api';
import { useAutosave } from '../hooks/useAutosave';
import { useUndoRedo } from '../hooks/useUndoRedo';

export interface TimelineProps {
  projectId: number;
  language: string;
  segments: TranslationSegment[];
  /** Playback position from the video element, in seconds. */
  position: number;
  onSeek: (seconds: number) => void;
  onChanged: (segments: TranslationSegment[]) => void;
  canEdit: boolean;
}

function formatTime(seconds: number): string {
  const s = Math.max(0, seconds);
  const m = Math.floor(s / 60);
  const rest = (s % 60).toFixed(2).padStart(5, '0');
  return `${String(m).padStart(2, '0')}:${rest}`;
}

export default function SubtitleTimeline({
  projectId,
  language,
  segments,
  position,
  onSeek,
  onChanged,
  canEdit,
}: TimelineProps) {
  const [drafts, setDrafts] = useState<Record<number, string>>({});
  const [notice, setNotice] = useState<string | null>(null);
  const [regenerating, setRegenerating] = useState<number | null>(null);
  const [pronunciation, setPronunciation] = useState<{ segment: TranslationSegment; spoken: string } | null>(null);
  const [historyFor, setHistoryFor] = useState<number | null>(null);
  const [versions, setVersions] = useState<Record<number, TranslationEdit[]>>({});
  const [historyError, setHistoryError] = useState<string | null>(null);

  const loadHistory = useCallback(
    async (segmentId: number) => {
      if (historyFor === segmentId) {
        setHistoryFor(null);
        return;
      }
      setHistoryFor(segmentId);
      setHistoryError(null);
      try {
        const response = await api.getTranslationHistory(projectId, language, segmentId);
        setVersions((current) => ({ ...current, [segmentId]: response.edits }));
      } catch (cause) {
        setHistoryError(cause instanceof ApiError ? `${cause.code}: ${cause.message}` : 'Could not load version history');
      }
    },
    [historyFor, language, projectId],
  );

  /** Restore a stored version: the previous text the server recorded, written back through the API. */
  const restoreVersion = useCallback(
    async (segment: TranslationSegment, version: TranslationEdit) => {
      setHistoryError(null);
      try {
        const patched = await api.editTranslation({
          project_id: projectId,
          segment_id: segment.id,
          language,
          text: version.previous_text,
        });
        onChanged(segments.map((row) => (row.id === segment.id ? { ...row, ...patched.segment } : row)));
        setDrafts((current) => ({ ...current, [segment.id]: version.previous_text }));
        const response = await api.getTranslationHistory(projectId, language, segment.id);
        setVersions((current) => ({ ...current, [segment.id]: response.edits }));
      } catch (cause) {
        setHistoryError(cause instanceof ApiError ? `${cause.code}: ${cause.message}` : 'Could not restore that version');
      }
    },
    [language, onChanged, projectId, segments],
  );
  const undoTarget = useRef<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const history = useUndoRedo((cause) => setError(cause instanceof Error ? cause.message : 'Edit failed'));

  const duration = Math.max(1, ...segments.map((s) => s.end_ms / 1000));
  const active = segments.find((s) => position * 1000 >= s.start_ms && position * 1000 < s.end_ms) ?? null;

  const commit = useCallback(
    async (value: { segmentId: number; text: string }) => {
      const original = segments.find((s) => s.id === value.segmentId);
      const patched = await api.editTranslation({
        project_id: projectId,
        segment_id: value.segmentId,
        language,
        text: value.text,
      });
      const next = segments.map((s) => (s.id === value.segmentId ? { ...s, ...patched.segment } : s));
      undoTarget.current = value.segmentId;
      onChanged(next);
      if (original) {
        const previous = original.text;
        history.record({
          label: `Edited segment ${original.sequence + 1}`,
          apply: async () => {
            await api.editTranslation({
              project_id: projectId,
              segment_id: value.segmentId,
              language,
              text: value.text,
            });
            onChanged(next);
            // The textarea shows the draft when one exists, so redo must move the draft too.
            setDrafts((d) => ({ ...d, [value.segmentId]: value.text }));
          },
          revert: async () => {
            await api.editTranslation({
              project_id: projectId,
              segment_id: value.segmentId,
              language,
              text: previous,
            });
            onChanged(segments.map((s) => (s.id === value.segmentId ? { ...s, text: previous } : s)));
            setDrafts((d) => ({ ...d, [value.segmentId]: previous }));
          },
        });
      }
    },
    [history, language, onChanged, projectId, segments],
  );

  const autosave = useAutosave(commit, { enabled: canEdit });

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const meta = event.metaKey || event.ctrlKey;
      if (!meta) return;
      if (event.key.toLowerCase() === 'z') {
        const target = event.target as HTMLElement;
        // Inside a text field the browser's own undo wins — we only take over elsewhere.
        if (target.tagName === 'TEXTAREA' || target.tagName === 'INPUT') return;
        event.preventDefault();
        void (event.shiftKey ? history.redo() : history.undo());
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [history]);

  const flags = useMemo(() => {
    const map = new Map<number, string[]>();
    segments.forEach((segment) => {
      if (segment.flags.length) map.set(segment.id, segment.flags);
    });
    return map;
  }, [segments]);

  const requestRegeneration = async (segment: TranslationSegment) => {
    setRegenerating(segment.id);
    setNotice(null);
    try {
      const job = await api.regenerateTranslation({ project_id: projectId, language, segment_ids: [segment.id] });
      setNotice(`Regeneration queued for segment ${segment.sequence + 1} (job ${job.job.id.slice(0, 8)}). The text stays as it is until the worker returns.`);
    } catch (cause) {
      setNotice(cause instanceof ApiError ? `${cause.code}: ${cause.message}` : 'Regeneration request failed');
    } finally {
      setRegenerating(null);
    }
  };

  const savePronunciation = async () => {
    if (!pronunciation) return;
    try {
      await api.savePronunciation({
        project_id: projectId,
        language,
        term: pronunciation.segment.source_text.slice(0, 80),
        spoken: pronunciation.spoken,
        kind: 'literal',
        note: `segment ${pronunciation.segment.sequence + 1}`,
      });
      setNotice('Pronunciation saved. Regenerate the clip to hear it.');
      setPronunciation(null);
    } catch (cause) {
      setNotice(cause instanceof ApiError ? `${cause.code}: ${cause.message}` : 'Could not save pronunciation');
    }
  };

  return (
    <section aria-labelledby="timeline-heading" data-testid="subtitle-timeline" className="space-y-3">
      <header className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="timeline-heading" className="text-sm font-semibold text-slate-800">
          Timeline · {language.toUpperCase()}
        </h2>
        <div className="flex items-center gap-2 text-xs">
          <span data-testid="autosave-state" data-state={autosave.state} className="rounded bg-slate-100 px-2 py-1">
            {autosave.state === 'saved' && autosave.savedAt
              ? `saved ${autosave.savedAt.toLocaleTimeString()}`
              : autosave.state === 'pending'
                ? 'unsaved changes'
                : autosave.state === 'saving'
                  ? 'saving…'
                  : autosave.state === 'error'
                    ? `not saved — ${autosave.error ?? 'retry'}`
                    : 'no changes yet'}
          </span>
          <button
            type="button"
            className="rounded border px-2 py-1 disabled:opacity-40"
            onClick={() => void history.undo()}
            disabled={!history.canUndo}
            title={history.undoLabel ? `Undo: ${history.undoLabel}` : 'Nothing to undo'}
          >
            Undo
          </button>
          <button
            type="button"
            className="rounded border px-2 py-1 disabled:opacity-40"
            onClick={() => void history.redo()}
            disabled={!history.canRedo}
            title={history.redoLabel ? `Redo: ${history.redoLabel}` : 'Nothing to redo'}
          >
            Redo
          </button>
        </div>
      </header>

      {/* Timeline: one block per segment, positioned by real start/end times. */}
      <div
        className="relative h-16 w-full rounded bg-slate-100"
        role="group"
        aria-label="Subtitle timeline"
        data-testid="timeline-track"
      >
        {segments.map((segment) => {
          const left = (segment.start_ms / 1000 / duration) * 100;
          const width = Math.max(0.6, ((segment.end_ms - segment.start_ms) / 1000 / duration) * 100);
          const isActive = active?.id === segment.id;
          return (
            <button
              key={segment.id}
              type="button"
              onClick={() => onSeek(segment.start_ms / 1000)}
              style={{ left: `${left}%`, width: `${width}%` }}
              className={`absolute top-2 h-8 overflow-hidden rounded px-1 text-[10px] ${
                isActive ? 'bg-indigo-600 text-white' : segment.status === 'flagged' ? 'bg-amber-300 text-slate-900' : 'bg-white text-slate-700'
              }`}
              aria-label={`Segment ${segment.sequence + 1}, ${formatTime(segment.start_ms / 1000)} to ${formatTime(segment.end_ms / 1000)}`}
              aria-current={isActive ? 'true' : undefined}
            >
              {segment.sequence + 1}
            </button>
          );
        })}
        <div
          className="pointer-events-none absolute top-0 h-full w-px bg-indigo-700"
          style={{ left: `${Math.min(100, (position / duration) * 100)}%` }}
          aria-hidden="true"
        />
      </div>

      {notice && (
        <p role="status" className="rounded border border-indigo-200 bg-indigo-50 p-2 text-xs text-indigo-900">
          {notice}
        </p>
      )}
      {error && (
        <p role="alert" className="rounded border border-red-300 bg-red-50 p-2 text-xs text-red-900">
          {error}
        </p>
      )}

      {segments.length === 0 ? (
        <p className="rounded border border-dashed p-4 text-sm text-slate-500" data-testid="timeline-empty">
          No translated segments yet. Run a translation to fill the timeline — nothing is shown before the
          pipeline produces it.
        </p>
      ) : (
        <ol className="space-y-2" data-testid="segment-list">
          {segments.map((segment) => {
            const draft = drafts[segment.id] ?? segment.text;
            const dirty = draft !== segment.text;
            return (
              <li
                key={segment.id}
                data-testid="segment-row"
                data-segment-id={segment.id}
                className={`rounded border p-2 ${active?.id === segment.id ? 'border-indigo-400 bg-indigo-50/40' : 'border-slate-200'}`}
              >
                <div className="flex items-center justify-between gap-2 text-xs text-slate-500">
                  <span>
                    #{segment.sequence + 1} · {formatTime(segment.start_ms / 1000)}–{formatTime(segment.end_ms / 1000)}
                    {segment.speaker_label ? ` · ${segment.speaker_label}` : ''}
                  </span>
                  <span className="flex items-center gap-1">
                    <span
                      className={`rounded px-1 ${segment.status === 'machine' ? 'bg-slate-100' : segment.status === 'edited' ? 'bg-emerald-100 text-emerald-800' : 'bg-amber-100 text-amber-900'}`}
                    >
                      {segment.status}
                    </span>
                    {flags.get(segment.id)?.map((flag) => (
                      <span key={flag} className="rounded bg-amber-100 px-1 text-amber-900">
                        {flag}
                      </span>
                    ))}
                  </span>
                </div>
                <p className="mt-1 text-xs italic text-slate-500" data-testid="segment-source">
                  {segment.source_text}
                </p>
                <label className="sr-only" htmlFor={`seg-${segment.id}`}>
                  Translation for segment {segment.sequence + 1}
                </label>
                <textarea
                  id={`seg-${segment.id}`}
                  data-testid="segment-input"
                  className="mt-1 w-full rounded border p-2 text-sm disabled:bg-slate-50"
                  value={draft}
                  rows={2}
                  disabled={!canEdit}
                  onChange={(event) => {
                    const text = event.target.value;
                    setDrafts((d) => ({ ...d, [segment.id]: text }));
                    autosave.schedule({ segmentId: segment.id, text });
                  }}
                  onBlur={() => void autosave.flush()}
                />
                <div className="mt-1 flex flex-wrap gap-2 text-xs">
                  <button
                    type="button"
                    className="rounded border px-2 py-1 disabled:opacity-40"
                    disabled={!canEdit || regenerating === segment.id}
                    onClick={() => void requestRegeneration(segment)}
                  >
                    {regenerating === segment.id ? 'Queuing…' : 'Regenerate this segment'}
                  </button>
                  <button
                    type="button"
                    className="rounded border px-2 py-1 disabled:opacity-40"
                    disabled={!canEdit}
                    onClick={() => setPronunciation({ segment, spoken: draft })}
                  >
                    Pronunciation…
                  </button>
                  <button
                    type="button"
                    className="rounded border px-2 py-1"
                    data-testid="history-toggle"
                    aria-expanded={historyFor === segment.id}
                    onClick={() => void loadHistory(segment.id)}
                  >
                    Version history
                  </button>
                  {dirty && (
                    <button type="button" className="rounded border px-2 py-1" onClick={() => void autosave.flush()}>
                      Save now
                    </button>
                  )}
                </div>
                {historyFor === segment.id && (
                  <div data-testid="version-history" className="mt-2 rounded border border-slate-200 bg-slate-50 p-2 text-xs">
                    <p className="font-semibold text-slate-700">Version history (from the server)</p>
                    {historyError && (
                      <p role="alert" className="text-red-700">
                        {historyError}
                      </p>
                    )}
                    {(versions[segment.id] ?? []).length === 0 ? (
                      <p className="text-slate-500">No earlier version was recorded for this segment.</p>
                    ) : (
                      <ol className="mt-1 space-y-1">
                        {(versions[segment.id] ?? []).map((edit) => (
                          <li key={edit.id} className="flex items-start justify-between gap-2">
                            <span>
                              <span className="text-slate-500">{new Date(edit.created_at).toLocaleString()} · {edit.actor ?? 'unknown'}</span>
                              <br />
                              <span className="italic">“{edit.previous_text}”</span> → “{edit.text}”
                            </span>
                            <button
                              type="button"
                              className="shrink-0 rounded border px-2 py-1 disabled:opacity-40"
                              disabled={!canEdit}
                              onClick={() => void restoreVersion(segment, edit)}
                            >
                              Restore
                            </button>
                          </li>
                        ))}
                      </ol>
                    )}
                  </div>
                )}
              </li>
            );
          })}
        </ol>
      )}

      {pronunciation && (
        <div role="dialog" aria-modal="true" aria-labelledby="pron-heading" className="rounded border border-slate-300 p-3">
          <h3 id="pron-heading" className="text-sm font-semibold">
            Pronunciation for segment {pronunciation.segment.sequence + 1}
          </h3>
          <p className="text-xs text-slate-500">
            Source: <span className="italic">{pronunciation.segment.source_text}</span>
          </p>
          <label className="mt-2 block text-xs font-medium" htmlFor="spoken">
            Spoken form (what the voice should read)
          </label>
          <input
            id="spoken"
            className="mt-1 w-full rounded border p-2 text-sm"
            value={pronunciation.spoken}
            onChange={(event) => setPronunciation({ ...pronunciation, spoken: event.target.value })}
          />
          <div className="mt-2 flex gap-2">
            <button type="button" className="rounded bg-slate-900 px-3 py-1 text-xs text-white" onClick={() => void savePronunciation()}>
              Save pronunciation
            </button>
            <button type="button" className="rounded border px-3 py-1 text-xs" onClick={() => setPronunciation(null)}>
              Cancel
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
