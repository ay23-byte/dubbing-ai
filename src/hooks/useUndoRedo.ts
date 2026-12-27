/**
 * Undo/redo for edits the server supports (P09).
 *
 * The stack stores *operations*, not snapshots: each entry knows how to apply itself and how to
 * revert. An operation only enters the history once the server has accepted it, so `undo` never
 * claims to have reverted something that never persisted — a failed save leaves the history
 * untouched and surfaces the error instead.
 */
import { useCallback, useMemo, useRef, useState } from 'react';

export interface Operation {
  /** Human label, shown in the history list ("Edited segment 4"). */
  label: string;
  apply: () => Promise<void>;
  revert: () => Promise<void>;
}

export interface UndoRedo {
  undoLabel: string | null;
  redoLabel: string | null;
  canUndo: boolean;
  canRedo: boolean;
  /** Push an operation that has already been applied on the server. */
  record: (operation: Operation) => void;
  undo: () => Promise<void>;
  redo: () => Promise<void>;
  reset: () => void;
  history: Array<{ label: string; direction: 'undo' | 'redo' }>;
}

const LIMIT = 50;

export function useUndoRedo(onError?: (error: unknown) => void): UndoRedo {
  const [undoStack, setUndoStack] = useState<Operation[]>([]);
  const [redoStack, setRedoStack] = useState<Operation[]>([]);
  const busy = useRef(false);

  const record = useCallback((operation: Operation) => {
    setUndoStack((stack) => [...stack.slice(-(LIMIT - 1)), operation]);
    setRedoStack([]);
  }, []);

  const run = useCallback(
    async (direction: 'undo' | 'redo') => {
      if (busy.current) return;
      const source = direction === 'undo' ? undoStack : redoStack;
      const operation = source.at(-1);
      if (!operation) return;
      busy.current = true;
      try {
        if (direction === 'undo') await operation.revert();
        else await operation.apply();
        const move = (stack: Operation[]) => stack.slice(0, -1);
        if (direction === 'undo') {
          setUndoStack(move);
          setRedoStack((stack) => [...stack, operation]);
        } else {
          setRedoStack(move);
          setUndoStack((stack) => [...stack, operation]);
        }
      } catch (error) {
        onError?.(error);
      } finally {
        busy.current = false;
      }
    },
    [onError, redoStack, undoStack],
  );

  return useMemo(
    () => ({
      undoLabel: undoStack.at(-1)?.label ?? null,
      redoLabel: redoStack.at(-1)?.label ?? null,
      canUndo: undoStack.length > 0,
      canRedo: redoStack.length > 0,
      record,
      undo: () => run('undo'),
      redo: () => run('redo'),
      reset: () => {
        setUndoStack([]);
        setRedoStack([]);
      },
      history: [
        ...undoStack.map((op) => ({ label: op.label, direction: 'undo' as const })).reverse(),
        ...redoStack.map((op) => ({ label: op.label, direction: 'redo' as const })),
      ],
    }),
    [record, redoStack, run, undoStack],
  );
}
