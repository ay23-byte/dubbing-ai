/**
 * Autosave with an explicit, visible lifecycle (P09).
 *
 * States are `idle → pending → saving → saved | error`. `pending` is what lets the UI say
 * "unsaved changes" truthfully; `saved` carries the server timestamp so the panel can show when the
 * last accepted write happened, instead of claiming everything is fine on a timer.
 */
import { useCallback, useEffect, useRef, useState } from 'react';

export type AutosaveState = 'idle' | 'pending' | 'saving' | 'saved' | 'error';

export interface Autosave<T> {
  state: AutosaveState;
  savedAt: Date | null;
  error: string | null;
  /** Queue a value; it is written after `delayMs` of quiet, or immediately via `flush()`. */
  schedule: (value: T) => void;
  flush: () => Promise<void>;
  cancel: () => void;
}

export function useAutosave<T>(
  save: (value: T) => Promise<void>,
  { delayMs = 1200, enabled = true }: { delayMs?: number; enabled?: boolean } = {},
): Autosave<T> {
  const [state, setState] = useState<AutosaveState>('idle');
  const [savedAt, setSavedAt] = useState<Date | null>(null);
  const [error, setError] = useState<string | null>(null);
  const queued = useRef<{ value: T } | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const inFlight = useRef(false);
  const saveRef = useRef(save);
  useEffect(() => {
    saveRef.current = save;
  }, [save]);

  const clearTimer = () => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
  };

  const flush = useCallback(async () => {
    clearTimer();
    if (!queued.current || inFlight.current) return;
    const { value } = queued.current;
    queued.current = null;
    inFlight.current = true;
    setState('saving');
    try {
      await saveRef.current(value);
      setSavedAt(new Date());
      setState('saved');
      setError(null);
    } catch (cause) {
      setState('error');
      setError(cause instanceof Error ? cause.message : 'Could not save');
      // Keep the value so the user can retry without retyping.
      queued.current = { value };
    } finally {
      inFlight.current = false;
    }
  }, []);

  const schedule = useCallback(
    (value: T) => {
      if (!enabled) return;
      queued.current = { value };
      setState('pending');
      clearTimer();
      timer.current = setTimeout(() => void flush(), delayMs);
    },
    [delayMs, enabled, flush],
  );

  useEffect(() => clearTimer, []);

  return { state, savedAt, error, schedule, flush, cancel: () => clearTimer() };
}
